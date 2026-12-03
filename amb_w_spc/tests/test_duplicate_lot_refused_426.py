# TASKS-426 item D (decision 452), DB-free: a second level 1 lot record with a golden number another level 1
# record holds is refused by the server, under a locking read.
#
#   * refused at the insert (the form's Duplicate of a Lot, an import or an API insert with a copied number) and
#     when a stored record's number or level changes; in `BatchAMB.set_batch_naming` and in its fallback mirror
#   * a record that already is the holder is not asked again: its saves read and lock nothing
#   * the read that looks for the holder is a locking read (`FOR UPDATE`): it answers from what is committed now
#     and holds what it read until the request ends, so two requests at the same moment cannot both pass
#   * the same in `create_lot_from_work_order`: one Work Order, one Lot
#   * no unique key is added (Sub-lots carry their Lot's number); a Migrated record is fenced too since TASKS-427
#
# What a database does with two sessions is not played here: that is the two-session run on the scratch site.
# Here: what is read, with which lock, in which order, and what a hit does.
#
# Run: python -m unittest amb_w_spc.tests.test_duplicate_lot_refused_426   (no site needed)

import contextlib
import json
import pathlib
import unittest
from unittest import mock

from amb_w_spc.sfc_manufacturing import golden_number as gn
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_hierarchy_button_425 import Site, frappes_key, work_order
from amb_w_spc.tests.test_lot_quality import Refused, fake_frappe
from amb_w_spc.tests.test_stored_number_kept_426 import SWITCH, Lot, Plain, one_save

LOT_JSON = pathlib.Path(bam.__file__).with_suffix(".json")
HELD = "9907140261"
HOLDER = "LOTE-HOLDER"


class Deadlock(Exception):
	"""Stands in for `frappe.QueryDeadlockError` (not a ValidationError in Frappe 16.17.5)."""


@contextlib.contextmanager
def site(held=(HELD,), switch=False, highest=0):
	"""`batch_amb` over a fake frappe whose lot table holds one other level 1 record, HOLDER, for each number of
	`held`. -> the fake; `f.fence` lists the fence's reads as (query, values)."""
	f = fake_frappe()
	f.QueryDeadlockError = Deadlock
	f.fence = []

	def sql(query, values=None, **kw):
		if "MAX(" in query:
			return [[highest]]
		if "custom_golden_number = %s" in query:
			f.fence.append((query, values))
			return [[HOLDER]] if values[0] in held and values[1] != HOLDER else []
		return []

	f.db.sql.side_effect = sql
	f.db.exists.return_value = None
	f.db.get_value.return_value = None
	with contextlib.ExitStack() as stack:
		for module in (bam, gn):
			stack.enter_context(mock.patch.object(module, "frappe", f))
			stack.enter_context(mock.patch.object(module, "_", lambda s: s))
		stack.enter_context(mock.patch(SWITCH, return_value=switch))
		stack.enter_context(mock.patch.object(gn, "mint_year_yy", lambda: "26"))
		yield f


def new_lot(**fields):
	return Lot(new=True, **dict({"name": "LOTE-NEW", "custom_golden_number": HELD}, **fields))


class TestTheReadIsALockingRead(unittest.TestCase):
	def test_the_fence_reads_for_update(self):
		with site(held=()) as f:
			bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW")
		((query, values),) = f.fence
		self.assertTrue(query.rstrip().endswith("FOR UPDATE"), query)
		self.assertEqual(values, (HELD, "LOTE-NEW"))
		# what it reads is unchanged: level 1 as the code reads it, the record itself left out
		self.assertIn("custom_batch_level IS NULL OR custom_batch_level IN ('', '1')", query)
		self.assertIn("name != IFNULL(%s, '')", query)
		self.assertNotIn("docstatus", query)  # a cancelled lot record still holds its number

	def test_no_unique_key_is_added(self):
		# a Search Index since TASKS-427 item A.2 (decision 459), never a unique key: test_fence_and_index_427
		(number,) = [
			f
			for f in json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"]
			if f["fieldname"] == "custom_golden_number"
		]
		self.assertEqual((number["unique"], number["search_index"]), (0, 1))


class TestRefusedAtTheInsert(unittest.TestCase):
	def test_a_new_level_1_record_with_a_held_number_is_refused_and_nothing_is_filled(self):
		doc = new_lot(item_to_manufacture="9907")
		with site() as f, self.assertRaises(Refused):
			doc.set_batch_naming()
		message = f.throw.call_args.args[0]
		# its own sentence since the review of TASKS-426 (finding 8): test_review_426_refusals
		self.assertEqual(
			message,
			f"A Lot cannot be duplicated: lot number {HELD} already identifies lot record {HOLDER}, and one "
			f"number is one Lot. Nothing has been written. For a Sub-lot or a Container of that Lot, open {HOLDER} "
			"and use Create > Lot / Sub-lot / Container. A new Lot is made with the same button, from its Work "
			"Order.",
		)
		for fieldname in ("custom_generated_batch_name", "custom_product_family", "custom_consecutive"):
			self.assertIsNone(getattr(doc, fieldname), fieldname)

	def test_the_forms_duplicate_of_a_lot_is_refused_with_or_without_an_item(self):
		# the Duplicate carries the source's number; the number field is read-only in the form
		for fields in ({"item_to_manufacture": "9907", "work_order_ref": "MFG-WO-14026"}, {}):
			with self.subTest(fields=fields), site(), self.assertRaises(Refused):
				one_save(new_lot(**fields))

	def test_the_mirror_refuses_the_same(self):
		doc = Plain(name="LOTE-NEW", item_to_manufacture="9907", custom_golden_number=HELD)
		doc.__dict__["_before"] = None  # not stored yet
		with site() as f, self.assertRaises(Refused):
			bam._run_golden_number_logic(doc)
		self.assertIn(f"golden number {HELD} already identifies lot {HOLDER}", f.throw.call_args.args[0])
		self.assertIsNone(doc.custom_generated_batch_name)

	def test_a_new_record_with_a_number_nobody_holds_passes_and_was_asked(self):
		doc = new_lot(custom_golden_number="9907150261")
		with site() as f:
			one_save(doc)
		self.assertEqual(doc.custom_golden_number, "9907150261")
		self.assertTrue(f.fence)
		self.assertTrue(all(values == ("9907150261", "LOTE-NEW") for _query, values in f.fence))

	def test_a_newly_minted_number_is_fenced_as_before(self):
		doc = Lot(new=True, name="LOTE-NEW", item_to_manufacture="9907", work_order_ref="MFG-WO-14026")
		with site() as f, self.assertRaises(Refused):
			doc.set_batch_naming()  # switch off: the Work Order gives 9907 140 26 1, which HOLDER holds
		self.assertIsNone(doc.custom_golden_number)
		self.assertIn("CANNOT CREATE", f.throw.call_args.args[0])


class TestRefusedWhenNumberOrLevelChanges(unittest.TestCase):
	def test_a_stored_record_whose_number_changes_to_a_held_one(self):
		doc = Lot(custom_golden_number="9907150261")
		doc.custom_golden_number = HELD
		with site() as f, self.assertRaises(Refused):
			doc.set_batch_naming()
		self.assertTrue(f.throw.call_args.args[0].startswith(f"CANNOT SAVE — golden number {HELD}"))

	def test_a_stored_record_whose_number_changes_to_a_free_one_passes(self):
		doc = Lot(custom_golden_number="9907150261")
		doc.custom_golden_number = "9907151261"
		with site() as f:
			doc.set_batch_naming()
		self.assertEqual([values for _query, values in f.fence], [("9907151261", "LOTE-TEST-1")])

	def test_a_stored_sub_lot_that_becomes_level_1(self):
		# a Sub-lot carries its Lot's number by design; as a level 1 record it would be a second holder
		for doc in (
			Lot(custom_batch_level="2", custom_golden_number=HELD),
			Plain(custom_batch_level="2", custom_golden_number=HELD),
		):
			doc.custom_batch_level = "1"
			with self.subTest(kind=type(doc).__name__), site(), self.assertRaises(Refused):
				bam._set_batch_naming_on_doc(doc)

	def test_a_record_whose_stored_row_is_not_known_is_asked(self):
		doc = Plain(custom_golden_number=HELD)
		doc.__dict__["_before"] = None
		self.assertTrue(bam._l1_identity_changed(doc))
		self.assertTrue(bam._l1_identity_changed(mock.Mock(spec=[], custom_golden_number=HELD)))


class TestTheHolderIsNotAskedAgain(unittest.TestCase):
	def test_an_ordinary_or_release_save_of_a_stored_record_reads_and_locks_nothing(self):
		for doc in (Lot(custom_golden_number=HELD), Plain(custom_golden_number=HELD)):
			with self.subTest(kind=type(doc).__name__), site() as f:
				# its own number is "held" in this table by HOLDER too: an existing pair is not refused at a
				# save that changes neither number nor level
				if isinstance(doc, Lot):
					one_save(doc)
				else:
					bam._run_golden_number_logic(doc)
				self.assertEqual(f.fence, [])
				f.db.sql.assert_not_called()

	def test_an_empty_stored_level_is_level_1(self):
		doc = Lot(custom_batch_level=None, custom_golden_number=HELD)
		self.assertFalse(bam._l1_identity_changed(doc))
		doc.custom_batch_level = "1"
		self.assertFalse(bam._l1_identity_changed(doc))

	def test_sub_lots_and_containers_are_never_fenced(self):
		for level in ("2", "3"):
			doc = Lot(new=True, custom_batch_level=level, custom_golden_number=HELD, parent_batch_amb=HOLDER)
			with self.subTest(level=level), site() as f:
				doc.set_batch_naming()
				bam._run_golden_number_logic(doc)
				self.assertEqual(f.fence, [])


class TestAMigratedRecordIsFencedToo(unittest.TestCase):
	def test_the_migrated_branch_asks_the_fence(self):
		# TASKS-427 item A.1 (decision 458): until then this branch read nothing. More in test_fence_and_index_427
		doc = new_lot(custom_batch_origin="Migrated")
		with site() as f, self.assertRaises(Refused):
			doc.set_batch_naming()
		self.assertEqual([values for _query, values in f.fence], [(HELD, "LOTE-NEW")])

	def test_a_migrated_record_still_counts_as_a_holder(self):
		query = None
		with site(held=()) as f:
			bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW")
			((query, _values),) = f.fence
		self.assertNotIn("custom_batch_origin", query)


class TestNothingIsSwallowedInTheHook(unittest.TestCase):
	def test_a_refusal_is_handed_on_once_with_no_error_log(self):
		doc = new_lot(item_to_manufacture="9907")
		with site() as f, self.assertRaises(Refused):
			bam.batch_amb_validate(doc)
		self.assertEqual(len(f.fence), 1)  # before: logged, then the fallback read and refused again
		f.log_error.assert_not_called()

	def test_a_deadlock_is_handed_on_and_the_fallback_does_not_carry_on(self):
		# Since TASKS-427 item A.8 the fence turns a deadlock of ITS locking read into a refusal; since TASKS-448
		# item C.1 with no plain look, only "press again" (test_fence_and_index_427). The hook hands that refusal
		# on; the fallback does not run a second statement.
		doc = new_lot(item_to_manufacture="9907")
		with site() as f:
			f.QueryDeadlockError = Deadlock
			f.db.sql.side_effect = Deadlock("1213")
			with self.assertRaises(Refused):
				bam.batch_amb_before_save(doc)
			self.assertEqual(f.db.sql.call_count, 1)
			self.assertEqual(
				f.throw.call_args.args[0],
				"Another lot record was being created at the same moment; press again.",
			)
		f.log_error.assert_not_called()

	def test_any_other_error_still_falls_back(self):
		doc = new_lot(custom_golden_number="9907150261")
		with site() as f, mock.patch.object(Lot, "set_batch_naming", side_effect=RuntimeError("other")):
			bam.batch_amb_validate(doc)
		f.log_error.assert_called_once()
		self.assertEqual(doc.custom_generated_batch_name, "9907150261")  # the mirror ran


class TestOneWorkOrderOneLot(unittest.TestCase):
	def test_the_look_for_the_lot_is_a_locking_read_after_the_work_orders_row_is_locked(self):
		with Site(work_orders=work_order()) as s:
			bam.create_hierarchy_record("1", work_order="WO-TEST-001")
		# TASKS-437 item D.1: the new document is built and its naming series' row locked before the look; since
		# TASKS-446 item B.2 (decision 569) before the Work Order's row too
		self.assertEqual(
			s.events,
			[
				("new", "Batch AMB"),
				("lock", "Series", frappes_key()),
				("lock", "Work Order", "WO-TEST-001"),
				("lot of", "WO-TEST-001"),
			],
		)
		# TASKS-433 item C.1: the locking read is on `work_order_ref` alone (its index can serve it); the older
		# field is read by a second statement (test_work_order_index_433), a locking read too since TASKS-437
		# item D.1 (test_older_field_under_lock_437)
		# (TASKS-438 item E.4: the naming series' row is inserted if missing, then locked: two statements first)
		_insert, _series, (query, values), (older, older_values) = (c.args for c in s.f.db.sql.call_args_list)
		self.assertEqual((values, older_values), (("WO-TEST-001",), ("WO-TEST-001", "WO-TEST-001")))
		self.assertTrue(query.rstrip().endswith("FOR UPDATE"), query)
		self.assertIn("WHERE work_order_ref = %s", query)
		self.assertTrue(older.rstrip().endswith("FOR UPDATE"), older)
		self.assertIn("WHERE work_order = %s", older)
		for statement in (query, older):
			self.assertIn("custom_batch_level IS NULL OR custom_batch_level IN ('', '1')", statement)

	def test_the_second_creator_is_refused_by_what_the_first_committed_while_it_waited(self):
		def first_commits(s):
			s.existing_lot = "LOTE-FIRST"  # visible to a read of committed data, not to an older snapshot

		with Site(work_orders=work_order()) as s, self.assertRaises(Refused):
			s.on_lock = first_commits
			bam.create_hierarchy_record("1", work_order="WO-TEST-001")
		self.assertIn("already has a Lot: LOTE-FIRST", s.f.throw.call_args.args[0])
		self.assertIsNone(s.child.inserted)  # built before the look (TASKS-437 item D.1), never inserted

	def test_a_caller_that_only_asks_reads_without_a_lock(self):
		with Site(work_orders=work_order(), existing_lot="LOTE-00001") as s:
			self.assertEqual(bam.lot_of_work_order("WO-TEST-001"), "LOTE-00001")
		self.assertNotIn("FOR UPDATE", s.f.db.sql.call_args.args[0])


if __name__ == "__main__":
	unittest.main()
