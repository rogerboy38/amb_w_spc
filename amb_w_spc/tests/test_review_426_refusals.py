# Review of TASKS-426, findings 8 to 11 and 13, DB-free.
#
#   * finding 8: a NEW level 1 record that arrives with a number another level 1 record holds (the form's own
#     Duplicate of a Lot, an import with a copied number) is refused with a sentence of its own, in Spanish too;
#     a number minted in the save, and a stored record whose number changed, keep the fence's sentence
#   * finding 9: `assign_golden_number_to_batch` hands on a deadlock and a lock wait that ran out; any other
#     fault is still its outcome "error" with an Error Log row
#
# Run: python -m unittest amb_w_spc.tests.test_review_426_refusals   (no site needed)

import csv
import inspect
import pathlib
import unittest
from unittest import mock

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests import test_duplicate_lot_refused_426 as fenced
from amb_w_spc.tests.test_duplicate_lot_refused_426 import HELD, HOLDER, new_lot
from amb_w_spc.tests.test_lot_quality import Refused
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


if __name__ == "__main__":
	unittest.main()
