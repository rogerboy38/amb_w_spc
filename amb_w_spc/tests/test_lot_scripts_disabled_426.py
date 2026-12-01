# TASKS-426 item G.3 (decision 456), DB-free: the Server Scripts of the lot record that do nothing ship disabled.
#
#   * six records have "disabled" 0 -> 1 and nothing else: script text, "modified" and every other value untouched;
#     the records stay (the fixture import writes each record again at every migrate, so the fixture carries the
#     switch)
#   * "validate_var_code39_ok" stays enabled: the one Server Script of the lot record that executes statements
#   * pinned: exactly which Client Scripts and Server Scripts of the lot record ship enabled
#   * nothing calls the three that are of type API: no method string in this app is one of their method names
#
# What each of the six did (TASKS-425 report C.1): three "DocType Event" scripts only define functions, so nothing
# happened at their event; of the three "API" scripts one defines functions only, one cannot run (its first line
# is an import, which the Server Script sandbox does not provide) and one fails on a decorator the sandbox does
# not provide.
#
# Run: python -m unittest amb_w_spc.tests.test_lot_scripts_disabled_426   (no site needed)

import ast
import hashlib
import json
import pathlib
import re
import unittest

APP = pathlib.Path(__file__).resolve().parents[1]
SERVER_SCRIPTS = APP / "fixtures" / "server_script.json"
CLIENT_SCRIPTS = APP / "fixtures" / "client_script.json"
LOT = "Batch AMB"

# name -> (script type, event, API method, sha256 of the script text, "modified")
DISABLED_BY_THIS_TASK = {
	"Batch AMB Custom Tree API": (
		"API",
		"Before Insert",
		"batch_amb_custom_tree_api",
		"0305af081eb0699bd02fefdf6c6b77dbc9ddf16cd2c07d7bf38a9bda9d0888b3",
		"2025-09-21 11:25:34.268747",
	),
	"Complex Workflow Management": (
		"DocType Event",
		"Before Save",
		None,
		"e10420aca3088155539ca1ab0a3725d20e74ba543074a11d564f6a00e2bec364",
		"2025-09-21 11:25:34.326208",
	),
	"History Tracking": (
		"DocType Event",
		"Before Save",
		None,
		"038309edb21d9515249bbc6f39948618fdc8f220787b311a2c19712717ecc58c",
		"2025-09-21 11:25:34.306170",
	),
	"Manual History Entries": (
		"DocType Event",
		"Before Insert",
		None,
		"4292396735d0ae5433baba52de4a952a122700d04f2c43c27aa61fda65be0a97",
		"2025-09-21 11:25:34.344774",
	),
	"Prevent NestedSet Processing": (
		"API",
		"Before Insert",
		"prevent_nestedset",
		"3b6fa921048bfe76be92c4f3690effc6daeac56ac0c0044ca13d2b35f26ea0d1",
		"2025-09-21 11:25:34.205422",
	),
	"batch_announcements_for_navbar_widget": (
		"API",
		"Before Insert",
		"Get running batch announcements for navbar widget",
		"65c875ddb41d76b39a1b210517535f4eefd703c3c34ca67468a6f8c737065130",
		"2025-11-10 17:52:14.791645",
	),
}
STAYS_ENABLED = "validate_var_code39_ok"
STAYS_ENABLED_SHA256 = "f7a4c8a099d4a0862f584c6afb9c61f0af4d7f0785ed146c832e515cf1aa4b5c"


def load(path):
	with open(path, encoding="utf-8") as f:
		return json.load(f)


def sha(row):
	return hashlib.sha256(row["script"].encode("utf-8")).hexdigest()


class TestTheSixShipDisabled(unittest.TestCase):
	def setUp(self):
		self.rows = {r["name"]: r for r in load(SERVER_SCRIPTS)}

	def test_each_is_disabled_and_kept(self):
		for name in DISABLED_BY_THIS_TASK:
			with self.subTest(script=name):
				self.assertEqual(self.rows[name]["disabled"], 1)

	def test_nothing_else_of_them_changed(self):
		for name, (kind, event, api_method, digest, modified) in DISABLED_BY_THIS_TASK.items():
			with self.subTest(script=name):
				row = self.rows[name]
				self.assertEqual(
					(row["script_type"], row["reference_doctype"], row["doctype_event"], row["api_method"]),
					(kind, LOT, event, api_method),
				)
				self.assertEqual(sha(row), digest)
				self.assertEqual(row["modified"], modified)  # not bumped, as for "Batch L2"
				self.assertEqual((row["docstatus"], row["allow_guest"]), (0, 0))

	def test_none_of_the_event_scripts_did_anything_at_its_event(self):
		# only function definitions at the top level: executed at the event, they ran no statement
		for name, (kind, *_rest) in DISABLED_BY_THIS_TASK.items():
			if kind != "DocType Event":
				continue
			with self.subTest(script=name):
				body = ast.parse(self.rows[name]["script"]).body
				self.assertTrue(body)
				self.assertEqual({type(node).__name__ for node in body}, {"FunctionDef"})


class TestWhatShipsEnabled(unittest.TestCase):
	def test_the_one_server_script_of_the_lot_record(self):
		enabled = [r for r in load(SERVER_SCRIPTS) if r["reference_doctype"] == LOT and not r["disabled"]]
		self.assertEqual([r["name"] for r in enabled], [STAYS_ENABLED])
		(row,) = enabled
		self.assertEqual((row["script_type"], row["doctype_event"]), ("DocType Event", "Before Save"))
		self.assertEqual(sha(row), STAYS_ENABLED_SHA256)

	def test_no_client_script_of_the_lot_record(self):
		rows = load(CLIENT_SCRIPTS)
		self.assertEqual([r["name"] for r in rows if r["dt"] == LOT and r["enabled"]], [])
		# nor one attached elsewhere that registers handlers for the lot record ("Batch L1", item G.2)
		self.assertEqual([r["name"] for r in rows if r["enabled"] and LOT in r["script"]], [])

	def test_every_server_script_that_ships_enabled(self):
		self.assertEqual(
			sorted(
				(r["name"], r["reference_doctype"], r["doctype_event"])
				for r in load(SERVER_SCRIPTS)
				if not r["disabled"]
			),
			[
				("SAP Movement Type Validation", "Stock Entry", "Validate"),
				("Stock Entry Signature Validation", "Stock Entry", "Before Save"),
				("Work Order Zone Assignment", "Work Order", "Before Save"),
				("Work Order Zone Status Update", "Stock Entry", "On Submit"),
				("validate_var_code39_ok", "Batch AMB", "Before Save"),
			],
		)

	def test_no_api_script_ships_enabled(self):
		self.assertEqual(
			[r["name"] for r in load(SERVER_SCRIPTS) if r["script_type"] == "API" and not r["disabled"]], []
		)


class TestNothingCallsTheApiOnes(unittest.TestCase):
	"""Frappe serves an API Server Script only for a request whose method is EXACTLY its `api_method`
	(frappe/handler.py `execute_cmd`). No method string of this app is one of the three."""

	METHODS = tuple(v[2] for v in DISABLED_BY_THIS_TASK.values() if v[2])

	def called(self, text):
		found = []
		for method in self.METHODS:
			name = re.escape(method)
			pattern = (
				r"""(?:method|cmd)["']?\s*[:=]\s*["']"""
				+ name
				+ r"""["']|/api/method/"""
				+ name
				+ r"(?![\w.])"
			)
			if re.search(pattern, text):
				found.append(method)
		return found

	def test_the_check_finds_a_call_when_there_is_one(self):
		self.assertEqual(self.called("frappe.call({ method: 'prevent_nestedset' })"), ["prevent_nestedset"])
		self.assertEqual(
			self.called('fetch("/api/method/batch_amb_custom_tree_api")'), ["batch_amb_custom_tree_api"]
		)
		# a longer dotted name is another method: Frappe would look for a Python module of that name
		self.assertEqual(self.called("method: 'batch_amb_custom_tree_api.add_batch_node'"), [])

	def test_no_source_file_of_this_app_calls_one(self):
		checked = 0
		for path in sorted(APP.rglob("*")):
			if path.suffix not in (".js", ".py", ".html", ".vue", ".ts") or "tests" in path.parts:
				continue
			checked += 1
			with self.subTest(file=str(path.relative_to(APP))):
				self.assertEqual(self.called(path.read_text(encoding="utf-8", errors="replace")), [])
		self.assertGreater(checked, 100)

	def test_no_fixture_script_calls_one(self):
		for path in (CLIENT_SCRIPTS, SERVER_SCRIPTS):
			for row in load(path):
				with self.subTest(script=row["name"]):
					self.assertEqual(self.called(row["script"]), [])


if __name__ == "__main__":
	unittest.main()
