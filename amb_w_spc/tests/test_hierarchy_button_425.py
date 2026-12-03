# TASKS-425 item A (decisions 439, 443, 444), DB-free: the hierarchy button of the lot form.
#
#   * ONE button on a saved lot record (group Create); "Create Sublot" and "Create Container" are gone
#   * the dialog always offers Lot, Sub-lot, Container (Spanish by translation: Lote, Sub-lote, Contenedor)
#   * Sub-lot and Container go through `create_child_batch` -> `lot_quality.insert_child`: born Pending, no
#     certificate link, a late container inherits, one history row
#   * the parent comes from where the user is; the server names the valid parents and the form asks only when
#     there are several; the server judges the parent again whatever the form sent
#   * Lot asks for a Work Order and the server creates the level 1 record from it; the refusals: no Work Order,
#     a draft, a cancelled, closed or stopped one, and one that already has a level 1 lot record
#   * the permission checked is the one of the path that existed: the insert's (create on Batch AMB)
#
# The server functions run for real against an in-memory set of lot records; `create_child_batch` runs for real
# with documents that run the real guard at their insert (test_lot_quality_hierarchy.Child). The form script runs
# under node with a stubbed `frappe` (skipped when node is not installed).
#
# Run: python -m unittest amb_w_spc.tests.test_hierarchy_button_425   (no site needed)

import contextlib
import csv
import datetime
import inspect
import json
import pathlib
import re
import shutil
import subprocess
import unittest
from unittest import mock

import frappe as real_frappe
from frappe.model import naming as real_naming

from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_lot_quality import INTERNAL, Refused, fake_frappe, site
from amb_w_spc.tests.test_lot_quality_hierarchy import PENDING_NO_CERTIFICATE, Child, Fields

APP = pathlib.Path(__file__).resolve().parents[1]
LOT_JS = APP / "sfc_manufacturing" / "doctype" / "batch_amb" / "batch_amb.js"
ES_CSV = APP / "translations" / "es.csv"
PARENTS = "amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb.hierarchy_parents"
CREATE = "amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb.create_hierarchy_record"
BUTTON = ["Lot / Sub-lot / Container", "Create"]
LINKS = ("coa_reference", "coa_amb", "coa_amb2")


class Denied(Exception):
	pass


def lot(name, level, parent=None, **more):
	return dict(
		{"name": name, "title": name, "custom_batch_level": level, "parent_batch_amb": parent}, **more
	)


# A lot with two sub-lots and containers, a lot with one sub-lot, a lot with none, one barrel record (level 4),
# and a lot whose level is empty (it counts as level 1).
TREE = [
	lot("LOT-A", "1", title="0227001261"),
	lot("SUB-A1", "2", "LOT-A"),
	lot("SUB-A2", "2", "LOT-A", title="0227001261-2"),
	lot("CON-A1X", "3", "SUB-A1"),
	lot("BAR-A1X1", "4", "CON-A1X"),
	lot("LOT-B", "1"),
	lot("SUB-B1", "2", "LOT-B"),
	lot("LOT-C", "1"),
	lot("LOT-D", None),
	lot("SUB-D1", "2", "LOT-D"),
]


#: TASKS-433 item C.1: the predicate of the second statement of the locking look for a Work Order's Lot (the
#: records that name the Work Order in the older `work_order` only; a locking read since TASKS-437 item D.1)
OLDER_FIELD_ONLY = "work_order_ref IS NULL OR work_order_ref <> %s"


#: TASKS-437 item D.1 (review finding 1, option 4): the creator locks the row of the naming series its new Lot
#: will take, between the Work Order's row and the look. What the fake site needs for Frappe's own naming
#: functions (`frappe.model.naming`, run for real): the DocType's `autoname`, the series the site gives a new
#: record (the app's Property Setter "Batch AMB-naming_series-default"), and a fixed "now" (no site to read a
#: time zone from); no app's `naming_series_variables` (ERPNext's parser reads a setting: run with it in
#: test_lot_creator_series_lock_437).
LOT_AUTONAME = json.loads(
	(APP / "sfc_manufacturing" / "doctype" / "batch_amb" / "batch_amb.json").read_text(encoding="utf-8")
)["autoname"]
(LOT_SERIES,) = [
	row["value"]
	for row in json.loads((APP / "fixtures" / "property_setter.json").read_text(encoding="utf-8"))
	if row.get("name") == "Batch AMB-naming_series-default"
]
NOW = datetime.datetime(2026, 12, 2, 10, 0, 0)


def frappe_naming_without_a_site():
	"""The patches under which Frappe's naming functions run here: a fixed now, no app parser."""
	return [
		mock.patch("frappe.model.naming.now_datetime", lambda: NOW),
		mock.patch("frappe.model.naming.has_custom_parser", lambda part: None),
	]


def frappes_key(series=LOT_SERIES):
	"""The key Frappe's own `NamingSeries.get_prefix` gives for `series` (no copy of its parsing)."""
	with contextlib.ExitStack() as stack:
		for patch in frappe_naming_without_a_site():
			stack.enter_context(patch)
		return real_naming.NamingSeries(series).get_prefix()


class Site:
	"""`batch_amb` with a fake frappe over an in-memory set of lot records and Work Orders.
	`series_row`: the row of the naming series the creator locks (TASKS-437 item D.1): its `current`, or None
	when it does not exist yet."""

	def __init__(
		self,
		lots=TREE,
		work_orders=None,
		existing_lot=None,
		unreadable=(),
		parent_doc=None,
		series_row=7,
		insert_events=False,
	):
		self.series_row = self.series_row_at_start = series_row
		self.series_inserts, self.insert_pending, self.insert_events = [], None, insert_events
		self.lots = {row["name"]: dict(row) for row in lots}
		self.work_orders = work_orders or {}
		self.unreadable = set(unreadable)
		self.child = Child()
		self.checked = []
		self.existing_lot = existing_lot
		self.events = []  # in order: ("lock", doctype, name), ("lot of", work order), ("new", doctype)
		self.on_lock = None  # called when a row is locked: what another user commits while this one waits
		f = self.f = fake_frappe()
		f.PermissionError = Denied
		f.db.get_value.side_effect = self.get_value
		f.get_list.side_effect = self.get_list
		f.has_permission.side_effect = self.has_permission
		f.db.sql.side_effect = self.sql
		f.new_doc.side_effect = self.new_doc
		f.get_doc.side_effect = lambda doctype, name: parent_doc or self.parent_doc(name)
		f.get_meta.side_effect = self.get_meta

	def get_value(self, doctype, name, fields, as_dict=False, for_update=False):
		table = self.lots if doctype == "Batch AMB" else self.work_orders
		row = table.get(name)
		if for_update:
			self.events.append(("lock", doctype, name))
			if self.on_lock:
				self.on_lock(self)
		if isinstance(fields, str):
			return row.get(fields) if row else None
		return real_frappe._dict({f: row.get(f) for f in fields}) if row else None

	def get_meta(self, doctype):
		if doctype == "Batch AMB":
			return real_frappe._dict(autoname=LOT_AUTONAME)
		return mock.MagicMock(name=f"meta of {doctype}")

	def series(self, query, values):
		"""TASKS-437 item D.1: the creator's locking read of the naming series' row, as an event.
		TASKS-438 item E.4 (decision 527): just before it, the row is inserted with `current` 0 when it is
		missing (`SERIES_ROW_INSERT_IF_MISSING`): the row is then there, with 0; one that exists keeps its
		counter. Every lock must follow that insert for the same key (`series_inserts` lists the keys inserted;
		an event of its own only on a site made with `insert_events=True`, so the older event lists stand)."""
		text = " ".join(query.split())
		assert values == (frappes_key(),), (query, values)
		if text == bam.SERIES_ROW_INSERT_IF_MISSING:
			self.series_inserts.append(values[0])
			self.insert_pending = values[0]
			if self.insert_events:
				self.events.append(("insert if missing", "Series", values[0]))
			if self.series_row is None:
				self.series_row = 0
			return ()
		assert text == bam.SERIES_ROW_LOCK, query
		assert self.insert_pending == values[0], "the series row is locked before it was inserted if missing"
		self.insert_pending = None
		self.events.append(("lock", "Series", values[0]))
		return [] if self.series_row is None else [[self.series_row]]

	def sql(self, query, values=None, **kw):
		if "`tabSeries`" in query:
			return self.series(query, values)
		if OLDER_FIELD_ONLY in query:
			# TASKS-433 item C.1: the locking look is two statements; this second one is not an event
			# of its own here, and on this site no record names a Work Order in the older field only. What it
			# reads and where it stands: test_work_order_index_433.
			return []
		self.events.append(("lot of", values[0]))
		return [[self.existing_lot, None]] if self.existing_lot else []

	def new_doc(self, doctype):
		self.events.append(("new", doctype))
		return self.born(self.child)

	@staticmethod
	def born(doc):
		"""What Frappe's `new_doc` gives a new lot document here: the site's default naming series."""
		doc.naming_series = LOT_SERIES
		return doc

	def get_list(self, doctype, filters=None, fields=None, order_by=None, limit_page_length=None):
		assert doctype == "Batch AMB" and order_by == "name asc" and limit_page_length == 0
		found = [
			real_frappe._dict({f: row.get(f) for f in fields})
			for row in self.lots.values()
			if all(row.get(k) == v for k, v in filters.items()) and row["name"] not in self.unreadable
		]
		return sorted(found, key=lambda row: row["name"])

	def has_permission(self, doctype, ptype="read", doc=None, throw=False):
		self.checked.append((doctype, ptype, doc, throw))
		allowed = doc not in self.unreadable
		if throw and not allowed:
			raise Denied(doc)
		return allowed

	def parent_doc(self, name):
		parent = Fields(
			**dict(
				{"is_group": 1, "current_plant2": "1 (Mix)", "current_item_code": "0227"}, **self.lots[name]
			)
		)
		parent.db_set = mock.Mock()
		self.parent = parent
		return parent

	def __enter__(self):
		self.stack = [
			mock.patch.object(bam, "frappe", self.f),
			mock.patch.object(bam, "_", lambda s: s),
			site(frappe=self.f),
			*frappe_naming_without_a_site(),
		]
		for cm in self.stack:
			cm.__enter__()
		return self

	def __exit__(self, *exc):
		for cm in reversed(self.stack):
			cm.__exit__(*exc)


def parents(asked_from, level, **kw):
	with Site(**kw):
		return [entry["name"] for entry in bam.hierarchy_parents(asked_from, level)]


class TestTheValidParents(unittest.TestCase):
	def test_each_level_from_each_kind_of_record(self):
		# (asked from, level) -> the valid parents, in the order offered
		expected = {
			("LOT-A", "2"): ["LOT-A"],  # a Sub-lot from a Lot: under it
			("LOT-A", "3"): ["SUB-A1", "SUB-A2"],  # a Container from a Lot with two Sub-lots: the real choice
			("SUB-A1", "2"): ["LOT-A"],  # a Sub-lot from a Sub-lot: beside it, under its Lot
			("SUB-A1", "3"): ["SUB-A1"],  # a Container from a Sub-lot: under it
			("CON-A1X", "2"): ["LOT-A"],  # from a Container: the Lot of its chain
			("CON-A1X", "3"): ["SUB-A1"],  # a Container from a Container: beside it
			("BAR-A1X1", "2"): ["LOT-A"],  # from a barrel record (level 4): the chain above it
			("BAR-A1X1", "3"): ["SUB-A1"],
			("LOT-B", "3"): ["SUB-B1"],  # one Sub-lot: no choice
			("LOT-C", "3"): [],  # no Sub-lot: no valid parent
			("LOT-C", "2"): ["LOT-C"],
			("LOT-D", "2"): ["LOT-D"],  # an empty level is level 1
			("LOT-D", "3"): ["SUB-D1"],
		}
		for (asked_from, level), names in expected.items():
			with self.subTest(asked_from=asked_from, level=level):
				self.assertEqual(parents(asked_from, level), names)

	def test_a_lot_has_no_parent_and_another_level_has_none_either(self):
		for level in ("1", "4", "", None, "x"):
			with self.subTest(level=level):
				self.assertEqual(parents("LOT-A", level), [])

	def test_every_parent_named_is_exactly_one_level_above(self):
		with Site() as s:
			for row in TREE:
				for level in ("2", "3"):
					for entry in bam.hierarchy_parents(row["name"], level):
						self.assertEqual(bam._level_of(s.lots[entry["name"]]), str(int(level) - 1))

	def test_the_entry_carries_the_name_and_the_title(self):
		with Site():
			self.assertEqual(
				bam.hierarchy_parents("LOT-A", "3"),
				[
					{"name": "SUB-A1", "title": "SUB-A1", "label": "SUB-A1"},
					# TASKS-426 item H.2: what the dialog shows, the name with the title beside it
					{"name": "SUB-A2", "title": "0227001261-2", "label": "SUB-A2 (0227001261-2)"},
				],
			)

	def test_the_user_must_read_the_record_asked_from(self):
		# TASKS-444 item N5: the answer of a name that does not exist (test_permission_before_does_not_exist_444)
		with Site(unreadable={"LOT-A"}) as s, self.assertRaises(Refused):
			bam.hierarchy_parents("LOT-A", "2")
		self.assertEqual(s.checked, [("Batch AMB", "read", "LOT-A", False)])
		self.assertEqual(
			s.f.throw.call_args.args,
			("You may not read lot record LOT-A, or it does not exist.", Denied),
		)

	def test_a_parent_the_user_may_not_read_is_not_named(self):
		self.assertEqual(parents("LOT-A", "3", unreadable={"SUB-A2"}), ["SUB-A1"])
		self.assertEqual(parents("SUB-A1", "2", unreadable={"LOT-A"}), [])

	def test_a_record_that_does_not_exist(self):
		with Site(), self.assertRaises(Refused):
			bam.hierarchy_parents("GONE", "2")

	def test_a_loop_in_the_parent_pointers_ends_the_walk(self):
		loop = [lot("X", "3", "Y"), lot("Y", "3", "X")]
		self.assertEqual(parents("X", "3", lots=loop), [])

	def test_it_writes_nothing(self):
		with Site() as s:
			bam.hierarchy_parents("LOT-A", "3")
		s.f.db.set_value.assert_not_called()
		s.f.new_doc.assert_not_called()
		s.f.db.commit.assert_not_called()


class TestAContainerAskedFromALot(unittest.TestCase):
	"""Review of TASKS-425: the choice list for a Container asked from a Lot holds only level 2 records directly
	under that Lot. The tree here has, directly under the Lot, records that are not Sub-lots (written past the
	form: a Container, a barrel record, a record with an empty level), and Sub-lots under another Lot."""

	LOTS = (
		lot("LOT-X", "1"),
		lot("SUB-X1", "2", "LOT-X"),
		lot("SUB-X2", "2", "LOT-X"),
		lot("CON-STRAY", "3", "LOT-X"),  # a Container directly under the Lot
		lot("BAR-STRAY", "4", "LOT-X"),
		lot("NOLEVEL-STRAY", None, "LOT-X"),  # an empty level is level 1
		lot("CON-X1A", "3", "SUB-X1"),  # under a Sub-lot of this Lot: two levels down, not a parent
		lot("LOT-Y", "1"),
		lot("SUB-Y1", "2", "LOT-Y"),  # a Sub-lot of another Lot
	)

	def test_only_level_2_records_directly_under_that_lot(self):
		self.assertEqual(parents("LOT-X", "3", lots=self.LOTS), ["SUB-X1", "SUB-X2"])
		self.assertEqual(parents("LOT-Y", "3", lots=self.LOTS), ["SUB-Y1"])

	def test_a_lot_whose_only_children_are_not_sub_lots_has_no_valid_parent(self):
		lots = [row for row in self.LOTS if not row["name"].startswith("SUB-X")]
		self.assertEqual(parents("LOT-X", "3", lots=lots), [])

	def test_the_server_is_asked_for_the_level_and_the_lot_together(self):
		with Site(lots=self.LOTS) as s:
			bam.hierarchy_parents("LOT-X", "3")
		self.assertEqual(
			s.f.get_list.call_args.kwargs["filters"],
			{"parent_batch_amb": "LOT-X", "custom_batch_level": "2"},
		)

	def test_every_entry_would_pass_the_servers_own_judgement_of_the_parent(self):
		with Site(lots=self.LOTS):
			for entry in bam.hierarchy_parents("LOT-X", "3"):
				bam._refuse_wrong_parent("3", entry["name"])
			for stray in ("CON-STRAY", "BAR-STRAY", "NOLEVEL-STRAY"):
				with self.subTest(stray=stray), self.assertRaises(Refused):
					bam._refuse_wrong_parent("3", stray)


def add(level, parent=None, work_order=None, **kw):
	"""-> (result, site) of `create_hierarchy_record`."""
	with Site(**kw) as s:
		return bam.create_hierarchy_record(level, parent=parent, work_order=work_order), s


def certified(name, level, parent=None, status="Passed", source="Own certificate"):
	return lot(
		name,
		level,
		parent,
		quality_status=status,
		status_source=source,
		released_by_doctype=INTERNAL,
		released_by="CERT-1",
		certificate_status=status,
		coa_amb2="CERT-1",
		coa_reference="CERT-OLD",
		coa_amb="CERT-OLD",
	)


class TestASubLotOrAContainer(unittest.TestCase):
	def test_it_goes_through_the_path_that_holds_the_rules(self):
		for level, parent in (("2", "LOT-A"), ("3", "SUB-A1")):
			with (
				self.subTest(level=level),
				mock.patch.object(
					bam, "create_child_batch", return_value={"success": True, "name": "LOTE-NEW"}
				) as path,
			):
				out, _s = add(level, parent)
				path.assert_called_once_with(parent, level)
				self.assertEqual(out, {"name": "LOTE-NEW", "level": level})
		source = inspect.getsource(bam.create_hierarchy_record)
		self.assertIn("create_child_batch(parent, level)", source)
		self.assertIn("lot_quality.insert_child(child, parent)", inspect.getsource(bam.create_child_batch))

	def test_a_new_child_is_pending_with_no_certificate_link_and_names_its_parent(self):
		for level, parent in (("2", "LOT-A"), ("3", "SUB-A1")):
			with self.subTest(level=level):
				out, s = add(level, parent)
				self.assertEqual(out, {"name": "LOTE-NEW", "level": level})
				self.assertEqual(s.child.inserted, PENDING_NO_CERTIFICATE)
				self.assertEqual((s.child.custom_batch_level, s.child.parent_batch_amb), (level, parent))
				self.assertEqual({f: s.child.get(f) for f in LINKS}, dict.fromkeys(LINKS))
				self.assertEqual(s.child.rows, [])  # a parent with no certificate: an insert like any other

	def test_under_a_certified_parent_no_link_is_copied_and_there_is_one_history_row(self):
		lots = [certified("LOT-A", "1"), certified("SUB-A1", "2", "LOT-A", source="Inherited")]
		out, s = add("2", "LOT-A", lots=lots)
		self.assertEqual(out["name"], "LOTE-NEW")
		self.assertEqual(s.child.inserted, PENDING_NO_CERTIFICATE)
		self.assertEqual({f: s.child.get(f) for f in LINKS}, dict.fromkeys(LINKS))
		(row,) = s.child.rows
		self.assertIn("created after approval of COA AMB2 CERT-1: Pending until certified", row["comments"])

	def test_a_late_container_inherits_with_one_history_row_and_no_link(self):
		lots = [certified("LOT-A", "1"), certified("SUB-A1", "2", "LOT-A", source="Inherited")]
		_out, s = add("3", "SUB-A1", lots=lots)
		self.assertEqual(
			s.child.inserted,
			{
				"quality_status": "Passed",
				"status_source": "Inherited",
				"released_by_doctype": INTERNAL,
				"released_by": "CERT-1",
				"certificate_status": "Passed",
			},
		)
		self.assertEqual({f: s.child.get(f) for f in LINKS}, dict.fromkeys(LINKS))
		(row,) = s.child.rows
		self.assertIn("created after approval of COA AMB2 CERT-1: inherits from SUB-A1", row["comments"])

	def test_a_wrong_parent_sent_by_hand_is_refused_and_nothing_is_created(self):
		wrong = (
			("2", "SUB-A1"),  # a Sub-lot under a Sub-lot
			("2", "CON-A1X"),
			("3", "LOT-A"),  # a Container directly under a Lot
			("3", "CON-A1X"),  # a Container under a Container
			("3", "BAR-A1X1"),
			("3", "LOT-D"),  # an empty level is level 1
			("2", "GONE"),  # a record that does not exist
			("2", None),
			("2", ""),
			("3", ["SUB-A1"]),  # not a name
		)
		for level, parent in wrong:
			with (
				self.subTest(level=level, parent=parent),
				mock.patch.object(bam, "create_child_batch") as path,
			):
				with self.assertRaises(Refused):
					add(level, parent)
				path.assert_not_called()

	def test_a_parent_the_user_may_not_read_is_refused_and_nothing_is_copied_from_it(self):
		# review of TASKS-425: `create_child_batch` copies fields of the parent into the child
		for level, parent in (("2", "LOT-A"), ("3", "SUB-A1")):
			with (
				self.subTest(level=level),
				mock.patch.object(bam, "create_child_batch") as path,
				Site(unreadable={parent}) as s,
			):
				with self.assertRaises(Denied):
					bam.create_hierarchy_record(level, parent=parent)
				path.assert_not_called()
				self.assertEqual(s.checked, [("Batch AMB", "read", parent, True)])
				s.f.get_doc.assert_not_called()
				s.f.new_doc.assert_not_called()

	def test_read_on_the_parent_is_asked_for_every_child_before_it_is_created(self):
		with mock.patch.object(bam, "create_child_batch", return_value={"success": True, "name": "N"}):
			_out, s = add("3", "SUB-A1")
		self.assertEqual(s.checked, [("Batch AMB", "read", "SUB-A1", True)])

	def test_an_unreadable_parent_of_the_wrong_level_is_denied_and_its_level_is_not_told(self):
		with Site(unreadable={"CON-A1X"}) as s, self.assertRaises(Denied):
			bam.create_hierarchy_record("3", parent="CON-A1X")
		s.f.throw.assert_not_called()  # not the refusal that names the parent's level

	def test_the_refusal_names_the_record_and_both_levels(self):
		with Site() as s, self.assertRaises(Refused):
			bam.create_hierarchy_record("3", parent="LOT-A")
		(message,) = s.f.throw.call_args.args
		self.assertEqual(
			message,
			"LOT-A cannot be the parent of a Container: it is a Lot, and a Container goes under a Sub-lot.",
		)
		s.f.new_doc.assert_not_called()
		s.f.get_doc.assert_not_called()

	def test_a_refusal_reported_by_the_old_path_is_raised_so_the_request_writes_nothing(self):
		reported = {
			"success": False,
			"consumed_name": "LOTE-00009",
			"message": "refused [series value consumed and not used: LOTE-00009]",
		}
		with mock.patch.object(bam, "create_child_batch", return_value=reported), Site() as s:
			with self.assertRaises(Refused):
				bam.create_hierarchy_record("2", parent="LOT-A")
			self.assertEqual(s.f.throw.call_args.args, (reported["message"],))
		for nothing in (None, {}, {"success": True}):
			with mock.patch.object(bam, "create_child_batch", return_value=nothing), Site():
				with self.assertRaises(Refused):
					bam.create_hierarchy_record("2", parent="LOT-A")

	def test_a_level_that_is_not_lot_sub_lot_or_container_is_refused(self):
		for level in ("4", "0", "", None, "2 ", 2.5):
			with self.subTest(level=level), mock.patch.object(bam, "create_child_batch") as path:
				with self.assertRaises(Refused):
					add(level, "CON-A1X")
				path.assert_not_called()

	def test_the_level_may_arrive_as_a_number(self):
		out, _s = add(2, "LOT-A")
		self.assertEqual(out, {"name": "LOTE-NEW", "level": "2"})


WO = {
	"name": "WO-TEST-001",
	"docstatus": 1,
	"status": "In Process",
	"production_item": "0227",
	"company": "TEST CO",
}


def work_order(**changes):
	row = dict(WO, **changes)
	return {row["name"]: row}


class TestALotFromAWorkOrder(unittest.TestCase):
	def test_the_server_creates_the_level_1_record_from_the_work_order(self):
		out, s = add("1", work_order="WO-TEST-001", work_orders=work_order())
		self.assertEqual(out, {"name": "LOTE-NEW", "level": "1"})
		child = s.child
		self.assertEqual(
			(
				child.custom_batch_level,
				child.is_group,
				child.work_order_ref,
				child.item_to_manufacture,
				child.company,
			),
			("1", 1, "WO-TEST-001", "0227", "TEST CO"),
		)
		self.assertIsNone(child.parent_batch_amb)
		# a Lot does not pass through the rules of a child's birth: nothing is set, the field's default follows.
		# TASKS-427 item A.9.2: the guard's first line stores the two empty status Selects as the empty string
		self.assertEqual(child.inserted, dict(dict.fromkeys(lq.GUARDED_FIELDS), **lq.EMPTY_AS_STORED))
		self.assertEqual({f: child.get(f) for f in LINKS}, dict.fromkeys(LINKS))
		self.assertIsNone(
			child.custom_golden_number
		)  # the controller mints it at the insert, not this writer
		s.f.new_doc.assert_called_once_with("Batch AMB")

	def test_every_status_of_a_submitted_work_order_that_is_not_refused(self):
		for status in (
			"Submitted",
			"Not Started",
			"In Process",
			"Stock Reserved",
			"Stock Partially Reserved",
			"Completed",
		):
			with self.subTest(status=status):
				out, _s = add("1", work_order="WO-TEST-001", work_orders=work_order(status=status))
				self.assertEqual(out["name"], "LOTE-NEW")

	def refused(self, **kw):
		with Site(**kw) as s, self.assertRaises(Refused):
			bam.create_hierarchy_record("1", work_order=kw.pop("ask", "WO-TEST-001"))
		self.assertIsNone(s.child.inserted)
		s.f.new_doc.assert_not_called()
		return s.f.throw.call_args.args[0]

	def test_a_draft_work_order_is_refused(self):
		self.assertEqual(
			self.refused(work_orders=work_order(docstatus=0, status="Draft")),
			"Work Order WO-TEST-001 is a draft: submit it before a Lot is created from it.",
		)

	def test_a_cancelled_closed_or_stopped_work_order_is_refused(self):
		cancelled = "Work Order WO-TEST-001 is cancelled: no Lot is created from it."
		self.assertEqual(self.refused(work_orders=work_order(docstatus=2, status="Cancelled")), cancelled)
		self.assertEqual(self.refused(work_orders=work_order(docstatus=1, status="Cancelled")), cancelled)
		self.assertEqual(self.refused(work_orders=work_order(docstatus=2, status="In Process")), cancelled)
		for status in ("Closed", "Stopped"):
			with self.subTest(status=status):
				self.assertEqual(
					self.refused(work_orders=work_order(status=status)),
					f"Work Order WO-TEST-001 is {status}: no Lot is created from it.",
				)

	def test_a_work_order_that_already_has_a_level_1_lot_record_is_refused_naming_it(self):
		with Site(work_orders=work_order(), existing_lot="LOTE-00001") as s, self.assertRaises(Refused):
			bam.create_hierarchy_record("1", work_order="WO-TEST-001")
		self.assertEqual(
			s.f.throw.call_args.args[0],
			"Work Order WO-TEST-001 already has a Lot: LOTE-00001. Open that Lot, or add a Sub-lot under it.",
		)
		self.assertIsNone(s.child.inserted)  # built before the look (TASKS-437 item D.1), never inserted
		# TASKS-433 item C.1: the look under lock is two statements, one per field (test_work_order_index_433);
		# TASKS-437 item D.1: after the naming series' row; TASKS-438 item E.4: inserted if missing, then locked
		(insert, _k1), (series, _key), (query, values), (older, older_values) = (
			c.args for c in s.f.db.sql.call_args_list
		)
		self.assertEqual((insert, series), (bam.SERIES_ROW_INSERT_IF_MISSING, bam.SERIES_ROW_LOCK))
		self.assertEqual((values, older_values), (("WO-TEST-001",), ("WO-TEST-001", "WO-TEST-001")))
		self.assertIn("WHERE work_order_ref = %s", query)
		self.assertIn("WHERE work_order = %s", older)
		self.assertIn(OLDER_FIELD_ONLY, older)
		for statement in (query, older):
			# level 1 as the golden number fence reads it
			self.assertIn("custom_batch_level IS NULL OR custom_batch_level IN ('', '1')", statement)
			# a cancelled lot record still holds its golden number
			self.assertNotIn("docstatus", statement)

	def test_the_work_orders_row_is_locked_before_its_lot_is_looked_for(self):
		# review of TASKS-425, "one Work Order, one Lot" under two users at once
		_out, s = add("1", work_order="WO-TEST-001", work_orders=work_order())
		# TASKS-437 item D.1: the new document is built and its naming series' row locked; since TASKS-446 item B.2
		# (decision 569) both come before the Work Order's row
		self.assertEqual(
			s.events,
			[
				("new", "Batch AMB"),
				("lock", "Series", frappes_key()),
				("lock", "Work Order", "WO-TEST-001"),
				("lot of", "WO-TEST-001"),
			],
		)
		(lock,) = [c for c in s.f.db.get_value.call_args_list if c.kwargs.get("for_update")]
		# TASKS-444 item A4 (decision 559): the locked row is read again, for its state to be judged under the lock
		self.assertEqual(
			(lock.args, lock.kwargs),
			(
				("Work Order", "WO-TEST-001", bam.WORK_ORDER_FIELDS_FOR_A_LOT),
				{"as_dict": True, "for_update": True},
			),
		)

	def test_the_second_of_two_creators_waits_and_then_finds_the_first_ones_lot(self):
		"""The first creator commits its lot record while the second waits for the Work Order's row: the second
		looks for the lot record only after it has the row, finds that one, and creates nothing. (That the look
		then reads the first one's commit is the database's isolation level: see `create_lot_from_work_order`.)"""

		def the_first_commits(site):
			site.existing_lot = "LOTE-FIRST"

		with Site(work_orders=work_order()) as s, self.assertRaises(Refused):
			s.on_lock = the_first_commits
			bam.create_hierarchy_record("1", work_order="WO-TEST-001")
		self.assertEqual(
			s.f.throw.call_args.args[0],
			"Work Order WO-TEST-001 already has a Lot: LOTE-FIRST. Open that Lot, or add a Sub-lot under it.",
		)
		self.assertEqual(
			s.events,
			[
				("new", "Batch AMB"),
				("lock", "Series", frappes_key()),
				("lock", "Work Order", "WO-TEST-001"),
				("lot of", "WO-TEST-001"),
			],
		)
		self.assertIsNone(s.child.inserted)

	def test_no_row_is_locked_for_a_work_order_that_is_refused_for_itself(self):
		for changes in ({"docstatus": 0, "status": "Draft"}, {"docstatus": 2, "status": "Cancelled"}):
			with (
				self.subTest(changes=changes),
				Site(work_orders=work_order(**changes)) as s,
				self.assertRaises(Refused),
			):
				bam.create_hierarchy_record("1", work_order="WO-TEST-001")
			self.assertEqual(s.events, [])
		with Site(work_orders=work_order(), unreadable={"WO-TEST-001"}) as s, self.assertRaises(Denied):
			bam.create_hierarchy_record("1", work_order="WO-TEST-001")
		self.assertEqual(s.events, [])

	def test_no_work_order_or_one_that_does_not_exist(self):
		for asked in (None, "", "   ", ["WO-TEST-001"]):
			with self.subTest(asked=asked), Site(work_orders=work_order()) as s:
				with self.assertRaises(Refused):
					bam.create_hierarchy_record("1", work_order=asked)
				self.assertEqual(
					s.f.throw.call_args.args[0], "A Lot is created from a Work Order: choose one."
				)
				s.f.new_doc.assert_not_called()
		with Site() as s, self.assertRaises(Refused):
			bam.create_hierarchy_record("1", work_order="WO-GONE")
		self.assertEqual(s.f.throw.call_args.args[0], "Work Order WO-GONE does not exist.")

	def test_a_parent_sent_with_a_lot_is_ignored(self):
		out, s = add("1", parent="SUB-A1", work_order="WO-TEST-001", work_orders=work_order())
		self.assertEqual(out["level"], "1")
		self.assertIsNone(s.child.parent_batch_amb)

	def test_the_statuses_refused_are_statuses_of_the_work_order(self):
		self.assertEqual(bam.WORK_ORDER_STATUSES_REFUSED, ("Stopped", "Closed", "Cancelled"))


class TestWhoMayUseIt(unittest.TestCase):
	def test_the_three_functions_of_the_button(self):
		for fn in (bam.hierarchy_parents, bam.create_hierarchy_record, bam.create_child_batch):
			self.assertIn(fn, real_frappe.whitelisted, fn.__name__)
			self.assertNotIn(fn, real_frappe.guest_methods, fn.__name__)
		for fn in (bam.create_lot_from_work_order, bam.lot_of_work_order, bam._refuse_wrong_parent):
			self.assertNotIn(fn, real_frappe.whitelisted, fn.__name__)

	def test_the_call_that_creates_is_post_only_and_the_form_posts(self):
		# review of TASKS-425: a GET (a link, an image address) cannot create a record
		allowed = real_frappe.allowed_http_methods_for_whitelisted_func
		self.assertEqual(allowed[bam.create_hierarchy_record], ["POST"])
		self.assertIn("GET", allowed[bam.hierarchy_parents])  # read-only
		text = LOT_JS.read_text(encoding="utf-8")
		start = text.index("method: HIERARCHY_CREATE_METHOD")
		call = text[text.rindex("frappe.call({", 0, start) : text.index("callback", start)]
		self.assertNotIn("type:", call)  # frappe.call posts unless told otherwise

	def test_the_inserts_are_the_users_own(self):
		# the permission the path checked before this task: the insert's (create on Batch AMB); not widened
		for fn in (
			bam.create_hierarchy_record,
			bam.create_lot_from_work_order,
			bam.create_child_batch,
			lq.insert_child,
		):
			source = inspect.getsource(fn)
			self.assertNotIn("ignore_permissions", source, fn.__name__)
			self.assertNotIn("set_user", source, fn.__name__)
		self.assertIn("lot.insert()", inspect.getsource(bam.create_lot_from_work_order))

	def test_a_lot_needs_read_on_its_work_order(self):
		with Site(work_orders=work_order(), unreadable={"WO-TEST-001"}) as s, self.assertRaises(Denied):
			bam.create_hierarchy_record("1", work_order="WO-TEST-001")
		self.assertEqual(s.checked, [("Work Order", "read", "WO-TEST-001", True)])
		s.f.new_doc.assert_not_called()


class TestTheWords(unittest.TestCase):
	def test_the_three_levels_in_spanish_by_translation(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		self.assertEqual(
			{word: shipped.get(word) for word in ("Lot", "Sub-lot", "Container")},
			{"Lot": "Lote", "Sub-lot": "Sub-lote", "Container": "Contenedor"},
		)
		with Site():
			self.assertEqual([bam._level_label(n) for n in ("1", "2", "3")], ["Lot", "Sub-lot", "Container"])
		text = LOT_JS.read_text(encoding="utf-8")
		for word in ("Lot", "Sub-lot", "Container"):
			self.assertIn(f'__("{word}")', text)  # English in the code
		for spanish in ("Lote", "Sub-lote", "Contenedor"):
			self.assertNotIn(f'"{spanish}"', text)

	def test_every_text_of_the_button_has_a_spanish_row(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			lines = [line for line in csv.reader(f) if line]
		self.assertEqual([len(line) for line in lines], [3] * len(lines))
		shipped = {line[0]: line[1] for line in lines}
		self.assertEqual(len(shipped), len(lines))  # no source twice
		source = "".join(
			inspect.getsource(fn)
			for fn in (
				bam.hierarchy_parents,
				bam._refuse_wrong_parent,
				bam._level_label,
				bam.create_lot_from_work_order,
				bam.create_hierarchy_record,
			)
		)
		import re

		texts = re.findall(r'_\(\s*"((?:[^"\\]|\\.)*)"', source)
		js = LOT_JS.read_text(encoding="utf-8")
		block = js[js.index("const HIERARCHY_PARENTS_METHOD") : js.index("function set_default_values(frm)")]
		texts += re.findall(r'__\("((?:[^"\\]|\\.)*)"', block)
		self.assertGreater(len(texts), 20)
		self.assertEqual([t for t in texts if t not in shipped and t not in ("Work Order", "Create")], [])
		for source_text, spanish in shipped.items():
			self.assertEqual(
				sorted(re.findall(r"\{\d\}", source_text)),
				sorted(re.findall(r"\{\d\}", spanish)),
				source_text,
			)


RUNNER = r"""
const fs = require("fs"), vm = require("vm");
const cfg = JSON.parse(process.argv[1]);
const out = { buttons: [], calls: [], routes: [], new_docs: [], msgs: [], alerts: [], dialogs: [], hidden: 0 };
const forms = {};
const loose = () => new Proxy(function () {}, { get: (t, k) => (k === Symbol.toPrimitive ? () => "" : loose()), apply: () => loose() });
let dialog = null;
function Dialog(opts) {
  dialog = this;
  this.opts = opts;
  this.values = {};
  this.props = {};
  for (const df of opts.fields) { this.props[df.fieldname] = Object.assign({}, df); if (df.default !== undefined) this.values[df.fieldname] = df.default; }
  // Site run of TASKS-426 (defect 2): an HTML field is modelled as Frappe 16.17.5 renders it
  // (form/controls/html.js, ui/field_group.js). `shown` is what its wrapper displays. A refresh (which is all that
  // `set_df_property` does after setting the property) writes the content ONLY when there is some
  // (`refresh_input`): emptying `options` leaves what was displayed. `set_value` / `html` replace it, also by
  // nothing. The harness reads `shown`, not `options`: a stub in which `options = ""` cleared the display hid the
  // stale "Under ..." line until a browser showed it.
  this.shown = {};
  this.controls = {};
  for (const df of opts.fields) {
    if (df.fieldtype !== "HTML") continue;
    const props = this.props[df.fieldname], name = df.fieldname, shown = this.shown;
    const control = {
      df: props,
      get_content() { return props.options || ""; },
      _set_html(html) { shown[name] = html; },
      refresh_input() { const content = control.get_content(); if (content) control._set_html(content); },
      refresh() { control.refresh_input(); },
      html(html) { control._set_html(html || control.get_content()); },
      set_value(html) { props.options = html; control.html(html); return Promise.resolve(); },
    };
    shown[name] = "";
    control.refresh();
    this.controls[name] = control;
  }
  this.get_field = (f) => this.controls[f] || { df: this.props[f], refresh() {} };
  this.get_value = (f) => this.values[f];
  this.set_value = (f, v) => { if (this.controls[f]) { this.controls[f].set_value(v); return; } this.values[f] = v; };
  this.set_df_property = (f, p, v) => { this.props[f][p] = v; this.get_field(f).refresh(); };
  // TASKS-433 item C.4: the dialog's primary button, as far as the script uses it (the class "hide", which is
  // also how `frappe.ui.Dialog.set_primary_action` shows it); `create_hidden` lists every state it was given
  this.create_hidden = [];
  this.get_primary_btn = () => ({ toggleClass: (name, on) => { if (name === "hide") this.create_hidden.push(!!on); } });
  this.show = () => {};
  this.hide = () => { out.hidden += 1; };
}
const frappe = new Proxy({
  ui: { form: { on(dt, h) { forms[dt] = Object.assign(forms[dt] || {}, h); } }, Dialog },
  utils: { escape_html: (s) => s },
  call(opts) {
    out.calls.push({ method: opts.method, args: opts.args || null });
    const replies = cfg.replies || {};
    let reply = replies[opts.method];
    if (reply && reply.by_level) reply = reply.by_level[opts.args.level];
    if (reply !== undefined && opts.callback) opts.callback(reply);
  },
  set_route(...a) { out.routes.push(a); },
  new_doc(dt, values) { out.new_docs.push([dt, values || null]); },
  msgprint(m) { out.msgs.push(m); },
  show_alert(m) { out.alerts.push(m.message || m); },
  route_options: null,
}, { get: (t, k) => (k in t ? t[k] : loose()) });
const ctx = { frappe, __: (s, a) => (a ? s.replace(/\{(\d)\}/g, (m, i) => a[i]) : s), console: { log() {}, warn() {}, error() {} },
              $: loose(), cur_frm: null, setTimeout() {}, setInterval() {}, window: {}, document: loose(), flt: Number, cint: Number,
              locals: {} };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), ctx, { filename: "batch_amb.js" });
let press = null;
const frm = new Proxy({
  doc: cfg.doc, flags: {}, fields_dict: {},
  is_new: () => cfg.is_new === true,
  is_dirty: () => false,
  set_value(field, value) { frm.doc[field] = value; },
  add_custom_button(label, fn, group) { out.buttons.push([label, group || null]); if (label === cfg.button) press = fn; return loose(); },
  page: { clear_actions() {}, set_primary_action() {} },
}, { get: (t, k) => (k in t ? t[k] : loose()) });
if (cfg.is_new === true) cfg.doc.__islocal = 1;
forms["Batch AMB"].refresh(frm);
if (press) {
  out.calls = [];
  press();
  for (const step of cfg.steps || []) {
    if (step.set) { Object.assign(dialog.values, step.set); if (step.set.level !== undefined) dialog.props.level.onchange(); }
    if (step.create) dialog.opts.primary_action(Object.assign({}, dialog.values));
  }
  out.dialogs.push({
    title: dialog.opts.title, primary: dialog.opts.primary_action_label, values: dialog.values,
    fields: dialog.opts.fields.map((df) => [df.fieldname, df.fieldtype]),
    level_options: dialog.props.level.options, level_default: dialog.opts.fields[0].default,
    parent: { options: dialog.props.parent.options, hidden: dialog.props.parent.hidden, reqd: dialog.props.parent.reqd },
    line: dialog.shown.parent_line, line_hidden: dialog.props.parent_line.hidden ? 1 : 0,
    create_hidden: dialog.create_hidden,
    work_order: { depends_on: dialog.props.work_order.depends_on, mandatory: dialog.props.work_order.mandatory_depends_on,
                  query: dialog.props.work_order.get_query() },
  });
}
console.log(JSON.stringify(out));
"""

ONE = {"message": [{"name": "LOT-A", "title": "0227001261"}]}
TWO = {"message": [{"name": "SUB-A1", "title": "SUB-A1"}, {"name": "SUB-A2", "title": "0227001261-2"}]}
NONE = {"message": []}
MADE = {"message": {"name": "LOTE-00077", "level": "2"}}


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestTheForm(unittest.TestCase):
	def run_js(self, **cfg):
		p = subprocess.run(
			["node", "-e", RUNNER, json.dumps(cfg), str(LOT_JS)], capture_output=True, text=True, timeout=60
		)
		self.assertEqual(p.returncode, 0, p.stderr)
		return json.loads(p.stdout.strip().splitlines()[-1])

	def press(self, level="1", steps=(), parents=ONE, made=MADE, name="LOTE-00001", **doc):
		out = self.run_js(
			doc=dict({"name": name, "docstatus": 0, "custom_batch_level": level}, **doc),
			button=BUTTON[0],
			steps=list(steps),
			replies={PARENTS: parents, CREATE: made},
		)
		(dialog,) = out["dialogs"]
		return out, dialog

	def test_one_button_on_a_saved_record_of_every_level_and_none_on_an_unsaved_one(self):
		for level in ("1", "2", "3", "4", None):
			with self.subTest(level=level):
				doc = {"name": "LOTE-00001", "docstatus": 0, "custom_batch_level": level}
				buttons = self.run_js(doc=doc)["buttons"]
				self.assertEqual(buttons.count(BUTTON), 1)
				unsaved = self.run_js(doc=dict(doc, name="new-batch-amb-xyz"), is_new=True)["buttons"]
				self.assertNotIn(BUTTON, unsaved)

	def test_create_sublot_and_create_container_are_gone(self):
		for level in ("1", "2", "3", "4"):
			for is_new in (False, True):
				labels = [
					b[0]
					for b in self.run_js(
						doc={"name": "L", "docstatus": 0, "custom_batch_level": level}, is_new=is_new
					)["buttons"]
				]
				self.assertEqual([x for x in labels if "Sublot" in x or "Create Container" in x], [])
		text = LOT_JS.read_text(encoding="utf-8")
		for gone in (
			"create_sublot_batch",
			"create_container_batch",
			"__('Create Sublot')",
			"__('Create Container')",
		):
			self.assertNotIn(gone, text)
		self.assertNotIn("frappe.new_doc('Batch AMB'", text)  # no blank lot form is opened by this script
		self.assertNotIn('frappe.new_doc("Batch AMB"', text)

	def test_the_button_is_registered_by_its_own_function_in_the_block_for_saved_records(self):
		text = LOT_JS.read_text(encoding="utf-8")
		self.assertEqual(text.count("add_hierarchy_button(frm);"), 1)
		block = text[text.index("if (!frm.is_new()) {") : text.index("// BatchL2 enhancements")]
		self.assertIn("add_hierarchy_button(frm);", block)
		long_function = text[
			text.index("function setup_custom_buttons(frm)") : text.index(
				"function add_bom_button_to_form(frm)"
			)
		]
		self.assertNotIn("hierarchy", long_function)

	def test_the_dialog_always_offers_the_three_levels(self):
		for level in ("1", "2", "3", "4"):
			with self.subTest(level=level):
				_out, dialog = self.press(level)
				self.assertEqual(
					dialog["level_options"],
					[
						{"value": "1", "label": "Lot"},
						{"value": "2", "label": "Sub-lot"},
						{"value": "3", "label": "Container"},
					],
				)
				self.assertEqual(
					dialog["fields"],
					[
						["level", "Select"],
						["work_order", "Link"],
						["parent", "Select"],
						["parent_line", "HTML"],
					],
				)

	def test_what_is_proposed_first_is_the_level_below(self):
		self.assertEqual(
			[self.press(level)[1]["level_default"] for level in ("1", "2", "3", "4")], ["2", "3", "3", "3"]
		)
		self.assertEqual(self.press(None)[1]["level_default"], "2")  # an empty level is a lot

	def test_the_parent_is_prefilled_and_not_asked_when_there_is_one(self):
		out, dialog = self.press("1", parents=ONE)
		self.assertEqual(out["calls"], [{"method": PARENTS, "args": {"lot": "LOTE-00001", "level": "2"}}])
		self.assertEqual(dialog["parent"], {"options": [], "hidden": 1, "reqd": 0})
		self.assertEqual(dialog["line"], '<p class="text-muted">Under LOT-A (0227001261)</p>')

	def test_the_parent_is_asked_only_when_there_is_a_real_choice(self):
		_out, dialog = self.press(
			"1", steps=[{"set": {"level": "3"}}], parents={"by_level": {"2": ONE, "3": TWO}}
		)
		self.assertEqual(
			dialog["parent"],
			{
				"options": [
					{"value": "SUB-A1", "label": "SUB-A1"},
					{"value": "SUB-A2", "label": "SUB-A2 (0227001261-2)"},
				],
				"hidden": 0,
				"reqd": 1,
			},
		)
		self.assertEqual(dialog["line"], "")
		self.assertIsNone(dialog["values"].get("parent") or None)  # nothing is chosen for the user

	# ---- site run of TASKS-426 (defect 2): the line of another level does not stay on screen ----
	UNDER = '<p class="text-muted">Under LOT-A (0227001261)</p>'

	def test_the_line_is_shown_when_there_is_one_parent_and_hidden_otherwise(self):
		_out, dialog = self.press("1", parents=ONE)
		self.assertEqual((dialog["line"], dialog["line_hidden"]), (self.UNDER, 0))

	def test_choosing_lot_takes_the_under_line_away(self):
		# the dialog opens on Sub-lot with its one parent; "Lot" has no parent: only the Work Order is asked
		_out, dialog = self.press("1", steps=[{"set": {"level": "1"}}], parents=ONE)
		self.assertEqual((dialog["line"], dialog["line_hidden"]), ("", 1))
		self.assertEqual(dialog["parent"]["hidden"], 1)

	def test_choosing_container_with_several_parents_takes_the_under_line_away(self):
		# the line named the Lot, which cannot be a Container's parent; the choice "Under" is what is shown
		_out, dialog = self.press(
			"1", steps=[{"set": {"level": "3"}}], parents={"by_level": {"2": ONE, "3": TWO}}
		)
		self.assertEqual((dialog["line"], dialog["line_hidden"]), ("", 1))
		self.assertEqual((dialog["parent"]["hidden"], dialog["parent"]["reqd"]), (0, 1))

	def test_the_line_comes_back_with_the_level_that_has_one(self):
		_out, dialog = self.press(
			"1",
			steps=[{"set": {"level": "3"}}, {"set": {"level": "1"}}, {"set": {"level": "2"}}],
			parents={"by_level": {"2": ONE, "3": TWO}},
		)
		self.assertEqual((dialog["line"], dialog["line_hidden"]), (self.UNDER, 0))

	def test_while_the_server_has_not_answered_no_line_of_the_level_before_is_shown(self):
		# no reply for level 3: the dialog waits, and must not go on showing the Sub-lot's line
		out = self.run_js(
			doc={"name": "LOTE-00001", "docstatus": 0, "custom_batch_level": "1"},
			button=BUTTON[0],
			steps=[{"set": {"level": "3"}}],
			replies={PARENTS: {"by_level": {"2": ONE}}},
		)
		(dialog,) = out["dialogs"]
		self.assertEqual((dialog["line"], dialog["line_hidden"]), ("", 1))

	def test_the_harness_models_the_html_control_as_the_framework_renders_it(self):
		"""The facts the model stands on, read from the installed framework: a refresh writes the content only
		when there is some; `set_value` writes whatever it is given; `set_df_property` only refreshes."""
		public = pathlib.Path(real_frappe.__file__).resolve().parent / "public" / "js" / "frappe"
		control = re.sub(r"\s+", " ", (public / "form" / "controls" / "html.js").read_text(encoding="utf-8"))
		self.assertIn(
			"refresh_input() { const content = this.get_content(); if (content) { this._set_html(content); } }",
			control,
		)
		self.assertIn("this.df.options = html; this.html(html);", control)
		self.assertIn("html(html) { this._set_html(html || this.get_content()); }", control)
		group = re.sub(r"\s+", " ", (public / "ui" / "field_group.js").read_text(encoding="utf-8"))
		self.assertIn("field.df[prop] = value; field.refresh(); }", group)

	def test_no_valid_parent_says_so_and_creates_nothing(self):
		out, dialog = self.press(
			"1",
			steps=[{"set": {"level": "3"}}, {"create": True}],
			parents={"by_level": {"2": ONE, "3": NONE}},
		)
		text = "There is no Sub-lot here yet: add a Sub-lot first, then the Container under it."
		self.assertEqual(dialog["line"], f'<p class="text-muted">{text}</p>')
		self.assertEqual(out["msgs"], [text])
		self.assertNotIn(CREATE, [c["method"] for c in out["calls"]])

	def test_the_browser_sends_the_level_and_the_parent_nothing_more(self):
		out, _dialog = self.press("1", steps=[{"create": True}], parents=ONE)
		self.assertEqual(out["calls"][-1], {"method": CREATE, "args": {"level": "2", "parent": "LOT-A"}})
		self.assertEqual(out["routes"], [["Form", "Batch AMB", "LOTE-00077"]])
		self.assertEqual(out["alerts"], ["Sub-lot LOTE-00077 created"])
		self.assertEqual(out["hidden"], 1)
		self.assertEqual(out["new_docs"], [])

	def test_the_parent_chosen_among_several_is_the_one_sent(self):
		steps = [{"set": {"level": "3"}}, {"create": True}, {"set": {"parent": "SUB-A2"}}, {"create": True}]
		out, _dialog = self.press(
			"1",
			steps=steps,
			parents={"by_level": {"2": ONE, "3": TWO}},
			made={"message": {"name": "LOTE-00078", "level": "3"}},
		)
		creates = [c for c in out["calls"] if c["method"] == CREATE]
		self.assertEqual(creates, [{"method": CREATE, "args": {"level": "3", "parent": "SUB-A2"}}])
		self.assertEqual(out["msgs"], ["Choose the record to add it under."])  # the first press: none chosen
		self.assertEqual(out["alerts"], ["Container LOTE-00078 created"])

	def test_each_level_from_each_kind_of_record_asks_the_server_for_this_record(self):
		for level in ("1", "2", "3", "4"):
			for asked in ("2", "3"):
				with self.subTest(level=level, asked=asked):
					out, _dialog = self.press(
						level, steps=[{"set": {"level": asked}}, {"create": True}], parents=ONE
					)
					asks = [c for c in out["calls"] if c["method"] == PARENTS]
					self.assertEqual(
						asks[-1], {"method": PARENTS, "args": {"lot": "LOTE-00001", "level": asked}}
					)
					self.assertEqual(
						out["calls"][-1], {"method": CREATE, "args": {"level": asked, "parent": "LOT-A"}}
					)

	def test_a_lot_asks_for_a_work_order_and_sends_it_with_no_parent(self):
		steps = [{"set": {"level": "1", "work_order": "WO-TEST-001"}}, {"create": True}]
		out, dialog = self.press("2", steps=steps, made={"message": {"name": "LOTE-00079", "level": "1"}})
		self.assertEqual(
			out["calls"][-1], {"method": CREATE, "args": {"level": "1", "work_order": "WO-TEST-001"}}
		)
		self.assertEqual(out["routes"], [["Form", "Batch AMB", "LOTE-00079"]])
		self.assertEqual(out["alerts"], ["Lot LOTE-00079 created"])
		self.assertEqual(out["new_docs"], [])  # no blank lot form
		self.assertEqual(dialog["parent"], {"options": [], "hidden": 1, "reqd": 0})
		self.assertEqual(dialog["line"], "")
		self.assertEqual(
			(dialog["work_order"]["depends_on"], dialog["work_order"]["mandatory"]),
			('eval:doc.level=="1"',) * 2,
		)
		self.assertEqual(
			dialog["work_order"]["query"],
			{"filters": {"docstatus": 1, "status": ["not in", list(bam.WORK_ORDER_STATUSES_REFUSED)]}},
		)

	def test_a_refusal_of_the_server_leaves_the_dialog_open_and_goes_nowhere(self):
		out, _dialog = self.press("1", steps=[{"create": True}], made={"exc": "ValidationError"})
		self.assertEqual((out["routes"], out["hidden"], out["alerts"]), ([], 0, []))

	def test_a_late_answer_for_another_level_is_dropped(self):
		text = LOT_JS.read_text(encoding="utf-8")
		self.assertIn("if (state.level !== level) {\n                return;", text)

	def test_the_methods_named_by_the_form_are_the_whitelisted_functions(self):
		text = LOT_JS.read_text(encoding="utf-8")
		self.assertIn(f'"{PARENTS}"', text)
		self.assertIn(f'"{CREATE}"', text)
		self.assertNotIn("batch_amb.create_child_batch", text)  # one door: the server's


if __name__ == "__main__":
	unittest.main()
