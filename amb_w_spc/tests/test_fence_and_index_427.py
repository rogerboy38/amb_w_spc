# TASKS-427, lot app, DB-free: the level 1 fence after the fourth round.
#
#   A.1 (decision 458)  a record marked "Migrated" is fenced like every other level 1 record
#   A.2 (decision 459)  Search Index on the lot number and on the parent; the fence's read can use it
#   A.3 (decision 460)  a level 1 record that names a parent is refused at save, by any path
#   A.8 (decision 482)  the database refuses the locking read (1213, or 1020 with snapshot isolation on):
#                       the same plain refusal, in the fence and in `create_lot_from_work_order`
#
# What a database does with two sessions is not played here (that is the two-session run on the scratch site,
# with `innodb_snapshot_isolation` 0 and 1). Here: what is read, with which lock, and what a hit or a database
# refusal does.
#
# Run: python -m unittest amb_w_spc.tests.test_fence_and_index_427   (no site needed)

import contextlib
import csv
import inspect
import json
import pathlib
import re
import unittest
from unittest import mock

import frappe as real_frappe
import pymysql

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_duplicate_lot_refused_426 import HELD, HOLDER, new_lot, site
from amb_w_spc.tests.test_hierarchy_button_425 import Site, work_order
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


class TestTheStoredNumberIsStripped(unittest.TestCase):
	"""Review of TASKS-427, finding 13: the number was stripped to be judged, and stored as it came. A holder
	stored with a space is not found by the fence, whose predicate compares the column as it is."""

	PADDED = (f" {HELD}", f"{HELD} ", f"\t{HELD}\n", f"  {HELD}  ")

	def test_a_set_value_that_only_adds_a_space_is_stored_without_it(self):
		# the route of the finding: to `_l1_identity_changed` this is no change, so the fence is not asked
		for padded in self.PADDED:
			for kind in (Lot, Plain):
				with self.subTest(padded=padded, kind=kind.__name__), site() as f:
					doc = kind(custom_golden_number=HELD)  # stored with HELD: it is the holder
					doc.custom_golden_number = padded
					self.assertFalse(bam._l1_identity_changed(doc))
					if kind is Lot:
						one_save(doc)
					else:
						bam._run_golden_number_logic(doc)
					self.assertEqual(doc.custom_golden_number, HELD)
					self.assertEqual(f.fence, [])  # still not asked: it is the holder

	def test_a_new_record_is_stored_stripped_by_the_class_and_by_the_mirror(self):
		for padded in (f" {FREE}", f"{FREE} "):
			for kind in ("class", "mirror", "hook"):
				with self.subTest(padded=padded, kind=kind), site() as f:
					doc = new_lot(custom_golden_number=padded)
					if kind == "class":
						doc.set_batch_naming()
					elif kind == "mirror":
						bam._run_golden_number_logic(doc)
					else:
						bam._set_batch_naming_on_doc(doc)
					self.assertEqual(doc.custom_golden_number, FREE)
					self.assertEqual(doc.custom_generated_batch_name, FREE)
					# the fence was asked with the stripped number, by the predicate as it was
					self.assertEqual([values for _query, values in f.fence], [(FREE, "LOTE-NEW")])
					self.assertIn("WHERE custom_golden_number = %s", f.fence[0][0])
					self.assertNotIn("TRIM", f.fence[0][0].upper())

	def test_a_migrated_record_too(self):
		doc = migrated(custom_golden_number=f" {FREE} ")
		with site():
			doc.set_batch_naming()
		self.assertEqual(doc.custom_golden_number, FREE)

	def test_a_padded_copy_of_a_held_number_is_refused_and_written_nowhere(self):
		doc = new_lot(custom_golden_number=f" {HELD}")
		with site() as f, self.assertRaises(Refused):
			doc.set_batch_naming()
		self.assertEqual([values for _query, values in f.fence], [(HELD, "LOTE-NEW")])

	def test_a_number_of_spaces_only_is_an_empty_one(self):
		doc = new_lot(custom_golden_number="   ")
		with site():
			doc.set_batch_naming()
		self.assertEqual(doc.custom_golden_number, "")
		# ... and with an item a number is minted, as for an empty one
		doc = new_lot(custom_golden_number="   ", item_to_manufacture="9907", work_order_ref="MFG-WO-15026")
		with site():
			doc.set_batch_naming()
		self.assertEqual(doc.custom_golden_number, FREE)

	def test_a_clean_number_is_not_written_again_and_nothing_else_is_touched(self):
		class Watched(Lot):
			def __setattr__(self, name, value):
				self.__dict__.setdefault("_writes", []).append(name)
				self.__dict__[name] = value

		doc = Watched(custom_golden_number=HELD, custom_generated_batch_name=HELD)
		with site():
			bam._stripped_golden(doc)
		self.assertEqual(doc.__dict__.get("_writes"), None)
		self.assertEqual(bam._stripped_golden(Plain(custom_golden_number=None)), "")
		# a Sub-lot or a Container is not this step's: it carries its Lot's number
		for level in ("2", "3"):
			child = Lot(custom_batch_level=level, custom_golden_number=f" {HELD}", parent_batch_amb=HOLDER)
			with site():
				child.set_batch_naming()
				bam._run_golden_number_logic(child)
			self.assertEqual(child.custom_golden_number, f" {HELD}")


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


# ----------------------------------------------------------------------------------------------------------------
# A.8: the database refuses the locking read
# ----------------------------------------------------------------------------------------------------------------
CONFLICT = real_frappe.QueryDeadlockError  # the framework's own class, as `frappe.db.sql` raises it
TIMEOUT = real_frappe.QueryTimeoutError
RECORD_CHANGED = (1020, "Record has changed since last read in table 'tabBatch AMB'")
DEADLOCK = (1213, "Deadlock found when trying to get lock; try restarting transaction")
IN_USE = (
	"Lot number {0} is taken, or a lot record with it is being saved, at this moment. Nothing has been written. "
	"Look for the lot record that carries {0} and open it; if there is none, try again."
)
IN_USE_TITLE = "Lot number in use"
NO_LOT = (
	"A Lot is being created for Work Order {0}, or another lot record was being saved, at this moment, so it could "
	"not be checked whether {0} already has a Lot. No Lot was created. Open the Lot of {0} if it has one now; if it "
	"has none, press the button again."
)
NO_LOT_TITLE = "No Lot was created"
WO = "WO-TEST-001"


def as_frappe_raises(code_and_text, kind=CONFLICT):
	"""The error as `frappe.db.sql` raises it: the framework's class around the driver's error."""
	return kind(pymysql.err.OperationalError(*code_and_text))


@contextlib.contextmanager
def refusing(error, seen_after=None, held=(HELD,)):
	"""The fence's site, with a database that REFUSES the fence's locking read with `error` and answers the plain
	look that follows with `seen_after` (the holder's name, or None: not visible to this request).
	-> the fake; `f.fence` lists every read of the fence as (query, values)."""
	with site(held=held) as f:
		f.QueryDeadlockError, f.QueryTimeoutError = CONFLICT, TIMEOUT

		def sql(query, values=None, **kw):
			if "custom_golden_number = %s" in query:
				f.fence.append((query, values))
				if "FOR UPDATE" in query:
					raise error
				return [[seen_after]] if seen_after else []
			return []

		f.db.sql.side_effect = sql
		yield f


def refusal(run):
	"""-> (sentence, keywords) of the refusal `run` ends with."""
	with site() as f:
		f.QueryDeadlockError = CONFLICT
		try:
			run()
		except Refused:
			return f.throw.call_args.args[0], f.throw.call_args.kwargs
	raise AssertionError("not refused")


class TestWhatTheFrameworkRaises(unittest.TestCase):
	"""What A.8 rests on, read from Frappe 16.17.5 itself (no database needed for it)."""

	def test_1020_and_1213_and_nothing_else_are_the_deadlock_class(self):
		try:
			from frappe.database.mariadb.database import MariaDBExceptionUtil as util
		except Exception as error:  # the driver is not installed here
			self.skipTest(f"frappe's MariaDB layer cannot be imported: {error}")
		codes = [1020, 1205, 1213, 1062, 1792, 2006, 2013]
		self.assertEqual(
			[c for c in codes if util.is_deadlocked(pymysql.err.OperationalError(c, ""))], [1020, 1213]
		)
		self.assertEqual([c for c in codes if util.is_timedout(pymysql.err.OperationalError(c, ""))], [1205])

	def test_it_is_not_a_refusal_and_not_the_timeout_class(self):
		self.assertFalse(issubclass(CONFLICT, real_frappe.ValidationError))
		self.assertFalse(issubclass(CONFLICT, TIMEOUT) or issubclass(TIMEOUT, CONFLICT))

	def test_only_that_class_is_caught(self):
		with site() as f:
			f.QueryDeadlockError, f.QueryTimeoutError = CONFLICT, TIMEOUT
			self.assertEqual(bam._conflict_errors(), (CONFLICT,))

	def test_a_framework_without_the_class_catches_nothing(self):
		with site() as f:
			f.QueryDeadlockError = mock.MagicMock(name="not a class")
			self.assertEqual(bam._conflict_errors(), ())
			f.db.sql.side_effect = RuntimeError("other")
			with self.assertRaises(RuntimeError):
				bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW")


class TestTheFenceWhenTheDatabaseRefusesItsRead(unittest.TestCase):
	def test_the_holder_seen_by_the_plain_look_is_named_in_the_same_sentence_as_without_the_error(self):
		calls = {
			"a new record that carries the number": lambda: bam._enforce_l1_golden_fence(
				HELD, doc_name="LOTE-NEW", kept=True
			),
			"a minted number": lambda: bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW"),
			"a stored record": lambda: bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW", verb="SAVE"),
			"the copier": lambda: bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW", verb="ASSIGN"),
		}
		for error in (RECORD_CHANGED, DEADLOCK):
			for what, call in calls.items():
				with self.subTest(error=error[0], what=what):
					expected = refusal(call)  # snapshot isolation off: the locking read answers
					with (
						refusing(as_frappe_raises(error), seen_after=HOLDER) as f,
						self.assertRaises(Refused),
					):
						call()
					self.assertEqual((f.throw.call_args.args[0], f.throw.call_args.kwargs), expected)
					self.assertIn(HOLDER, expected[0])

	def test_a_holder_the_plain_look_does_not_see_the_sentence_names_no_record(self):
		for error in (RECORD_CHANGED, DEADLOCK):
			for kept in (True, False):
				with self.subTest(error=error[0], kept=kept):
					with refusing(as_frappe_raises(error)) as f, self.assertRaises(Refused):
						bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW", kept=kept)
					self.assertEqual(f.throw.call_args.args[0], IN_USE.format(HELD))
					self.assertEqual(f.throw.call_args.kwargs, {"title": IN_USE_TITLE})
					f.throw.assert_called_once()
					# plain words: the number, that it is taken, that nothing was written; no record, no codes
					for word in ("LOTE-NEW", HOLDER, "1020", "1213", "Deadlock", "L1", "F-0", "CANNOT"):
						self.assertNotIn(word, f.throw.call_args.args[0])

	def test_never_a_pass_even_for_a_number_nobody_held(self):
		# after the error the read holds no lock: carrying on could make a second holder
		with refusing(as_frappe_raises(RECORD_CHANGED), held=()) as f, self.assertRaises(Refused):
			bam._enforce_l1_golden_fence(FREE, doc_name="LOTE-NEW")
		self.assertEqual(f.throw.call_args.args[0], IN_USE.format(FREE))

	def test_two_statements_the_same_read_with_and_without_the_lock_and_nothing_retried(self):
		with refusing(as_frappe_raises(RECORD_CHANGED), seen_after=HOLDER) as f, self.assertRaises(Refused):
			bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW")
		(locking, values), (plain, plain_values) = f.fence
		self.assertEqual(f.db.sql.call_count, 2)
		self.assertTrue(locking.rstrip().endswith("FOR UPDATE"), locking)
		self.assertNotIn("FOR UPDATE", plain)
		self.assertNotIn("LOCK IN SHARE MODE", plain)
		self.assertEqual(" ".join(locking.split()), " ".join(plain.split()) + " FOR UPDATE")
		self.assertEqual(values, plain_values)
		self.assertEqual(values, (HELD, "LOTE-NEW"))

	def test_without_an_error_there_is_one_statement_as_before(self):
		with site() as f, self.assertRaises(Refused):
			bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW")
		self.assertEqual(len(f.fence), 1)
		with site(held=()) as f:
			bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW")
		self.assertEqual(len(f.fence), 1)
		f.throw.assert_not_called()

	def test_no_other_error_of_the_database_is_caught(self):
		others = (
			as_frappe_raises((1205, "Lock wait timeout exceeded; try restarting transaction"), kind=TIMEOUT),
			pymysql.err.OperationalError(2013, "Lost connection to MySQL server during query"),
			pymysql.err.ProgrammingError(1064, "You have an error in your SQL syntax"),
			RuntimeError("other"),
		)
		for error in others:
			with self.subTest(error=type(error).__name__), refusing(error, seen_after=HOLDER) as f:
				with self.assertRaises(type(error)) as raised:
					bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW")
				self.assertIs(raised.exception, error)
				self.assertEqual(len(f.fence), 1)  # no second look
				f.throw.assert_not_called()

	def test_an_error_of_the_plain_look_is_not_caught_either(self):
		again = as_frappe_raises(DEADLOCK)
		with site() as f:
			f.QueryDeadlockError = CONFLICT
			f.db.sql.side_effect = [as_frappe_raises(RECORD_CHANGED), again]
			with self.assertRaises(CONFLICT) as raised:
				bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW")
			self.assertIs(raised.exception, again)
			self.assertEqual(f.db.sql.call_count, 2)

	def test_a_save_refused_this_way_fills_nothing_and_the_hook_hands_the_refusal_on(self):
		for seen_after, start in ((HOLDER, DUPLICATE), (None, IN_USE.format(HELD))):
			for step in ("the controller", "the validate hook", "the mirror"):
				with self.subTest(seen_after=seen_after, step=step):
					doc = new_lot(item_to_manufacture="9907")
					if step == "the mirror":
						doc = Plain(name="LOTE-NEW", item_to_manufacture="9907", custom_golden_number=HELD)
						doc.__dict__["_before"] = None
						start = start if seen_after is None else f"CANNOT SAVE — golden number {HELD}"
					with refusing(as_frappe_raises(RECORD_CHANGED), seen_after=seen_after) as f:
						with self.assertRaises(Refused):
							{
								"the controller": doc.set_batch_naming,
								"the validate hook": lambda: bam.batch_amb_validate(doc),
								"the mirror": lambda: bam._run_golden_number_logic(doc),
							}[step]()
						self.assertTrue(
							f.throw.call_args.args[0].startswith(start), f.throw.call_args.args[0]
						)
						self.assertEqual(len(f.fence), 2)  # not logged and asked again by the fallback
						f.log_error.assert_not_called()
					for fieldname in (
						"custom_generated_batch_name",
						"custom_product_family",
						"custom_consecutive",
					):
						self.assertIsNone(getattr(doc, fieldname), fieldname)

	def test_a_minted_number_refused_this_way_is_not_written_on_the_record(self):
		doc = Lot(new=True, name="LOTE-NEW", item_to_manufacture="9907", work_order_ref="MFG-WO-14026")
		with refusing(as_frappe_raises(RECORD_CHANGED)) as f, self.assertRaises(Refused):
			doc.set_batch_naming()  # switch off: the Work Order gives HELD
		self.assertEqual(f.throw.call_args.args[0], IN_USE.format(HELD))
		self.assertIsNone(doc.custom_golden_number)


class TestTheCopierWhenTheDatabaseRefusesTheFencesRead(unittest.TestCase):
	def test_it_answers_the_refusal_as_its_outcome_and_writes_nothing(self):
		# `assign_golden_number_to_batch` turns a refusal of the fence into the outcome "refused_collision"
		for seen_after in (HOLDER, None):
			with self.subTest(seen_after=seen_after):
				batch = mock.Mock(
					custom_golden_number="", custom_generated_batch_name=HELD, item_to_manufacture="9907"
				)
				batch.name = "LOTE-TEST-1"
				with refusing(as_frappe_raises(RECORD_CHANGED), seen_after=seen_after) as f:
					f.get_doc.return_value = batch
					out = bam.assign_golden_number_to_batch("LOTE-TEST-1")
					self.assertEqual((out["outcome"], out["indicator"]), ("refused_collision", "orange"))
					sentence = f.throw.call_args.args[0]
					self.assertTrue(
						sentence == IN_USE.format(HELD) if seen_after is None else HOLDER in sentence,
						sentence,
					)
					f.log_error.assert_not_called()
				batch.save.assert_not_called()
				self.assertEqual(batch.custom_golden_number, "")


class RefusingSite(Site):
	"""The creator's site with a database that refuses a locking read: `at` "row" (the Work Order's row) or "look"
	(the look for the Work Order's Lot). `seen_after`: the Lot the plain look that follows sees, or None."""

	def __init__(self, error, at="look", seen_after=None, **kw):
		super().__init__(work_orders=work_order(), **kw)
		self.error, self.at, self.seen_after = error, at, seen_after
		self.statements = []
		self.f.QueryDeadlockError, self.f.QueryTimeoutError = CONFLICT, TIMEOUT

	def get_value(self, doctype, name, fields, as_dict=False, for_update=False):
		if for_update:
			self.statements.append("row FOR UPDATE")
			if self.at == "row":
				raise self.error
		return super().get_value(doctype, name, fields, as_dict=as_dict, for_update=for_update)

	def sql(self, query, values=None, **kw):
		locking = "FOR UPDATE" in query
		self.statements.append("look FOR UPDATE" if locking else "look")
		self.assertions(query, values)
		if locking:
			if self.at == "look":
				raise self.error
			return []
		return [[self.seen_after]] if self.seen_after else []

	@staticmethod
	def assertions(query, values):
		assert "work_order_ref = %s OR work_order = %s" in query and values == (WO, WO), (query, values)


class TestTheCreatorWhenTheDatabaseRefusesItsRead(unittest.TestCase):
	def create(self, **kw):
		with RefusingSite(**kw) as s:
			try:
				bam.create_hierarchy_record("1", work_order=WO)
			except Refused:
				return s, s.f.throw.call_args.args[0], s.f.throw.call_args.kwargs
		raise AssertionError("a Lot was created")

	def test_the_lot_seen_by_the_plain_look_is_named_in_the_same_refusal_as_without_the_error(self):
		with Site(work_orders=work_order(), existing_lot="LOTE-FIRST") as plain, self.assertRaises(Refused):
			bam.create_hierarchy_record("1", work_order=WO)
		expected = (plain.f.throw.call_args.args[0], plain.f.throw.call_args.kwargs)
		self.assertEqual(
			expected[0],
			f"Work Order {WO} already has a Lot: LOTE-FIRST. Open that Lot, or add a Sub-lot under it.",
		)
		for error in (RECORD_CHANGED, DEADLOCK):
			for at in ("look", "row"):
				with self.subTest(error=error[0], at=at):
					s, sentence, keywords = self.create(
						error=as_frappe_raises(error), at=at, seen_after="LOTE-FIRST"
					)
					self.assertEqual((sentence, keywords), expected)
					s.f.new_doc.assert_not_called()

	def test_a_lot_the_plain_look_does_not_see_the_refusal_names_none_and_no_lot_is_created(self):
		for error in (RECORD_CHANGED, DEADLOCK):
			for at in ("look", "row"):
				with self.subTest(error=error[0], at=at):
					s, sentence, keywords = self.create(error=as_frappe_raises(error), at=at)
					self.assertEqual(sentence, NO_LOT.format(WO))
					self.assertEqual(keywords, {"title": NO_LOT_TITLE})
					s.f.new_doc.assert_not_called()
					s.f.throw.assert_called_once()
					for word in ("1020", "1213", "Deadlock", "LOTE-"):
						self.assertNotIn(word, sentence)

	def test_the_statements_in_order_and_nothing_retried(self):
		s, _sentence, _keywords = self.create(error=as_frappe_raises(RECORD_CHANGED), at="look")
		self.assertEqual(s.statements, ["row FOR UPDATE", "look FOR UPDATE", "look"])
		s, _sentence, _keywords = self.create(error=as_frappe_raises(RECORD_CHANGED), at="row")
		self.assertEqual(s.statements, ["row FOR UPDATE", "look"])

	def test_without_an_error_the_two_locking_reads_and_no_plain_look(self):
		with RefusingSite(error=None, at=None) as s:
			bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(s.statements, ["row FOR UPDATE", "look FOR UPDATE"])
		s.f.new_doc.assert_called_once()

	def test_no_other_error_of_the_database_is_caught(self):
		others = (
			as_frappe_raises((1205, "Lock wait timeout exceeded; try restarting transaction"), kind=TIMEOUT),
			pymysql.err.OperationalError(2013, "Lost connection to MySQL server during query"),
			RuntimeError("other"),
		)
		for error in others:
			for at in ("look", "row"):
				with self.subTest(error=type(error).__name__, at=at), RefusingSite(error=error, at=at) as s:
					with self.assertRaises(type(error)) as raised:
						bam.create_hierarchy_record("1", work_order=WO)
					self.assertIs(raised.exception, error)
					self.assertNotIn("look", s.statements)  # no plain look
					s.f.new_doc.assert_not_called()
					s.f.throw.assert_not_called()

	def test_an_error_of_the_insert_is_handed_on_as_it_is(self):
		# the insert is not wrapped: it has written by then, and what the database undid is not known here
		error = as_frappe_raises(DEADLOCK)
		with RefusingSite(error=None, at=None) as s:
			s.child.insert = mock.Mock(side_effect=error)
			with self.assertRaises(CONFLICT) as raised:
				bam.create_hierarchy_record("1", work_order=WO)
			self.assertIs(raised.exception, error)
			self.assertEqual(s.statements, ["row FOR UPDATE", "look FOR UPDATE"])
			s.f.throw.assert_not_called()


class TestTheTwoSentencesAreInSpanishToo(unittest.TestCase):
	def test_each_has_its_row_with_the_same_placeholders(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		for text in (IN_USE, IN_USE_TITLE, NO_LOT, NO_LOT_TITLE):
			self.assertIn(text, shipped)
			self.assertNotEqual(shipped[text], text)
			self.assertEqual(shipped[text].count("{0}"), text.count("{0}"))
		self.assertIn(f'"{IN_USE}"', inspect.getsource(bam._enforce_l1_golden_fence))
		self.assertIn(f'"{NO_LOT}"', inspect.getsource(bam.create_lot_from_work_order))


if __name__ == "__main__":
	unittest.main()
