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
#   * finding 11: the history row of a birth is written with an empty reference and named by the guard after the
#     record is named, by the button and by the hook alike: a name that arrived with the record is not kept
#   * finding 13: the button's insert carries no writer's pass: the guard judges every birth against the birth
#     values, so a status set during the insert is refused by the button as by any other path
#   * finding 7: the docstring of `create_child_batch` no longer says that the fence has no lock
#
# Run: python -m unittest amb_w_spc.tests.test_review_426_refusals   (no site needed)

import csv
import inspect
import pathlib
import unittest
from unittest import mock

from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests import test_child_rules_at_insert_426 as rules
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
			custom_golden_number="",
			custom_generated_batch_name=HELD,
			item_to_manufacture="9907",
			# TASKS-500 item A1, gap 2: the Work Order the mint wrote with the value (FFF "140" = HELD[4:7])
			custom_minted_from_work_order="MFG-WO-14001",
		)
		batch.name = "LOTE-TEST-1"
		# TASKS-500 fix round F4: the mint's recomputation has its own suite (test_lot_stock_batch_500)
		with (
			fenced.site(held=()) as f,
			mock.patch.object(
				bam, "_value_minted_for", side_effect=lambda b, v: bool(b.custom_minted_from_work_order)
			),
		):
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
				if (at, kind) == ("fence", Deadlock):
					continue  # TASKS-448 item C.1: the fence's own refusal, below
				with self.subTest(at=at, kind=kind.__name__):
					error = kind("1213")
					out, f, _batch = self.assign(at, error)
					self.assertIs(out, error)
					f.log_error.assert_not_called()  # no Error Log row for a request that is rolled back

	def test_a_deadlock_at_the_fences_read_is_the_fences_refusal_save_again(self):
		# TASKS-427 item A.8: the fence turns a deadlock of its locking read into its refusal, which the copier
		# answers as "refused_collision"; TASKS-448 item C.1: with no plain look, the sentence "save again"
		out, f, batch = self.assign("fence", Deadlock("1213"))
		self.assertEqual((out["outcome"], out["indicator"]), ("refused_collision", "orange"))
		self.assertEqual(
			f.throw.call_args.args[0],
			"Another lot record was being saved or created at the same moment; save again.",
		)
		self.assertEqual(f.db.sql.call_count, 1)
		batch.save.assert_not_called()
		f.log_error.assert_not_called()

	def test_any_other_fault_is_still_the_outcome_error_with_its_log_row(self):
		for at in ("fence", "save"):
			with self.subTest(at=at):
				out, f, _batch = self.assign(at, RuntimeError("something else"))
				self.assertEqual((out["outcome"], out["indicator"]), ("error", "red"))
				f.log_error.assert_called_once()

	def test_a_refusal_of_the_fence_is_still_the_outcome_refused_collision(self):
		batch = mock.Mock(
			custom_golden_number="",
			custom_generated_batch_name=HELD,
			item_to_manufacture="9907",
			# TASKS-500 item A1, gap 2: the Work Order the mint wrote with the value (FFF "140" = HELD[4:7])
			custom_minted_from_work_order="MFG-WO-14001",
		)
		batch.name = "LOTE-TEST-1"
		with (
			fenced.site() as f,
			mock.patch.object(
				bam, "_value_minted_for", side_effect=lambda b, v: bool(b.custom_minted_from_work_order)
			),
		):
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


class Interfered(rules.World):
	"""The child-rules world, where something sets a field of every new record right after one event's hooks:
	what a hook of another app or a Server Script could do during an insert."""

	def __init__(self, *lots, after=None, change=None):
		super().__init__(*lots)
		self.after, self.change = after, change
		self.flags_seen = []

	def new(self, **fields):
		doc = super().new(**fields)
		doc._between["before_validate"] = lambda d: self.flags_seen.append(dict(d.flags))
		if self.after:
			seen = doc._between.get(self.after)
			doc._between[self.after] = lambda d: (seen and seen(d), d.set(*self.change))
		return doc


# the births that write a history row, and one that writes none
WITH_A_ROW = ("a Sub-lot under a certified Lot", "a Container under a certified Sub-lot")
WITHOUT_A_ROW = "a Sub-lot under a Lot with no certificate"
SERVER_PATHS = (rules.by_the_button, rules.by_a_direct_call)


class TestTheRowOfABirthIsNamedAfterNaming(unittest.TestCase):
	def test_born_leaves_the_reference_empty_whatever_the_document_is_called(self):
		tree, level, parent = rules.CASES["a Container under a certified Sub-lot"]
		rows = {row["name"]: row for row in tree()}
		for name in (None, "SENT-BY-A-CLIENT", "new-batch-amb-xyz"):
			child = rules.Record(None, name=name, custom_batch_level=level, parent_batch_amb=parent)
			child.set("current_plant2", "1 (Mix)")
			child.set("current_item_code", "9907")
			with self.subTest(name=name), rules.World(*tree()):
				self.assertIs(lq.born(child, Fields(**rows[parent])), True)
				(row,) = child.processing_history
				self.assertIsNone(row["batch_reference"])
				self.assertEqual(row["processing_action"], lq.HISTORY_ACTION)

	def test_a_name_that_arrives_with_the_record_is_not_kept_in_its_row(self):
		# an API client or an import file can send a name; the series gives the record another one
		for case in WITH_A_ROW:
			tree, level, parent = rules.CASES[case]
			with self.subTest(case=case), rules.World(*tree()) as w:
				doc = w.new(
					name="SENT-BY-A-CLIENT",
					custom_batch_level=level,
					parent_batch_amb=parent,
					work_order_ref="WO-TEST-001",
				).insert()
				self.assertNotEqual(doc.name, "SENT-BY-A-CLIENT")
				(row,) = w.lots[doc.name]["processing_history"]
				self.assertEqual(row["batch_reference"], doc.name)

	def test_every_path_ends_with_the_records_own_name_in_its_row(self):
		for case in WITH_A_ROW:
			tree, level, parent = rules.CASES[case]
			for path in rules.PATHS:
				with self.subTest(case=case, path=path.__name__), rules.World(*tree()) as w:
					name = path(w, level, parent)
					for doc in w.made:  # the form's Duplicate makes two
						(row,) = w.lots[doc.name]["processing_history"]
						self.assertEqual(row["batch_reference"], doc.name)
					self.assertIn(name, [doc.name for doc in w.made])


class TestTheButtonsInsertIsJudgedLikeAnyOther(unittest.TestCase):
	def test_no_writers_pass_is_up_during_the_insert_only_the_birth_pass(self):
		for case in (*WITH_A_ROW, WITHOUT_A_ROW):
			tree, level, parent = rules.CASES[case]
			for path in SERVER_PATHS:
				with self.subTest(case=case, path=path.__name__), Interfered(*tree()) as w:
					path(w, level, parent)
					(flags,) = w.flags_seen
					self.assertNotIn(lq.WRITER_FLAG, flags)
					self.assertIsInstance(flags[lq.BIRTH_FLAG], lq._Birth)
					self.assertEqual(w.made[0].flags, {})  # nothing is left after it

	def test_a_status_set_during_the_buttons_insert_is_refused(self):
		# what a hook or a Server Script could do after the rules ran. Until this review a birth that wrote a
		# history row was inserted under the writer's pass, and this went through by the button.
		for case in (*WITH_A_ROW, WITHOUT_A_ROW):
			tree, level, parent = rules.CASES[case]
			for after in ("before_insert", "before_validate"):  # caught at the guard's first and second line
				for change in (("quality_status", "Failed"), ("released_by", "CERT-OTHER")):
					with (
						self.subTest(case=case, after=after, change=change),
						Interfered(*tree(), after=after, change=change) as w,
					):
						before = {name: dict(row) for name, row in w.lots.items()}
						with self.assertRaises(Refused):
							bam.create_hierarchy_record(level, parent=parent)
						message = w.f.throw.call_args_list[0].args[0]
						self.assertIn("nothing else may set it during the insert", message)
						self.assertIn(change[1], message)
						self.assertEqual(set(w.lots), set(before))  # the child is not there

	def test_a_duplicate_batch_is_judged_too(self):
		tree, _level, _parent = rules.CASES["a Sub-lot under a certified Lot"]
		for after in ("before_insert", "before_validate"):
			with (
				self.subTest(after=after),
				Interfered(*tree(), after=after, change=("quality_status", "Passed")) as w,
			):
				copy = w.new(**{k: v for k, v in w.lots["SUB-1"].items() if k != "name"})
				with self.assertRaises(Refused):
					lq.insert_copy(copy, "SUB-1")
				self.assertIn("nothing else may set it during the insert", w.f.throw.call_args.args[0])
				self.assertEqual(copy.flags, {})  # refused at either line, no pass is left on the document

	def test_untouched_the_births_are_what_they_were(self):
		for case, (status, source) in (
			("a Sub-lot under a certified Lot", ("Pending", "")),
			("a Container under a certified Sub-lot", ("Passed", "Inherited")),
			(WITHOUT_A_ROW, ("Pending", "")),
		):
			tree, level, parent = rules.CASES[case]
			with self.subTest(case=case), Interfered(*tree()) as w:
				stored = w.lots[rules.by_the_button(w, level, parent)]
				self.assertEqual((stored["quality_status"], stored.get("status_source")), (status, source))
				self.assertEqual(
					len(stored.get("processing_history") or []), 0 if case == WITHOUT_A_ROW else 1
				)
				w.f.throw.assert_not_called()


class TestTheGateStatementIsTrueToTheCode(unittest.TestCase):
	"""Finding 7: `create_child_batch`'s docstring says where its guarantees end; two of its paragraphs were
	overtaken by TASKS-426."""

	def test_it_no_longer_says_what_is_no_longer_so(self):
		text = " ".join(bam.create_child_batch.__doc__.split())
		for stale in (
			"with no FOR UPDATE",
			"That class stays OPEN",
			"a second button exists",
			"does not survive `before_save`",
			"(:477)",
		):
			self.assertNotIn(stale, text)

	def test_what_it_says_instead_is_what_the_code_does(self):
		text = " ".join(bam.create_child_batch.__doc__.split())
		# the fence is a locking read, and the title's sibling read too
		self.assertIn("the L1 golden fence is a LOCKING read (`FOR UPDATE`", text)
		self.assertIn(
			'FOR UPDATE""",',
			" ".join(inspect.getsource(bam._sibling_titles).split()).replace('E """', 'E"""'),
		)
		# the fence's statement is built from the plain one since TASKS-427 item A.8 (the look after a refusal
		# of the database is the same statement without the lock)
		self.assertIn(
			'frappe.db.sql(holder_read + "\\n FOR UPDATE", (golden, doc_name))',
			" ".join(inspect.getsource(bam._enforce_l1_golden_fence).split()),
		)
		# the composer it names exists and is the one both callers use
		self.assertIn("`compose_title`", text)
		self.assertIn("compose_title(self)", inspect.getsource(bam.BatchAMB.auto_set_title))
		# what it named as open until TASKS-427 (decision 458) is closed: the Migrated branch asks the fence
		self.assertNotIn('"Migrated" is not fenced', text)
		self.assertIn('CLOSED for a record marked "Migrated"', text)
		migrated = inspect.getsource(bam.BatchAMB.set_batch_naming).split('if origin == "Migrated":')[1]
		self.assertIn("_fence_kept_golden(", migrated.split("return")[0])
		self.assertEqual(bam.TITLE_MAX_LENGTH, 60)
		self.assertIn("at most 60 characters", text)

	def test_the_tokens_the_older_test_of_this_statement_reads_are_still_there(self):
		for token in ("F-43", "set_value", "DOUBLE-MINT", "auto_set_title"):
			self.assertIn(token, bam.create_child_batch.__doc__)


if __name__ == "__main__":
	unittest.main()
