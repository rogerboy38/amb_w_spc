# TASKS-448 second read, findings 1 and 5 (lot app, DB-free).
#
#   Finding 1: the mark by which "Duplicate Batch" makes a Lot copy wait for its Work Order
#   (`LOT_COPY_WAITS_FOR_ITS_WORK_ORDER`) lives only during the copy's insert. Any LATER server save of the copy
#   that named no Work Order (a Quality Hold, an API write: the Work Order is mandatory only on the desk form) ran
#   the minter with no Work Order, so with its fallback consecutive "001": refused by the golden number fence when
#   that number was held (the hold failed), or kept for good when it was free. Now, at the SAVE of a STORED Lot
#   whose stored number is empty and which names no Work Order, nothing is minted and the title stays empty
#   (`_lot_number_waits_at_this_save`); an INSERT is minted as before (a purchase receipt's Lot); a later save that
#   names a Work Order mints by the minter's rules.
#
#   Finding 5: a number minted at the save of a STORED record, refused by the database at the fence's locking
#   read, gets the "save again" sentence (`at_a_save`), not the insert's "press again".
#
# Every number here is invented: item "9999", mint year "99", plant "9".
#
# Run: python -m unittest amb_w_spc.tests.test_lot_number_waits_at_a_save_448   (no site needed)

import contextlib
import unittest
from unittest import mock

from amb_w_spc.sfc_manufacturing import golden_number as gn
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_child_copy_is_a_sibling_427 import SavingWorld, tree
from amb_w_spc.tests.test_duplicate_lot_refused_426 import site
from amb_w_spc.tests.test_fence_and_index_427 import (
	PRESS_AGAIN,
	PRESS_AGAIN_TITLE,
	RECORD_CHANGED,
	SAVE_AGAIN,
	SAVE_AGAIN_TITLE,
	as_frappe_raises,
	refusing,
)
from amb_w_spc.tests.test_lot_quality import Refused
from amb_w_spc.tests.test_stored_number_kept_426 import Lot, Plain, one_save

ITEM = "9999"
#: what the minter makes of ITEM at plant "9" in year "99": with no Work Order (its fallback consecutive "001"),
#: and from WORK_ORDER (its counter "999")
FALLBACK = "9999001999"
WORK_ORDER = "WO-TEST-99999"
FROM_THE_WORK_ORDER = "9999999999"
#: the fence's refusal of a number minted here that another Lot holds
HELD_BY_ANOTHER = "CANNOT CREATE — golden number {0} already identifies lot"


@contextlib.contextmanager
def lots(held=(FALLBACK,)):
	"""The fence's site (`held`: the numbers another Lot holds), the projection switch off, the mint year "99"."""
	with site(held=held) as f, mock.patch.object(gn, "mint_year_yy", lambda: "99"):
		yield f


def the_copy():
	"""The row "Duplicate Batch" of a Lot stored: no number, no title, no Work Order (TASKS-448 item C.2)."""
	with SavingWorld(*tree()) as world:
		made = dict(world.lots[bam.duplicate_batch("LOT-1")])
	for fieldname in (*bam.LOT_IDENTITY_FIELDS, "work_order_ref", "work_order"):
		assert not made.get(fieldname), fieldname
	return dict(made, item_to_manufacture=ITEM, production_plant_name="9")


def stored(**fields):
	"""The copy as a STORED Lot at a later save: its stored row has no number."""
	return Lot(new=False, **dict(the_copy(), **fields))


def as_an_insert(doc):
	doc.__dict__["_new"] = True
	doc.__dict__["_before"] = None
	return doc


class TestAServerSaveOfTheCopyWithNoWorkOrder(unittest.TestCase):
	"""The reviewer's scenario: a Quality Hold (`lot_quality._set` -> `doc.save()`) on the copy before anyone chose
	its Work Order. The fallback number is held by another Lot."""

	def test_no_number_no_title_and_no_refusal_of_the_fence(self):
		doc = stored(quality_status="On Hold")
		with lots() as f:
			one_save(doc)  # the controller's validate and before_save, and both hooks, in Frappe's order
		f.throw.assert_not_called()
		self.assertEqual(f.fence, [])  # nothing minted, so nothing asked
		for fieldname in bam.LOT_IDENTITY_FIELDS:
			if fieldname != "batch_id":  # its own rule (`_own_batch_id`), not the minter's
				self.assertFalse(getattr(doc, fieldname), fieldname)

	def test_the_instrument_the_same_record_at_an_insert_mints_the_fallback_and_the_fence_refuses_it(self):
		# what that save did before this rule: minted from no Work Order, the held "001" number
		with lots() as f, self.assertRaises(Refused):
			as_an_insert(stored()).set_batch_naming()
		self.assertTrue(
			f.throw.call_args.args[0].startswith(HELD_BY_ANOTHER.format(FALLBACK)), f.throw.call_args.args[0]
		)
		self.assertEqual([values[0] for _query, values in f.fence], [FALLBACK])

	def test_saved_again_and_again_it_keeps_waiting(self):
		doc = stored()
		with lots(held=()) as f:
			for _ in range(3):
				one_save(doc)
				doc.__dict__["_before"] = {
					"custom_batch_level": "1",
					"custom_golden_number": doc.custom_golden_number,
				}
		self.assertFalse(doc.custom_golden_number)
		self.assertFalse(doc.title)
		self.assertEqual(f.fence, [])

	def test_the_hooks_on_a_record_loaded_without_the_class(self):
		for exists in (False, True):
			with self.subTest(stored_row_read_again=exists), lots() as f:
				doc = Plain(**the_copy())  # a stored record: its stored row has no number
				f.db.exists.return_value = exists
				bam.batch_amb_validate(doc)
				bam.batch_amb_before_save(doc)
				f.throw.assert_not_called()
				self.assertEqual(f.fence, [])
				self.assertFalse(doc.custom_golden_number)
				self.assertFalse(doc.title)
				# judged on the record as sent: the copy read again from the table (no record "as stored when the
				# save began") is not read at all
				f.get_doc.assert_not_called()


class TestALaterSaveThatNamesAWorkOrder(unittest.TestCase):
	def test_mints_by_the_minters_rules_and_the_title_follows(self):
		for make in (
			lambda: stored(work_order_ref=WORK_ORDER),
			lambda: Plain(**dict(the_copy(), work_order_ref=WORK_ORDER)),
		):
			doc = make()
			with self.subTest(doc=type(doc).__name__), lots() as f:
				if isinstance(doc, Lot):
					one_save(doc)
				else:
					bam.batch_amb_validate(doc)
					bam.batch_amb_before_save(doc)
				f.throw.assert_not_called()
				self.assertEqual(doc.custom_golden_number, FROM_THE_WORK_ORDER)
				self.assertEqual(doc.title, FROM_THE_WORK_ORDER)
				self.assertEqual(
					[values[0] for _query, values in f.fence], [FROM_THE_WORK_ORDER] * len(f.fence)
				)
				self.assertTrue(f.fence)

	def test_its_number_is_judged_by_the_fence(self):
		with lots(held=(FROM_THE_WORK_ORDER,)) as f, self.assertRaises(Refused):
			stored(work_order_ref=WORK_ORDER).set_batch_naming()
		self.assertTrue(
			f.throw.call_args.args[0].startswith(HELD_BY_ANOTHER.format(FROM_THE_WORK_ORDER)),
			f.throw.call_args.args[0],
		)


class TestWhatIsNotTouched(unittest.TestCase):
	def test_an_insert_with_no_work_order_is_minted_as_before(self):
		# a purchase receipt's Lot, a Lot sent by the API: minted at the insert from no Work Order, as before
		for doc in (as_an_insert(stored()), as_an_insert(Plain(**the_copy()))):
			with self.subTest(doc=type(doc).__name__), lots(held=()) as f:
				if isinstance(doc, Lot):
					doc.set_batch_naming()
				else:
					bam._run_golden_number_logic(doc)
				f.throw.assert_not_called()
				self.assertEqual(doc.custom_golden_number, FALLBACK)

	def test_a_stored_lot_whose_number_this_save_empties_is_minted_as_before(self):
		# only a STORED number that is empty makes the number wait
		for doc in (stored(), Plain(**the_copy())):
			doc.__dict__["_before"] = {"custom_batch_level": "1", "custom_golden_number": "9999999903"}
			with self.subTest(doc=type(doc).__name__), lots(held=()) as f:
				if isinstance(doc, Lot):
					doc.set_batch_naming()
				else:
					bam._run_golden_number_logic(doc)
				f.throw.assert_not_called()
				self.assertEqual(doc.custom_golden_number, FALLBACK)

	def test_the_rule_itself(self):
		waits = dict(custom_batch_level="1", item_to_manufacture=ITEM)
		cases = {
			"a stored Lot, no number, no Work Order": (waits, {"custom_golden_number": None}, True),
			"its stored level is empty": (waits, {"custom_batch_level": None}, True),
			"an insert": (waits, None, False),
			"names a Work Order": (dict(waits, work_order_ref=WORK_ORDER), {}, False),
			"names the older Work Order field": (dict(waits, work_order="WO-TEST-OLD"), {}, False),
			"arrives with a number": (dict(waits, custom_golden_number="9999999903"), {}, False),
			"its stored number is there": (waits, {"custom_golden_number": "9999999903"}, False),
			"a stored Sub-lot": (waits, {"custom_batch_level": "2"}, False),
			"a Sub-lot": (dict(waits, custom_batch_level="2"), {}, False),
			"marked Migrated": (dict(waits, custom_batch_origin="Migrated"), {}, False),
			"no item": (dict(waits, item_to_manufacture=None), {}, False),
		}
		for what, (fields, before, expected) in cases.items():
			doc = Plain(**fields)
			doc.__dict__["_before"] = before
			with self.subTest(what):
				self.assertIs(bam._lot_number_waits_at_this_save(doc), expected)


class TestAMintAtTheSaveOfAStoredRecordSaysSaveAgain(unittest.TestCase):
	"""Finding 5: the minter tells the fence that the number is minted at the save of a stored record
	(`at_a_save`), so a refusal of the database at the fence's locking read asks to SAVE again."""

	def refused(self, run):
		with refusing(as_frappe_raises(RECORD_CHANGED), held=()) as f, self.assertRaises(Refused):
			run()
		self.assertEqual(len(f.fence), 1)  # the locking read only
		return f.throw.call_args.args[0], f.throw.call_args.kwargs

	def test_the_controller_and_the_mirror_at_a_save(self):
		doc = stored(work_order_ref=WORK_ORDER)
		self.assertEqual(self.refused(doc.set_batch_naming), (SAVE_AGAIN, {"title": SAVE_AGAIN_TITLE}))
		self.assertIsNone(doc.custom_golden_number)
		plain = Plain(**dict(the_copy(), work_order_ref=WORK_ORDER))  # no `is_new`: a stored record
		self.assertEqual(
			self.refused(lambda: bam._run_golden_number_logic(plain)),
			(SAVE_AGAIN, {"title": SAVE_AGAIN_TITLE}),
		)
		self.assertIsNone(plain.custom_golden_number)

	def test_at_an_insert_press_again(self):
		doc = as_an_insert(stored(work_order_ref=WORK_ORDER))
		self.assertEqual(self.refused(doc.set_batch_naming), (PRESS_AGAIN, {"title": PRESS_AGAIN_TITLE}))


if __name__ == "__main__":
	unittest.main()
