# TASKS-428 item F.6 (the Container part), DB-free: the Container form shows its receipt state.
#
#   * on a saved Container (level 3), ONE call to the certificates app's whitelisted `receipt_line(container)`;
#     its text ("Receipt: pending" / "Receipt: OK (certificate)" / "Receipt: rejected (certificate)", already in
#     the user's language) is shown as a permanent dashboard comment, green / red / orange by state
#   * no call on another level or on an unsaved record; nothing shown for an answer without a text
#   * the line uses neither the intro (the hold line) nor the headline (the status)
#
# The form script runs under node with a stubbed `frappe` (skipped when node is not installed).
#
# Run: python -m unittest amb_w_spc.tests.test_receipt_line_on_the_container_428   (no site needed)

import shutil
import unittest

from amb_w_spc.tests.test_container_batch_428 import LOT_JS, container_doc, run_form

LINE = "amb_w_tds.receipt.receipt_line"
PANEL = "amb_w_spc.sfc_manufacturing.powder_lots.container_panel"


def answer(state, text):
	return {
		"message": {
			"state": state,
			"certificate": "COA-AMB2-0007" if state != "pending" else None,
			"text": text,
		}
	}


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestTheReceiptLine(unittest.TestCase):
	def test_one_call_and_the_line_by_state(self):
		for state, text, color in (
			("pending", "Receipt: pending", "orange"),
			("receivable", "Receipt: OK (COA-AMB2-0007)", "green"),
			("rejected", "Recepción: rechazado (COA-AMB2-0007)", "red"),
		):
			with self.subTest(state=state):
				out = run_form(doc=container_doc(), replies={LINE: answer(state, text)})
				self.assertEqual(
					[c for c in out["calls"] if c["method"] == LINE],
					[{"method": LINE, "args": {"container": "CON-1"}}],
				)
				self.assertEqual(out["comments"], [[text, color, True]])

	def test_no_call_on_another_level_or_an_unsaved_record(self):
		for level in ("1", "2", "4", None):
			with self.subTest(level=level):
				out = run_form(
					doc=container_doc(level), replies={LINE: answer("pending", "Receipt: pending")}
				)
				self.assertNotIn(LINE, [c["method"] for c in out["calls"]])
				self.assertEqual(out["comments"], [])
		out = run_form(
			doc=container_doc(), is_new=True, replies={LINE: answer("pending", "Receipt: pending")}
		)
		self.assertNotIn(LINE, [c["method"] for c in out["calls"]])

	def test_nothing_shown_without_a_text_or_on_an_error(self):
		for reply in ({"message": {}}, {"exc": "missing"}, {"message": None}):
			with self.subTest(reply=reply):
				self.assertEqual(run_form(doc=container_doc(), replies={LINE: reply})["comments"], [])

	def test_it_does_not_disturb_the_stock_buttons(self):
		out = run_form(
			doc=container_doc(),
			replies={LINE: answer("pending", "Receipt: pending"), PANEL: {"message": {"batch": None}}},
		)
		self.assertIn(["Make stock Batch", "Create"], out["buttons"])
		self.assertEqual(out["comments"], [["Receipt: pending", "orange", True]])


class TestWhereItIs(unittest.TestCase):
	def test_neither_the_intro_nor_the_headline(self):
		text = LOT_JS.read_text(encoding="utf-8")
		start = text.index("function add_receipt_line(frm)")
		body = text[start : text.index("\n}\n", start)]
		self.assertIn("frm.dashboard.add_comment(", body)
		for taken in ("set_intro", "set_headline_alert", "set_headline"):
			self.assertNotIn(taken, body)
		self.assertEqual(text.count("add_receipt_line(frm);"), 1)
		block = text[text.index("if (!frm.is_new()) {") : text.index("// BatchL2 enhancements")]
		self.assertIn("add_receipt_line(frm);", block)


if __name__ == "__main__":
	unittest.main()
