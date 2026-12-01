# Review of TASKS-426, findings 8 to 11 and 13, DB-free.
#
#   * finding 8: a NEW level 1 record that arrives with a number another level 1 record holds (the form's own
#     Duplicate of a Lot, an import with a copied number) is refused with a sentence of its own, in Spanish too;
#     a number minted in the save, and a stored record whose number changed, keep the fence's sentence
#   * finding 9: `assign_golden_number_to_batch` hands on a deadlock and a lock wait that ran out; any other
#     fault is still its outcome "error" with an Error Log row
#   * finding 10: the date hold of a release save is asked before the expiry hook's `try`: a fault in it is
#     raised, never logged and passed over; a fault in the derivation is still only logged
#   * the line no test pinned: a release save with no stored row (`get_doc_before_save()` is None) leaves both
#     dates as the document carries them and derives nothing
#
# Run: python -m unittest amb_w_spc.tests.test_review_426_refusals   (no site needed)

import csv
import inspect
import pathlib
import unittest
from unittest import mock

from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests import test_duplicate_lot_refused_426 as fenced
from amb_w_spc.tests import test_lot_dates_426 as dates
from amb_w_spc.tests.test_duplicate_lot_refused_426 import HELD, HOLDER, new_lot
from amb_w_spc.tests.test_lot_quality import Refused
from amb_w_spc.tests.test_lot_quality_hierarchy import Fields
from amb_w_spc.tests.test_review_426_form_title import blank_lot_form, world
from amb_w_spc.tests.test_stored_number_kept_426 import Lot

APP = pathlib.Path(bam.__file__).resolve().parents[3]
ES_CSV = APP / "translations" / "es.csv"
NOT_DUPLICATED = (
	"A Lot cannot be duplicated: lot number {0} already identifies lot record {1}, and one number is one Lot. "
	"Nothing has been written. For a Sub-lot or a Container of that Lot, open {1} and use Create > Lot / Sub-lot "
	"/ Container. A new Lot is made with the same button, from its Work Order."
)
NOT_DUPLICATED_TITLE = "A Lot cannot be duplicated"


def spanish():
	with open(ES_CSV, encoding="utf8", newline="") as f:
		return {line[0]: line[1] for line in csv.reader(f) if line}


class TestALotCannotBeDuplicated(unittest.TestCase):
	def test_a_new_lot_with_a_held_number_gets_its_own_sentence(self):
		doc = new_lot(item_to_manufacture="9907")
		with fenced.site() as f, self.assertRaises(Refused):
			doc.set_batch_naming()
		self.assertEqual(f.throw.call_args.args[0], NOT_DUPLICATED.format(HELD, HOLDER))
		self.assertEqual(f.throw.call_args.kwargs, {"title": NOT_DUPLICATED_TITLE})
		# the record that will not exist is not named; nothing of the minter's vocabulary
		for word in ("LOTE-NEW", "L1 root", "F-0", "CANNOT", "series"):
			self.assertNotIn(word, f.throw.call_args.args[0])
		# the same one locking read, nothing filled
		((query, values),) = f.fence
		self.assertTrue(query.rstrip().endswith("FOR UPDATE"))
		self.assertEqual(values, (HELD, "LOTE-NEW"))
		self.assertIsNone(doc.custom_generated_batch_name)

	def test_the_forms_duplicate_of_a_lot_is_refused_so_with_and_without_the_controller_class(self):
		for controller in (True, False):
			with self.subTest(controller=controller), world(controller=controller) as w:
				source = w.lots["LOT-1"]
				copy = {k: v for k, v in source.items() if k != "name"}
				before = {name: dict(row) for name, row in w.lots.items()}
				with self.assertRaises(Refused):
					w.new(**copy).insert()
				self.assertEqual(w.f.throw.call_args.args[0], NOT_DUPLICATED.format("9907001261", "LOT-1"))
				self.assertEqual(w.lots, before)  # nothing written

	def test_an_import_with_a_copied_number_is_refused_so(self):
		with world() as w, self.assertRaises(Refused):
			w.new(**blank_lot_form(custom_golden_number="9907001261")).insert()
		self.assertEqual(w.f.throw.call_args.args[0], NOT_DUPLICATED.format("9907001261", "LOT-1"))

	def test_a_minted_number_keeps_the_minters_sentence(self):
		# the Work Order gives 9907 001 26 1, which LOT-1 holds: the person duplicated nothing
		for controller in (True, False):
			with self.subTest(controller=controller), world(controller=controller) as w:
				with self.assertRaises(Refused):
					w.new(**blank_lot_form(work_order_ref="MFG-WO-00126")).insert()
				message = w.f.throw.call_args.args[0]
				self.assertTrue(message.startswith("CANNOT CREATE — golden number 9907001261"), message)
				self.assertEqual(w.f.throw.call_args.kwargs, {"title": "Golden Number Collision"})

	def test_a_stored_record_whose_number_changed_keeps_the_fences_sentence(self):
		doc = Lot(custom_golden_number="9907150261")
		doc.custom_golden_number = HELD
		with fenced.site() as f, self.assertRaises(Refused):
			doc.set_batch_naming()
		self.assertTrue(f.throw.call_args.args[0].startswith(f"CANNOT SAVE — golden number {HELD}"))

	def test_the_fence_asked_directly_keeps_its_sentence(self):
		for verb in ("CREATE", "ASSIGN"):
			with self.subTest(verb=verb), fenced.site() as f, self.assertRaises(Refused):
				bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW", verb=verb)
			self.assertTrue(f.throw.call_args.args[0].startswith(f"CANNOT {verb} — "))

	def test_a_free_number_passes(self):
		with fenced.site(held=()) as f:
			bam._enforce_l1_golden_fence(HELD, doc_name="LOTE-NEW", kept=True)
		f.throw.assert_not_called()

	def test_the_sentence_and_its_title_are_in_spanish_too(self):
		source = inspect.getsource(bam._enforce_l1_golden_fence)
		shipped = spanish()
		for text in ("".join(NOT_DUPLICATED), NOT_DUPLICATED_TITLE):
			self.assertIn(f'_("{text}")', source)
			self.assertIn(text, shipped)
			self.assertNotEqual(shipped[text], text)
		for part in ("{0}", "{1}", "Lote / Sub-lote / Contenedor"):
			self.assertIn(part, shipped[NOT_DUPLICATED])
		self.assertEqual(shipped[NOT_DUPLICATED].count("{1}"), 2)


class Deadlock(Exception):
	"""Stands in for `frappe.QueryDeadlockError` (not a ValidationError in Frappe 16.17.5)."""


class LockTimeout(Exception):
	"""Stands in for `frappe.QueryTimeoutError`."""


class TestTheCopierHandsOnALockFailure(unittest.TestCase):
	def assign(self, at, error):
		"""`assign_golden_number_to_batch` on a record with a computed number and no golden number; `error` is
		raised at the fence's locking read ("fence") or at the save ("save")."""
		batch = mock.Mock(
			custom_golden_number="", custom_generated_batch_name=HELD, item_to_manufacture="9907"
		)
		batch.name = "LOTE-TEST-1"
		with fenced.site(held=()) as f:
			f.QueryDeadlockError, f.QueryTimeoutError = Deadlock, LockTimeout
			f.get_doc.return_value = batch
			if at == "fence":
				f.db.sql.side_effect = error
			else:
				batch.save.side_effect = error
			try:
				return bam.assign_golden_number_to_batch("LOTE-TEST-1"), f, batch
			except (Deadlock, LockTimeout) as raised:
				return raised, f, batch

	def test_a_deadlock_or_a_lock_timeout_is_raised_not_turned_into_a_result(self):
		for at in ("fence", "save"):
			for kind in (Deadlock, LockTimeout):
				with self.subTest(at=at, kind=kind.__name__):
					error = kind("1213")
					out, f, _batch = self.assign(at, error)
					self.assertIs(out, error)
					f.log_error.assert_not_called()  # no Error Log row for a request that is rolled back

	def test_any_other_fault_is_still_the_outcome_error_with_its_log_row(self):
		for at in ("fence", "save"):
			with self.subTest(at=at):
				out, f, _batch = self.assign(at, RuntimeError("something else"))
				self.assertEqual((out["outcome"], out["indicator"]), ("error", "red"))
				f.log_error.assert_called_once()

	def test_a_refusal_of_the_fence_is_still_the_outcome_refused_collision(self):
		batch = mock.Mock(
			custom_golden_number="", custom_generated_batch_name=HELD, item_to_manufacture="9907"
		)
		batch.name = "LOTE-TEST-1"
		with fenced.site() as f:
			f.QueryDeadlockError, f.QueryTimeoutError = Deadlock, LockTimeout
			f.get_doc.return_value = batch
			out = bam.assign_golden_number_to_batch("LOTE-TEST-1")
		self.assertEqual(out["outcome"], "refused_collision")
		batch.save.assert_not_called()

	def test_with_no_fault_it_assigns(self):
		out, _f, batch = self.assign("save", None)
		self.assertEqual(out["outcome"], "assigned")
		batch.save.assert_called_once()


def release_flags():
	"""What the writer puts on a document for the length of a release save (`LotTable.save` with `release`)."""
	return {lq.WRITER_FLAG: lq._WRITER, lq.RELEASE_FLAG: lq._RELEASE}


class TestTheHoldOfAReleaseSaveIsNeverPassedOver(unittest.TestCase):
	def lot(self, **stored):
		return dates.Lot(work_order={"actual_start_date": dates.d("2026-11-25")}, **stored)

	def test_a_fault_in_the_hold_is_raised_not_logged(self):
		lot = self.lot(wo_start_date=dates.d("2026-11-18"), expiry_date=dates.d("2028-11-17"))
		fault = mock.patch.object(bam, "_hold_dates_in_release_save", side_effect=RuntimeError("hold"))
		with dates.bench() as f, fault:
			with self.assertRaises(RuntimeError):
				lot.save()
			f.log_error.assert_not_called()
		self.assertEqual(lot.saves, 0)  # the save did not go on: nothing was written
		self.assertEqual(lot.stored["wo_start_date"], dates.d("2026-11-18"))

	def test_a_fault_while_the_stored_dates_are_put_back_is_raised_too(self):
		lot = self.lot(wo_start_date=dates.d("2026-11-18"))
		lot.flags = release_flags()
		with dates.bench() as f, mock.patch.object(dates.Row, "get", side_effect=RuntimeError("row")):
			with self.assertRaises(RuntimeError):
				lot.save()
			f.log_error.assert_not_called()
		self.assertEqual(lot.stored["wo_start_date"], dates.d("2026-11-18"))

	def test_a_fault_in_the_derivation_is_still_only_logged(self):
		lot = self.lot()
		with (
			dates.bench() as f,
			mock.patch.object(bam, "compute_batch_expiry", side_effect=RuntimeError("x")),
		):
			lot.save()
			f.log_error.assert_called_once()
		self.assertEqual(lot.saves, 1)
		self.assertEqual(lot.stored["wo_start_date"], dates.d("2026-11-25"))  # an ordinary save: it follows

	def test_the_hold_is_asked_once_and_before_anything_is_derived(self):
		lot = self.lot(wo_start_date=dates.d("2026-11-18"))
		lot.flags = release_flags()
		with dates.bench() as f, mock.patch.object(bam, "compute_batch_expiry") as compute:
			lot.save()
			compute.assert_not_called()
			f.msgprint.assert_not_called()
		self.assertEqual(lot.stored["wo_start_date"], dates.d("2026-11-18"))


class TestAReleaseSaveWithNoStoredRow(unittest.TestCase):
	"""`get_doc_before_save()` is None: an insert, or a document that cannot say."""

	def hook(self, doc):
		with dates.bench() as f:
			held = bam._hold_dates_in_release_save(doc)
			bam.batch_amb_expiry_hook(doc)
		return held, f

	def test_both_dates_stay_as_the_document_carries_them_and_nothing_is_derived(self):
		for carried in (
			{
				"wo_start_date": dates.d("2026-11-20")
			},  # a start and a shelf life: an ordinary save would derive
			{"wo_start_date": dates.d("2026-11-20"), "expiry_date": dates.d("2028-06-30")},
			{},
		):
			lot = dates.Lot(**carried)
			lot.flags = release_flags()
			self.assertIsNone(lot.get_doc_before_save())
			with self.subTest(carried=carried):
				held, f = self.hook(lot)
				self.assertIs(held, True)
				for fieldname in dates.DATES:
					self.assertEqual(lot.fields.get(fieldname), carried.get(fieldname), fieldname)
				f.log_error.assert_not_called()
				f.msgprint.assert_not_called()
				f.db.get_value.assert_not_called()  # no shelf life was read

	def test_a_document_that_cannot_say_is_read_the_same_way(self):
		doc = Fields(wo_start_date=dates.d("2026-11-20"), item_to_manufacture="9907")
		doc.flags = release_flags()
		held, f = self.hook(doc)
		self.assertIs(held, True)
		self.assertEqual((doc.wo_start_date, doc.expiry_date), (dates.d("2026-11-20"), None))
		f.log_error.assert_not_called()

	def test_the_same_record_in_an_ordinary_save_derives(self):
		# the control: without the release marker the expiry is derived from that start
		lot = dates.Lot(wo_start_date=dates.d("2026-11-20"))
		held, _f = self.hook(lot)
		self.assertIs(held, False)
		self.assertEqual(lot.fields["expiry_date"], dates.d("2028-11-19"))


if __name__ == "__main__":
	unittest.main()
