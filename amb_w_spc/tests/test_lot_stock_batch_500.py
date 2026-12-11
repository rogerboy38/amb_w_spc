# TASKS-500 items A1 and A2, lot app, DB-free: the stock Batch of a lot record and its link, behind its own switch
# (site config `amb_lot_stock_batch`, off by default); the analysed powder of a Laboratory order on its powder's lot;
# the three gaps of A1 ("sync_batch_systems", "Generated Batch Name", the debug button).
#
# The database is an in-memory world (`World`): Batches, lot records, Items, Work Orders, BOMs, bundles, Comments.
# The certificates app's REAL lookup (`amb_w_tds.certificate_rules.lot_batches_or_reason`) and the warehouse app's
# REAL hold verdict (`rnd_warehouse_management...qc_hold_gate.batch_verdict`) are run on that world when those apps
# are on the path (they are skipped, and say so, when not). The user's right is asked through Frappe's REAL
# permission code in `TestTheRightWithFrappesOwnCode`.
#
# Run: python -m unittest amb_w_spc.tests.test_lot_stock_batch_500   (no site needed)

import ast
import csv
import datetime
import json
import pathlib
import unittest
from unittest import mock

import frappe
import frappe.permissions as perms

from amb_w_spc.sfc_manufacturing import batch_projection as projection
from amb_w_spc.sfc_manufacturing import lot_stock_batch as lsb
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam

APP = pathlib.Path(__file__).resolve().parents[1]
USER = "test-maker"
LOT_NUMBER = "9999001261"
SUB_TITLE = "9999001261-1"
POWDER = "9901"
ANALYSED = "A9901"
WO = "MFG-WO-TEST-00101"
LAB_WO = "MFG-WO-TEST-00102"
START = datetime.date(2026, 3, 2)
_UNSET = object()


def ident(text, *args, **kwargs):
	return text


def _match(row, filters):
	for key, want in (filters or {}).items():
		got = row.get(key)
		if isinstance(want, list | tuple):
			op, value = want[0], want[1]
			if op == "in" and got not in value:
				return False
			if op == "is" and value == "set" and not got:
				return False
		elif got != want:
			return False
	return True


class FakeBatch:
	def __init__(self, world):
		self._world, self.flags, self._values = world, frappe._dict(), {}

	def set(self, key, value):
		self._values[key] = value

	def __setattr__(self, key, value):
		if key.startswith("_") or key == "flags":
			object.__setattr__(self, key, value)
		else:
			self._values[key] = value

	def __getattr__(self, key):
		return self.__dict__["_values"].get(key)

	def insert(self, ignore_permissions=False):
		name = self._values["batch_id"]
		self._world.inserted.append(
			{
				"values": dict(self._values),
				"ignore_permissions": ignore_permissions,
				"flags": dict(self.flags),
			}
		)
		self._world.batches[name] = dict(self._values, name=name, disabled=0)
		self._values["name"] = name
		return self


class FakeComment:
	def __init__(self, world, values):
		self._world, self.values = world, values

	def insert(self, ignore_permissions=False):
		self._world.comments.append(dict(self.values, ignore_permissions=ignore_permissions))
		return self


class World:
	"""The site's rows, in memory; counts every read."""

	def __init__(self):
		self.reads = 0
		self.value_reads = []  # (doctype, name or filters, locking read?)
		self.items = {
			POWDER: {"has_batch_no": 1, "has_expiry_date": 0, "shelf_life_in_days": 365},
			ANALYSED: {"has_batch_no": 1, "has_expiry_date": 0, "shelf_life_in_days": 365},
			"9902": {"has_batch_no": 0, "has_expiry_date": 0, "shelf_life_in_days": 0},
		}
		self.batches = {}
		self.lots = {}
		self.work_orders = {}
		self.boms = {}
		self.bundles = {}
		self.comments = []
		self.inserted = []
		self.writable = set()
		self.messages = []

	# --- rows -------------------------------------------------------------------------------------------------
	def lot(self, name, **values):
		row = frappe._dict(
			name=name,
			doctype="Batch AMB",
			custom_batch_level="1",
			custom_golden_number=LOT_NUMBER,
			title=LOT_NUMBER,
			item_to_manufacture=POWDER,
			quality_status="Pending",
			wo_start_date=START,
			work_order_ref=WO,
			parent_batch_amb=None,
			flags=frappe._dict(),
		)
		row.update(values)
		self.lots[name] = row
		return row

	def work_order(self, name, item, consumed, bom=None, start=None):
		self.work_orders[name] = {
			"name": name,
			"production_item": item,
			"bom_no": bom,
			"actual_start_date": start,
			"consumed": list(consumed),
		}

	# --- frappe.db ----------------------------------------------------------------------------------------------
	def get_value(self, doctype, name, fields=None, as_dict=False, **kwargs):
		self.reads += 1
		self.value_reads.append((doctype, name, bool(kwargs.get("for_update"))))
		table = {
			"Batch": self.batches,
			"Item": self.items,
			"Work Order": self.work_orders,
			"Batch AMB": self.lots,
		}[doctype]
		if isinstance(name, dict):
			found = [n for n, row in sorted(table.items()) if _match(row, name)]
			row = table[found[0]] if found else None
			if row is None:
				return None
			return row.get(fields) if isinstance(fields, str) else row.get("name")
		row = table.get(name)
		if row is None:
			return None
		if isinstance(fields, str):
			return row.get(fields)
		values = {f: row.get(f) for f in fields}
		return frappe._dict(values) if as_dict else tuple(values.values())

	def exists(self, doctype, name):
		self.reads += 1
		return name if doctype == "Batch" and name in self.batches else None

	def get_all(self, doctype, filters=None, pluck=None, **kwargs):
		self.reads += 1
		if doctype == "Work Order Item":
			return list(self.work_orders.get(filters["parent"], {}).get("consumed", []))
		if doctype == "BOM Item":
			return list(self.boms.get(filters["parent"], []))
		if doctype == "Serial and Batch Entry":
			return list(self.bundles.get(filters["parent"], []))
		table = {"Batch": self.batches, "Batch AMB": self.lots}[doctype]
		return [name for name, row in sorted(table.items()) if _match(row, filters)]

	# --- frappe ----------------------------------------------------------------------------------------------------
	def get_doc(self, *args, **kwargs):
		if args and isinstance(args[0], dict):
			assert args[0]["doctype"] == "Comment", args[0]
			return FakeComment(self, args[0])
		doctype, name = args[0], args[1]
		self.reads += 1
		if doctype == "Batch AMB" and name in self.lots:
			return self.lots[name]
		raise frappe.DoesNotExistError(doctype=doctype)

	def new_doc(self, doctype):
		assert doctype == "Batch", doctype
		return FakeBatch(self)

	def has_permission(self, doctype, ptype="read", doc=None, *args, **kwargs):
		assert (doctype, ptype) == ("Batch AMB", "write"), (doctype, ptype)
		name = doc if isinstance(doc, str) else doc.get("name")
		if name not in self.lots:
			raise frappe.DoesNotExistError(doctype=doctype)
		return name in self.writable

	def msgprint(self, message, *args, **kwargs):
		self.messages.append(message)

	def lot_of_work_order(self, work_order, *args, **kwargs):
		self.reads += 1
		for name, row in sorted(self.lots.items()):
			if row.get("custom_batch_level") in ("1", "", None) and row.get("work_order_ref") == work_order:
				return name
		return None


class Site(unittest.TestCase):
	switch = 1

	def setUp(self):
		for key, value in (
			("flags", frappe._dict()),
			("message_log", []),
			("session", frappe._dict(user=USER)),
			("lang", "en"),
			("conf", frappe._dict({lsb.SWITCH: self.switch})),
		):
			before = getattr(frappe.local, key, _UNSET)
			self.addCleanup(self._restore, key, before)
			setattr(frappe.local, key, value)
		self.w = w = World()
		db = mock.MagicMock(name="db")
		db.get_value.side_effect = w.get_value
		db.exists.side_effect = w.exists
		for patcher in (
			mock.patch.object(frappe, "db", db),
			mock.patch.object(frappe, "get_all", side_effect=w.get_all),
			mock.patch.object(frappe, "get_doc", side_effect=w.get_doc),
			mock.patch.object(frappe, "new_doc", side_effect=w.new_doc),
			mock.patch.object(frappe, "has_permission", side_effect=w.has_permission),
			mock.patch.object(frappe, "msgprint", side_effect=w.msgprint),
			mock.patch.object(lsb, "_", side_effect=ident),
			mock.patch.object(bam, "_", side_effect=ident),
			mock.patch.object(bam, "lot_of_work_order", side_effect=w.lot_of_work_order),
		):
			patcher.start()
			self.addCleanup(patcher.stop)
		w.work_order(WO, POWDER, ["9801"], start=START)
		w.work_order(LAB_WO, ANALYSED, [POWDER])
		w.writable.update({"LOT-1", "SUB-1", "SUB-2"})

	@staticmethod
	def _restore(key, before):
		if before is _UNSET:
			delattr(frappe.local, key)
		else:
			setattr(frappe.local, key, before)

	def entry(self, purpose, work_order, rows):
		return frappe._dict(
			doctype="Stock Entry",
			name="STE-TEST-1",
			purpose=purpose,
			work_order=work_order,
			items=[frappe._dict(r) for r in rows],
		)


# ======================================================================================================================
# the switch: off by default, and with it off nothing is read or written
# ======================================================================================================================
class TestSwitchOff(Site):
	switch = 0

	def test_off_is_the_default_and_reads_only_its_own_key(self):
		frappe.local.conf = frappe._dict()
		self.assertFalse(lsb.is_on())
		frappe.local.conf = frappe._dict({lsb.SWITCH: 1})
		self.assertTrue(lsb.is_on())
		# independent of the projection's switch, which stays off
		self.assertFalse(projection.is_projection_enabled())
		frappe.local.conf = frappe._dict({"batch_amb_projection_enabled": 1})
		self.assertFalse(lsb.is_on())

	def test_the_switch_as_text_0_is_off_and_1_is_on(self):
		# fix round F6 (R1): a site config value written as text
		for value, on in (("0", False), ("", False), ("1", True), (0, False), (1, True)):
			with self.subTest(value=value):
				frappe.local.conf = frappe._dict({lsb.SWITCH: value})
				self.assertEqual(lsb.is_on(), on)
		frappe.local.conf = frappe._dict({lsb.SWITCH: "0"})
		self.assertEqual(lsb.ensure_lot_batch(self.w.lot("LOT-1"))["action"], "off")
		self.assertEqual(self.w.batches, {})

	def test_off_nothing_is_read_or_written_by_any_entry_point(self):
		lot = self.w.lot("LOT-1")
		self.assertEqual(lsb.ensure_lot_batch(lot)["action"], "off")
		lsb.lot_on_update(lot)
		lsb.refuse_lot_of_laboratory_order(frappe._dict(work_order_ref=LAB_WO, flags=frappe._dict()))
		lsb.refuse_lot_of_laboratory_order_named(LAB_WO)
		self.assertEqual(lsb.ensure_analysed_batch("X", ANALYSED, LAB_WO)["action"], "off")
		entry = self.entry("Manufacture", WO, [{"item_code": POWDER, "t_warehouse": "FG - T"}])
		lsb.stock_entry_before_validate(entry)
		self.assertEqual(self.w.reads, 0)
		self.assertEqual((self.w.batches, self.w.comments, self.w.messages), ({}, [], []))
		self.assertIsNone(entry["items"][0].get("batch_no"))

	def test_off_the_lot_insert_hook_does_not_refuse_a_lot_of_a_laboratory_order(self):
		doc = frappe._dict(custom_batch_level="1", work_order_ref=LAB_WO, flags=frappe._dict(), title=None)
		with mock.patch.object(bam, "_refuse_second_lot_at_insert") as second:
			bam.batch_amb_before_insert(doc)
		second.assert_called_once_with(doc)
		self.assertEqual(self.w.reads, 0)


# ======================================================================================================================
# A1: the Batch of a Lot and of a Sub-lot
# ======================================================================================================================
class TestTheLotsBatch(Site):
	def test_a_lot_gets_its_batch_named_by_its_lot_number_linked_with_its_dates_and_a_history_comment(self):
		lot = self.w.lot("LOT-1")
		out = lsb.ensure_lot_batch(lot)
		self.assertEqual(out, {"action": "made", "reason": None, "batch": LOT_NUMBER})
		made = self.w.batches[LOT_NUMBER]
		self.assertEqual(made["item"], POWDER)
		self.assertEqual(made["custom_batch_amb"], "LOT-1")
		self.assertEqual((made["reference_doctype"], made["reference_name"]), ("Batch AMB", "LOT-1"))
		self.assertEqual(made["manufacturing_date"], START)
		self.assertEqual(str(made["expiry_date"]), "2027-03-02")  # start + 365 days, the lot's W4a rule
		self.assertEqual(made["custom_golden_number"], LOT_NUMBER)
		(insert,) = self.w.inserted
		self.assertTrue(insert["ignore_permissions"])  # the user is given no right on Batch
		self.assertTrue(insert["flags"].get(projection.CONTROLLER_FLAG))
		(comment,) = self.w.comments
		self.assertEqual((comment["reference_doctype"], comment["reference_name"]), ("Batch AMB", "LOT-1"))
		self.assertEqual(comment["comment_type"], "Info")
		self.assertIn(LOT_NUMBER, comment["content"])
		self.assertIn(USER, comment["content"])

	def test_the_lots_stored_expiry_is_kept(self):
		lot = self.w.lot("LOT-1", expiry_date=datetime.date(2028, 1, 31))
		lsb.ensure_lot_batch(lot)
		self.assertEqual(self.w.batches[LOT_NUMBER]["expiry_date"], datetime.date(2028, 1, 31))

	def test_idempotent_one_batch_per_record_and_item(self):
		lot = self.w.lot("LOT-1")
		lsb.ensure_lot_batch(lot)
		again = lsb.ensure_lot_batch(lot)
		self.assertEqual(again, {"action": "exists", "reason": None, "batch": LOT_NUMBER})
		self.assertEqual((len(self.w.batches), len(self.w.comments)), (1, 1))

	def test_a_sub_lot_gets_its_title_as_id(self):
		self.w.lot("LOT-1")
		sub = self.w.lot("SUB-1", custom_batch_level="2", title=SUB_TITLE, parent_batch_amb="LOT-1")
		self.assertEqual(lsb.ensure_lot_batch(sub)["batch"], SUB_TITLE)
		self.assertEqual(self.w.batches[SUB_TITLE]["custom_batch_amb"], "SUB-1")

	def test_no_batch_without_an_id_by_the_rule(self):
		cases = (
			dict(custom_batch_level="2", title="9999001261-SUB"),  # a provisional title
			dict(custom_batch_level="2", title="9999009999-1"),  # not its lot number's
			dict(custom_golden_number="A030001261"),  # a letter-led number
			dict(custom_golden_number=""),
		)
		for values in cases:
			with self.subTest(**values):
				lot = self.w.lot("SUB-1", **values)
				self.assertEqual(
					lsb.ensure_lot_batch(lot),
					{"action": "skipped", "reason": "no id by the rule", "batch": None},
				)
		self.assertEqual((self.w.batches, self.w.comments), ({}, []))

	def test_containers_and_below_get_none(self):
		for level in ("3", "4"):
			with self.subTest(level=level):
				lot = self.w.lot("SUB-1", custom_batch_level=level)
				self.assertEqual(lsb.ensure_lot_batch(lot)["reason"], "level")
		self.assertEqual(self.w.batches, {})

	def test_none_for_a_rejected_lot(self):
		lot = self.w.lot("LOT-1", quality_status="Failed")
		self.assertEqual(lsb.ensure_lot_batch(lot)["reason"], "rejected")
		self.assertEqual(self.w.batches, {})

	def test_none_for_an_item_that_is_not_batch_tracked(self):
		lot = self.w.lot("LOT-1", item_to_manufacture="9902")
		self.assertEqual(lsb.ensure_lot_batch(lot)["reason"], "item not batch-tracked")
		self.assertEqual(self.w.batches, {})

	def test_the_users_own_right_on_the_lot_record_first_nothing_written_without_it(self):
		lot = self.w.lot("LOT-1")
		self.w.writable.clear()
		self.assertEqual(lsb.ensure_lot_batch(lot)["action"], "refused")
		self.assertEqual((self.w.batches, self.w.comments, self.w.inserted), ({}, [], []))

	def test_a_missing_record_answers_as_one_the_user_may_not_change(self):
		ghost = frappe._dict(name="LOT-GONE", custom_batch_level="1")
		self.w.writable.add("LOT-GONE")
		self.assertFalse(lsb.may_change_lot_record(ghost))
		self.assertFalse(lsb.may_change_lot_record("LOT-GONE"))

	def test_an_id_already_taken_by_another_batch_is_left_alone(self):
		self.w.batches[LOT_NUMBER] = {"name": LOT_NUMBER, "item": POWDER, "custom_batch_amb": None}
		lot = self.w.lot("LOT-1")
		self.assertEqual(lsb.ensure_lot_batch(lot)["reason"], "id taken")
		self.assertIsNone(self.w.batches[LOT_NUMBER]["custom_batch_amb"])  # not adopted
		self.assertEqual(self.w.comments, [])

	def test_with_or_without_expiry_it_waits_for_its_manufacturing_date_and_its_dates_are_never_filled_later(
		self,
	):
		# fix round F2: made only once the lot's rule gives a manufacturing date; Finish makes it with the Work
		# Order's actual start; a later call finds it and changes no date
		for has_expiry in (1, 0):
			with self.subTest(has_expiry=has_expiry):
				self.setUp()
				self.w.items[POWDER]["has_expiry_date"] = has_expiry
				lot = self.w.lot("LOT-1", wo_start_date=None)
				self.assertEqual(
					lsb.ensure_lot_batch(lot),
					{"action": "skipped", "reason": "no manufacturing date yet", "batch": None},
				)
				self.assertEqual((self.w.batches, self.w.comments, self.w.inserted), ({}, [], []))
				self.assertEqual(lsb.ensure_lot_batch(lot, work_order_start=START)["action"], "made")
				made = self.w.batches[LOT_NUMBER]
				self.assertEqual(
					(made["manufacturing_date"], str(made["expiry_date"])), (START, "2027-03-02")
				)
				later = datetime.date(2026, 5, 1)
				self.assertEqual(lsb.ensure_lot_batch(lot, work_order_start=later)["action"], "exists")
				self.assertEqual(
					(made["manufacturing_date"], str(made["expiry_date"])), (START, "2027-03-02")
				)
				self.assertEqual(len(self.w.inserted), 1)

	def test_the_legacy_production_date_is_a_manufacturing_date(self):
		lot = self.w.lot("LOT-1", wo_start_date=None, production_start_date=datetime.date(2025, 6, 1))
		self.assertEqual(lsb.ensure_lot_batch(lot)["action"], "made")
		self.assertEqual(self.w.batches[LOT_NUMBER]["manufacturing_date"], datetime.date(2025, 6, 1))

	def test_a_lot_with_an_empty_level_is_a_lot_and_gets_its_batch(self):
		# fix round F6 (R3)
		for level in ("", None):
			with self.subTest(level=level):
				self.setUp()
				lot = self.w.lot("LOT-1", custom_batch_level=level)
				self.assertEqual(lsb.ensure_lot_batch(lot)["action"], "made")
				self.assertIn(LOT_NUMBER, self.w.batches)

	def test_the_item_to_manufacture_wins_over_the_current_item(self):
		# fix round F6 (R4)
		lot = self.w.lot("LOT-1", current_item_code="9902")
		self.assertEqual(lsb.ensure_lot_batch(lot)["action"], "made")
		self.assertEqual(self.w.batches[LOT_NUMBER]["item"], POWDER)
		self.setUp()
		lot = self.w.lot("LOT-1", item_to_manufacture=None, current_item_code=POWDER)
		self.assertEqual(lsb.ensure_lot_batch(lot)["action"], "made")
		self.assertEqual(self.w.batches[LOT_NUMBER]["item"], POWDER)

	def test_a_sub_lot_born_pending_under_a_failed_lot_gets_none(self):
		# fix round F3 (decision 336: a Sub-lot is born Pending under a Failed Lot)
		self.w.lot("LOT-1", quality_status="Failed")
		sub = self.w.lot("SUB-1", custom_batch_level="2", title=SUB_TITLE, parent_batch_amb="LOT-1")
		self.assertEqual(
			lsb.ensure_lot_batch(sub), {"action": "skipped", "reason": "rejected", "batch": None}
		)
		self.assertEqual((self.w.batches, self.w.comments), ({}, []))
		self.w.lots["LOT-1"]["quality_status"] = "Passed"
		self.assertEqual(lsb.ensure_lot_batch(sub)["action"], "made")

	def test_the_walk_up_the_chain_reads_every_record_and_ends(self):
		self.w.lot("LOT-1")
		self.w.lot("SUB-1", custom_batch_level="2", title=SUB_TITLE, parent_batch_amb="LOT-1")
		self.w.lot("CON-1", custom_batch_level="3", parent_batch_amb="SUB-1")
		self.assertFalse(lsb.rejected_on_chain("CON-1"))
		self.w.lots["LOT-1"]["quality_status"] = "Rejected"
		self.assertTrue(lsb.rejected_on_chain("CON-1"))
		self.assertTrue(lsb.rejected_on_chain(self.w.lots["SUB-1"]))
		# a chain that comes back to itself, and one that names a record that is gone, end without an answer of
		# rejection
		self.w.lot("LOOP-1", parent_batch_amb="LOOP-2")
		self.w.lot("LOOP-2", parent_batch_amb="LOOP-1")
		reads = self.w.reads
		self.assertFalse(lsb.rejected_on_chain("LOOP-1"))
		self.assertEqual(self.w.reads - reads, 3)  # LOOP-1, LOOP-2, LOOP-1 again: the walk ends there
		self.w.lot("ORPHAN-1", parent_batch_amb="LOT-GONE")
		self.assertFalse(lsb.rejected_on_chain("ORPHAN-1"))

	def test_a_batch_made_by_another_request_at_the_same_moment_is_the_answer(self):
		# fix round F5: the insert meets the same Batch, inserted by another request after our reads
		lot = self.w.lot("LOT-1")
		world = self.w

		def raced(batch, ignore_permissions=False):
			world.batches[LOT_NUMBER] = {"name": LOT_NUMBER, "item": POWDER, "custom_batch_amb": "LOT-1"}
			raise frappe.DuplicateEntryError("Batch", LOT_NUMBER)

		with mock.patch.object(FakeBatch, "insert", raced):
			out = lsb.ensure_lot_batch(lot)
		self.assertEqual(out, {"action": "exists", "reason": None, "batch": LOT_NUMBER})
		self.assertEqual(self.w.comments, [])
		# fix round G1: the read after the duplicate is a LOCKING read (the latest committed row under REPEATABLE
		# READ); the reads before it are plain
		batch_reads = [r for r in self.w.value_reads if r[0] == "Batch"]
		self.assertEqual(batch_reads[-1], ("Batch", {"custom_batch_amb": "LOT-1", "item": POWDER}, True))
		self.assertTrue(all(not locking for _dt, _name, locking in batch_reads[:-1]))

	def test_a_duplicate_that_is_not_this_records_batch_is_handed_on(self):
		lot = self.w.lot("LOT-1")

		def taken(batch, ignore_permissions=False):
			raise frappe.DuplicateEntryError("Batch", LOT_NUMBER)

		with mock.patch.object(FakeBatch, "insert", taken), self.assertRaises(frappe.DuplicateEntryError):
			lsb.ensure_lot_batch(lot)
		self.assertEqual(self.w.comments, [])


class TestTheLotsHook(Site):
	def test_on_update_makes_it(self):
		lot = self.w.lot("LOT-1")
		lsb.lot_on_update(lot)
		self.assertIn(LOT_NUMBER, self.w.batches)

	def test_not_in_a_release_save(self):
		lot = self.w.lot("LOT-1")
		with mock.patch("amb_w_spc.sfc_manufacturing.lot_quality.is_release_save", return_value=True):
			lsb.lot_on_update(lot)
		self.assertEqual(self.w.batches, {})

	def test_not_in_a_migrate_patch_install_or_import(self):
		lot = self.w.lot("LOT-1")
		for flag in ("in_migrate", "in_patch", "in_install", "in_import", "in_fixtures"):
			with self.subTest(flag=flag):
				frappe.local.flags = frappe._dict({flag: True})
				lsb.lot_on_update(lot)
				self.assertEqual(self.w.batches, {})
		frappe.local.flags = frappe._dict()

	def test_hooked_once_on_update_after_the_projection(self):
		from amb_w_spc import hooks

		events = hooks.doc_events["Batch AMB"]["on_update"]
		mine = "amb_w_spc.sfc_manufacturing.lot_stock_batch.lot_on_update"
		self.assertEqual(events.count(mine), 1)
		self.assertGreater(
			events.index(mine),
			events.index("amb_w_spc.sfc_manufacturing.batch_projection.project_batch_amb_outputs"),
		)
		self.assertEqual(
			hooks.doc_events["Stock Entry"]["before_validate"],
			["amb_w_spc.sfc_manufacturing.lot_stock_batch.stock_entry_before_validate"],
		)


# ======================================================================================================================
# A1: the certificates app's final approval finds the link written here (its REAL lookup)
# ======================================================================================================================
class TestTheCertificateApprovalFindsIt(Site):
	def setUp(self):
		super().setUp()
		try:
			from amb_w_tds import certificate_rules
		except ImportError:
			self.skipTest("amb_w_tds is not on the path")
		self.rules = certificate_rules
		meta = mock.MagicMock()
		meta.has_field.return_value = True
		for patcher in (
			mock.patch.object(frappe, "get_meta", return_value=meta),
			mock.patch.object(certificate_rules, "_", side_effect=ident),
		):
			patcher.start()
			self.addCleanup(patcher.stop)

	def test_before_the_batch_the_approval_has_its_refusal_after_it_finds_the_batch(self):
		lot = self.w.lot("LOT-1")
		sub = self.w.lot("SUB-1", custom_batch_level="2", title=SUB_TITLE, parent_batch_amb="LOT-1")
		certificate = frappe._dict(doctype="COA AMB", name="COA-TEST-1", batch_reference="LOT-1")
		batches, reason = self.rules.lot_batches_or_reason(certificate)
		self.assertEqual(batches, [])
		self.assertIn("no stock Batch is linked to lot record LOT-1", reason)
		lsb.ensure_lot_batch(lot)
		lsb.ensure_lot_batch(sub)
		self.assertEqual(self.rules.lot_batches_or_reason(certificate), ([LOT_NUMBER, SUB_TITLE], None))
		on_the_sub_lot = frappe._dict(doctype="COA AMB", name="COA-TEST-2", batch_reference="SUB-1")
		self.assertEqual(self.rules.lot_batches_or_reason(on_the_sub_lot), ([SUB_TITLE], None))

	def test_the_field_it_reads_is_the_one_written(self):
		self.assertEqual(self.rules.BATCH_LOT_FIELD, lsb.LINK_FIELD)


# ======================================================================================================================
# A2: the Laboratory order
# ======================================================================================================================
class TestTheLaboratoryOrder(Site):
	def order(self, name):
		return self.w.work_orders[name]

	def test_told_apart_by_the_item_pair_and_one_consumed_item(self):
		self.assertEqual(lsb.laboratory_pair(self.order(LAB_WO)), (POWDER, ANALYSED))
		self.assertIsNone(lsb.laboratory_pair(self.order(WO)))
		for consumed in ([POWDER, "9801"], ["9801"], []):
			with self.subTest(consumed=consumed):
				self.w.work_order("WO-X", ANALYSED, consumed)
				self.assertIsNone(lsb.laboratory_pair(self.order("WO-X")))
		self.w.work_order("WO-Z", "B" + POWDER, [POWDER])  # another letter is not the analysed item's
		self.assertIsNone(lsb.laboratory_pair(self.order("WO-Z")))
		self.w.work_order("WO-Y", "A", [""])
		self.assertIsNone(lsb.laboratory_pair(self.order("WO-Y")))

	def test_the_first_level_rows_of_its_own_bom_with_exploded_required_items(self):
		# fix round F1 (site run): with "Use Multi-Level BOM" the required items are the powder's raw materials
		self.w.work_order("WO-B", ANALYSED, ["9801", "9803"], bom="BOM-TEST-1")
		self.w.boms["BOM-TEST-1"] = [POWDER]
		self.assertEqual(lsb.laboratory_pair(self.order("WO-B")), (POWDER, ANALYSED))
		with self.assertRaises(frappe.ValidationError):
			lsb.refuse_lot_of_laboratory_order_named("WO-B")
		self.w.boms["BOM-TEST-1"] = [POWDER, POWDER]  # the same item twice is still one item
		self.assertEqual(lsb.laboratory_pair(self.order("WO-B")), (POWDER, ANALYSED))
		self.w.work_order("WO-B", ANALYSED, [], bom="BOM-TEST-1")
		self.assertEqual(lsb.laboratory_pair(self.order("WO-B")), (POWDER, ANALYSED))

	def test_the_bom_wins_over_the_required_items(self):
		# fix round F6 (R11): the BOM says two items, the required items one: not a Laboratory order; and the
		# other way round, a Laboratory order
		self.w.work_order("WO-B", ANALYSED, [POWDER], bom="BOM-TEST-1")
		self.w.boms["BOM-TEST-1"] = [POWDER, "9801"]
		self.assertIsNone(lsb.laboratory_pair(self.order("WO-B")))
		self.w.boms["BOM-TEST-1"] = []  # a BOM with no rows: no item
		self.assertIsNone(lsb.laboratory_pair(self.order("WO-B")))
		self.w.work_order("WO-C", ANALYSED, [POWDER, "9801"], bom="BOM-TEST-2")
		self.w.boms["BOM-TEST-2"] = [POWDER]
		self.assertEqual(lsb.laboratory_pair(self.order("WO-C")), (POWDER, ANALYSED))

	def test_a_new_lot_for_it_is_refused_with_this_sentence(self):
		doc = frappe._dict(custom_batch_level="1", work_order_ref=LAB_WO, flags=frappe._dict())
		with self.assertRaises(frappe.ValidationError) as caught:
			lsb.refuse_lot_of_laboratory_order(doc)
		self.assertEqual(
			str(caught.exception),
			f"Work Order {LAB_WO} is a Laboratory order: it turns {POWDER} into its analysed item {ANALYSED}, which "
			"keeps the lot number of the powder lot it consumes. No new Lot is made for it. When the powder is "
			f"moved to the order, a stock Batch of {ANALYSED} is made for the powder's lot record, and the order's "
			"output takes it.",
		)
		self.assertEqual(frappe.local.message_log[-1].get("title"), "No Lot for a Laboratory order")

	def test_one_work_order_one_lot_stays_for_every_other_order(self):
		doc = frappe._dict(custom_batch_level="1", work_order_ref=WO, flags=frappe._dict(), title=None)
		lsb.refuse_lot_of_laboratory_order(doc)  # nothing
		with mock.patch.object(bam, "_refuse_second_lot_at_insert") as second:
			bam.batch_amb_before_insert(doc)
		second.assert_called_once_with(doc)

	def test_the_insert_hook_refuses_before_the_second_lot_rule(self):
		doc = frappe._dict(custom_batch_level="1", work_order_ref=LAB_WO, flags=frappe._dict(), title=None)
		with mock.patch.object(bam, "_refuse_second_lot_at_insert") as second:
			with self.assertRaises(frappe.ValidationError):
				bam.batch_amb_before_insert(doc)
		second.assert_not_called()

	def test_a_migrated_lot_is_not_judged(self):
		doc = frappe._dict(work_order_ref=LAB_WO, flags=frappe._dict({bam.MIGRATED_LOT_FLAG: True}))
		lsb.refuse_lot_of_laboratory_order(doc)

	def test_the_creator_refuses_it_before_any_lock(self):
		source = ast.get_source_segment(
			(APP / "sfc_manufacturing/doctype/batch_amb/batch_amb.py").read_text(encoding="utf-8"),
			next(
				n
				for n in ast.parse(
					(APP / "sfc_manufacturing/doctype/batch_amb/batch_amb.py").read_text(encoding="utf-8")
				).body
				if isinstance(n, ast.FunctionDef) and n.name == "create_lot_from_work_order"
			),
		)
		at = source.index("lot_stock_batch.refuse_lot_of_laboratory_order_named(")
		self.assertLess(source.index("_refuse_work_order_state(wo)"), at)
		self.assertLess(at, source.index("may_try_again = _may_make_it_once_more()"))


class TestTheAnalysedPowdersBatch(Site):
	def setUp(self):
		super().setUp()
		self.w.lot("LOT-1")
		self.w.lot("SUB-1", custom_batch_level="2", title=SUB_TITLE, parent_batch_amb="LOT-1")
		self.w.batches[SUB_TITLE] = {
			"name": SUB_TITLE,
			"batch_id": SUB_TITLE,
			"item": POWDER,
			"custom_batch_amb": "SUB-1",
			"manufacturing_date": START,
			"expiry_date": datetime.date(2027, 3, 2),
			"disabled": 0,
		}

	def transfer(self, *batches, purpose="Material Transfer for Manufacture", fg=False):
		rows = [
			{"item_code": POWDER, "s_warehouse": "Stores - T", "t_warehouse": "WIP - T", "batch_no": b}
			for b in batches
		]
		if fg:
			rows.append({"item_code": ANALYSED, "t_warehouse": "FG - T"})
		entry = self.entry(purpose, LAB_WO, rows)
		lsb.stock_entry_before_validate(entry)
		return entry

	def test_the_powders_batch_gets_its_analysed_batch_on_the_same_lot_record(self):
		self.transfer(SUB_TITLE)
		made = self.w.batches["A" + SUB_TITLE]
		self.assertEqual((made["item"], made["custom_batch_amb"]), (ANALYSED, "SUB-1"))
		self.assertEqual(
			(made["manufacturing_date"], made["expiry_date"]), (START, datetime.date(2027, 3, 2))
		)
		self.assertEqual(made["custom_golden_number"], LOT_NUMBER)
		(comment,) = self.w.comments
		self.assertEqual(comment["reference_name"], "SUB-1")
		self.assertIn(LAB_WO, comment["content"])
		self.assertIn(USER, comment["content"])

	def test_at_finish_the_output_row_takes_it_once(self):
		entry = self.transfer(SUB_TITLE, purpose="Manufacture", fg=True)
		self.assertEqual(entry["items"][-1]["batch_no"], "A" + SUB_TITLE)
		entry = self.transfer(SUB_TITLE, purpose="Manufacture", fg=True)  # idempotent
		self.assertEqual(entry["items"][-1]["batch_no"], "A" + SUB_TITLE)
		self.assertEqual(len([b for b in self.w.batches if b.startswith("A")]), 1)
		self.assertEqual(len(self.w.comments), 1)

	def test_a_powder_row_that_only_arrives_names_no_powder_lot_consumed(self):
		entry = self.entry(
			"Material Transfer for Manufacture",
			LAB_WO,
			[{"item_code": POWDER, "t_warehouse": "WIP - T", "batch_no": SUB_TITLE}],
		)
		lsb.stock_entry_before_validate(entry)
		self.assertNotIn("A" + SUB_TITLE, self.w.batches)

	def test_a_transfer_does_not_fill_an_output_row(self):
		entry = self.transfer(SUB_TITLE, fg=True)
		self.assertIsNone(entry["items"][-1].get("batch_no"))

	def test_two_powder_lots_leave_the_output_row_to_the_user(self):
		self.w.lot("SUB-2", custom_batch_level="2", title="9999001261-2", parent_batch_amb="LOT-1")
		self.w.batches["9999001261-2"] = dict(
			self.w.batches[SUB_TITLE], name="9999001261-2", batch_id="9999001261-2", custom_batch_amb="SUB-2"
		)
		entry = self.transfer(SUB_TITLE, "9999001261-2", purpose="Manufacture", fg=True)
		self.assertIn("A9999001261-2", self.w.batches)
		self.assertIsNone(entry["items"][-1].get("batch_no"))

	def test_a_batch_in_a_bundle_counts(self):
		self.w.bundles["SABB-TEST-1"] = [SUB_TITLE]
		entry = self.entry(
			"Manufacture",
			LAB_WO,
			[
				{"item_code": POWDER, "s_warehouse": "WIP - T", "serial_and_batch_bundle": "SABB-TEST-1"},
				{"item_code": ANALYSED, "t_warehouse": "FG - T"},
			],
		)
		lsb.stock_entry_before_validate(entry)
		self.assertEqual(entry["items"][-1]["batch_no"], "A" + SUB_TITLE)

	def test_not_made_unlinked_unwritable_or_rejected_said_once_nothing_written(self):
		cases = {
			"unlinked": lambda: self.w.batches[SUB_TITLE].update(custom_batch_amb=None),
			"unwritable": lambda: self.w.writable.discard("SUB-1"),
			"rejected": lambda: self.w.lots["SUB-1"].update(quality_status="Failed"),
		}
		for case, prepare in cases.items():
			with self.subTest(case=case):
				self.setUp()
				prepare()
				entry = self.transfer(SUB_TITLE, purpose="Manufacture", fg=True)
				self.assertNotIn("A" + SUB_TITLE, self.w.batches)
				self.assertEqual(self.w.comments, [])
				self.assertIsNone(entry["items"][-1].get("batch_no"))
				(message,) = self.w.messages
				self.assertIn(SUB_TITLE, message)

	def test_a_rejected_powder_lot_is_judged_before_its_existing_analysed_batch(self):
		# fix round F3: the A-Batch exists; the powder's lot, or the Lot above it, is then Failed: not reused
		for failed in ("SUB-1", "LOT-1"):
			with self.subTest(failed=failed):
				self.setUp()
				self.transfer(SUB_TITLE)
				self.assertIn("A" + SUB_TITLE, self.w.batches)
				self.w.lots[failed]["quality_status"] = "Failed"
				out = lsb.ensure_analysed_batch(SUB_TITLE, ANALYSED, LAB_WO)
				self.assertEqual((out["action"], out["reason"]), ("skipped", "rejected"))
				entry = self.transfer(SUB_TITLE, purpose="Manufacture", fg=True)
				self.assertIsNone(entry["items"][-1].get("batch_no"))
				(message,) = self.w.messages
				self.assertIn(SUB_TITLE, message)

	def test_no_message_for_an_analysed_item_that_is_not_batch_tracked(self):
		# fix round F6 (R16)
		self.w.items[ANALYSED]["has_batch_no"] = 0
		entry = self.transfer(SUB_TITLE, purpose="Manufacture", fg=True)
		self.assertEqual((self.w.messages, self.w.comments), ([], []))
		self.assertNotIn("A" + SUB_TITLE, self.w.batches)
		self.assertIsNone(entry["items"][-1].get("batch_no"))

	def test_an_analysed_batch_made_by_another_request_at_the_same_moment_is_used(self):
		# fix round F5
		world = self.w

		def raced(batch, ignore_permissions=False):
			world.batches["A" + SUB_TITLE] = {
				"name": "A" + SUB_TITLE,
				"item": ANALYSED,
				"custom_batch_amb": "SUB-1",
				"disabled": 0,
			}
			raise frappe.DuplicateEntryError("Batch", "A" + SUB_TITLE)

		with mock.patch.object(FakeBatch, "insert", raced):
			entry = self.transfer(SUB_TITLE, purpose="Manufacture", fg=True)
		self.assertEqual(entry["items"][-1]["batch_no"], "A" + SUB_TITLE)
		self.assertEqual((self.w.messages, self.w.comments), ([], []))

	def test_an_existing_analysed_batch_is_used_without_the_right_to_make_one(self):
		self.transfer(SUB_TITLE)
		self.w.writable.clear()
		entry = self.transfer(SUB_TITLE, purpose="Manufacture", fg=True)
		self.assertEqual(entry["items"][-1]["batch_no"], "A" + SUB_TITLE)
		self.assertEqual(self.w.messages, [])

	def test_the_hold_gate_judges_it_by_the_powder_lot(self):
		try:
			from rnd_warehouse_management.rnd_warehouse_management import qc_hold_gate as gate
		except ImportError:
			self.skipTest("rnd_warehouse_management is not on the path")
		self.transfer(SUB_TITLE)
		for lot in self.w.lots.values():
			lot.setdefault("status_source", "")
		meta = mock.MagicMock()
		meta.has_field.return_value = True
		with (
			mock.patch.object(frappe, "get_meta", return_value=meta),
			mock.patch.object(gate, "_", side_effect=ident),
			mock.patch.object(frappe.db, "exists", side_effect=lambda dt, name=None: dt == "DocType"),
		):
			ok, why, status = gate.batch_verdict("A" + SUB_TITLE, {})
			self.assertEqual((ok, status), (False, "Pending"))
			self.w.lots["SUB-1"]["quality_status"] = "Passed"
			self.assertEqual(gate.batch_verdict("A" + SUB_TITLE, {})[0], True)
			self.w.lots["LOT-1"]["status_source"] = (
				"Hold action"  # a hand hold on the powder's Lot holds it too
			)
			ok, why, status = gate.batch_verdict("A" + SUB_TITLE, {})
			self.assertEqual((ok, status), (False, "Hold action on LOT-1"))


class TestFinishOfAnyOtherOrder(Site):
	def finish(self):
		entry = self.entry(
			"Manufacture",
			WO,
			[{"item_code": "9801", "s_warehouse": "WIP - T"}, {"item_code": POWDER, "t_warehouse": "FG - T"}],
		)
		lsb.stock_entry_before_validate(entry)
		return entry

	def test_the_output_row_takes_the_lots_batch(self):
		self.w.lot("LOT-1")
		self.assertEqual(self.finish()["items"][-1]["batch_no"], LOT_NUMBER)

	def test_a_batch_that_waited_for_its_dates_is_made_at_finish_from_the_work_orders_start(self):
		for has_expiry in (1, 0):  # fix round F2: an item with expiry and one without
			with self.subTest(has_expiry=has_expiry):
				self.setUp()
				self.w.items[POWDER]["has_expiry_date"] = has_expiry
				lot = self.w.lot("LOT-1", wo_start_date=None)
				lsb.lot_on_update(lot)
				self.assertEqual(self.w.batches, {})
				self.assertEqual(self.finish()["items"][-1]["batch_no"], LOT_NUMBER)
				made = self.w.batches[LOT_NUMBER]
				self.assertEqual(
					(made["manufacturing_date"], str(made["expiry_date"])), (START, "2027-03-02")
				)

	def test_the_batch_of_a_failed_record_is_no_candidate(self):
		# fix round F3: the Sub-lot's Batch was made, then the Sub-lot failed: the Lot's Batch is the one left
		self.w.lot("LOT-1")
		sub = self.w.lot("SUB-1", custom_batch_level="2", title=SUB_TITLE, parent_batch_amb="LOT-1")
		lsb.ensure_lot_batch(sub)
		self.w.lots["SUB-1"]["quality_status"] = "Failed"
		self.assertEqual(self.finish()["items"][-1]["batch_no"], LOT_NUMBER)
		# the Lot itself failed after its Batch was made: no candidate at all
		self.setUp()
		lot = self.w.lot("LOT-1")
		lsb.ensure_lot_batch(lot)
		self.w.lots["LOT-1"]["quality_status"] = "Failed"
		self.assertIsNone(self.finish()["items"][-1].get("batch_no"))
		self.assertEqual(set(self.w.batches), {LOT_NUMBER})

	def test_a_disabled_batch_is_no_candidate(self):
		# fix round F6 (R19)
		lot = self.w.lot("LOT-1")
		lsb.ensure_lot_batch(lot)
		self.w.batches[LOT_NUMBER]["disabled"] = 1
		self.assertIsNone(self.finish()["items"][-1].get("batch_no"))

	def test_source_rows_and_rows_with_a_bundle_are_never_filled(self):
		# fix round F6 (R17, R18)
		self.w.lot("LOT-1")
		entry = self.entry(
			"Manufacture",
			WO,
			[
				{"item_code": POWDER, "s_warehouse": "WIP - T", "t_warehouse": "FG - T"},
				{"item_code": POWDER, "t_warehouse": "FG - T", "serial_and_batch_bundle": "SABB-TEST-9"},
				{"item_code": POWDER, "s_warehouse": "WIP - T"},
			],
		)
		lsb.stock_entry_before_validate(entry)
		self.assertIn(LOT_NUMBER, self.w.batches)
		for row in entry["items"]:
			self.assertIsNone(row.get("batch_no"), row)

	def test_with_a_sub_lots_batch_too_the_user_picks(self):
		self.w.lot("LOT-1")
		sub = self.w.lot("SUB-1", custom_batch_level="2", title=SUB_TITLE, parent_batch_amb="LOT-1")
		lsb.ensure_lot_batch(sub)
		self.assertIsNone(self.finish()["items"][-1].get("batch_no"))
		self.assertEqual(set(self.w.batches), {LOT_NUMBER, SUB_TITLE})

	def test_a_row_that_names_a_batch_keeps_it(self):
		self.w.lot("LOT-1")
		entry = self.entry(
			"Manufacture", WO, [{"item_code": POWDER, "t_warehouse": "FG - T", "batch_no": "OTHER"}]
		)
		lsb.stock_entry_before_validate(entry)
		self.assertEqual(entry["items"][0]["batch_no"], "OTHER")

	def test_no_lot_nothing(self):
		self.assertIsNone(self.finish()["items"][-1].get("batch_no"))
		self.assertEqual(self.w.batches, {})

	def test_other_purposes_and_entries_without_an_order_are_not_touched(self):
		self.w.lot("LOT-1")
		for purpose, work_order in (
			("Material Transfer for Manufacture", WO),
			("Material Receipt", WO),
			("Manufacture", None),
		):
			with self.subTest(purpose=purpose, work_order=work_order):
				entry = self.entry(purpose, work_order, [{"item_code": POWDER, "t_warehouse": "FG - T"}])
				lsb.stock_entry_before_validate(entry)
				self.assertIsNone(entry["items"][0].get("batch_no"))
		self.assertEqual(self.w.batches, {})


# ======================================================================================================================
# the user's right, with Frappe's REAL permission code
# ======================================================================================================================
class TestTheRightWithFrappesOwnCode(unittest.TestCase):
	def setUp(self):
		for key, value in (
			("flags", frappe._dict()),
			("message_log", []),
			("session", frappe._dict(user="test-clerk")),
			("lang", "en"),
		):
			before = getattr(frappe.local, key, _UNSET)
			self.addCleanup(Site._restore, key, before)
			setattr(frappe.local, key, value)
		self.write = 0
		meta = frappe._dict(name="Batch AMB", issingle=0, istable=0)

		def get_doc(doctype, name, *args, **kwargs):
			if name == "LOT-1":
				return frappe._dict(doctype=doctype, name=name, owner="test-other", flags=frappe._dict())
			frappe.throw(f"{doctype} {name} not found", frappe.DoesNotExistError(doctype=doctype))

		for patcher in (
			mock.patch.object(frappe, "get_meta", return_value=meta),
			mock.patch.object(frappe, "is_table", return_value=False),
			mock.patch.object(frappe, "get_doc", side_effect=get_doc),
			mock.patch.object(frappe, "get_lazy_doc", side_effect=get_doc),
			mock.patch.object(frappe, "get_system_settings", return_value=0),
			mock.patch.object(
				perms,
				"get_doc_permissions",
				side_effect=lambda doc, user=None, ptype=None, debug=False: {"write": self.write},
			),
			mock.patch.object(
				perms, "get_role_permissions", side_effect=lambda *a, **k: {"write": self.write}
			),
			mock.patch.object(perms, "get_doctype_ptype_map", return_value={}),
			mock.patch("frappe.share.get_shared", return_value=[]),
			mock.patch.object(perms, "_", side_effect=ident),
			mock.patch("frappe.utils.messages._", side_effect=ident),
		):
			patcher.start()
			self.addCleanup(patcher.stop)

	def test_write_on_the_lot_record_is_asked_and_nothing_is_left_said(self):
		self.write = 1
		self.assertTrue(lsb.may_change_lot_record("LOT-1"))
		self.write = 0
		self.assertFalse(lsb.may_change_lot_record("LOT-1"))
		self.assertFalse(lsb.may_change_lot_record("LOT-GONE"))
		self.assertEqual(frappe.local.message_log, [])

	def test_the_instrument_frappe_itself_would_have_said_something(self):
		self.write = 0
		self.assertFalse(frappe.has_permission("Batch AMB", "write", "LOT-1"))
		self.assertTrue(frappe.local.message_log)


# ======================================================================================================================
# the three gaps of A1
# ======================================================================================================================
class TestTheThreeGaps(unittest.TestCase):
	def test_gap_1_sync_batch_systems_is_gone_and_nothing_calls_it(self):
		from amb_w_spc.sfc_manufacturing.integration import batch_amb_integration

		self.assertFalse(hasattr(batch_amb_integration, "sync_batch_systems"))
		for path in APP.rglob("*"):
			if path.suffix in (".py", ".js", ".json") and "tests" not in path.parts and path.is_file():
				text = path.read_text(encoding="utf-8", errors="replace")
				self.assertNotIn("sync_batch_systems(", text, path)

	def test_gap_2_generated_batch_name_is_read_only(self):
		data = json.loads(
			(APP / "sfc_manufacturing/doctype/batch_amb/batch_amb.json").read_text(encoding="utf-8")
		)
		(field,) = [f for f in data["fields"] if f["fieldname"] == "custom_generated_batch_name"]
		self.assertEqual(field["read_only"], 1)

	def test_gap_3_the_debug_button_and_its_method_are_gone(self):
		js = (APP / "sfc_manufacturing/doctype/batch_amb/batch_amb.js").read_text(encoding="utf-8")
		for gone in ("add_debug_button", "Debug Test", "__('Debug')", "fixed_generate_serial_numbers"):
			self.assertNotIn(gone, js)
		tree = ast.parse(
			(APP / "sfc_manufacturing/doctype/batch_amb/batch_amb.py").read_text(encoding="utf-8")
		)
		module_level = [n.name for n in tree.body if isinstance(n, ast.FunctionDef)]
		self.assertNotIn("fixed_generate_serial_numbers", module_level)
		self.assertFalse(hasattr(bam, "fixed_generate_serial_numbers"))
		self.assertTrue(hasattr(bam.BatchAMB, "fixed_generate_serial_numbers"))  # the class method stays


class TestGap2TheCopyIsRefusedUnlessTheMintWroteIt(unittest.TestCase):
	"""Fix round F4: the WHOLE value must be the one the mint gives the record. The mint is the real
	`BatchAMB.set_batch_naming`, run on a lot record in memory (`stored_number_kept_426.Lot`) over a fake frappe; its
	year is "26"."""

	def plant(self, f, plants):
		def get_doc(doctype, name=None, *args, **kwargs):
			if doctype == "Production Plant AMB":
				return frappe._dict(plants[name])
			return self.lot

		f.get_doc.side_effect = get_doc

	def minted(self, plants=None, switch=False, **fields):
		"""A Lot minted by the real mint, then its number emptied (the state Assign is for)."""
		from amb_w_spc.tests import test_stored_number_kept_426 as stored

		values = dict(item_to_manufacture="9999-TEST", work_order_ref="MFG-WO-00101")
		values.update(fields)
		self.lot = stored.Lot(new=True, name="LOTE-TEST-1", **values)
		self.lot.__dict__["save"] = mock.Mock()
		with stored.site(switch=switch, highest=6) as f:
			self.plant(f, plants or {})
			self.lot.set_batch_naming()
		golden = self.lot.custom_golden_number
		self.lot.custom_golden_number = ""
		return golden

	def press(self, value=None, switch=False, plants=None):
		from amb_w_spc.tests import test_stored_number_kept_426 as stored

		if value is not None:
			self.lot.custom_generated_batch_name = value
		with stored.site(switch=switch) as f, mock.patch.object(bam, "_enforce_l1_golden_fence") as fence:
			self.plant(f, plants or {})
			f._.side_effect = ident
			out = bam.assign_golden_number_to_batch("LOTE-TEST-1")
		return out, fence

	def assertRefused(self, out, fence):
		self.assertEqual((out["outcome"], out["indicator"]), ("refused_not_minted", "orange"))
		self.assertIn("was not written by the lot number's mint", out["message"])
		self.lot.save.assert_not_called()
		fence.assert_not_called()
		self.assertEqual(self.lot.custom_golden_number, "")

	def test_the_mints_value_is_copied_for_every_plant_rule(self):
		plants = {
			"PLANT-ID": {"production_plant_id": 4},
			"PLANT-NAME": {"production_plant_name": "Dry plant"},
		}
		for fields, digit in (
			({}, "1"),
			({"production_plant": "PLANT-ID"}, "4"),
			({"production_plant": "PLANT-NAME"}, "2"),
			({"production_plant_name": "3 (Juice)"}, "3"),
		):
			with self.subTest(fields=fields):
				golden = self.minted(plants=plants, **fields)
				self.assertEqual(golden, "999900126" + digit)
				self.assertEqual(self.lot.custom_generated_batch_name, golden)
				out, fence = self.press(plants=plants)
				self.assertEqual((out["outcome"], out["indicator"]), ("assigned", "green"))
				self.assertEqual(self.lot.custom_golden_number, golden)
				self.lot.save.assert_called_once()
				fence.assert_called_once()

	def test_the_right_fff_with_another_item_year_or_plant_is_refused(self):
		self.assertEqual(self.minted(), LOT_NUMBER)
		for value in (
			"9998001261",  # another item
			"9999001251",  # another year
			"9999001262",  # another plant
			"9999022261",  # another Work Order's FFF
		):
			with self.subTest(value=value):
				self.minted()  # each value on a record of its own
				self.assertRefused(*self.press(value))

	def test_no_work_order_of_the_mint_or_no_item_is_refused(self):
		for fields in (
			{"custom_minted_from_work_order": None},
			{"custom_minted_from_work_order": ""},
			{"item_to_manufacture": None},
		):
			with self.subTest(fields=fields):
				self.minted()
				self.lot.__dict__.update(fields)
				self.assertRefused(*self.press(LOT_NUMBER))
		# a record with no item has no number by the mint, not even one of "0000"
		self.minted()
		self.lot.item_to_manufacture = None
		self.assertRefused(*self.press("0000001261"))

	def test_with_the_projection_on_the_consecutive_the_mint_stored_in_the_same_save(self):
		golden = self.minted(switch=True)
		self.assertEqual(golden, "9999007261")  # the counter's next number, not the Work Order's FFF
		self.assertEqual(self.lot.custom_consecutive, "007")
		out, _fence = self.press(switch=True)
		self.assertEqual(out["outcome"], "assigned")
		# the same value with the switch off now: the mint would give the Work Order's FFF
		self.minted(switch=True)
		self.assertRefused(*self.press(switch=False))
		# a consecutive that is not the value's, and a stored consecutive with another item
		self.minted(switch=True)
		self.lot.custom_consecutive = "008"
		self.assertRefused(*self.press(switch=True))
		self.minted(switch=True)
		self.assertRefused(*self.press("9998007261", switch=True))


# ======================================================================================================================
# the words
# ======================================================================================================================
SENTENCES = (
	"Stock Batch {0} of item {1} was made for this lot record and linked to it, by the system on behalf of user {2}, who may change this record.",
	"Work Order {0} is a Laboratory order: it turns {1} into its analysed item {2}, which keeps the lot number of the powder lot it consumes. No new Lot is made for it. When the powder is moved to the order, a stock Batch of {2} is made for the powder's lot record, and the order's output takes it.",
	"No Lot for a Laboratory order",
	"Stock Batch {0} of the analysed item {1} was made for this lot record and linked to it, from its Batch {2} consumed by Laboratory order {3}, by the system on behalf of user {4}, who may change this record.",
	"The stock Batch of {0} was not made for powder Batch {1}: it is not linked to a lot record your user may change, its lot is rejected, its id is taken, or it has no expiry date yet.",
	"Analysed powder",
	"CANNOT ASSIGN — the value {0} in Generated Batch Name was not written by the lot number's mint for this record: it is not the number the mint gives this record from its item, the Work Order it was minted from, the year and the plant. Nothing written. The lot number is made from the record's Work Order when the record is saved.",
)


class TestTheWords(unittest.TestCase):
	def test_every_new_sentence_is_in_the_code_and_has_its_spanish_row_with_the_same_placeholders(self):
		code = (APP / "sfc_manufacturing/lot_stock_batch.py").read_text(encoding="utf-8") + (
			APP / "sfc_manufacturing/doctype/batch_amb/batch_amb.py"
		).read_text(encoding="utf-8")
		with open(APP / "translations/es.csv", encoding="utf-8") as handle:
			rows = {r[0]: r[1] for r in csv.reader(handle) if r}
		for sentence in SENTENCES:
			with self.subTest(sentence=sentence[:40]):
				self.assertIn(json.dumps(sentence, ensure_ascii=False)[1:-1].replace('\\"', '"'), code)
				self.assertIn(sentence, rows)
				for n in range(5):
					self.assertEqual(sentence.count(f"{{{n}}}"), rows[sentence].count(f"{{{n}}}"))


if __name__ == "__main__":
	unittest.main()
