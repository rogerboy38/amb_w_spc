# Review of TASKS-425, items D and E, DB-free: Spanish for what the two dialogs of the certificates app print.
#
# The dialog before a withdrawal (decisions 442, 446) and the confirmation at the final approval (447) print the
# `outcome` of `lot_quality.release_preview` / `withdrawal_preview`: one of the sentences of `lot_outcome`, or the
# sentence of `_preview` for a certificate that names no lot record. Each is built through `_()`, English in the
# code (decision 437), so a row of this app's `translations/es.csv` is what a Spanish user reads. The status words
# inside the sentences (Pending, Hold, Failed, Passed) are the stored option values and stay as stored.
#
#   * every sentence of `lot_outcome` and `_preview` goes through `_()` and has a Spanish row with the same
#     placeholders; the templates are read from the code, so a new sentence without a row turns this red;
#   * `lot_outcome` returns nothing that did not go through `_()`;
#   * the texts of "Validate All Weights", moved into the form's own script (item B), have their rows too.
#
# Run: python -m unittest amb_w_spc.tests.test_outcome_sentences_spanish_425   (no site needed)

import ast
import csv
import inspect
import pathlib
import re
import textwrap
import unittest
from unittest import mock

from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.tests.test_lot_quality import site

APP = pathlib.Path(lq.__file__).resolve().parents[1]
ES_CSV = APP / "translations" / "es.csv"
LOT_JS = APP / "sfc_manufacturing" / "doctype" / "batch_amb" / "batch_amb.js"

OUTCOMES = {
	"lot record {0} is unchanged",
	"lot record {0} stays on its hand hold (Hold)",
	"lot record {0} is unchanged ({1})",
	"lot record {0} is taken back to Pending",
	"lot record {0} is on Hold by a certificate's result",
	"lot record {0} is Failed",
	"lot record {0} is released ({1})",
}
NO_LOT = "no lot record changes: the certificate names no lot record"
WEIGHTS = {
	"Validate All Weights",
	"No barrels to validate",
	"Barrel {0}: Missing weights",
	"Barrel {0}: Net weight calculation error",
	"Weight Validation Errors",
	"Validation Successful",
	"All barrel weights are valid",
}


def shipped():
	with open(ES_CSV, encoding="utf8", newline="") as f:
		return {line[0]: line[1] for line in csv.reader(f) if line}


def translated_in(function):
	"""-> the text of every `_("...")` call in `function`, read from its source."""
	tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
	return {
		node.args[0].value
		for node in ast.walk(tree)
		if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_"
	}


def placeholders(text):
	return sorted(re.findall(r"\{\d+\}", text))


class TestTheOutcomeSentences(unittest.TestCase):
	def test_the_sentences_in_the_code_are_the_ones_listed_here(self):
		self.assertEqual(translated_in(lq.lot_outcome), OUTCOMES)
		self.assertEqual(translated_in(lq._preview), {NO_LOT})

	def test_every_sentence_in_the_code_has_a_spanish_row(self):
		rows = shipped()
		for english in sorted(translated_in(lq.lot_outcome) | translated_in(lq._preview)):
			with self.subTest(english=english):
				spanish = rows.get(english)
				self.assertTrue(spanish and spanish.strip(), "no Spanish row")
				self.assertNotEqual(spanish, english)
				self.assertEqual(placeholders(spanish), placeholders(english))

	def test_every_outcome_is_returned_through_the_translation(self):
		"""Each case of `lot_outcome` and the no-lot case of `_preview`, with a `_` that marks what it was given:
		what comes back is a marked template with its values put in, so a translation applies to all of it."""
		seen = []

		def marked(text):
			seen.append(text)
			return "ES<" + text + ">"

		def line(before, after, source="Own certificate"):
			return [{"name": "L", "from": before, "to": after, "source": source}]

		cases = (
			([], "lot record {0} is unchanged"),
			(line("Passed", "Hold", lq.HOLD_ACTION), "lot record {0} stays on its hand hold (Hold)"),
			(line("Failed", "Failed"), "lot record {0} is unchanged ({1})"),
			(line("Passed", "Pending"), "lot record {0} is taken back to Pending"),
			(line("Pending", "Hold"), "lot record {0} is on Hold by a certificate's result"),
			(line("Pending", "Failed"), "lot record {0} is Failed"),
			(line("Pending", "Passed"), "lot record {0} is released ({1})"),
		)
		with site(), mock.patch.object(lq, "_", marked):
			for journal, template in cases:
				with self.subTest(template=template):
					to = journal[0]["to"] if journal else None
					self.assertEqual(lq.lot_outcome("L", journal), "ES<" + template.format("L", to) + ">")
			self.assertEqual(lq._preview(None, None)["outcome"], "ES<" + NO_LOT + ">")
		self.assertEqual(set(seen), OUTCOMES | {NO_LOT})

	def test_the_rows_keep_the_three_column_format_and_no_source_twice(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			lines = [line for line in csv.reader(f) if line]
		self.assertEqual([len(line) for line in lines], [3] * len(lines))
		self.assertEqual(len({line[0] for line in lines}), len(lines))


class TestValidateAllWeights(unittest.TestCase):
	def test_its_texts_go_through_the_translation_and_have_spanish_rows(self):
		text = LOT_JS.read_text(encoding="utf-8")
		start = text.index("function validate_all_barrel_weights(frm)")
		body = text[start : text.index("\n}\n", start)]
		in_code = set(re.findall(r"__\('([^']+)'", body)) | {"Validate All Weights"}
		self.assertIn("__('Validate All Weights')", text)
		self.assertEqual(in_code, WEIGHTS)
		rows = shipped()
		for english in sorted(in_code):
			with self.subTest(english=english):
				spanish = rows.get(english)
				self.assertTrue(spanish and spanish.strip(), "no Spanish row")
				self.assertNotEqual(spanish, english)
				self.assertEqual(placeholders(spanish), placeholders(english))


if __name__ == "__main__":
	unittest.main()
