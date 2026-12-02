# TASKS-427, lot app, DB-free: the level 1 fence after the fourth round.
#
#   A.1 (decision 458)  a record marked "Migrated" is fenced like every other level 1 record
#   A.2 (decision 459)  Search Index on the lot number and on the parent; the fence's read can use it
#   A.3 (decision 460)  a level 1 record that names a parent is refused at save, by any path
#
# What a database does with two sessions is not played here (that is the two-session run on the scratch site,
# with `innodb_snapshot_isolation` 0 and 1). Here: what is read, with which lock, and what a hit or a database
# refusal does.
#
# Run: python -m unittest amb_w_spc.tests.test_fence_and_index_427   (no site needed)

import csv
import inspect
import json
import pathlib
import re
import unittest

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_duplicate_lot_refused_426 import HELD, HOLDER, new_lot, site
from amb_w_spc.tests.test_lot_quality import Refused
from amb_w_spc.tests.test_stored_number_kept_426 import Lot, Plain, one_save

ES_CSV = pathlib.Path(bam.__file__).resolve().parents[3] / "translations" / "es.csv"
LOT_JSON = pathlib.Path(bam.__file__).with_suffix(".json")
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


class TestTheTwoSearchIndexes(unittest.TestCase):
	"""A.2: the only schema change of the round. A migrate adds `custom_golden_number_index` and
	`parent_batch_amb_index` (frappe/database/mariadb/schema.py: "ADD INDEX `<fieldname>_index`(`<fieldname>`)")."""

	def fields(self):
		return json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"]

	def test_exactly_the_two_fields_carry_a_search_index_and_none_a_unique_key(self):
		fields = self.fields()
		self.assertEqual(
			sorted(f["fieldname"] for f in fields if f.get("search_index")),
			["custom_golden_number", "parent_batch_amb"],
		)
		self.assertEqual([f["fieldname"] for f in fields if f.get("unique")], [])

	def test_both_are_columns_an_index_can_be_made_on(self):
		# Frappe makes no index on a text or long text column (database/schema.py, `get_index_definitions`)
		kinds = {f["fieldname"]: f["fieldtype"] for f in self.fields()}
		self.assertEqual((kinds["custom_golden_number"], kinds["parent_batch_amb"]), ("Data", "Link"))

	def test_the_fence_compares_the_bare_column_so_that_the_index_can_be_used(self):
		with site(held=()) as f:
			bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW")
		((query, values),) = f.fence
		flat = " ".join(query.split())
		self.assertIn("WHERE custom_golden_number = %s AND", flat)
		# no function around the indexed column anywhere in the statement
		self.assertIsNone(re.search(r"\w+\(\s*`?custom_golden_number", flat), flat)
		self.assertEqual(values, (HELD, "LOTE-NEW"))
		self.assertTrue(flat.endswith("LIMIT 1 FOR UPDATE"), flat)
		# no index is named in the statement: on a site not yet migrated it must still run
		self.assertNotIn("INDEX", flat.upper())

	def test_an_empty_number_is_never_read_for(self):
		# what lets the predicate drop IFNULL: the fence asks only for a number that is there
		for number in (None, "", "   "):
			with self.subTest(number=number), site() as f:
				bam._enforce_l1_golden_fence(number, doc_name="LOTE-NEW")
				self.assertEqual(f.fence, [])
				f.db.sql.assert_not_called()

	def test_the_number_is_read_for_as_stripped(self):
		with site() as f, self.assertRaises(Refused):
			bam._enforce_l1_golden_fence(f"  {HELD} ", doc_name="LOTE-NEW")
		self.assertEqual(f.fence[0][1], (HELD, "LOTE-NEW"))

	def test_the_sibling_read_compares_the_bare_parent_column(self):
		flat = " ".join(inspect.getsource(bam._sibling_titles).split())
		self.assertIn("WHERE parent_batch_amb = %s AND custom_batch_level = %s", flat)
		self.assertIsNone(re.search(r"\w+\(\s*`?parent_batch_amb", flat), flat)


PARENT = "LOTE-PARENT"
NO_PARENT = (
	"A Lot has no parent, and this record is a Lot (level 1) that names {0} as its parent. Nothing has been saved. "
	"For a Sub-lot or a Container under {0}, open {0} and use Create > Lot / Sub-lot / Container. For a Lot, leave "
	"the parent empty."
)
NO_PARENT_TITLE = "A Lot has no parent"


class TestALotThatNamesAParentIsRefused(unittest.TestCase):
	"""A.3. The level judged is the one the record carries when the save begins: nothing sets it during a save."""

	def assert_refused(self, f, doc):
		self.assertEqual(f.throw.call_args.args[0], NO_PARENT.format(PARENT))
		self.assertEqual(f.throw.call_args.kwargs, {"title": NO_PARENT_TITLE})
		# before anything is read or minted
		f.db.sql.assert_not_called()
		self.assertEqual(f.fence, [])
		self.assertIsNone(doc.custom_generated_batch_name)

	def test_a_new_level_1_record_with_a_parent_is_refused_before_anything_is_read(self):
		for level in ("1", 1, "", None):  # an empty level is level 1
			with self.subTest(level=level), site(held=()) as f:
				doc = new_lot(
					custom_batch_level=level,
					parent_batch_amb=PARENT,
					custom_golden_number=None,
					item_to_manufacture="9907",
					work_order_ref="MFG-WO-14026",
				)
				with self.assertRaises(Refused):
					doc.set_batch_naming()
				self.assert_refused(f, doc)
				self.assertIsNone(doc.custom_golden_number)  # no number was minted for it

	def test_refused_with_a_number_of_its_own_and_when_marked_migrated(self):
		for fields in (
			{"custom_golden_number": FREE},
			{"custom_golden_number": FREE, "custom_batch_origin": "Migrated"},
		):
			with self.subTest(fields=fields), site(held=()) as f:
				doc = new_lot(parent_batch_amb=PARENT, **fields)
				with self.assertRaises(Refused):
					doc.set_batch_naming()
				self.assert_refused(f, doc)

	def test_a_stored_lot_that_is_given_a_parent_is_refused(self):
		doc = Lot(custom_golden_number=FREE)
		doc.parent_batch_amb = PARENT
		with site(held=()) as f, self.assertRaises(Refused):
			one_save(doc)
		self.assert_refused(f, doc)

	def test_a_stored_child_that_is_made_level_1_and_keeps_its_parent_is_refused(self):
		doc = Lot(custom_golden_number=HELD, custom_batch_level="2", parent_batch_amb=PARENT)
		doc.custom_batch_level = "1"
		with site() as f, self.assertRaises(Refused):
			doc.set_batch_naming()
		self.assert_refused(f, doc)  # the parent is judged before the fence reads for the number

	def test_the_validate_and_before_save_hooks_refuse_a_record_loaded_without_the_class(self):
		# on such a record the class method runs on a copy LOADED from the database: the rule reads the one sent
		for hook in (bam.batch_amb_validate, bam.batch_amb_before_save):
			with self.subTest(hook=hook.__name__), site(held=()) as f:
				doc = Plain(custom_golden_number=FREE, parent_batch_amb=PARENT)
				with self.assertRaises(Refused):
					hook(doc)
				self.assert_refused(f, doc)
				f.db.exists.assert_not_called()
				f.get_doc.assert_not_called()
				f.log_error.assert_not_called()  # a refusal is handed on, never logged and retried

	def test_the_mirror_refuses_the_same(self):
		doc = Plain(parent_batch_amb=PARENT, custom_golden_number=None, item_to_manufacture="9907")
		with site(held=()) as f, self.assertRaises(Refused):
			bam._run_golden_number_logic(doc)
		self.assert_refused(f, doc)
		self.assertIsNone(doc.custom_golden_number)

	def test_a_sub_lot_and_a_container_with_their_parent_are_not_judged(self):
		for level in ("2", "3", "4", 2, 3):
			with self.subTest(level=level), site() as f:
				doc = new_lot(custom_batch_level=level, parent_batch_amb=PARENT)
				bam._refuse_lot_with_parent(doc)
				doc.set_batch_naming()
				bam.batch_amb_validate(doc)
				f.throw.assert_not_called()

	def test_a_lot_without_a_parent_is_saved_as_before(self):
		for parent in (None, "", "   "):
			with self.subTest(parent=parent), site(held=()) as f:
				doc = new_lot(custom_golden_number=FREE, parent_batch_amb=parent)
				one_save(doc)
				f.throw.assert_not_called()
				self.assertEqual(doc.custom_generated_batch_name, FREE)

	def test_nothing_in_the_app_sets_the_level_during_a_save(self):
		# what lets the rule judge the level as it arrives: the only writers of the field are the two creators,
		# on a NEW record before its insert. A third writer must be looked at before this list grows.
		source = pathlib.Path(bam.__file__).read_text(encoding="utf-8")
		writers = re.findall(r"^\s*(\w+)\.custom_batch_level = (.+)$", source, re.M)
		# (the child's line belongs to the hierarchy button's creator and may move into `lot_quality.born`)
		self.assertLessEqual(set(writers), {("child", "child_level"), ("lot", '"1"')})
		self.assertIn(("lot", '"1"'), writers)
		for other in (
			'set("custom_batch_level"',
			"set('custom_batch_level'",
			'setattr(doc, "custom_batch_level"',
		):
			self.assertNotIn(other, source)
		hook = inspect.getsource(bam.batch_amb_before_insert)
		self.assertNotIn("custom_batch_level", hook.split('"""')[2])

	def test_the_refusal_is_in_spanish_too(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		for text in (NO_PARENT, NO_PARENT_TITLE):
			self.assertIn(text, shipped)
			self.assertNotEqual(shipped[text], text)
			self.assertEqual(shipped[text].count("{0}"), text.count("{0}"))
		self.assertIn(f'"{NO_PARENT}"', inspect.getsource(bam._refuse_lot_with_parent))


if __name__ == "__main__":
	unittest.main()
