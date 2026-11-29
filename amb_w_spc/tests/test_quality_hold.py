# TASKS-414 Part B (decisions 396-403), DB-free: the hold action on a lot record.
#
#   * a submittable Quality Hold places a hand hold through the lot's one writer (ONE history row naming it) and
#     its whitelisted `lift` lifts it; Cancel is refused; one hold in force per record
#   * who (396): Quality User / Quality Manager (and System Manager, the Administrator login) place; only a Quality
#     Manager lifts, never the placer (by person); the Administrator login lifts, recorded by name, unless it placed
#   * a lift gives the stored certificate verdict (the worst of the standing ones), or Pending; never a release
#     without a certificate (400); a certificate in Pending Supervisor does not stop it
#   * the seam (397): the writer's two hold paths refuse any caller but the Quality Hold controller
#   * `held_record` walks up `parent_batch_amb` with a loop guard (398)
#   * one summary per place and per lift through the release summary's sender (399, 328, 333)
#   * the DocType JSON, the form scripts and the wiring
#
# The controller runs against the in-memory lot table of test_lot_quality (`Table`) through the module's seam and a
# fake frappe; the form scripts run under node with a stubbed `frappe` (skipped when node is not installed).
#
# Run: python -m unittest amb_w_spc.tests.test_quality_hold   (no site needed)

import ast
import contextlib
import json
import pathlib
import shutil
import subprocess
import types
import unittest
from unittest import mock

import frappe as real_frappe

from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.sfc_manufacturing.doctype.quality_hold import quality_hold as qh
from amb_w_spc.tests import test_release_summary as trs
from amb_w_spc.tests.test_lot_quality import (
	INTERNAL,
	NoOutgoingAccount,
	Refused,
	Table,
	fake_frappe,
	rec,
	site,
)

APP = pathlib.Path(lq.__file__).resolve().parent.parent  # amb_w_spc/amb_w_spc
QH_DIR = pathlib.Path(qh.__file__).resolve().parent
QH_JSON = QH_DIR / "quality_hold.json"
QH_JS = QH_DIR / "quality_hold.js"
QH_LIST_JS = QH_DIR / "quality_hold_list.js"
LOT_JS = APP / "sfc_manufacturing" / "doctype" / "batch_amb" / "batch_amb.js"

QM1, QM2, QU, SM, OTHER, ADMIN = "qm-one", "qm-two", "qu-one", "sm-one", "maker-one", "Administrator"
WO_OWNER = "planner"
ROLES = {
	QM1: ["Quality Manager"],
	QM2: ["Quality Manager"],
	QU: ["Quality User"],
	SM: ["System Manager"],
	OTHER: ["Manufacturing User"],
	ADMIN: [],  # the login passes by its name, not by a role
}
EMAIL = {user: f"mail-{user}" for user in (QM1, QM2, QU, SM, OTHER, WO_OWNER)}
EMAIL[ADMIN] = "mail-admin"
MUTED = "summary not sent: mail is muted"


class HoldDoc(qh.QualityHold):
	"""A Quality Hold without the framework's constructor: the controller's own methods, on plain attributes."""

	def __init__(self, s, name, **fields):
		self.__dict__.update(
			doctype=lq.QUALITY_HOLD,
			name=name,
			lot=None,
			reason=None,
			state=None,
			origin="By hand",
			quality_inspection=None,
			placed_by=None,
			placed_on=None,
			lifted_by=None,
			lifted_on=None,
			lift_reason=None,
			docstatus=0,
			_table_fieldnames=set(),
		)
		self.__dict__.update(fields)
		self.db_sets = []
		s.holds[name] = self

	def db_set(self, values, value=None, **kwargs):
		self.db_sets.append(dict(values))
		self.__dict__.update(values)


class Site:
	"""The lot table, the holds, the users and their roles, a Work Order: what the controller and the summary read."""

	def __init__(self, *records, users=None, work_order="WO-1", wo_owner=WO_OWNER):
		self.table = Table(*records)
		self.holds, self.locks, self.other_reads, self.savers = {}, [], [], []
		self.hold_reads = []  # every read of a Quality Hold in force: (lot, for_update)
		self.releases = []  # what `release` the writer's table carried at each save
		self.events = []  # the lift's reads, in order: ("lot of", hold), ("lock", lot), ("hold", name, for_update)
		self.users = {u: {"enabled": 1, "email": e} for u, e in EMAIL.items()} if users is None else users
		self.work_order, self.wo_owner = work_order, wo_owner
		self.f = f = fake_frappe()
		f.get_roles.side_effect = lambda user=None: list(ROLES.get(user or f.session.user, []))
		f.utils.now_datetime.return_value = "2026-11-29 15:00:00"
		f.db.get_value.side_effect = self.get_value
		f.db.exists.side_effect = lambda dt, name: dt == lq.DOCTYPE and name in self.table.rows
		f.get_doc.side_effect = self.get_doc
		save = self.table.save

		def saved(*args, **kwargs):
			self.savers.append(f.session.user)
			self.releases.append(getattr(self.table, "release", None))
			return save(*args, **kwargs)

		self.table.save = saved

	def get_value(self, dt, name, fields, as_dict=False, for_update=False, order_by=None):
		if dt == lq.DOCTYPE:
			row = self.table.rows.get(name)
			if row is None:
				return None
			if fields == "work_order_ref":
				return self.work_order
			if fields == "name":
				if for_update:
					self.locks.append(name)
					self.events.append(("lock", name))
				return name
			return {k: row.get(k) for k in fields}
		if dt == lq.QUALITY_HOLD and isinstance(name, str):  # one hold, by its name
			self.events.append(("lot of", name))
			hold = self.holds.get(name)
			return hold.get(fields) if hold else None
		if dt == lq.QUALITY_HOLD:
			self.hold_reads.append((name["lot"], for_update))
			found = [
				h.name
				for h in sorted(self.holds.values(), key=lambda h: h.name)
				if h.lot == name["lot"]
				and h.docstatus == name["docstatus"]
				and h.state == name["state"]
				and ("name" not in name or h.name != name["name"][1])
			]
			return found[0] if found else None
		if dt == "Work Order":
			return self.wo_owner if name == self.work_order else None
		if dt == "User":
			u = self.users.get(name)
			return None if u is None else {k: u.get(k) for k in fields}
		self.other_reads.append(dt)
		return None

	def get_doc(self, doctype, name, for_update=None):
		assert doctype == lq.QUALITY_HOLD, doctype
		self.events.append(("hold", name, for_update))
		if name not in self.holds:
			raise Refused(f"{name} not found")
		return self.holds[name]

	@contextlib.contextmanager
	def running(self, user, mail=None):
		self.f.session.user = user
		with site(self.table, frappe=self.f, mail=mail), contextlib.ExitStack() as stack:
			stack.enter_context(mock.patch.object(qh, "frappe", self.f))
			stack.enter_context(mock.patch.object(qh, "_", lambda s: s))
			yield self.f

	def new(self, name="QH-26-00001", lot="L", reason="foreign matter found", **fields):
		return HoldDoc(self, name, lot=lot, reason=reason, **fields)

	def submit(self, doc, user=QM1, mail=None):
		"""What Frappe's submit runs of the controller: validate, before_submit, (the write), on_submit."""
		with self.running(user, mail=mail):
			doc.docstatus = 1
			try:
				doc.validate()
				doc.before_submit()
				doc.on_submit()
			except Exception:
				doc.docstatus = 0
				raise
		return doc

	def lift(self, name="QH-26-00001", reason="deviation closed", user=QM2, mail=None):
		with self.running(user, mail=mail):
			return qh.lift(name, reason)

	def placed(self, user=QM1, **kwargs):
		return self.submit(self.new(**kwargs), user=user)

	def mails(self):
		return [c.kwargs for c in self.f.sendmail.call_args_list]


def lot_with(**kw):
	return rec("L", **kw)


# ----------------------------------------------------------------------------------------------------------------
class TestPlace(unittest.TestCase):
	def test_submit_places_the_hold_through_the_writer_with_one_row_naming_it(self):
		s = Site(lot_with(status="Passed", source="Own certificate", cert="CERT-1"))
		doc = s.placed()
		self.assertEqual(
			s.table.state("L"), ("Hold", "Hold action", "CERT-1", "Passed")
		)  # the verdict is kept
		(row,) = s.table.history
		self.assertEqual(row.reason, "hand hold placed: foreign matter found (Quality Hold QH-26-00001)")
		self.assertEqual((doc.state, doc.placed_by, doc.placed_on), ("In force", QM1, "2026-11-29 15:00:00"))
		self.assertEqual(s.savers, [QM1])
		self.assertEqual(s.locks, ["L"])  # the lot row is locked before the "one in force" check

	def test_a_reason_is_required(self):
		for reason in (None, "", "   "):
			with self.subTest(reason=reason):
				s = Site(lot_with())
				with self.assertRaises(Refused):
					s.submit(s.new(reason=reason))
				self.assertEqual((s.table.history, s.table.state("L")), ([], ("Pending", "", None, None)))
				self.assertEqual(s.table.reads, [])  # refused by the controller, before the writer is called

	def test_the_reason_is_stored_trimmed(self):
		s = Site(lot_with())
		doc = s.submit(s.new(reason="  dented drum  "))
		self.assertEqual(doc.reason, "dented drum")
		self.assertIn("hand hold placed: dented drum (", s.table.history[0].reason)

	def test_who_places_a_quality_user_or_manager_a_system_manager_the_administrator_login(self):
		for user in (QU, QM1, SM, ADMIN):
			with self.subTest(user=user):
				s = Site(lot_with())
				self.assertEqual(s.placed(user=user).placed_by, user)
		s = Site(lot_with())
		with self.assertRaises(Refused):
			s.placed(user=OTHER)
		self.assertIn("Quality User or a Quality Manager", s.f.throw.call_args.args[0])
		self.assertEqual(s.table.history, [])

	def test_a_second_hold_in_force_on_the_same_record_is_refused_naming_the_first(self):
		s = Site(lot_with())
		s.placed()
		second = s.new(name="QH-26-00002", reason="again")
		with self.assertRaises(Refused):
			s.submit(second, user=QU)
		message = s.f.throw.call_args.args[0]
		self.assertIn("already on a hand hold by Quality Hold QH-26-00001", message)
		self.assertEqual(len(s.table.history), 1)
		self.assertEqual(second.docstatus, 0)

	def test_the_one_in_force_check_at_submit_is_a_locking_read(self):
		# review finding 5: under REPEATABLE READ only a locking read sees a hold another session committed after
		# this transaction began
		s = Site(lot_with())
		s.placed()
		self.assertEqual(s.hold_reads, [("L", True)])
		with s.running(QU):
			s.new(name="QH-26-00002").validate()  # a draft's save asks nothing
		self.assertEqual(s.hold_reads, [("L", True)])
		self.assertIsNone(qh.in_force_for.__defaults__[0])
		self.assertIs(qh.in_force_for.__defaults__[1], False)  # other readers: a plain read

	def test_a_draft_for_a_held_record_is_allowed_and_holds_nothing(self):
		s = Site(lot_with())
		s.placed()
		draft = s.new(name="QH-26-00002", placed_by=OTHER, state="Lifted", lifted_by=OTHER, lift_reason="x")
		with s.running(QU):
			draft.validate()  # a save of the draft
		self.assertEqual(
			[draft.get(f) for f in (*qh.PLACE_FIELDS, *qh.LIFT_FIELDS)], [None] * 6
		)  # what the client sent is not kept
		self.assertEqual(len(s.table.history), 1)

	def test_a_lifted_hold_does_not_stop_a_new_one(self):
		s = Site(lot_with())
		s.placed()
		s.lift()
		s.submit(s.new(name="QH-26-00002", reason="second look"), user=QU)
		self.assertEqual(s.table.state("L")[:2], ("Hold", "Hold action"))

	def test_the_lot_must_exist(self):
		s = Site(lot_with())
		for lot in (None, "", "NOPE"):
			with self.subTest(lot=lot), self.assertRaises(Refused):
				s.submit(s.new(lot=lot))
		self.assertEqual(s.table.history, [])

	def test_the_place_and_the_lift_save_through_a_table_that_names_the_hold(self):
		# review finding 1: the table's `release` makes the lot's save quiet like a release's (is_release_save)
		s = Site(lot_with())
		s.placed()
		s.lift()
		self.assertEqual(s.releases, [("Quality Hold", "QH-26-00001")] * 2)
		with site():
			table = qh._fresh_table("QH-26-00009")
		self.assertEqual((table.release, table.written_rows), (("Quality Hold", "QH-26-00009"), {}))

	def test_a_record_already_on_a_hand_hold_with_no_quality_hold_is_taken_over_with_one_row(self):
		# for ruling: none can exist where nothing could place one; the new hold takes it, the status stays
		s = Site(lot_with(status="Hold", source="Hold action"))
		s.placed()
		(row,) = s.table.history
		self.assertEqual(s.table.state("L"), ("Hold", "Hold action", None, None))
		self.assertIn("(Quality Hold QH-26-00001)", row.reason)


class TestCancelRefused(unittest.TestCase):
	def test_cancel_is_refused_lift_is_the_way(self):
		s = Site(lot_with())
		doc = s.placed()
		for method in (doc.before_cancel, doc.on_cancel):
			with s.running(QM2), self.assertRaises(Refused):
				method()
			self.assertIn("lifted, not cancelled", s.f.throw.call_args.args[0])
		with s.running(QM2), self.assertRaises(Refused):
			doc.on_trash()
		self.assertEqual(s.table.state("L")[:2], ("Hold", "Hold action"))

	def test_a_draft_may_be_deleted(self):
		s = Site(lot_with())
		with s.running(QU):
			s.new().on_trash()
		s.f.throw.assert_not_called()


# ----------------------------------------------------------------------------------------------------------------
class TestLift(unittest.TestCase):
	def test_a_second_quality_manager_lifts_to_the_certificates_verdict(self):
		s = Site(lot_with(status="Passed", source="Own certificate", cert="CERT-1"))
		s.placed()
		self.assertEqual(s.lift(), "Passed")
		self.assertEqual(s.table.state("L"), ("Passed", "Own certificate", "CERT-1", "Passed"))
		row = s.table.history[-1]
		self.assertEqual(row.reason, "hand hold lifted: deviation closed (Quality Hold QH-26-00001)")
		hold = s.holds["QH-26-00001"]
		self.assertEqual(
			hold.db_sets,
			[
				{
					"state": "Lifted",
					"lifted_by": QM2,
					"lifted_on": "2026-11-29 15:00:00",
					"lift_reason": "deviation closed",
				}
			],
		)
		self.assertEqual(s.savers, [QM1, QM2])
		self.assertEqual(len(s.table.history), 2)  # one row to place, one to lift

	def test_the_lift_locks_the_lot_row_then_the_hold_row_before_any_check(self):
		# coordinator's finding: two Quality Managers lifting at once must not both pass the "in force" check
		s = Site(lot_with())
		s.placed()
		s.events.clear()
		s.lift()
		self.assertEqual(
			s.events[:3], [("lot of", "QH-26-00001"), ("lock", "L"), ("hold", "QH-26-00001", True)]
		)
		# the second lift: refused by the state check, which comes after both locks
		s.events.clear()
		with self.assertRaises(Refused):
			s.lift(user=ADMIN)
		self.assertIn("is not a hold in force (state: Lifted)", s.f.throw.call_args.args[0])
		self.assertEqual(s.events, [("lot of", "QH-26-00001"), ("lock", "L"), ("hold", "QH-26-00001", True)])
		self.assertEqual(len(s.table.history), 2)

	def test_the_placer_cannot_lift(self):
		s = Site(lot_with())
		s.placed(user=QM1)
		with self.assertRaises(Refused):
			s.lift(user=QM1)
		self.assertIn("four eyes, by person", s.f.throw.call_args.args[0])
		self.assertEqual((s.table.state("L")[:2], len(s.table.history)), (("Hold", "Hold action"), 1))

	def test_a_quality_user_or_a_system_manager_cannot_lift(self):
		for user in (QU, SM, OTHER):
			with self.subTest(user=user):
				s = Site(lot_with())
				s.placed(user=QM1)
				with self.assertRaises(Refused):
					s.lift(user=user)
				self.assertIn("Quality Manager only", s.f.throw.call_args.args[0])
				self.assertEqual(s.holds["QH-26-00001"].db_sets, [])

	def test_the_administrator_login_lifts_recorded_by_name(self):
		s = Site(lot_with())
		s.placed(user=QU)
		s.lift(user=ADMIN)
		hold = s.holds["QH-26-00001"]
		self.assertEqual((hold.state, hold.lifted_by), ("Lifted", ADMIN))
		self.assertEqual(s.savers[-1], ADMIN)  # the row's `changed_by` is the session user

	def test_the_administrator_login_that_placed_cannot_lift(self):
		s = Site(lot_with())
		s.placed(user=ADMIN)
		with self.assertRaises(Refused):
			s.lift(user=ADMIN)
		s.lift(user=QM2)
		self.assertEqual(s.holds["QH-26-00001"].lifted_by, QM2)

	def test_only_a_hold_in_force_is_lifted_and_with_a_reason(self):
		s = Site(lot_with())
		s.new()  # a draft
		with self.assertRaises(Refused):
			s.lift()
		s = Site(lot_with())
		s.placed()
		s.table.reads.clear()
		for reason in (None, "", "  "):
			with self.subTest(reason=reason), self.assertRaises(Refused):
				s.lift(reason=reason)
		self.assertEqual(s.table.reads, [])  # refused by the controller, before the writer is called
		s.lift(reason="  closed  ")
		self.assertEqual(s.holds["QH-26-00001"].lift_reason, "closed")
		with self.assertRaises(Refused):
			s.lift()  # lifted already
		self.assertEqual(len(s.table.history), 2)

	def test_a_lifted_hold_or_a_draft_never_lifts_the_hold_of_another_quality_hold(self):
		s = Site(lot_with())
		s.placed()
		s.lift()
		s.submit(s.new(name="QH-26-00002", reason="second look"), user=QU)
		s.new(name="QH-26-00003", reason="a draft for the held record")
		for name in ("QH-26-00001", "QH-26-00003"):
			with self.subTest(name=name), self.assertRaises(Refused):
				s.lift(name=name)
		self.assertEqual(s.table.state("L")[:2], ("Hold", "Hold action"))
		self.assertEqual(s.holds["QH-26-00002"].state, "In force")
		self.assertEqual(len(s.table.history), 3)

	def test_no_certificate_gives_pending_never_a_release(self):
		s = Site(lot_with())
		s.placed()
		self.assertEqual(s.lift(), "Pending")
		self.assertEqual(s.table.state("L"), ("Pending", "", None, None))

	def test_a_certificate_approved_while_held_is_stored_and_taken_at_the_lift(self):
		s = Site(lot_with())
		s.placed()
		with s.running(QM2):
			lq.certificate_approved(INTERNAL, "CERT-1", "L", "Pass")
		self.assertEqual(s.table.state("L"), ("Hold", "Hold action", "CERT-1", "Passed"))
		s.lift()
		self.assertEqual(s.table.state("L"), ("Passed", "Own certificate", "CERT-1", "Passed"))

	def test_the_worst_of_two_standing_certificates_is_what_the_lift_gives(self):
		s = Site(lot_with())
		s.placed()
		with s.running(QM2):
			lq.certificate_approved(INTERNAL, "CERT-P", "L", "Pass")
			lq.certificate_approved(
				INTERNAL,
				"CERT-F",
				"L",
				"Fail",
				others=[{"doctype": INTERNAL, "name": "CERT-P", "result": "Pass"}],
			)
		self.assertEqual(s.table.state("L"), ("Hold", "Hold action", "CERT-F", "Failed"))
		self.assertEqual(s.lift(), "Failed")
		self.assertEqual(s.table.state("L"), ("Failed", "Own certificate", "CERT-F", "Failed"))

	def test_a_lift_while_a_certificate_is_in_pending_supervisor_reads_no_certificate(self):
		# the certificate mid-way has written nothing on the lot: the lift takes what is stored
		s = Site(lot_with(status="Passed", source="Own certificate", cert="CERT-OLD"))
		s.placed()
		s.other_reads.clear()
		self.assertEqual(s.lift(), "Passed")
		self.assertEqual(s.other_reads, [])  # no COA AMB / COA AMB2 read by the lift
		self.assertNotIn(INTERNAL, [c.args[0] for c in s.f.db.get_value.call_args_list])

	def test_a_lift_while_a_certificate_awaits_the_supervisor_then_its_approval_writes_as_usual(self):
		# the letter's case: a stored verdict (CERT-1, Passed); CERT-2 is in Pending Supervisor (filled, not
		# approved: no writer call, nothing on the lot); the lift takes the stored verdict; the later approval of
		# CERT-2 writes on the lifted record as on any record
		s = Site(lot_with(status="Passed", source="Own certificate", cert="CERT-1"))
		s.certificates = {(INTERNAL, "CERT-2"): {"workflow_state": "Pending Supervisor", "docstatus": 0}}
		s.placed()
		self.assertEqual(s.table.state("L"), ("Hold", "Hold action", "CERT-1", "Passed"))
		self.assertEqual(s.lift(), "Passed")
		self.assertEqual(s.table.state("L"), ("Passed", "Own certificate", "CERT-1", "Passed"))
		self.assertEqual(len(s.table.history), 2)
		with s.running(QM2):
			written = lq.certificate_approved(
				INTERNAL,
				"CERT-2",
				"L",
				"Fail",
				others=[{"doctype": INTERNAL, "name": "CERT-1", "result": "Pass"}],
			)
		self.assertTrue(written)
		self.assertEqual(s.table.state("L"), ("Failed", "Own certificate", "CERT-2", "Failed"))
		self.assertEqual(len(s.table.history), 3)
		self.assertIn("certificate COA AMB2 CERT-2 approved with result Fail", s.table.history[-1].reason)

	def test_a_held_sub_lot_lifted_inherits_again(self):
		s = Site(
			rec("L", status="Passed", source="Own certificate", cert="CERT-1"),
			rec("S", "2", "L", status="Passed", source="Inherited", cert="CERT-1"),
		)
		s.placed(lot="S")
		s.lift()
		self.assertEqual(s.table.state("S"), ("Passed", "Inherited", "CERT-1", "Passed"))


# ----------------------------------------------------------------------------------------------------------------
class TestTheSeam(unittest.TestCase):
	def test_the_writer_refuses_to_place_a_hold_for_any_other_caller(self):
		for key in (None, object(), True, "lot_quality._HOLD_KEY", repr(lq._HOLD_KEY)):
			with self.subTest(key=key):
				t = Table(lot_with())
				with site(t):
					with self.assertRaises(Refused):
						lq.set_lot_quality_status("L", "Hold", reason="x", source="Hold action", key=key)
					with self.assertRaises(Refused):
						lq._set(t, "L", "Hold", reason="x", source="Hold action", key=key)
				self.assertEqual((t.history, t.reads), ([], []))  # refused before anything is read

	def test_the_writer_refuses_to_lift_a_hold_for_any_other_caller(self):
		for key in (None, object(), True):
			with self.subTest(key=key):
				t = Table(lot_with(status="Hold", source="Hold action"))
				with site(t):
					with self.assertRaises(Refused):
						lq.lift_hand_hold("L", "x", key=key)
					with self.assertRaises(Refused):
						lq._lift(t, "L", "x", key=key)
				self.assertEqual((t.history, t.state("L")[:2]), ([], ("Hold", "Hold action")))

	def test_the_other_paths_of_the_writer_need_no_key(self):
		# a certificate's approval on a held record, the install reset's `_set` to Pending
		t = Table(lot_with(status="Hold", source="Hold action"), rec("P", status="Passed"))
		with site(t):
			lq.certificate_approved(INTERNAL, "CERT-1", "L", "Pass")
			lq._set(t, "P", lq.PENDING, reason="install reset")
		self.assertEqual(t.state("L"), ("Hold", "Hold action", "CERT-1", "Passed"))
		self.assertEqual(t.state("P"), ("Pending", "", None, None))

	def test_only_the_quality_hold_controller_passes_the_key(self):
		users = []
		for path in sorted(APP.rglob("*.py")):
			if "tests" in path.parts or path == pathlib.Path(lq.__file__).resolve():
				continue
			text = path.read_text(encoding="utf-8", errors="replace")
			if "_HOLD_KEY" in text:
				users.append(path.relative_to(APP).as_posix())
		self.assertEqual(users, ["sfc_manufacturing/doctype/quality_hold/quality_hold.py"])

	def test_the_hold_paths_are_not_whitelisted_and_lift_and_held_record_are(self):
		for fn in (lq.set_lot_quality_status, lq.lift_hand_hold, lq._set, lq._lift, lq.send_hold_summary):
			self.assertNotIn(fn, real_frappe.whitelisted, fn.__name__)
		self.assertIn(qh.lift, real_frappe.whitelisted)
		self.assertIn(lq.held_record, real_frappe.whitelisted)
		self.assertNotIn(lq.held_record, real_frappe.guest_methods)
		self.assertNotIn(qh.lift, real_frappe.guest_methods)


# ----------------------------------------------------------------------------------------------------------------
class TestHeldRecord(unittest.TestCase):
	def walk(self, *records, lot):
		s = Site(*records)
		with s.running(QU):
			return lq.held_record(lot), s.f

	def test_it_walks_up_from_the_record_itself(self):
		records = (
			rec("L", status="Hold", source="Hold action"),
			rec("S", "2", "L"),
			rec("C", "3", "S"),
			rec("FREE"),
		)
		for lot, held in (("L", "L"), ("S", "L"), ("C", "L"), ("FREE", None)):
			with self.subTest(lot=lot):
				self.assertEqual(self.walk(*records, lot=lot)[0], held)

	def test_the_nearest_hold_is_named(self):
		records = (
			rec("L", status="Hold", source="Hold action"),
			rec("S", "2", "L", status="Hold", source="Hold action"),
			rec("C", "3", "S"),
		)
		self.assertEqual(self.walk(*records, lot="C")[0], "S")

	def test_a_loop_in_the_parent_pointers_ends_the_walk(self):
		records = (rec("A", parent="B"), rec("B", parent="A"))
		self.assertIsNone(self.walk(*records, lot="A")[0])

	def test_empty_is_none_and_read_permission_is_asked(self):
		self.assertIsNone(self.walk(rec("L"), lot="")[0])
		_held, f = self.walk(rec("L"), lot="L")
		f.has_permission.assert_called_once_with("Batch AMB", "read", "L", throw=True)
		f.db.set_value.assert_not_called()


# ----------------------------------------------------------------------------------------------------------------
class TestHoldLine(unittest.TestCase):
	"""Review finding 2: the Batch AMB form's one read of a hold (`lot_quality.hold_line`)."""

	def line(self, *records, lot, may_read_holds=True, place=None):
		s = Site(*records)
		if place:
			s.placed(lot=place)
		s.hold_reads.clear()
		with s.running(QU) as f:
			f.has_permission.reset_mock()
			f.has_permission.side_effect = lambda dt, ptype="read", doc=None, **kw: (
				dt == lq.DOCTYPE or may_read_holds
			)
			return lq.hold_line(lot), s, f

	def test_the_held_record_and_its_hold_in_force(self):
		records = (rec("L"), rec("S", "2", "L"), rec("FREE"))
		for lot, want in (
			("L", {"held": "L", "hold": "QH-26-00001"}),
			("S", {"held": "L", "hold": "QH-26-00001"}),
			("FREE", {"held": None, "hold": None}),
		):
			with self.subTest(lot=lot):
				got, s, f = self.line(*records, lot=lot, place="L")
				self.assertEqual(got, want)
				f.has_permission.assert_any_call("Batch AMB", "read", lot, throw=True)
				if want["held"]:
					f.has_permission.assert_any_call("Quality Hold", "read")
					self.assertEqual(s.hold_reads, [("L", False)])  # the hold of the HELD record, read once
				else:
					self.assertEqual(s.hold_reads, [])

	def test_a_user_who_may_not_read_quality_hold_gets_the_line_without_the_hold(self):
		got, s, f = self.line(rec("L"), lot="L", place="L", may_read_holds=False)
		self.assertEqual(got, {"held": "L", "hold": None})
		self.assertEqual(s.hold_reads, [])  # not even read
		f.throw.assert_not_called()

	def test_on_hold_action_with_no_hold_in_force(self):
		got, _s, _f = self.line(rec("L", status="Hold", source="Hold action"), lot="L")
		self.assertEqual(got, {"held": "L", "hold": None})

	def test_it_is_whitelisted_not_for_guests_and_writes_nothing(self):
		self.assertIn(lq.hold_line, real_frappe.whitelisted)
		self.assertNotIn(lq.hold_line, real_frappe.guest_methods)
		_got, s, f = self.line(rec("L"), lot="L", place="L")
		f.db.set_value.assert_not_called()
		self.assertEqual(len(s.table.history), 1)  # the place only


# ----------------------------------------------------------------------------------------------------------------
class TestTheHoldSaveIsQuietInTheLotController(unittest.TestCase):
	"""Review finding 1, through the real `LotTable.save`, the real guard and the REAL `BatchAMB.validate` /
	`on_update` (test_release_summary's controller site): a hand hold placed or lifted by the Quality Hold is not
	mailed per record (`notify_stakeholders`: every Quality Manager, `now=True`, a "Notifications Sent" row) and
	not synced with Lote AMB; it writes ONE history row each, and its one summary is the only mail."""

	def test_place_and_lift(self):
		db = trs.controller_db()
		for user in (QM1, QM2):
			db.users[user] = {"enabled": 1, "email": EMAIL[user]}
		holds = {}
		with trs.controller_site(db) as f, contextlib.ExitStack() as stack:
			lot_doc = f.get_doc.side_effect
			f.get_doc.side_effect = (
				lambda dt, name, **kw: holds[name] if dt == lq.QUALITY_HOLD else lot_doc(dt, name)
			)
			f.get_roles.side_effect = lambda user=None: list(ROLES.get(user or f.session.user, []))
			stack.enter_context(mock.patch.object(qh, "frappe", f))
			stack.enter_context(mock.patch.object(qh, "_", lambda s: s))
			doc = HoldDoc(types.SimpleNamespace(holds=holds), "QH-26-00001", lot="S1", reason="dented drum")
			f.session.user = QM1
			doc.docstatus = 1
			doc.before_submit()
			doc.on_submit()
			self.assertEqual(db.rows["S1"]["quality_status"], "Hold")
			f.session.user = QM2
			self.assertEqual(qh.lift("QH-26-00001", "checked"), "Pending")
		self.assertEqual([e[1:] for e in db.saves()], [("S1", True), ("S1", True)])
		self.assertFalse(any(lq.is_release_save(d) for d in f.docs))  # the flags are down after the saves
		self.assertNotIn("Has Role", [c.args[0] for c in f.get_all.call_args_list])  # notify_stakeholders: no
		self.assertEqual(trs.lote_amb_inserts(f), [])  # sync_with_lote_amb: no
		rows = db.history["S1"]
		self.assertEqual([r["processing_action"] for r in rows], [lq.HISTORY_ACTION] * 2)  # one row each
		self.assertIn("hand hold placed: dented drum (Quality Hold QH-26-00001)", rows[0]["comments"])
		self.assertIn("hand hold lifted: checked (Quality Hold QH-26-00001)", rows[1]["comments"])
		mails = [c.kwargs for c in f.sendmail.call_args_list]
		self.assertEqual(
			[m["reference_doctype"] for m in mails], ["Quality Hold"] * 2
		)  # the two summaries only
		self.assertFalse(any(m.get("now") for m in mails))


# ----------------------------------------------------------------------------------------------------------------
class TestSummary(unittest.TestCase):
	def test_one_note_at_the_place_to_the_placer_and_the_work_order_owner(self):
		s = Site(lot_with())
		s.placed(user=QU)
		(mail,) = s.mails()
		self.assertEqual(mail["recipients"], [EMAIL[QU], EMAIL[WO_OWNER]])
		self.assertEqual((mail["reference_doctype"], mail["reference_name"]), ("Quality Hold", "QH-26-00001"))
		self.assertFalse({"now", "delayed"} & set(mail))
		self.assertIn("lot record L placed on a hand hold", mail["subject"])
		self.assertIn("foreign matter found", mail["message"])

	def test_one_note_at_the_lift_to_the_placer_the_lifter_and_the_work_order_owner(self):
		s = Site(lot_with())
		s.placed(user=QU)
		s.f.sendmail.reset_mock()
		s.lift(user=QM2)
		(mail,) = s.mails()
		self.assertEqual(mail["recipients"], [EMAIL[QU], EMAIL[QM2], EMAIL[WO_OWNER]])
		self.assertIn("lifted, now Pending", mail["subject"])
		self.assertIn("deviation closed", mail["message"])

	def test_the_recipient_rules_each_once_enabled_only_never_administrator(self):
		users = {u: {"enabled": 1, "email": e} for u, e in EMAIL.items()}
		users[QM2] = {"enabled": 0, "email": EMAIL[QM2]}
		s = Site(lot_with(), users=users, wo_owner=QU)
		s.placed(user=QU)
		self.assertEqual(s.mails()[0]["recipients"], [EMAIL[QU]])  # the placer owns the Work Order: once
		s.f.sendmail.reset_mock()
		s.lift(user=QM2)  # disabled lifter: not told
		self.assertEqual(s.mails()[0]["recipients"], [EMAIL[QU]])
		s = Site(lot_with(), wo_owner=ADMIN)
		s.placed(user=ADMIN)
		s.f.sendmail.assert_not_called()  # Administrator is never a recipient: nobody to tell

	def test_muted_mail_is_noted_on_the_holds_row_and_the_hold_stands(self):
		s = Site(lot_with())
		s.submit(s.new(), mail={"conf": {"mute_emails": 1}})
		s.f.sendmail.assert_not_called()
		(row,) = s.table.history
		self.assertEqual(row.added, [MUTED])
		self.assertEqual(s.table.state("L")[:2], ("Hold", "Hold action"))
		self.assertIn("the hold stands", s.f.msgprint.call_args.args[0])
		s.f.log_error.assert_not_called()

	def test_no_outgoing_account_at_the_lift_is_noted_on_the_lift_row_and_the_lift_stands(self):
		s = Site(lot_with())
		s.placed()

		def sendmail(**kwargs):
			s.f.local.message_log.append({"message": "Please setup default outgoing Email Account"})
			raise NoOutgoingAccount("no account")

		s.f.sendmail.side_effect = sendmail
		s.lift()
		place_row, lift_row = s.table.history
		self.assertEqual(place_row.added, [])
		self.assertEqual(lift_row.added, ["summary not sent: no outgoing email account (OutgoingEmailError)"])
		self.assertEqual(s.holds["QH-26-00001"].state, "Lifted")
		self.assertEqual(s.f.local.message_log, [])
		self.assertIn("the lift stands", s.f.msgprint.call_args.args[0])

	def test_the_hold_summary_reuses_the_senders_internals(self):
		calls = {
			ast.unparse(n.func)
			for n in ast.walk(ast.parse(_source(lq.send_hold_summary)))
			if isinstance(n, ast.Call)
		}
		self.assertTrue({"_send_summary", "_emails_of", "_work_order_owner", "_note_on_release_row"} <= calls)
		self.assertNotIn("frappe.sendmail", calls)
		release = {
			ast.unparse(n.func)
			for n in ast.walk(ast.parse(_source(lq.release_summary_recipients)))
			if isinstance(n, ast.Call)
		}
		self.assertTrue(
			{"_emails_of", "_work_order_owner"} <= release
		)  # one recipient rule for all summaries


def _source(fn):
	import inspect
	import textwrap

	return textwrap.dedent(inspect.getsource(fn))


# ----------------------------------------------------------------------------------------------------------------
class TestAChildUnderAHeldLot(unittest.TestCase):
	def test_a_container_born_under_a_held_lot_takes_the_certificates_verdict_not_the_hold(self):
		parent = rec("L", status="Hold", source="Hold action", cert="CERT-1", says="Passed")
		child = types.SimpleNamespace(
			name="C9", custom_batch_level="3", current_plant2="1", current_item_code="0227"
		)
		child.flags = {}
		child.set = lambda k, v: setattr(child, k, v)
		child.get = lambda k, d=None: getattr(child, k, d)
		child.rows = []
		child.append = lambda table, row: child.rows.append(row)
		child.insert = lambda: child
		with site():
			lq.insert_child(child, parent)
		self.assertEqual(
			(child.quality_status, child.status_source, child.released_by), ("Passed", "Inherited", "CERT-1")
		)


# ----------------------------------------------------------------------------------------------------------------
def qh_json():
	return json.loads(QH_JSON.read_text(encoding="utf-8"))


class TestTheDocType(unittest.TestCase):
	def test_the_doctype(self):
		d = qh_json()
		self.assertEqual(
			(d["name"], d["module"], d["is_submittable"], d["autoname"], d.get("custom")),
			("Quality Hold", "SFC Manufacturing", 1, "QH-.YY.-.#####", 0),
		)
		self.assertEqual(QH_DIR.name, "quality_hold")
		self.assertEqual(QH_DIR.parent.parent.name, "sfc_manufacturing")
		self.assertIn("SFC Manufacturing", (APP / "modules.txt").read_text(encoding="utf-8").splitlines())
		self.assertTrue((QH_DIR / "__init__.py").exists())
		self.assertEqual(lq.QUALITY_HOLD, d["name"])

	def test_the_fields(self):
		fields = {f["fieldname"]: f for f in qh_json()["fields"]}
		want = {
			"lot": ("Link", "Batch AMB", 1, 0, 0),
			"reason": ("Small Text", None, 1, 0, 0),
			"state": ("Select", "In force\nLifted", 0, 1, 1),
			"origin": ("Select", "By hand\nQuality Inspection", 0, 0, 0),
			"quality_inspection": ("Link", "Quality Inspection", 0, 1, 0),
			"placed_by": ("Link", "User", 0, 1, 1),
			"placed_on": ("Datetime", None, 0, 1, 1),
			"lifted_by": ("Link", "User", 0, 1, 1),
			"lifted_on": ("Datetime", None, 0, 1, 1),
			"lift_reason": ("Small Text", None, 0, 1, 1),
		}
		for fieldname, (fieldtype, options, reqd, read_only, no_copy) in want.items():
			f = fields[fieldname]
			self.assertEqual(
				(
					f["fieldtype"],
					f.get("options"),
					f.get("reqd", 0),
					f.get("read_only", 0),
					f.get("no_copy", 0),
				),
				(fieldtype, options, reqd, read_only, no_copy),
				fieldname,
			)
		self.assertEqual(fields["origin"]["default"], "By hand")
		self.assertEqual(qh_json()["field_order"], list(fields))
		# immutable after submit: no field may be changed by Update After Submit
		self.assertEqual([n for n, f in fields.items() if f.get("allow_on_submit")], [])
		self.assertEqual((qh.IN_FORCE, qh.LIFTED, qh.BY_HAND), ("In force", "Lifted", "By hand"))

	def test_the_permissions(self):
		perms = {p["role"]: p for p in qh_json()["permissions"]}
		self.assertEqual(set(perms), {"Quality User", "Quality Manager", "System Manager"})
		for role, p in perms.items():
			self.assertEqual([p.get(k, 0) for k in ("read", "create", "write", "submit")], [1, 1, 1, 1], role)
			self.assertEqual([p.get(k, 0) for k in ("cancel", "amend")], [0, 0], role)
			self.assertEqual(p.get("permlevel", 0), 0)
		# review finding 3: a Quality User or a Quality Manager discards a draft; a submitted hold is never deleted
		# (the framework refuses it for docstatus 1, and `on_trash` too)
		self.assertEqual(
			{r: p.get("delete", 0) for r, p in perms.items()},
			{
				"Quality User": 1,
				"Quality Manager": 1,
				"System Manager": 0,
			},
		)
		self.assertEqual(set(qh.PLACE_ROLES), set(perms))
		self.assertEqual(qh.LIFT_ROLE, "Quality Manager")

	def test_no_doc_events_for_the_hold_and_no_new_patch(self):
		hooks = (APP / "hooks.py").read_text(encoding="utf-8")
		self.assertNotIn("Quality Hold", hooks)  # its controller methods are its wiring
		self.assertNotIn("quality_hold", (APP / "patches.txt").read_text(encoding="utf-8"))


# ----------------------------------------------------------------------------------------------------------------
RUNNER = r"""
const fs = require("fs"), vm = require("vm");
const cfg = JSON.parse(process.argv[1]);
const out = { buttons: [], calls: [], routes: [], new_docs: [], intro: [], prompts: [], msgs: [], reloads: 0 };
const forms = {};
const loose = () => new Proxy(function () {}, { get: (t, k) => (k === Symbol.toPrimitive ? () => "" : loose()), apply: () => loose() });
const frappe = {
  ui: { form: { on(dt, h) { forms[dt] = Object.assign(forms[dt] || {}, h); } } },
  call(opts) { out.calls.push({ method: opts.method, args: opts.args }); opts.callback(cfg.reply || {}); },
  db: { get_value(dt, filters, field) { out.calls.push({ get_value: dt, filters, field });
        return { then(fn) { fn({ message: cfg.in_force ? { name: cfg.in_force } : {} }); } }; } },
  set_route(...a) { out.routes.push(a); },
  new_doc(dt, values) { out.new_docs.push([dt, values]); },
  msgprint(m) { out.msgs.push(m); },
  prompt(fields, fn, title, label) { out.prompts.push({ fields, title, label }); fn({ reason: cfg.reason }); },
  listview_settings: {}, provide() {}, require() {}, realtime: loose(), utils: loose(), model: loose(),
};
const ctx = { frappe, __: (s, a) => (a ? s.replace(/\{(\d)\}/g, (m, i) => a[i]) : s), console: { log() {}, warn() {}, error() {} },
              $: loose(), cur_frm: null, setTimeout() {}, setInterval() {}, window: {}, document: loose(), flt: Number, cint: Number };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), ctx);
const frm = {
  doc: cfg.doc,
  is_new: () => false,
  add_custom_button(label, fn, group) { out.buttons.push([label, group || null]); if (cfg.click === label) fn(); },
  set_intro(text, color) { out.intro.push([text, color]); },
  reload_doc() { out.reloads += 1; },
};
if (cfg.run === "lot") ctx.add_hold_buttons(frm);
if (cfg.run === "hold") forms["Quality Hold"].refresh(frm);
if (cfg.run === "list") out.indicator = frappe.listview_settings["Quality Hold"].get_indicator(cfg.doc);
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestTheForms(unittest.TestCase):
	def run_js(self, path, **cfg):
		p = subprocess.run(
			["node", "-e", RUNNER, json.dumps(cfg), str(path)], capture_output=True, text=True, timeout=60
		)
		self.assertEqual(p.returncode, 0, p.stderr)
		return json.loads(p.stdout.strip().splitlines()[-1])

	def lot(self, status_source="", **cfg):
		return self.run_js(LOT_JS, run="lot", doc={"name": "L", "status_source": status_source}, **cfg)

	def test_place_hold_opens_a_new_quality_hold_for_this_lot(self):
		out = self.lot(click="Place hold", reply={"message": {"held": None, "hold": None}})
		self.assertEqual(out["buttons"], [["Place hold", "Quality"]])
		self.assertEqual(out["new_docs"], [["Quality Hold", {"lot": "L"}]])
		self.assertEqual(out["intro"], [])

	def test_lift_hold_opens_the_hold_in_force(self):
		out = self.lot(
			"Hold action", click="Lift hold", reply={"message": {"held": "L", "hold": "QH-26-00001"}}
		)
		self.assertEqual(out["buttons"], [["Lift hold", "Quality"]])
		self.assertEqual(out["routes"], [["Form", "Quality Hold", "QH-26-00001"]])

	def test_on_hold_action_with_no_hold_in_force_offers_place_hold(self):
		# review finding 6: a record on "Hold action" that no Quality Hold placed: the new hold takes it over
		out = self.lot("Hold action", click="Place hold", reply={"message": {"held": "L", "hold": None}})
		self.assertEqual(out["buttons"], [["Place hold", "Quality"]])
		self.assertEqual(out["new_docs"], [["Quality Hold", {"lot": "L"}]])
		self.assertEqual(out["intro"], [["on a hand hold", "red"]])

	def test_the_held_lines(self):
		above = self.lot(reply={"message": {"held": "TOP", "hold": "QH-26-00007"}})
		self.assertEqual(above["intro"], [["held above: TOP", "red"]])
		self.assertEqual(above["buttons"], [["Place hold", "Quality"]])  # this record is not the held one
		mine = self.lot("Hold action", reply={"message": {"held": "L", "hold": "QH-26-00001"}})
		self.assertEqual(mine["intro"], [["on a hand hold (Quality Hold QH-26-00001)", "red"]])
		self.assertEqual(self.lot(reply={"message": {"held": None, "hold": None}})["intro"], [])
		failed = self.lot(reply={"exc": "PermissionError"})  # the call failed: Place hold, no line
		self.assertEqual((failed["buttons"], failed["intro"]), ([["Place hold", "Quality"]], []))

	def test_the_form_reads_a_hold_by_one_server_call_only(self):
		# review finding 2: no client read of Quality Hold (a permission dialog for a user who reads the lot only)
		for reply in (
			{"message": {"held": "L", "hold": "QH-26-00001"}},
			{"message": {"held": "TOP", "hold": None}},
			{"message": {"held": None, "hold": None}},
		):
			out = self.lot("Hold action", reply=reply)
			self.assertEqual(
				out["calls"],
				[{"method": "amb_w_spc.sfc_manufacturing.lot_quality.hold_line", "args": {"lot": "L"}}],
				reply,
			)
		text = LOT_JS.read_text(encoding="utf-8")
		self.assertNotIn('get_value("Quality Hold"', text)
		self.assertNotIn("frappe.db.get_value('Quality Hold'", text)
		self.assertNotIn("lot_quality.held_record", text)

	def test_the_method_named_by_the_lot_form_is_the_whitelisted_function(self):
		text = LOT_JS.read_text(encoding="utf-8")
		self.assertIn('"amb_w_spc.sfc_manufacturing.lot_quality.hold_line"', text)
		self.assertIn("add_hold_buttons(frm);", text)
		self.assertIn(
			'"amb_w_spc.sfc_manufacturing.doctype.quality_hold.quality_hold.lift"',
			QH_JS.read_text(encoding="utf-8"),
		)

	def test_the_lift_button_on_a_hold_in_force_asks_the_reason_and_calls_lift(self):
		doc = {"name": "QH-26-00001", "docstatus": 1, "state": "In force"}
		out = self.run_js(
			QH_JS, run="hold", doc=doc, click="Lift", reason="closed", reply={"message": "Passed"}
		)
		self.assertEqual(out["buttons"], [["Lift", None]])
		(prompt,) = out["prompts"]
		self.assertEqual(prompt["fields"][0]["reqd"], 1)
		self.assertEqual(
			out["calls"],
			[
				{
					"method": "amb_w_spc.sfc_manufacturing.doctype.quality_hold.quality_hold.lift",
					"args": {"name": "QH-26-00001", "reason": "closed"},
				}
			],
		)
		self.assertEqual(out["reloads"], 1)
		for doc in (
			{"docstatus": 0, "state": ""},
			{"docstatus": 1, "state": "Lifted"},
			{"docstatus": 2, "state": ""},
		):
			self.assertEqual(self.run_js(QH_JS, run="hold", doc=doc)["buttons"], [], doc)

	def test_the_list_indicator(self):
		for doc, label in (
			({"docstatus": 1, "state": "In force"}, "In force"),
			({"docstatus": 1, "state": "Lifted"}, "Lifted"),
			({"docstatus": 0, "state": None}, "Draft"),
		):
			self.assertEqual(self.run_js(QH_LIST_JS, run="list", doc=doc)["indicator"][0], label)


if __name__ == "__main__":
	unittest.main()
