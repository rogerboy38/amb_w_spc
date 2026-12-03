# TASKS-448 site run, defect 2 (decision 583, item C.4), lot app, DB-free: a Sub-lot or a Container made by the
# server's OWN paths while its Lot is being re-pointed takes the Lot's Work Order read UNDER LOCK.
#
#   * The site run (iso off): the hierarchy button's Sub-lot (`create_child_batch`) filled the Lot's OLD Work Order
#     from a plain read, then the insert (`batch_amb_before_insert` -> `carry_lots_work_order(..., lock_the_lot=True)`)
#     waited for the re-point, read the NEW one under lock and refused the child "Not its Lot's Work Order", with a
#     second "Message" box and an Error Log row "Error creating child batch". The REST insert, which names nothing,
#     was made on the new Work Order.
#   * Now the button and "Duplicate Batch" of a Sub-lot or a Container (`duplicate_child`) mark the child with the
#     Work Order they filled (`LOT_WORK_ORDER_FILLED_FLAG`, server-only); at the insert, where the field still holds
#     it, the Lot's Work Order read under lock takes its place before it is judged.
#   * A REST, form or import child that NAMES a Work Order other than its Lot's (read under lock) is refused as
#     before: no request can set the mark (`flags` is one of Frappe's RESERVED_KEYWORDS).
#
# The race stand-in: the Lot's row read WITHOUT a lock gives the old Work Order (the request's snapshot), read
# WITH a lock the new one (committed by the re-point the insert waited for).
#
# Run: python -m unittest amb_w_spc.tests.test_child_takes_the_locked_work_order_448   (no site needed)

import unittest
from unittest import mock

import frappe as real_frappe
from frappe.model.base_document import RESERVED_KEYWORDS

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_child_copy_is_a_sibling_427 import SavingWorld, tree
from amb_w_spc.tests.test_child_rules_at_insert_426 import Record
from amb_w_spc.tests.test_lot_quality import Refused

OLD = "WO-TEST-001"  # the Lot's Work Order in every row of `tree()`
NEW = "WO-TEST-002"  # the one a re-point of the Lot committed while the insert waited


class InsertRecord(Record):
	"""The insert double, which also answers Frappe's `is_new()` as an insert does (True until the end of the
	insert): the `before_validate` rule of a SAVE (`batch_amb_lot_work_order`, a plain read) is then not run at the
	insert, as on a site. (The double of the earlier tests cannot say, so that rule ran at its inserts too, harmless
	while a plain read and a locked read gave the same row.)"""

	def is_new(self):
		return True


class RaceWorld(SavingWorld):
	"""The insert world of the copy tests, with a re-point of LOT-1 to `NEW` that only a LOCKING read sees
	(`repointed` False: no re-point, both reads give the old Work Order)."""

	def __init__(self, *lots, repointed=True, **more):
		super().__init__(*lots, **more)
		self.repointed = repointed
		self.locked = []

	def new(self, **fields):
		doc = InsertRecord(self, **fields)
		self.made.append(doc)
		doc._between["before_validate"] = bam.batch_amb_before_save
		return doc

	def get_value(self, doctype, name, fields, as_dict=False, for_update=False):
		if doctype == "Batch AMB" and for_update and name == "LOT-1" and self.repointed:
			self.locked.append(name)
			row = dict(self.lots[name], work_order_ref=NEW)
			return real_frappe._dict({f: row.get(f) for f in fields}) if as_dict else row.get(fields)
		return super().get_value(doctype, name, fields, as_dict=as_dict, for_update=for_update)


class TestTheServersOwnChildFollowsTheRePoint(unittest.TestCase):
	def test_the_buttons_sub_lot_and_container(self):
		for parent, level in (("LOT-1", "2"), ("SUB-1", "3")):
			with self.subTest(level=level), RaceWorld(*tree()) as world:
				out = bam.create_child_batch(parent, level)
				self.assertTrue(out["success"], out)
				self.assertEqual(world.lots[out["name"]]["work_order_ref"], NEW)
				self.assertEqual(world.locked, ["LOT-1"])
				world.f.throw.assert_not_called()
				world.f.log_error.assert_not_called()
				self.assertEqual(world.made[-1].flags, {})  # the mark is used up

	def test_duplicate_batch_of_a_sub_lot(self):
		for name in ("SUB-1", "SUB-2"):
			with self.subTest(source=name), RaceWorld(*tree()) as world:
				made = bam.duplicate_batch(name)
				self.assertEqual(world.lots[made]["work_order_ref"], NEW)
				world.f.throw.assert_not_called()
				self.assertEqual(world.made[-1].flags, {})

	def test_without_a_re_point_nothing_changes(self):
		with RaceWorld(*tree(), repointed=False) as world:
			out = bam.create_child_batch("LOT-1", "2")
			self.assertEqual(world.lots[out["name"]]["work_order_ref"], OLD)
			self.assertEqual(world.lots[bam.duplicate_batch("SUB-1")]["work_order_ref"], OLD)


class TestARequestsChildIsJudgedAsBefore(unittest.TestCase):
	def test_a_child_that_names_the_old_work_order_is_refused(self):
		with RaceWorld(*tree()) as world:
			with self.assertRaises(Refused):
				world.new(custom_batch_level="2", parent_batch_amb="LOT-1", work_order_ref=OLD).insert()
			self.assertEqual(world.f.throw.call_args.kwargs, {"title": "Not its Lot's Work Order"})
			said = world.f.throw.call_args.args[0]
			self.assertTrue(
				said.startswith(f"This new record cannot be on Work Order {OLD}: its Lot, LOT-1,"), said
			)

	def test_a_child_that_names_nothing_takes_the_new_one(self):
		with RaceWorld(*tree()) as world:
			doc = world.new(custom_batch_level="2", parent_batch_amb="LOT-1").insert()
			self.assertEqual(world.lots[doc.name]["work_order_ref"], NEW)

	def test_no_request_can_set_the_mark(self):
		# `BaseDocument.__init__` and `update` skip these keys: `frappe.get_doc(dict)`, `/api/resource`, the desk's
		# save, `frappe.client.insert`, the Data Import
		self.assertIn("flags", RESERVED_KEYWORDS)


class TestTheRuleItself(unittest.TestCase):
	"""`carry_lots_work_order(..., lock_the_lot=True)` on a marked record."""

	def judge(self, **fields):
		with RaceWorld(*tree()) as world:
			doc = world.new(custom_batch_level="2", parent_batch_amb="LOT-1", **fields)
			doc.flags[bam.LOT_WORK_ORDER_FILLED_FLAG] = OLD
			try:
				bam.carry_lots_work_order(doc, lock_the_lot=True)
			except Refused:
				return doc, world.f.throw.call_args.kwargs
			return doc, None

	def test_the_value_the_server_filled_is_replaced_by_the_locked_read(self):
		doc, refused = self.judge(work_order_ref=OLD)
		self.assertIsNone(refused)
		self.assertEqual(doc.work_order_ref, NEW)
		self.assertNotIn(bam.LOT_WORK_ORDER_FILLED_FLAG, doc.flags)

	def test_a_value_changed_after_the_server_filled_it_is_judged(self):
		doc, refused = self.judge(work_order_ref="WO-TEST-003")
		self.assertEqual(refused, {"title": "Not its Lot's Work Order"})

	def test_the_older_field_is_judged_as_before(self):
		doc, refused = self.judge(work_order_ref=OLD, work_order=OLD)
		self.assertEqual(refused, {"title": "Not its Lot's Work Order"})

	def test_without_the_lock_the_mark_is_not_used(self):
		# a save's rule (no lock): judged on the Work Order the record names, whatever mark it carries
		with RaceWorld(*tree()) as world:
			doc = world.new(custom_batch_level="2", parent_batch_amb="LOT-1", work_order_ref="WO-TEST-003")
			doc.flags[bam.LOT_WORK_ORDER_FILLED_FLAG] = "WO-TEST-003"
			with self.assertRaises(Refused):
				bam.carry_lots_work_order(doc)
			self.assertEqual(doc.work_order_ref, "WO-TEST-003")
			self.assertEqual(world.locked, [])

	def test_the_copy_of_a_sub_lot_leaves_no_mark(self):
		# taken off after the insert also where the insert never reached the rule (refused before it)
		with RaceWorld(*tree()) as world:
			with mock.patch.object(bam, "carry_lots_work_order", side_effect=Refused):
				with self.assertRaises(Refused):
					bam.duplicate_batch("SUB-1")
			self.assertNotIn(bam.LOT_WORK_ORDER_FILLED_FLAG, world.made[-1].flags)


if __name__ == "__main__":
	unittest.main()
