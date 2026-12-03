# TASKS-444 item N5 (decision 560), lot part, DB-free: the hierarchy dialog's list of parents (`hierarchy_parents`)
# gives a name the user may not read and a name that does not exist the SAME answer: one sentence, one error class
# (Frappe's permission error), no other message; so the answer does not tell whether a lot record of that name
# exists. Until this task a missing name was told "Lot record {0} does not exist." (a validation error) and an
# unreadable one got Frappe's permission refusal.
#
# Run: python -m unittest amb_w_spc.tests.test_permission_before_does_not_exist_444   (no site needed)

import csv
import unittest

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_hierarchy_button_425 import ES_CSV, Denied, Site
from amb_w_spc.tests.test_lot_quality import Refused

SENTENCE = "You may not read lot record {0}, or it does not exist."


def answer(name, level="2", **site):
	"""-> what the user is told: the arguments of the one `frappe.throw`, and every message left."""
	with Site(**site) as s:
		with unittest.TestCase().assertRaises(Refused):
			bam.hierarchy_parents(name, level)
		return s.f.throw.call_args, list(s.f.local.message_log), s


class TestTheSameAnswer(unittest.TestCase):
	def test_unreadable_and_missing_are_told_the_same(self):
		for level in ("2", "3"):
			with self.subTest(level=level):
				unreadable, unreadable_messages, _s = answer("LOT-A", level, unreadable={"LOT-A"})
				missing, missing_messages, s = answer("LOT-A", level, lots=[])
				self.assertEqual(unreadable, missing)
				self.assertEqual(unreadable.args, (SENTENCE.format("LOT-A"), Denied))
				self.assertEqual(unreadable.kwargs, {})
				self.assertEqual(unreadable_messages, missing_messages)
				# nothing is asked of a name that does not exist, so Frappe's own "not found" never answers
				self.assertEqual(s.checked, [])

	def test_frappe_is_asked_without_throw_so_it_leaves_no_message_of_its_own(self):
		_call, _messages, s = answer("LOT-A", unreadable={"LOT-A"})
		self.assertEqual(s.checked, [("Batch AMB", "read", "LOT-A", False)])

	def test_a_name_that_is_not_text_gets_the_same_answer(self):
		for name in (None, "", 7, ["LOT-A"]):
			with self.subTest(name=name):
				call, _messages, _s = answer(name)
				self.assertEqual(call.args, (SENTENCE.format(name), Denied))

	def test_a_readable_record_still_gets_its_parents(self):
		with Site() as s:
			out = bam.hierarchy_parents("LOT-A", "2")
		self.assertEqual([entry["name"] for entry in out], ["LOT-A"])
		s.f.throw.assert_not_called()

	def test_a_lot_asks_nothing(self):
		with Site(lots=[]) as s:
			self.assertEqual(bam.hierarchy_parents("GONE", "1"), [])
		s.f.throw.assert_not_called()


class TestTheWords(unittest.TestCase):
	def test_the_sentence_in_spanish_too(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		self.assertIn(SENTENCE, shipped)
		self.assertNotEqual(shipped[SENTENCE], SENTENCE)
		self.assertEqual(shipped[SENTENCE].count("{0}"), 1)


if __name__ == "__main__":
	unittest.main()
