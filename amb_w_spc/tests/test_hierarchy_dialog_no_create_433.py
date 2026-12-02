# TASKS-433 item C.4 (decision 492), the lot app's part, DB-free: a dialog of the lot form that shows the
# server's answer before an action offers no button for the action once that answer says it cannot be done.
#
# The approval dialog itself is the certificates app's. In the lot app's form scripts ONE dialog is fed by a
# server answer before its action: the hierarchy dialog ("Lot / Sub-lot / Container"), which asks the server for
# the valid parents of the level chosen. When the server names none, the dialog said so and still offered
# "Create"; it now hides "Create" for that level.
#
#   * no valid parent for the level chosen: the line says why, "Create" is hidden
#   * a parent, several parents, a Lot (no parent asked), no answer yet: "Create" is offered
#   * the level is changed: the button follows the answer for the new level
#   * the check behind the button stays: the action reached without the button creates nothing
#
# The form script runs under node with a stubbed `frappe` (skipped when node is not installed). What a browser
# draws is the run on the scratch site.
#
# Run: python -m unittest amb_w_spc.tests.test_hierarchy_dialog_no_create_433   (no site needed)

import json
import pathlib
import shutil
import subprocess
import unittest

import frappe as real_frappe

from amb_w_spc.tests.test_hierarchy_button_425 import (
	BUTTON,
	CREATE,
	LOT_JS,
	MADE,
	NONE,
	ONE,
	PARENTS,
	RUNNER,
	TWO,
)

NO_SUB_LOT = "There is no Sub-lot here yet: add a Sub-lot first, then the Container under it."
NO_LOT = "No Lot was found above this record."


def line(text):
	return f'<p class="text-muted">{text}</p>'


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestCreateIsOfferedOnlyWhenTheServerNamedAParent(unittest.TestCase):
	def press(self, level="1", steps=(), parents=ONE, replies=None):
		cfg = {
			"doc": {"name": "LOTE-00001", "docstatus": 0, "custom_batch_level": level},
			"button": BUTTON[0],
			"steps": list(steps),
			"replies": {PARENTS: parents, CREATE: MADE} if replies is None else replies,
		}
		p = subprocess.run(
			["node", "-e", RUNNER, json.dumps(cfg), str(LOT_JS)], capture_output=True, text=True, timeout=60
		)
		self.assertEqual(p.returncode, 0, p.stderr)
		out = json.loads(p.stdout.strip().splitlines()[-1])
		(dialog,) = out["dialogs"]
		return out, dialog

	def test_no_valid_parent_for_a_container_the_line_says_why_and_create_is_hidden(self):
		# a Container asked from a Lot that has no Sub-lot yet
		_out, dialog = self.press(
			"1", steps=[{"set": {"level": "3"}}], parents={"by_level": {"2": ONE, "3": NONE}}
		)
		self.assertEqual(dialog["line"], line(NO_SUB_LOT))
		self.assertIs(dialog["create_hidden"][-1], True)

	def test_no_valid_parent_for_a_sub_lot_too(self):
		_out, dialog = self.press("1", parents=NONE)
		self.assertEqual(dialog["line"], line(NO_LOT))
		self.assertIs(dialog["create_hidden"][-1], True)

	def test_one_parent_or_several_create_is_offered(self):
		for parents in (ONE, TWO):
			with self.subTest(parents=len(parents["message"])):
				_out, dialog = self.press("1", parents=parents)
				self.assertIs(dialog["create_hidden"][-1], False)
				self.assertNotIn(True, dialog["create_hidden"])

	def test_a_lot_asks_no_parent_and_create_is_offered(self):
		_out, dialog = self.press("1", steps=[{"set": {"level": "1"}}], parents=NONE)
		self.assertEqual(dialog["line_hidden"], 1)
		self.assertIs(dialog["create_hidden"][-1], False)

	def test_until_the_server_has_answered_create_is_not_hidden(self):
		# no reply arrives for the parents: nothing has said the action cannot be done
		out, dialog = self.press("1", replies={})
		self.assertEqual([c["method"] for c in out["calls"]], [PARENTS])
		self.assertEqual(dialog["line_hidden"], 1)
		self.assertTrue(dialog["create_hidden"])
		self.assertNotIn(True, dialog["create_hidden"])

	def test_the_button_follows_the_answer_when_the_level_is_changed(self):
		by_level = {"by_level": {"2": ONE, "3": NONE}}
		# Sub-lot (a parent) -> Container (none) -> Sub-lot again -> Lot
		_out, dialog = self.press("1", steps=[{"set": {"level": "3"}}], parents=by_level)
		self.assertIs(dialog["create_hidden"][-1], True)
		self.assertIn(False, dialog["create_hidden"])  # it was offered for the Sub-lot first
		_out, dialog = self.press(
			"1", steps=[{"set": {"level": "3"}}, {"set": {"level": "2"}}], parents=by_level
		)
		self.assertIs(dialog["create_hidden"][-1], False)
		self.assertEqual(dialog["line"], line("Under LOT-A (0227001261)"))
		_out, dialog = self.press(
			"1", steps=[{"set": {"level": "3"}}, {"set": {"level": "1"}}], parents=by_level
		)
		self.assertIs(dialog["create_hidden"][-1], False)
		self.assertEqual(dialog["line_hidden"], 1)

	def test_the_check_behind_the_button_stays(self):
		# the action reached without the button (the Enter key): the same sentence, and nothing is created
		out, dialog = self.press(
			"1",
			steps=[{"set": {"level": "3"}}, {"create": True}],
			parents={"by_level": {"2": ONE, "3": NONE}},
		)
		self.assertIs(dialog["create_hidden"][-1], True)
		self.assertEqual(out["msgs"], [NO_SUB_LOT])
		self.assertNotIn(CREATE, [c["method"] for c in out["calls"]])
		self.assertEqual((out["routes"], out["hidden"]), ([], 0))

	def test_a_create_that_is_offered_creates_as_before(self):
		out, dialog = self.press("1", steps=[{"create": True}], parents=ONE)
		self.assertIs(dialog["create_hidden"][-1], False)
		self.assertEqual(out["calls"][-1], {"method": CREATE, "args": {"level": "2", "parent": "LOT-A"}})
		self.assertEqual(out["routes"], [["Form", "Batch AMB", "LOTE-00077"]])


class TestHowTheButtonIsHidden(unittest.TestCase):
	def test_the_class_the_framework_itself_uses_to_show_a_dialogs_primary_button(self):
		# frappe/public/js/frappe/ui/dialog.js (16.17.5): `get_primary_btn` is the footer's primary button, and
		# `set_primary_action` shows it by taking the class "hide" off
		source = (
			pathlib.Path(real_frappe.__file__).resolve().parent
			/ "public"
			/ "js"
			/ "frappe"
			/ "ui"
			/ "dialog.js"
		).read_text(encoding="utf-8")
		self.assertIn('get_primary_btn() {\n\t\treturn this.standard_actions.find(".btn-primary");', source)
		self.assertIn('this.get_primary_btn().removeClass("hide").html(label);', source)
		script = LOT_JS.read_text(encoding="utf-8")
		self.assertEqual(
			script.count('dialog.get_primary_btn().toggleClass("hide", hierarchy_create_is_refused(state));'),
			1,
		)

	def test_the_rule_is_one_function_and_the_dialog_asks_it_at_every_answer(self):
		script = LOT_JS.read_text(encoding="utf-8")
		start = script.index("function show_hierarchy_parents(dialog, state) {")
		body = script[start : script.index("\n}\n", start)]
		self.assertTrue(body.rstrip().endswith("hierarchy_offer_create(dialog, state);"))
		self.assertIn(
			'return state.level !== "1" && state.loaded && !state.parents.length;',
			script[script.index("function hierarchy_create_is_refused(state) {") :],
		)


class TestTheOtherDialogsOfTheLotApp(unittest.TestCase):
	"""The survey of the builder report, pinned where a later change would matter: no other form script of the
	app asks the server for a preview of an action and then offers a confirm."""

	APP = LOT_JS.parents[3]

	def scripts(self):
		return sorted(path for path in self.APP.rglob("*.js") if "node_modules" not in path.parts)

	def test_no_script_of_the_app_calls_a_preview_of_the_certificates_or_of_a_hold(self):
		holders = sorted(
			str(path.relative_to(self.APP))
			for path in self.scripts()
			if any(
				word in path.read_text(encoding="utf-8", errors="replace")
				for word in ("for_action", "preview_approval", "preview_withdrawal", "release_preview")
			)
		)
		self.assertEqual(holders, [])

	def test_the_hierarchy_dialog_is_the_only_one_built_on_a_server_answer_about_what_may_be_created(self):
		holders = sorted(
			str(path.relative_to(self.APP))
			for path in self.scripts()
			if "hierarchy_parents" in path.read_text(encoding="utf-8", errors="replace")
		)
		self.assertEqual(holders, ["sfc_manufacturing/doctype/batch_amb/batch_amb.js"])


if __name__ == "__main__":
	unittest.main()
