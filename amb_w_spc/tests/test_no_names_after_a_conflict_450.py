# TASKS-450 item D.2 (decision 590 d, ruling 578), lot app, DB-free.
#
#   * the golden number's fence (`_enforce_l1_golden_fence`) names the holder only to a user who may read it, asked
#     with Frappe's REAL permission code (`frappe.has_permission`, `frappe.permissions.has_permission` with its
#     `print_logs` decorator, `frappe.throw`, `frappe.msgprint`; only what they would read from a database is
#     stubbed) through `_may_read_lot_record_quietly`, which leaves no message of Frappe's. A holder this request's
#     plain read cannot load (only the locking read saw it) counts as unreadable. Anyone else: the same refusal,
#     same title, no holder's name (and, for a number minted at this save, no number). A reader keeps the named
#     sentence;
#   * the hierarchy button's Lot (`create_lot_from_work_order`): after a refusal of the database, the second
#     attempt's refusal because another lot record holds the Work Order or the number (marked
#     `REFUSED_BY_ANOTHER_LOT_RECORD`) is answered only "press again", with its messages taken out; every other
#     refusal is handed on as it is; outside a conflict the named refusal stays.
#
# Run: python -m unittest amb_w_spc.tests.test_no_names_after_a_conflict_450   (no site needed)

import csv
import unittest
from typing import ClassVar
from unittest import mock

import frappe

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_duplicate_lot_refused_426 import HOLDER
from amb_w_spc.tests.test_duplicate_lot_refused_426 import site as fence_site
from amb_w_spc.tests.test_fence_and_index_427 import DEADLOCK, NO_LOT, NO_LOT_TITLE, WO, as_frappe_raises
from amb_w_spc.tests.test_hierarchy_button_425 import ES_CSV
from amb_w_spc.tests.test_lot_creator_whole_attempt_433 import (
	LOOKS,
	REFUSED_AT_THE_SERIES,
	WholeAttemptSite,
	at_the_insert,
)
from amb_w_spc.tests.test_lot_quality import Refused
from amb_w_spc.tests.test_unreadable_like_missing_real_frappe_444 import EARLIER, EXISTS, MISSING, RealFrappe

NUMBER = "9999042999"  # invented
OWN = "LOTE-TEST-NEW"
COLLISION_TITLE = "Golden Number Collision"
DUPLICATED_TITLE = "A Lot cannot be duplicated"
UNNAMED = (
	"CANNOT {1} — the golden number of {0} already identifies another lot record. Nothing has been written. "
	"One golden = one lot (F-0): review the Work Order series before retrying."
)
#: second read, MINOR-4: the sentence as one whole sentence per verb, each with its own Spanish row
UNNAMED_PER_VERB = {verb: UNNAMED.replace("{1}", verb) for verb in ("CREATE", "SAVE", "ASSIGN")}
UNNAMED_KEPT = (
	"A Lot cannot be duplicated: lot number {0} already identifies another lot record, and one number is one Lot. "
	"Nothing has been written. A new Lot is made with Create > Lot / Sub-lot / Container, from its Work Order."
)
NAMED = (
	"CANNOT {3} — golden number {0} already identifies lot {1}. {2} would be a second L1 root carrying the same "
	"identity. Nothing has been written. One golden = one lot (F-0): review the Work Order series before retrying."
)
#: TASKS-451 item E.2 (decision 597): the named sentence as one whole sentence per verb, each with its Spanish row
NAMED_PER_VERB = {verb: NAMED.replace("{3}", verb) for verb in ("CREATE", "SAVE", "ASSIGN")}
SPANISH_NAMED = (
	"NO SE PUEDE {3} — el número de lote {0} ya identifica al lote {1}. {2} sería una segunda raíz L1 con la misma "
	"identidad. No se ha escrito nada. Un número = un lote (F-0): revise la serie de la Orden de Trabajo antes de "
	"intentarlo de nuevo."
)
SPANISH_VERB = {"CREATE": "CREAR", "SAVE": "GUARDAR", "ASSIGN": "ASIGNAR"}
SPANISH_TITLE = "Colisión de número de lote"
THIS_NEW_DOCUMENT = "this new document"
MARK = "amb_w_spc_refused_by_another_lot_record"


class FenceWithRealPermissions(RealFrappe):
	"""The fence's locking read answers `holder`; Frappe's permission code is real (`RealFrappe`)."""

	holder = EXISTS

	def setUp(self):
		super().setUp()
		before = getattr(frappe.local, "db", None)
		self.addCleanup(setattr, frappe.local, "db", before)
		frappe.local.db = mock.MagicMock(name="db")
		frappe.local.db.sql.side_effect = lambda query, values=None, **kw: [(self.holder,)]

	def refusal(self, **kw):
		frappe.local.message_log = [EARLIER]
		with self.assertRaises(frappe.ValidationError) as caught:
			bam._enforce_l1_golden_fence(NUMBER, **kw)
		log = list(frappe.local.message_log)
		self.assertIs(log[0], EARLIER)
		self.assertEqual(len(log), 2, [m.message for m in log])  # the refusal only: no message of Frappe's
		self.assertEqual(log[1].message, str(caught.exception))
		self.assertTrue(getattr(caught.exception, MARK, False))
		return str(caught.exception), log[1].title, repr(log)


class TestANonReaderGetsNoName(FenceWithRealPermissions):
	def test_a_number_minted_here(self):
		for verb, doc_name, shown in (
			("CREATE", OWN, OWN),
			("CREATE", None, "this new document"),
			("SAVE", OWN, OWN),
			("ASSIGN", OWN, OWN),
		):
			with self.subTest(verb=verb, doc_name=doc_name):
				text, title, log = self.refusal(doc_name=doc_name, verb=verb)
				self.assertEqual(text, UNNAMED.format(shown, verb))
				self.assertEqual(title, COLLISION_TITLE)
				self.assertNotIn(EXISTS, log)
				self.assertNotIn(NUMBER, log)
				self.assertNotIn("does not have doctype access", log)

	def test_a_kept_number_keeps_the_number_it_sent_and_not_the_holder(self):
		text, title, log = self.refusal(doc_name=OWN, kept=True)
		self.assertEqual(text, UNNAMED_KEPT.format(NUMBER))
		self.assertEqual(title, DUPLICATED_TITLE)
		self.assertNotIn(EXISTS, log)

	def test_a_holder_only_the_locking_read_sees_counts_as_unreadable(self):
		# its row was committed after this request's snapshot: Frappe's read check raises "not found" (taken back)
		self.holder = MISSING
		for kept in (False, True):
			with self.subTest(kept=kept):
				text, _title, log = self.refusal(doc_name=OWN, kept=kept)
				self.assertEqual(text, UNNAMED_KEPT.format(NUMBER) if kept else UNNAMED.format(OWN, "CREATE"))
				self.assertNotIn(MISSING, log)
				self.assertNotIn("not found", log)

	def test_frappe_itself_would_have_left_its_own_message(self):
		# the instrument: Frappe's record check asked plainly leaves "does not have doctype access" for the holder
		frappe.local.message_log = []
		self.assertFalse(frappe.has_permission("Batch AMB", "read", EXISTS))
		self.assertEqual(len(frappe.local.message_log), 1)
		self.assertIn("does not have doctype access", frappe.local.message_log[0].message)


class TestAReaderKeepsTheNamedSentence(FenceWithRealPermissions):
	readable = frozenset({EXISTS})

	def test_minted_and_kept(self):
		text, title, _log = self.refusal(doc_name=OWN, verb="CREATE")
		self.assertEqual(text, NAMED.format(NUMBER, EXISTS, OWN, "CREATE"))
		self.assertEqual(title, COLLISION_TITLE)
		text, title, _log = self.refusal(doc_name=OWN, kept=True)
		self.assertIn(f"lot number {NUMBER} already identifies lot record {EXISTS}", text)
		self.assertEqual(title, DUPLICATED_TITLE)


class TestBothRefusalsAreMarked(unittest.TestCase):
	def test_the_fence(self):
		with fence_site(held=(NUMBER,)) as _f, self.assertRaises(Refused) as caught:
			bam._enforce_l1_golden_fence(NUMBER, doc_name=OWN)
		self.assertTrue(getattr(caught.exception, MARK, False))
		self.assertEqual(bam.REFUSED_BY_ANOTHER_LOT_RECORD, MARK)

	def test_one_work_order_one_lot(self):
		with fence_site() as _f, self.assertRaises(Refused) as caught:
			bam._refuse_second_lot(WO, "LOTE-HOLDER")
		self.assertTrue(getattr(caught.exception, MARK, False))

	def test_a_refusal_of_the_database_is_not(self):
		with fence_site() as f, self.assertRaises(Refused) as caught:
			f.db.sql.side_effect = as_frappe_raises(DEADLOCK, f.QueryDeadlockError)
			bam._enforce_l1_golden_fence(NUMBER, doc_name=OWN)
		self.assertFalse(getattr(caught.exception, MARK, False))


def marked(text):
	error = Refused(text)
	setattr(error, MARK, True)
	return error


#: what a refusal by another lot record leaves in the log before it is raised (Frappe's `throw` logs first)
NAMED_HOLDER = NAMED.format(NUMBER, "LOTE-HOLDER", "LOTE-NEW-2", "CREATE")


class TestTheButtonsLotAfterAConflict(unittest.TestCase):
	def press(self, second, log=()):
		"""The first attempt refused by the database at its insert; the second insert raises `second`."""
		with WholeAttemptSite(
			inserts=[
				at_the_insert(as_frappe_raises(DEADLOCK)),
				at_the_insert(second, at="row", says=[NAMED_HOLDER]),
			],
			log=log,
		) as s:
			try:
				out = bam.create_hierarchy_record("1", work_order=WO)
			except Exception as error:
				return s, error
		raise AssertionError(f"a Lot was created: {out}")

	def test_a_number_held_by_another_lot_only_press_again(self):
		s, error = self.press(marked(NAMED_HOLDER), log=[EARLIER])
		self.assertIsInstance(error, Refused)
		self.assertEqual(s.f.throw.call_args.args, (NO_LOT.format(WO),))
		self.assertEqual(s.f.throw.call_args.kwargs, {"title": NO_LOT_TITLE})
		# the second attempt's messages are taken out; what the request had said before stays
		self.assertEqual(s.f.local.message_log, [EARLIER])
		self.assertNotIn("LOTE-HOLDER", repr(s.f.local.message_log))
		# no traceback carries the named refusal either
		self.assertIsNone(error.__cause__)
		self.assertTrue(error.__suppress_context__ or error.__context__ is None)
		# both attempts rolled back; nothing stored, no third attempt
		self.assertEqual(
			s.statements,
			[*REFUSED_AT_THE_SERIES, *LOOKS, "insert: series read FOR UPDATE", "insert: row", "rollback"],
		)
		self.assertEqual((s.stored, s.rollbacks), ([], [{}, {}]))

	def test_every_other_refusal_of_the_second_attempt_is_handed_on(self):
		other = Refused("a refusal that names no other lot record")
		s, error = self.press(other)
		self.assertIs(error, other)
		self.assertEqual(s.rollbacks, [{}])

	def test_without_a_conflict_the_refusal_is_handed_on_as_it_is(self):
		named = marked(NAMED_HOLDER)
		with WholeAttemptSite(inserts=[at_the_insert(named, at="row")]) as s:
			with self.assertRaises(Refused) as caught:
				bam.create_hierarchy_record("1", work_order=WO)
		self.assertIs(caught.exception, named)
		self.assertEqual(s.rollbacks, [])


class TestTheWords(unittest.TestCase):
	def test_the_new_sentences_in_spanish(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		for text in (*UNNAMED_PER_VERB.values(), UNNAMED_KEPT, "this new document"):
			with self.subTest(text=text[:30]):
				self.assertIn(text, shipped)
				self.assertNotEqual(shipped[text], text)
				self.assertIn("{0}", shipped[text] if text != "this new document" else "{0}")
		self.assertNotIn(UNNAMED, shipped)  # the row with the verb as a placeholder is gone

	def test_second_read_minor_4_each_verb_is_translated_in_its_own_sentence(self):
		# "NO SE PUEDE {1}" took the English verb ("NO SE PUEDE CREATE"): one whole sentence per verb now
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		for verb, spanish in (
			("CREATE", "NO SE PUEDE CREAR "),
			("SAVE", "NO SE PUEDE GUARDAR "),
			("ASSIGN", "NO SE PUEDE ASIGNAR "),
		):
			with self.subTest(verb=verb):
				row = shipped[UNNAMED_PER_VERB[verb]]
				self.assertTrue(row.startswith(spanish), row)
				self.assertNotIn("{1}", row)
				for english in ("CREATE", "SAVE", "ASSIGN"):
					self.assertNotIn(english, row)

	def test_every_verb_the_module_passes_has_its_sentence(self):
		import inspect
		import re

		source = inspect.getsource(bam)
		passed = set(re.findall(r'verb="([A-Z]+)"', source)) | set(
			re.findall(r'"([A-Z]+)" if new else "([A-Z]+)"', source)[0]
		)
		self.assertEqual(passed, set(UNNAMED_PER_VERB))
		code = inspect.getsource(bam._enforce_l1_golden_fence)
		for text in UNNAMED_PER_VERB.values():
			self.assertIn(" ".join(text.split()[:8]), " ".join(code.split()))

	def test_each_verb_gets_its_own_translated_sentence(self):
		# the fence hands `_()` the whole sentence of its verb, never a sentence with the verb filled in afterwards
		said, raised = [], {}
		with (
			fence_site(held=(NUMBER,)) as f,
			mock.patch.object(bam, "_", lambda text: said.append(text) or text),
			mock.patch.object(bam, "_may_read_lot_record_quietly", return_value=False),
		):
			for verb in ("CREATE", "SAVE", "ASSIGN"):
				with self.subTest(verb=verb), self.assertRaises(Refused):
					bam._enforce_l1_golden_fence(NUMBER, doc_name=OWN, verb=verb)
				raised[verb] = f.throw.call_args.args[0]
		for verb, text in UNNAMED_PER_VERB.items():
			self.assertIn(text, said)
			self.assertEqual(raised[verb], UNNAMED.format(OWN, verb))  # the English text as before
		self.assertNotIn(UNNAMED, said)


class TestTheNamedSentenceInSpanish451(unittest.TestCase):
	"""TASKS-451 item E.2 (decision 597): the title "Golden Number Collision", the named sentence one whole sentence
	per verb, and "this new document" (wrapped with `_()` where the named sentence passes it) each have a Spanish
	row; the English text a reader gets is the same as before."""

	def shipped(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			return {line[0]: line[1] for line in csv.reader(f) if line}

	def named_refusal(self, verb, doc_name=OWN, translate=None):
		said = []

		def underscore(text):
			said.append(text)
			return translate(text) if translate else text

		with (
			fence_site(held=(NUMBER,)) as f,
			mock.patch.object(bam, "_", underscore),
			mock.patch.object(bam, "_may_read_lot_record_quietly", return_value=True),
			self.assertRaises(Refused),
		):
			bam._enforce_l1_golden_fence(NUMBER, doc_name=doc_name, verb=verb)
		return f.throw.call_args, said

	def test_every_new_english_row_has_its_spanish_row(self):
		shipped = self.shipped()
		self.assertEqual(shipped[COLLISION_TITLE], SPANISH_TITLE)
		self.assertNotEqual(shipped[THIS_NEW_DOCUMENT], THIS_NEW_DOCUMENT)
		for verb, text in NAMED_PER_VERB.items():
			with self.subTest(verb=verb):
				self.assertEqual(shipped[text], SPANISH_NAMED.replace("{3}", SPANISH_VERB[verb]))
				for english in ("CREATE", "SAVE", "ASSIGN", "{3}"):
					self.assertNotIn(english, shipped[text])
		self.assertNotIn(NAMED, shipped)  # no row with the verb as a placeholder

	def test_each_verb_hands_its_whole_named_sentence_to_the_translator(self):
		for verb in ("CREATE", "SAVE", "ASSIGN"):
			with self.subTest(verb=verb):
				call, said = self.named_refusal(verb)
				self.assertIn(NAMED_PER_VERB[verb], said)
				self.assertNotIn(NAMED, said)
				self.assertIn(COLLISION_TITLE, said)

	def test_the_english_text_is_unchanged(self):
		for verb in ("CREATE", "SAVE", "ASSIGN"):
			for doc_name, shown in ((OWN, OWN), (None, THIS_NEW_DOCUMENT)):
				with self.subTest(verb=verb, doc_name=doc_name):
					call, _said = self.named_refusal(verb, doc_name=doc_name)
					self.assertEqual(call.args, (NAMED.format(NUMBER, HOLDER, shown, verb),))
					self.assertEqual(call.kwargs, {"title": COLLISION_TITLE})
		# any other verb gets the CREATE sentence, as the unnamed one (the module passes only these three)
		call, _said = self.named_refusal("OTHER")
		self.assertEqual(call.args, (NAMED.format(NUMBER, HOLDER, OWN, "CREATE"),))

	def test_this_new_document_is_translated_where_the_named_sentence_passes_it(self):
		call, said = self.named_refusal("CREATE", doc_name=None)
		self.assertIn(THIS_NEW_DOCUMENT, said)
		import inspect

		code = inspect.getsource(bam._enforce_l1_golden_fence)
		self.assertNotIn('or "this new document"', code)  # never passed untranslated

	def test_a_reader_in_spanish_gets_a_spanish_title_and_no_english_verb(self):
		shipped = self.shipped()
		for verb in ("CREATE", "SAVE", "ASSIGN"):
			for doc_name in (OWN, None):
				with self.subTest(verb=verb, doc_name=doc_name):
					call, _said = self.named_refusal(
						verb, doc_name=doc_name, translate=lambda text: shipped.get(text, text)
					)
					text = call.args[0]
					self.assertEqual(call.kwargs, {"title": SPANISH_TITLE})
					self.assertTrue(text.startswith(f"NO SE PUEDE {SPANISH_VERB[verb]} — "), text)
					for english in ("CANNOT", "CREATE", "SAVE", "ASSIGN", THIS_NEW_DOCUMENT):
						self.assertNotIn(english, text)
					self.assertIn(NUMBER, text)
					self.assertIn(HOLDER, text)


if __name__ == "__main__":
	unittest.main()
