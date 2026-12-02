# TASKS-427, lot app, DB-free: the level 1 fence after the fourth round.
#
#   A.1 (decision 458)  a record marked "Migrated" is fenced like every other level 1 record
#
# What a database does with two sessions is not played here (that is the two-session run on the scratch site,
# with `innodb_snapshot_isolation` 0 and 1). Here: what is read, with which lock, and what a hit or a database
# refusal does.
#
# Run: python -m unittest amb_w_spc.tests.test_fence_and_index_427   (no site needed)

import unittest

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_duplicate_lot_refused_426 import HELD, HOLDER, new_lot, site
from amb_w_spc.tests.test_lot_quality import Refused
from amb_w_spc.tests.test_stored_number_kept_426 import Lot, Plain, one_save

FREE = "9907150261"
DUPLICATE = f"A Lot cannot be duplicated: lot number {HELD} already identifies lot record {HOLDER}"


def migrated(**fields):
	"""A NEW level 1 record marked "Migrated" that arrives with the number HOLDER holds."""
	return new_lot(**dict({"custom_batch_origin": "Migrated"}, **fields))


class TestAMigratedRecordIsFenced(unittest.TestCase):
	def test_a_new_migrated_record_with_a_held_number_is_refused_and_nothing_is_filled(self):
		doc = migrated(item_to_manufacture="9907")
		with site() as f, self.assertRaises(Refused):
			doc.set_batch_naming()
		self.assertTrue(f.throw.call_args.args[0].startswith(DUPLICATE), f.throw.call_args.args[0])
		self.assertEqual([values for _query, values in f.fence], [(HELD, "LOTE-NEW")])
		for fieldname in ("custom_generated_batch_name", "custom_product_family", "custom_consecutive"):
			self.assertIsNone(getattr(doc, fieldname), fieldname)

	def test_refused_by_every_step_of_a_save_with_or_without_an_item(self):
		for fields in ({"item_to_manufacture": "9907", "work_order_ref": "MFG-WO-14026"}, {}):
			with self.subTest(fields=fields), site(), self.assertRaises(Refused):
				one_save(migrated(**fields))

	def test_no_flag_exempts_it(self):
		# a loader that meets a holder stops with the fence's sentence, whatever it says about itself
		for flag in ("in_import", "in_patch", "in_migrate", "in_install"):
			with self.subTest(flag=flag), site() as f:
				setattr(f.flags, flag, True)
				with self.assertRaises(Refused):
					migrated().set_batch_naming()

	def test_the_mirror_refuses_the_same(self):
		doc = Plain(name="LOTE-NEW", custom_batch_origin="Migrated", custom_golden_number=HELD)
		doc.__dict__["_before"] = None  # not stored yet
		with site() as f, self.assertRaises(Refused):
			bam._run_golden_number_logic(doc)
		self.assertIn(f"golden number {HELD} already identifies lot {HOLDER}", f.throw.call_args.args[0])
		self.assertIsNone(doc.custom_generated_batch_name)

	def test_a_stored_migrated_record_whose_number_changes_to_a_held_one(self):
		doc = Lot(custom_batch_origin="Migrated", custom_golden_number=FREE)
		doc.custom_golden_number = HELD
		with site() as f, self.assertRaises(Refused):
			doc.set_batch_naming()
		self.assertIn(
			f"CANNOT SAVE — golden number {HELD} already identifies lot {HOLDER}", f.throw.call_args.args[0]
		)

	def test_a_child_marked_migrated_that_becomes_level_1(self):
		doc = Lot(custom_batch_origin="Migrated", custom_golden_number=HELD, custom_batch_level="2")
		doc.custom_batch_level = "1"
		with site(), self.assertRaises(Refused):
			doc.set_batch_naming()

	def test_a_new_migrated_record_with_a_number_nobody_holds_passes_and_was_asked(self):
		doc = migrated(custom_golden_number=FREE)
		with site() as f:
			one_save(doc)
		self.assertEqual((doc.custom_golden_number, doc.custom_generated_batch_name), (FREE, FREE))
		self.assertTrue(f.fence)
		self.assertTrue(all(values == (FREE, "LOTE-NEW") for _query, values in f.fence))

	def test_the_holder_itself_is_not_asked_again(self):
		# a stored Migrated record saved with its own number: no read, no lock (a release save among them)
		doc = Lot(custom_batch_origin="Migrated", custom_golden_number=HELD)
		with site() as f:
			one_save(doc)
		self.assertEqual(f.fence, [])
		self.assertEqual(doc.custom_golden_number, HELD)

	def test_its_number_is_still_judged_before_the_fence_reads(self):
		# empty or not ten digits: refused by the Migrated check, and the lot table is not read for it
		for number in ("", "LEG-0042"):
			with self.subTest(number=number), site() as f:
				with self.assertRaises(Refused):
					migrated(custom_golden_number=number).set_batch_naming()
				self.assertEqual(f.fence, [])


if __name__ == "__main__":
	unittest.main()
