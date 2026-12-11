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
from amb_w_spc.tests.test_hierarchy_button_425 import OLDER_FIELD_ONLY, Site, frappes_key, work_order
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
		# TASKS-433 item C.1 (decision 484) adds the third, on `work_order_ref`: test_work_order_index_433;
		# TASKS-437 item D.1 (decision 510) the fourth, on `work_order`: test_older_field_under_lock_437
		fields = self.fields()
		self.assertEqual(
			sorted(f["fieldname"] for f in fields if f.get("search_index")),
			["custom_golden_number", "parent_batch_amb", "work_order", "work_order_ref"],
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
#: TASKS-448 item C.1 (decision 578): after a refused locking read, the fence, the insert's check, the save's check
#: and the creator answer ONLY "press again" (an insert, the creator) or "save again" (a stored record, the copier);
#: no plain look, never a Lot's name. Until TASKS-448 the fence had its own sentence ("Lot number {0} is taken, or a
#: lot record with it is being saved, at this moment. ...", title "Lot number in use") and the creator its own ("A
#: Lot is being created for Work Order {0}, ...", title "No Lot was created").
PRESS_AGAIN = "Another lot record was being created at the same moment; press again."
PRESS_AGAIN_TITLE = "No record was created"
SAVE_AGAIN = "Another lot record was being saved or created at the same moment; save again."
SAVE_AGAIN_TITLE = "Not saved"
IN_USE, IN_USE_TITLE = PRESS_AGAIN, PRESS_AGAIN_TITLE  # the fence at an insert
NO_LOT, NO_LOT_TITLE = PRESS_AGAIN, PRESS_AGAIN_TITLE  # the creator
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
	def test_no_holder_is_named_after_the_error_only_press_again_or_save_again(self):
		# TASKS-448 item C.1 (decision 578): a holder a plain look would see is NOT looked for and NOT named
		calls = {
			"a new record that carries the number": (
				lambda: bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW", kept=True),
				(PRESS_AGAIN, PRESS_AGAIN_TITLE),
			),
			"a minted number": (
				lambda: bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW"),
				(PRESS_AGAIN, PRESS_AGAIN_TITLE),
			),
			"a number minted at the save of a stored record": (
				lambda: bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW", at_a_save=True),
				(SAVE_AGAIN, SAVE_AGAIN_TITLE),
			),
			"a stored record": (
				lambda: bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW", verb="SAVE"),
				(SAVE_AGAIN, SAVE_AGAIN_TITLE),
			),
			"the copier": (
				lambda: bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW", verb="ASSIGN"),
				(SAVE_AGAIN, SAVE_AGAIN_TITLE),
			),
		}
		for error in (RECORD_CHANGED, DEADLOCK):
			for what, (call, (sentence, title)) in calls.items():
				with self.subTest(error=error[0], what=what):
					self.assertIn(
						HOLDER, refusal(call)[0]
					)  # snapshot isolation off: the locking read answers
					with (
						refusing(as_frappe_raises(error), seen_after=HOLDER) as f,
						self.assertRaises(Refused),
					):
						call()
					self.assertEqual(
						(f.throw.call_args.args[0], f.throw.call_args.kwargs), (sentence, {"title": title})
					)
					self.assertEqual(len(f.fence), 1)  # the locking read only: no plain look

	def test_a_holder_the_plain_look_does_not_see_the_sentence_names_no_record(self):
		for error in (RECORD_CHANGED, DEADLOCK):
			for kept in (True, False):
				with self.subTest(error=error[0], kept=kept):
					with refusing(as_frappe_raises(error)) as f, self.assertRaises(Refused):
						bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW", kept=kept)
					self.assertEqual(f.throw.call_args.args[0], IN_USE.format(HELD))
					self.assertEqual(f.throw.call_args.kwargs, {"title": IN_USE_TITLE})
					f.throw.assert_called_once()
					# plain words; no record, no number, no codes
					for word in ("LOTE-NEW", HOLDER, HELD, "1020", "1213", "Deadlock", "L1", "F-0", "CANNOT"):
						self.assertNotIn(word, f.throw.call_args.args[0])

	def test_never_a_pass_even_for_a_number_nobody_held(self):
		# after the error the read holds no lock: carrying on could make a second holder
		with refusing(as_frappe_raises(RECORD_CHANGED), held=()) as f, self.assertRaises(Refused):
			bam._enforce_l1_golden_fence(FREE, doc_name="LOTE-NEW")
		self.assertEqual(f.throw.call_args.args[0], IN_USE.format(FREE))

	def test_one_statement_the_locking_read_and_nothing_retried(self):
		# TASKS-448 item C.1: until then a plain read with the same predicate followed
		with refusing(as_frappe_raises(RECORD_CHANGED), seen_after=HOLDER) as f, self.assertRaises(Refused):
			bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW")
		((locking, values),) = f.fence
		self.assertEqual(f.db.sql.call_count, 1)
		self.assertTrue(locking.rstrip().endswith("FOR UPDATE"), locking)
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

	def test_messages_the_failed_read_left_are_taken_out_and_earlier_ones_stay(self):
		with refusing(as_frappe_raises(RECORD_CHANGED)) as f:
			earlier = {"message": "earlier"}
			f.local.message_log = [earlier]
			sql = f.db.sql.side_effect

			def noisy(query, values=None, **kw):
				f.local.message_log.append({"message": "left by the failed read"})
				return sql(query, values, **kw)

			f.db.sql.side_effect = noisy
			with self.assertRaises(Refused):
				bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW")
			self.assertEqual(f.local.message_log, [earlier])

	def test_a_save_refused_this_way_fills_nothing_and_the_hook_hands_the_refusal_on(self):
		# TASKS-448 item C.1: whatever a plain look would see, only the sentence that asks to press or save again
		for seen_after in (HOLDER, None):
			for step in ("the controller", "the validate hook", "the mirror"):
				with self.subTest(seen_after=seen_after, step=step):
					doc = new_lot(item_to_manufacture="9907")
					start = PRESS_AGAIN
					if step == "the mirror":
						doc = Plain(name="LOTE-NEW", item_to_manufacture="9907", custom_golden_number=HELD)
						doc.__dict__["_before"] = None
						start = SAVE_AGAIN  # a stored record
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
						self.assertEqual(len(f.fence), 1)  # not logged and asked again by the fallback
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
					custom_golden_number="",
					custom_generated_batch_name=HELD,
					item_to_manufacture="9907",
					# TASKS-500 item A1, gap 2: the Work Order the mint wrote with the value (FFF "140" = HELD[4:7])
					custom_minted_from_work_order="MFG-WO-14001",
				)
				batch.name = "LOTE-TEST-1"
				# TASKS-500 fix round F4: the mint's recomputation has its own suite (test_lot_stock_batch_500)
				with (
					refusing(as_frappe_raises(RECORD_CHANGED), seen_after=seen_after) as f,
					mock.patch.object(
						bam,
						"_value_minted_for",
						side_effect=lambda b, v: bool(b.custom_minted_from_work_order),
					),
				):
					f.get_doc.return_value = batch
					out = bam.assign_golden_number_to_batch("LOTE-TEST-1")
					self.assertEqual((out["outcome"], out["indicator"]), ("refused_collision", "orange"))
					# TASKS-448 item C.1: the copier's record is stored: "save again", never the holder
					self.assertEqual(f.throw.call_args.args[0], SAVE_AGAIN)
					f.log_error.assert_not_called()
				batch.save.assert_not_called()
				self.assertEqual(batch.custom_golden_number, "")


class RefusingSite(Site):
	"""The creator's site with a database that refuses a locking read: `at` "row" (the Work Order's row), "series"
	(the naming series' row, TASKS-437 item D.1), "series insert" (its insert if missing, TASKS-438 item E.4) or "look" (the look for the Work Order's Lot). `seen_after`: the Lot the plain look that follows sees, or None."""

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
		if "`tabSeries`" in query:
			# TASKS-437 item D.1: the naming series' row; since TASKS-446 item B.2 before the Work Order's row;
			# TASKS-438 item E.4: inserted if missing just before ("series insert": listed only on a site that asks)
			answer = self.series(query, values)
			if query == bam.SERIES_ROW_INSERT_IF_MISSING:
				if self.insert_events:
					self.statements.append("series insert")
				if self.at == "series insert":
					raise self.error
				return answer
			self.statements.append("series FOR UPDATE")
			if self.at == "series":
				raise self.error
			return answer
		if OLDER_FIELD_ONLY in query:
			return self.older_field_only(query, values)
		locking = "FOR UPDATE" in query
		self.statements.append("look FOR UPDATE" if locking else "look")
		self.assertions(query, values)
		if locking:
			if self.at == "look":
				raise self.error
			return []
		return [[self.seen_after]] if self.seen_after else []

	@staticmethod
	def older_field_only(query, values):
		"""TASKS-433 item C.1: an ANSWERED locking look is followed by a second statement for the records that
		name the Work Order in the older field only (a locking read too since TASKS-437 item D.1). It is part
		of the look: it is NOT listed in `statements` (so "look FOR UPDATE" there stands for the look under
		lock, both statements), and on these sites it finds nothing. Its text, its place and its answer:
		test_work_order_index_433 and test_older_field_under_lock_437."""
		assert query.rstrip().endswith("FOR UPDATE") and values == (WO, WO), (query, values)
		return []

	@staticmethod
	def assertions(query, values):
		if "FOR UPDATE" in query:  # TASKS-433 item C.1: the locking read is on `work_order_ref` alone
			assert "WHERE work_order_ref = %s" in query and values == (WO,), (query, values)
			assert " OR work_order" not in query, query
		else:
			assert "work_order_ref = %s OR work_order = %s" in query and values == (WO, WO), (query, values)


class TestTheCreatorWhenTheDatabaseRefusesItsRead(unittest.TestCase):
	def create(self, **kw):
		with RefusingSite(**kw) as s:
			try:
				bam.create_hierarchy_record("1", work_order=WO)
			except Refused:
				return s, s.f.throw.call_args.args[0], s.f.throw.call_args.kwargs
		raise AssertionError("a Lot was created")

	def test_a_lot_a_plain_look_would_see_is_not_named(self):
		# TASKS-448 item C.1 (decision 578): no plain look, so no name; on this site no second attempt is made
		# (Frappe's count of writes cannot be read), so the refusal is the insert's "press again"
		for error in (RECORD_CHANGED, DEADLOCK):
			for at in ("look", "series", "row"):
				with self.subTest(error=error[0], at=at):
					s, sentence, keywords = self.create(
						error=as_frappe_raises(error), at=at, seen_after="LOTE-FIRST"
					)
					self.assertEqual((sentence, keywords), (PRESS_AGAIN, {"title": PRESS_AGAIN_TITLE}))
					self.assertNotIn("look", s.statements)
					self.assertIsNone(s.child.inserted)

	def test_a_lot_the_plain_look_does_not_see_the_refusal_names_none_and_no_lot_is_created(self):
		for error in (RECORD_CHANGED, DEADLOCK):
			for at in ("look", "series", "row"):
				with self.subTest(error=error[0], at=at):
					s, sentence, keywords = self.create(error=as_frappe_raises(error), at=at)
					self.assertEqual(sentence, NO_LOT.format(WO))
					self.assertEqual(keywords, {"title": NO_LOT_TITLE})
					self.assertIsNone(s.child.inserted)
					s.f.throw.assert_called_once()
					for word in ("1020", "1213", "Deadlock", "LOTE-"):
						self.assertNotIn(word, sentence)

	def test_the_statements_in_order_and_nothing_retried(self):
		s, _sentence, _keywords = self.create(error=as_frappe_raises(RECORD_CHANGED), at="look")
		# TASKS-446 item B.2: the naming series' row first, then the Work Order's row, then the look
		# TASKS-448 item C.1: no plain look after the refusal
		self.assertEqual(s.statements, ["series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE"])
		s, _sentence, _keywords = self.create(error=as_frappe_raises(RECORD_CHANGED), at="series")
		self.assertEqual(s.statements, ["series FOR UPDATE"])
		s, _sentence, _keywords = self.create(error=as_frappe_raises(RECORD_CHANGED), at="row")
		self.assertEqual(s.statements, ["series FOR UPDATE", "row FOR UPDATE"])

	def test_without_an_error_the_two_locking_reads_and_no_plain_look(self):
		with RefusingSite(error=None, at=None) as s:
			bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(s.statements, ["series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE"])
		s.f.new_doc.assert_called_once()

	def test_no_other_error_of_the_database_is_caught(self):
		others = (
			as_frappe_raises((1205, "Lock wait timeout exceeded; try restarting transaction"), kind=TIMEOUT),
			pymysql.err.OperationalError(2013, "Lost connection to MySQL server during query"),
			RuntimeError("other"),
		)
		for error in others:
			for at in ("look", "series", "row"):
				with self.subTest(error=type(error).__name__, at=at), RefusingSite(error=error, at=at) as s:
					with self.assertRaises(type(error)) as raised:
						bam.create_hierarchy_record("1", work_order=WO)
					self.assertIs(raised.exception, error)
					self.assertNotIn("look", s.statements)  # no plain look
					self.assertIsNone(s.child.inserted)
					s.f.throw.assert_not_called()

	def test_an_error_of_the_insert_is_handed_on_as_it_is(self):
		# on this site Frappe's count of writes cannot be read (the fake's attribute is no number): the insert is
		# not wrapped, and the caller gets the database's own error (TASKS-433: with a count of 0 the whole
		# attempt is made once more, see test_lot_creator_whole_attempt_433)
		error = as_frappe_raises(DEADLOCK)
		with RefusingSite(error=None, at=None) as s:
			s.child.insert = mock.Mock(side_effect=error)
			with self.assertRaises(CONFLICT) as raised:
				bam.create_hierarchy_record("1", work_order=WO)
			self.assertIs(raised.exception, error)
			self.assertEqual(s.statements, ["series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE"])
			s.f.throw.assert_not_called()


# ---- site run of TASKS-427, defect 3b: a refused look when nobody holds the Work Order's Lot ---------------
# With `innodb_snapshot_isolation` on, the look for the Work Order's Lot (a locking read that walks the whole lot
# table) is refused with 1020 as soon as ANY lot record was committed by another request after this request's
# first read. The plain look then sees no Lot: the locking sequence is made once more, and only when this
# request had written nothing before (the database has undone its whole transaction).
#
# TASKS-433 (fix after the two-session probe): the second attempt is now the WHOLE attempt (the insert
# included, see test_lot_creator_whole_attempt_433), and it begins with `frappe.db.rollback()`. What these
# tests pinned for a refusal at the two locking reads still holds; what changed in them:
#   * "rollback" stands in the statements, between the two attempts and after a second refusal;
#   * a second refusal at a locking read is followed by the plain look as well (it is the same attempt code);
#   * Frappe's transaction control must be ours (`_disable_transaction_control` an integer 0).

ALREADY = "Work Order {0} already has a Lot: {1}. Open that Lot, or add a Sub-lot under it."
#: TASKS-437 item D.1: the naming series' row is locked; since TASKS-446 item B.2 (decision 569) FIRST, then the Work
#: Order's row, then the look
#: TASKS-448 item C.1 (decision 578): no plain look after a refusal any more (it followed each refused sequence)
FIRST_THREE = ["series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE"]
TWICE = [*FIRST_THREE, "rollback", "series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE"]
#: both attempts refused at the look: Frappe's rollback follows the second refusal too
TWICE_REFUSED = [*TWICE, "rollback"]


class TryAgainSite(Site):
	"""The creator's site with a database that refuses locking reads attempt by attempt.
	`refused`: for the 1st, 2nd, ... locking sequence, where the database refuses it: "row" (the Work Order's
	row), "series insert" (the naming series' row inserted if missing, TASKS-438 item E.4), "series" (that row
	locked, TASKS-437 item D.1), "look" (the look for its Lot) or None
	(answered); past its end every sequence is answered.
	`plain`: the Lot the plain look sees; `under_lock`: the Lot a locking look after the first sequence sees.
	`writes`: Frappe's count of the transaction's writes as this request finds it (`...` = not set: the
	fake's attribute is then no number). `second_row`: the Work Order's row as the second sequence reads it
	(None: it is gone). `control`: Frappe's switch `frappe.db._disable_transaction_control` (0: commits and
	rollbacks are ours; `...` = not set). `frappe.db.rollback()` is listed in `statements` and in `events`."""

	def __init__(
		self,
		refused=("look",),
		plain=None,
		under_lock=None,
		writes=0,
		error=None,
		second_row=...,
		control=0,
		**kw,
	):
		super().__init__(work_orders=work_order(), **kw)
		self.refused, self.plain, self.under_lock, self.second_row = refused, plain, under_lock, second_row
		self.error = error or as_frappe_raises(RECORD_CHANGED)
		self.errors = {}
		self.sequence = 0
		self.statements = []
		self.f.QueryDeadlockError, self.f.QueryTimeoutError = CONFLICT, TIMEOUT
		if writes is not ...:
			self.f.db.transaction_writes = writes
		if control is not ...:
			self.f.db._disable_transaction_control = control
		self.rollbacks = []  # the keyword arguments of each `frappe.db.rollback`
		self.f.db.rollback.side_effect = self.rollback

	def rollback(self, *args, **kw):
		assert not args, args
		self.rollbacks.append(kw)
		self.statements.append("rollback")
		self.events.append(("rollback",))
		# the database undoes the transaction: a series row it inserted is gone again, and Frappe's count is 0
		self.series_row = self.series_row_at_start
		if type(self.f.db.transaction_writes) is int:
			self.f.db.transaction_writes = 0

	def refuses(self, what):
		at = self.refused[self.sequence - 1] if self.sequence <= len(self.refused) else None
		if at == what:
			raise self.errors.get(self.sequence, self.error)

	def get_value(self, doctype, name, fields, as_dict=False, for_update=False):
		if for_update:
			self.statements.append("row FOR UPDATE")
			self.refuses("row")
			if self.sequence > 1 and self.second_row is not ...:
				if self.second_row is None:
					self.work_orders.pop(name, None)
				else:
					self.work_orders[name].update(self.second_row)
		return super().get_value(doctype, name, fields, as_dict=as_dict, for_update=for_update)

	def sql(self, query, values=None, **kw):
		if "`tabSeries`" in query:
			# TASKS-437 item D.1: the naming series' row; since TASKS-446 item B.2 before the Work Order's row;
			# TASKS-438 item E.4: inserted if missing just before ("series insert": listed only on a site that asks)
			answer = self.series(query, values)
			if query == bam.SERIES_ROW_INSERT_IF_MISSING:
				# TASKS-446 item B.2: the first statement of every locking sequence
				self.sequence += 1
				if self.insert_events:
					self.statements.append("series insert")
				self.refuses("series insert")
				if type(self.f.db.transaction_writes) is int:
					self.f.db.transaction_writes += 1  # Frappe counts it: it begins with INSERT
				return answer
			self.statements.append("series FOR UPDATE")
			self.refuses("series")
			return answer
		if OLDER_FIELD_ONLY in query:
			return RefusingSite.older_field_only(query, values)
		RefusingSite.assertions(query, values)
		if "FOR UPDATE" not in query:
			self.statements.append("look")
			return [[self.plain]] if self.plain else []
		self.statements.append("look FOR UPDATE")
		self.refuses("look")
		return [[self.under_lock, None]] if self.under_lock and self.sequence > 1 else []


class TestTheCreatorTriesOnceMoreWhenNobodyHoldsTheLot(unittest.TestCase):
	def refused(self, **kw):
		with TryAgainSite(**kw) as s:
			try:
				bam.create_hierarchy_record("1", work_order=WO)
			except Refused:
				return s, s.f.throw.call_args.args[0], s.f.throw.call_args.kwargs
		raise AssertionError(f"a Lot was created: {s.statements}")

	def assert_no_lot(self, s):
		# TASKS-437 item D.1: a new document is built before each look (its naming series' row is locked
		# first); refused, it is dropped, never inserted
		self.assertIsNone(s.child.inserted)
		s.f.throw.assert_called_once()

	def test_an_unrelated_commit_refuses_the_look_and_the_lot_is_created_all_the_same(self):
		for error in (RECORD_CHANGED, DEADLOCK):
			for at, statements, built in (
				("look", TWICE, 2),
				("series", ["series FOR UPDATE", *TWICE[3:]], 2),
				("row", ["series FOR UPDATE", "row FOR UPDATE", *TWICE[3:]], 2),
			):
				with self.subTest(error=error[0], at=at):
					with TryAgainSite(refused=(at,), error=as_frappe_raises(error)) as s:
						out = bam.create_hierarchy_record("1", work_order=WO)
					self.assertEqual(out, {"name": "LOTE-NEW", "level": "1"})
					self.assertEqual(s.statements, statements)
					s.f.throw.assert_not_called()
					# TASKS-437 item D.1: one new document per attempt (since TASKS-446 item B.2 it is built first,
					# for its naming series' row); one insert, of the last one
					self.assertEqual(s.f.new_doc.call_args_list, [mock.call("Batch AMB")] * built)
					self.assertEqual(s.events.count(("new", "Batch AMB")), built)
					self.assertIsNotNone(s.child.inserted)
					self.assertEqual((s.child.custom_batch_level, s.child.work_order_ref), ("1", WO))

	def test_the_same_record_as_without_the_error(self):
		def made(s):
			c = s.child
			return (c.custom_batch_level, c.is_group, c.work_order_ref, c.item_to_manufacture, c.company)

		with Site(work_orders=work_order()) as plain:
			expected = bam.create_hierarchy_record("1", work_order=WO)
		with TryAgainSite() as s:
			self.assertEqual(bam.create_hierarchy_record("1", work_order=WO), expected)
		self.assertEqual(made(s), made(plain))

	def test_a_lot_a_plain_look_would_see_is_never_named(self):
		# TASKS-448 item C.1 (decision 578): until then the plain look named "LOTE-FIRST" here. Now: safe to try
		# again, the second attempt looks UNDER LOCK (here it finds none, and the Lot is made); not safe, the
		# sentence that asks to press again, naming nothing
		with TryAgainSite(plain="LOTE-FIRST", writes=0) as s:
			self.assertEqual(
				bam.create_hierarchy_record("1", work_order=WO), {"name": "LOTE-NEW", "level": "1"}
			)
		self.assertEqual(s.statements, TWICE)
		s, sentence, keywords = self.refused(plain="LOTE-FIRST", writes=3)
		self.assertEqual((sentence, keywords), (PRESS_AGAIN, {"title": PRESS_AGAIN_TITLE}))
		self.assertNotIn("LOTE-FIRST", sentence)
		self.assertEqual(s.statements, FIRST_THREE)
		self.assert_no_lot(s)

	def test_a_lot_the_second_locking_look_finds_is_not_named_after_a_conflict(self):
		# TASKS-450 item D.2 (decision 590 d): until then it was named here; after a refusal of the database the
		# answer is only "press again", and the second attempt is rolled back as a refused one
		s, sentence, keywords = self.refused(under_lock="LOTE-FIRST")
		self.assertEqual(sentence, NO_LOT.format(WO))
		self.assertEqual(keywords, {"title": NO_LOT_TITLE})
		self.assertNotIn("LOTE-FIRST", sentence)
		self.assertEqual(s.statements, [*TWICE, "rollback"])
		self.assertIsNone(s.child.inserted)
		# the look's own refusal is made, then taken back with the attempt (its message too: with Frappe's real
		# message log in test_no_names_after_a_conflict_450); the answer is the last one
		self.assertEqual(s.f.throw.call_count, 2)

	def test_a_second_attempt_refused_again_the_sentence_that_names_no_lot_and_no_third(self):
		for error in (RECORD_CHANGED, DEADLOCK):
			for second, statements in (("look", TWICE_REFUSED), ("row", [*TWICE[:6], "rollback"])):
				with self.subTest(error=error[0], second=second):
					# the database would answer a third sequence: none is asked
					s, sentence, keywords = self.refused(
						refused=("look", second, None), error=as_frappe_raises(error)
					)
					self.assertEqual(sentence, NO_LOT.format(WO))
					self.assertEqual(keywords, {"title": NO_LOT_TITLE})
					self.assertEqual(s.statements, statements)
					self.assertEqual(s.sequence, 2)
					self.assertEqual(s.rollbacks, [{}, {}])  # a whole rollback each time, no savepoint
					self.assert_no_lot(s)

	def test_a_database_that_refuses_every_time_is_asked_twice(self):
		s, sentence, _keywords = self.refused(refused=("look",) * 9)
		self.assertEqual(sentence, NO_LOT.format(WO))
		self.assertEqual((s.sequence, s.statements), (2, TWICE_REFUSED))
		s, _sentence, _keywords = self.refused(refused=("row",) * 9)
		self.assertEqual(
			(s.sequence, s.statements),
			(2, [*["series FOR UPDATE", "row FOR UPDATE", "rollback"] * 2]),
		)

	def test_earlier_writes_in_the_transaction_no_second_attempt(self):
		# the database has undone them with the rest: to carry on would lose them without a word
		for writes in (1, 2, 200):
			for at, statements in (
				("look", FIRST_THREE),
				("row", ["series FOR UPDATE", "row FOR UPDATE"]),
			):
				with self.subTest(writes=writes, at=at):
					s, sentence, keywords = self.refused(refused=(at, None), writes=writes)
					self.assertEqual(sentence, NO_LOT.format(WO))
					self.assertEqual(keywords, {"title": NO_LOT_TITLE})
					self.assertEqual(s.statements, statements)
					self.assertEqual(s.rollbacks, [])  # the caller's transaction is not ended here
					self.assert_no_lot(s)

	def test_a_count_that_cannot_be_read_no_second_attempt(self):
		for writes in (..., None, "0", "", 0.0, False, True, -1, [], mock.Mock()):
			with self.subTest(writes=repr(writes)):
				s, sentence, _keywords = self.refused(refused=("look", None), writes=writes)
				self.assertEqual(sentence, NO_LOT.format(WO))
				self.assertEqual(s.statements, FIRST_THREE)
				self.assert_no_lot(s)

	def test_no_database_object_no_second_attempt(self):
		with site() as f:
			for db in (None, object()):
				f.db = db
				self.assertIs(bam._nothing_written_in_this_transaction(), False)
			f.db = mock.Mock(transaction_writes=0)
			self.assertIs(bam._nothing_written_in_this_transaction(), True)
			f.db.transaction_writes = 1
			self.assertIs(bam._nothing_written_in_this_transaction(), False)

	def test_the_count_is_read_before_the_first_locking_read(self):
		# a count of 0 before, another figure once the locking reads began: what counts is before
		with TryAgainSite() as s:
			s.on_lock = lambda site_: setattr(site_.f.db, "transaction_writes", 5)
			bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(s.statements, TWICE)
		# and the other way round: writes before, a count of 0 afterwards (the database undid them)
		with TryAgainSite(writes=4) as s, self.assertRaises(Refused):
			s.on_lock = lambda site_: setattr(site_.f.db, "transaction_writes", 0)
			bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(s.statements, FIRST_THREE)
		self.assertEqual(s.f.throw.call_args.args[0], NO_LOT.format(WO))

	def test_the_timeout_class_and_other_errors_are_not_caught_at_the_second_attempt_either(self):
		others = (
			as_frappe_raises((1205, "Lock wait timeout exceeded; try restarting transaction"), kind=TIMEOUT),
			pymysql.err.OperationalError(2013, "Lost connection to MySQL server during query"),
			RuntimeError("other"),
		)
		for error in others:
			for second in ("look", "row"):
				with self.subTest(error=type(error).__name__, second=second):
					with TryAgainSite(refused=("look", second)) as s:
						s.errors[2] = error
						with self.assertRaises(type(error)) as raised:
							bam.create_hierarchy_record("1", work_order=WO)
						self.assertIs(raised.exception, error)
						self.assertEqual(s.sequence, 2)
						self.assertIsNone(s.child.inserted)
						s.f.throw.assert_not_called()
			with self.subTest(error=type(error).__name__, first=True), TryAgainSite(error=error) as s:
				with self.assertRaises(type(error)):
					bam.create_hierarchy_record("1", work_order=WO)
				self.assertEqual(
					s.statements, ["series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE"]
				)  # no plain look, no retry
				self.assertIsNone(s.child.inserted)

	def test_the_work_order_is_judged_again_under_the_second_lock(self):
		# what was read before the error is older than the error: the second sequence reads the row again
		changed = (
			(
				{"docstatus": 2, "status": "Cancelled"},
				f"Work Order {WO} is cancelled: no Lot is created from it.",
			),
			({"status": "Stopped"}, f"Work Order {WO} is Stopped: no Lot is created from it."),
			({"status": "Closed"}, f"Work Order {WO} is Closed: no Lot is created from it."),
			({"docstatus": 0}, f"Work Order {WO} is a draft: submit it before a Lot is created from it."),
			(None, f"Work Order {WO} does not exist."),
		)
		for second_row, expected in changed:
			with self.subTest(second_row=second_row):
				s, sentence, _keywords = self.refused(second_row=second_row)
				self.assertEqual(sentence, expected)
				# no look, no Lot
				self.assertEqual(
					s.statements, [*FIRST_THREE, "rollback", "series FOR UPDATE", "row FOR UPDATE"]
				)
				self.assert_no_lot(s)

	def test_the_lot_carries_what_the_second_read_of_the_work_order_says(self):
		with TryAgainSite(second_row={"production_item": "0999", "status": "In Process"}) as s:
			bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(s.child.item_to_manufacture, "0999")

	def test_the_second_sequence_locks_the_row_before_it_looks(self):
		with TryAgainSite() as s:
			bam.create_hierarchy_record("1", work_order=WO)
		lock, look, new = ("lock", "Work Order", WO), ("lot of", WO), ("new", "Batch AMB")
		series = ("lock", "Series", frappes_key())  # TASKS-437 item D.1
		# this double's `sql` lists statements, not events (but for the series' row)
		# TASKS-446 item B.2: the new document (for its series' key), its series row, then the Work Order's row
		self.assertEqual(s.events, [new, series, lock, ("rollback",), new, series, lock])
		self.assertEqual(s.statements[-3:], ["series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE"])
		self.assertNotIn(look, s.events)

	def test_without_an_error_nothing_changes(self):
		for writes in (0, 5, ...):
			with self.subTest(writes=writes), TryAgainSite(refused=(), writes=writes) as s:
				bam.create_hierarchy_record("1", work_order=WO)
				self.assertEqual(s.statements, ["series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE"])
				s.f.new_doc.assert_called_once()

	def test_the_fence_makes_no_second_locking_attempt(self):
		# the fence runs inside a save, where earlier writes are normal: it is not changed
		with refusing(as_frappe_raises(RECORD_CHANGED)) as f:
			f.db.transaction_writes = 0
			with self.assertRaises(Refused):
				bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW")
			self.assertEqual(["FOR UPDATE" in query for query, _values in f.fence], [True])
		self.assertNotIn(
			"_nothing_written_in_this_transaction", inspect.getsource(bam._enforce_l1_golden_fence)
		)
		users = [
			name
			for name, fn in inspect.getmembers(bam, inspect.isfunction)
			if fn.__module__ == bam.__name__
			and name != "_nothing_written_in_this_transaction"
			and "_nothing_written_in_this_transaction(" in inspect.getsource(fn)
		]
		# TASKS-438 item E.3: the two conditions are read in one function, by the creator and by the hierarchy
		# button's child and "Duplicate Batch", each at its own entry; never by the fence
		self.assertEqual(users, ["_may_make_it_once_more"])
		readers = [
			name
			for name, fn in inspect.getmembers(bam, inspect.isfunction)
			if fn.__module__ == bam.__name__
			and "_may_make_it_once_more()" in "".join(inspect.getsource(fn).split('"""')[2:])
		]
		self.assertEqual(
			readers,
			["create_child_batch", "create_lot_from_work_order", "duplicate_batch", "duplicate_child"],
		)


class TestWhatTheFrameworkCountsAsAWrite(unittest.TestCase):
	"""What the second attempt's condition rests on, run against Frappe 16.17.5's own
	`Database.check_transaction_status` (no database needed: it only reads the statement's first word)."""

	def setUp(self):
		try:
			from frappe.database import database as dbmod
		except Exception as error:
			self.skipTest(f"frappe's database layer cannot be imported: {error}")
		self.dbmod = dbmod
		patch = mock.patch.object(dbmod.frappe, "conf", real_frappe._dict(), create=True)
		patch.start()
		self.addCleanup(patch.stop)
		self.db = mock.Mock(
			spec=["transaction_writes", "MAX_WRITES_PER_TRANSACTION", "check_implicit_commit"]
		)
		self.db.transaction_writes, self.db.MAX_WRITES_PER_TRANSACTION = 0, 200_000

	def run_(self, *statements):
		for statement in statements:
			self.dbmod.Database.check_transaction_status(self.db, statement)
		return self.db.transaction_writes

	def test_a_new_connection_object_starts_at_0(self):
		self.assertIn("self.transaction_writes = 0", inspect.getsource(self.dbmod.Database.__init__))

	def test_reads_and_locking_reads_are_not_counted(self):
		look = "SELECT name FROM `tabBatch AMB` WHERE work_order_ref = %s ORDER BY creation ASC LIMIT 1"
		self.assertEqual(self.run_(look, look + "\n           FOR UPDATE", "select 1 for update"), 0)

	def test_each_insert_update_and_delete_is_counted(self):
		self.assertEqual(self.run_("insert into `tabX` values (1)"), 1)
		self.assertEqual(self.run_("UPDATE `tabX` set a = 1", "  delete from `tabX`"), 3)

	def test_a_commit_and_a_rollback_set_it_back_to_0(self):
		for end in ("commit", "rollback", "commit and chain", "ROLLBACK AND CHAIN"):
			with self.subTest(end=end):
				self.assertEqual(self.run_("insert into `tabX` values (1)"), 1)
				self.assertEqual(self.run_(end), 0)

	def test_what_the_count_does_not_see(self):
		# written down in `_nothing_written_in_this_transaction`: a caller must not rely on the count for these
		self.assertEqual(
			self.run_("replace into `tabX` values (1)", "call p()", "/* x */ update `tabX` set a=1"), 0
		)
		self.assertEqual(
			self.run_("insert into `tabX` values (1)", "savepoint s", "rollback to savepoint s"), 0
		)

	def test_the_function_reads_that_attribute_and_only_an_integer_0_passes(self):
		with site() as f:
			f.db = self.db
			self.assertIs(bam._nothing_written_in_this_transaction(), True)
			self.run_("update `tabX` set a = 1")
			self.assertIs(bam._nothing_written_in_this_transaction(), False)
			self.run_("commit")
			self.assertIs(bam._nothing_written_in_this_transaction(), True)


class TestTheTwoSentencesAreInSpanishToo(unittest.TestCase):
	def test_each_has_its_row_with_the_same_placeholders(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		for text in (PRESS_AGAIN, PRESS_AGAIN_TITLE, SAVE_AGAIN, SAVE_AGAIN_TITLE):
			self.assertIn(text, shipped)
			self.assertNotEqual(shipped[text], text)
			self.assertEqual(shipped[text].count("{0}"), text.count("{0}"))
		# TASKS-448 item C.1: the fence and the creator use the two shared sentences, and have none of their own
		fence = inspect.getsource(bam._enforce_l1_golden_fence)
		self.assertIn("_refuse_insert_refused_by_the_database(said_before", fence)
		self.assertIn("_refuse_save_refused_by_the_database(said_before", fence)
		self.assertNotIn("Lot number in use", fence)
		creator = inspect.getsource(bam.create_lot_from_work_order).split('"""')[2]
		self.assertIn("_refuse_insert_refused_by_the_database(said_before", creator)
		self.assertNotIn("No Lot was created", creator)


if __name__ == "__main__":
	unittest.main()
