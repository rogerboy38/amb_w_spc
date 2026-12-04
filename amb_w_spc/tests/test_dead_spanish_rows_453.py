# TASKS-453 item F.5 (decision 602, finding A8), lot app, DB-free: the four Spanish rows whose English source left
# the code in TASKS-448 item C.1 (no Lot is named after a converted conflict) are gone from `translations/es.csv`,
# and the four sentences are in no source file of the app either.
#
# Run: python -m unittest amb_w_spc.tests.test_dead_spanish_rows_453   (no site needed)

import ast
import csv
import pathlib
import unittest

APP = pathlib.Path(__file__).resolve().parents[1]
ES_CSV = APP / "translations" / "es.csv"
#: the English of the four rows: the fence's sentence and title, and the creator's sentence and title, after a
#: refusal of the database (replaced by the insert's "press again" and the save's "save again" sentences)
GONE = (
	"Lot number {0} is taken, or a lot record with it is being saved, at this moment. Nothing has been written. "
	"Look for the lot record that carries {0} and open it; if there is none, try again.",
	"Lot number in use",
	"A Lot is being created for Work Order {0}, or another lot record was being saved, at this moment, so it could "
	"not be checked whether {0} already has a Lot. No Lot was created. Open the Lot of {0} if it has one now; if it "
	"has none, press the button again.",
	"No Lot was created",
)


def sources():
	"""Every source file of the app but its tests."""
	for path in sorted(APP.rglob("*")):
		if path.is_file() and path.suffix in (".py", ".js", ".json", ".html") and "tests" not in path.parts:
			yield path


def strings_of(path):
	"""The text a file can hand to the translator: for Python every string constant (adjacent literals joined, as
	Python joins them), for any other file its text."""
	text = path.read_text(encoding="utf-8", errors="replace")
	if path.suffix != ".py":
		return [text]
	return [
		node.value
		for node in ast.walk(ast.parse(text))
		if isinstance(node, ast.Constant) and isinstance(node.value, str)
	]


class TestTheDeadRowsAreGone(unittest.TestCase):
	def test_not_in_the_csv(self):
		with open(ES_CSV, encoding="utf-8", newline="") as f:
			english = {row[0] for row in csv.reader(f) if row}
		for sentence in GONE:
			with self.subTest(sentence=sentence[:40]):
				self.assertFalse(sentence in english, sentence)

	def test_not_in_the_code(self):
		found = []
		for path in sources():
			for text in strings_of(path):
				found += [(path.name, sentence[:40]) for sentence in GONE if sentence in text]
		self.assertEqual(found, [])

	def test_the_instrument_finds_a_sentence_that_is_there(self):
		# a sentence still in the code and the csv is found by the same reads
		kept = "A Lot has no parent"
		self.assertTrue(any(kept in text for path in sources() for text in strings_of(path)))
		with open(ES_CSV, encoding="utf-8", newline="") as f:
			self.assertIn(kept, {row[0] for row in csv.reader(f) if row})


if __name__ == "__main__":
	unittest.main()
