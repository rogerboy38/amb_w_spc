"""TASKS-553 (ruling 107, "Remove the whole chain"), DB-free.

1. The bot chain is gone from system_integration/scripts/automation_scripts.py: bot_authenticate (the only
   guest method), bot_submit_data, check_bot_rate_limit, generate_bot_session_token,
   validate_bot_session_token, create_audit_trail, add_to_date. The module still imports and its other
   whitelisted methods keep their decorators.
2. The whole repository has ZERO methods open to a Guest. Three AST checks over every scanned .py file:
   a. precise (named in the failure message): frappe.whitelist / whitelist (also an alias from
      `from frappe import whitelist as ...`) called with a truthy allow_guest, by keyword or as the first
      positional argument, in decorator or call form (whitelist(allow_guest=True)(fn)); a **kwargs splat counts;
   b. backstop: ANY call, whatever the callee, with a keyword allow_guest whose value is truthy or not a
      constant (catches `wl = frappe.whitelist; @wl(allow_guest=True)`, `getattr(frappe, "whitelist")(...)`,
      `functools.partial(frappe.whitelist, allow_guest=True)`);
   c. any reference to the attribute `guest_methods` (e.g. `frappe.guest_methods.add(fn)`).
   A non-constant allow_guest counts as a guest. A later commit that adds one fails this suite.
3. Every "Server Script" row of every fixtures/*.json under the app has a falsy allow_guest.
Positive controls run the same checks on small in-memory sources and an in-memory fixture list.

Stated limit (the letter's "tests excluded"): the scan covers every .py under the repository root
(the repo root is importable through amb_w_spc.pth, so top-level modules count) EXCEPT files in a directory
named `tests` or `test`, files named `test_*.py`, and `conftest.py`; .git, __pycache__ and node_modules are
skipped and symlinked directories are not followed. A guest method placed in an excluded file is not seen."""

import ast
import glob
import json
import os
import unittest

import frappe

from amb_w_spc.system_integration.scripts import automation_scripts as auto

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # .../amb_w_spc (the package)
REPO_ROOT = os.path.dirname(APP_DIR)  # the repository (on sys.path through amb_w_spc.pth)
EXCLUDED_DIRS = ("tests", "test")
SKIPPED_DIRS = (".git", "__pycache__", "node_modules")
REMOVED = ("bot_authenticate", "bot_submit_data", "check_bot_rate_limit", "generate_bot_session_token",
           "validate_bot_session_token", "create_audit_trail", "add_to_date")
KEPT_WHITELISTED = ("auto_create_spc_alert", "calculate_xbar_r_values", "auto_calculate_cpk",
                    "trigger_electronic_signature", "auto_generate_spc_reports")


def _whitelist_names(tree):
	"""Bare names that mean frappe.whitelist in this module."""
	names = set()
	for node in ast.walk(tree):
		if isinstance(node, ast.ImportFrom) and node.module == "frappe":
			for a in node.names:
				if a.name == "whitelist":
					names.add(a.asname or a.name)
	return names | {"whitelist"}


def _is_whitelist(func, names):
	if isinstance(func, ast.Attribute):
		return func.attr == "whitelist"
	if isinstance(func, ast.Name):
		return func.id in names
	return False


def _guest_arg(call):
	"""The allow_guest argument of a whitelist(...) call, as an AST node, or None if not given."""
	for kw in call.keywords:
		if kw.arg == "allow_guest":
			return kw.value
		if kw.arg is None:  # **kwargs: could carry allow_guest
			return kw.value
	if call.args:
		return call.args[0]  # frappe.whitelist(allow_guest=False, xss_safe=False, methods=None)
	return None


def guest_whitelists(source, filename="<src>"):
	"""[(filename, line)] of every whitelist(...) call in source that admits a Guest."""
	tree = ast.parse(source, filename=filename)
	names = _whitelist_names(tree)
	found = []
	for node in ast.walk(tree):
		if isinstance(node, ast.Call) and _is_whitelist(node.func, names):
			arg = _guest_arg(node)
			if arg is None:
				continue
			if isinstance(arg, ast.Constant) and not arg.value:
				continue
			found.append((filename, node.lineno))
	return found


def _is_guest_value(node):
	return not (isinstance(node, ast.Constant) and not node.value)


def guest_keyword_calls(source, filename="<src>"):
	"""Backstop: [(filename, line)] of ANY call with a keyword allow_guest that is truthy or not a constant."""
	found = []
	for node in ast.walk(ast.parse(source, filename=filename)):
		if isinstance(node, ast.Call):
			for kw in node.keywords:
				if kw.arg == "allow_guest" and _is_guest_value(kw.value):
					found.append((filename, node.lineno))
	return found


def guest_methods_refs(source, filename="<src>"):
	"""[(filename, line)] of every reference to an attribute named guest_methods."""
	return [(filename, n.lineno) for n in ast.walk(ast.parse(source, filename=filename))
	        if isinstance(n, ast.Attribute) and n.attr == "guest_methods"]


def all_guest_findings(source, filename="<src>"):
	return {"whitelist": guest_whitelists(source, filename),
	        "allow_guest keyword": guest_keyword_calls(source, filename),
	        "guest_methods": guest_methods_refs(source, filename)}


def _repo_sources():
	for root, dirs, files in os.walk(REPO_ROOT):  # followlinks=False: symlinked dirs (tmp ->) not entered
		dirs[:] = sorted(d for d in dirs if d not in EXCLUDED_DIRS + SKIPPED_DIRS)
		for f in sorted(files):
			if f.endswith(".py") and not f.startswith("test_") and f != "conftest.py":
				yield os.path.join(root, f)



def _falsy_check(value):
	return value in (None, False, 0, "0", "")


def server_script_guest_rows(rows):
	"""Names of the Server Script rows whose allow_guest is set."""
	return [r.get("name") for r in rows
	        if isinstance(r, dict) and r.get("doctype") == "Server Script" and not _falsy_check(r.get("allow_guest"))]


def _fixture_files():
	return sorted(glob.glob(os.path.join(APP_DIR, "**", "fixtures", "*.json"), recursive=True))


def _fixture_rows(path):
	with open(path, encoding="utf-8") as fh:
		data = json.load(fh)
	return data if isinstance(data, list) else [data]


class TestTheChainIsGone(unittest.TestCase):
	def test_the_seven_names_are_gone(self):
		for name in REMOVED:
			self.assertFalse(hasattr(auto, name), name)

	def test_nor_defined_anywhere_in_the_module_source(self):
		tree = ast.parse(open(auto.__file__, encoding="utf-8").read())
		defined = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
		self.assertEqual(defined & set(REMOVED), set())
		called = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
		self.assertEqual(called & set(REMOVED), set())

	def test_the_other_whitelisted_methods_stay_whitelisted(self):
		for name in KEPT_WHITELISTED:
			fn = getattr(auto, name)
			self.assertIn(fn, frappe.whitelisted, name)
			self.assertNotIn(fn, frappe.guest_methods, name)

	def test_no_guest_method_left_in_the_module(self):
		self.assertEqual({f.__name__ for f in frappe.guest_methods if f.__module__ == auto.__name__}, set())


class TestTheAppHasNoGuestMethod(unittest.TestCase):
	def test_the_walker_covers_the_repository(self):
		files = list(_repo_sources())
		self.assertGreater(len(files), 300)
		self.assertIn(os.path.join(APP_DIR, "system_integration", "scripts", "automation_scripts.py"), files)
		self.assertIn(os.path.join(APP_DIR, "www", "sfc_dashboard.py"), files)
		self.assertIn(os.path.join(REPO_ROOT, "browser", "global_browser.py"), files)  # outside the package
		self.assertIn(os.path.join(REPO_ROOT, "title_name_fixer.py"), files)
		# the stated exclusions, and only those
		for f in files:
			parts = os.path.relpath(f, REPO_ROOT).split(os.sep)
			self.assertFalse(set(parts[:-1]) & set(EXCLUDED_DIRS + SKIPPED_DIRS), f)
			self.assertFalse(parts[-1].startswith("test_") or parts[-1] == "conftest.py", f)

	def test_zero_guest_whitelisted_functions(self):
		found = {"whitelist": [], "allow_guest keyword": [], "guest_methods": []}
		for path in _repo_sources():
			with open(path, encoding="utf-8") as fh:
				for kind, hits in all_guest_findings(fh.read(), os.path.relpath(path, REPO_ROOT)).items():
					found[kind] += hits
		self.assertEqual(found, {"whitelist": [], "allow_guest keyword": [], "guest_methods": []})


class TestNoGuestServerScriptInTheFixtures(unittest.TestCase):
	def test_the_fixtures_are_read(self):
		rows = [r for f in _fixture_files() for r in _fixture_rows(f)
		        if isinstance(r, dict) and r.get("doctype") == "Server Script"]
		self.assertIn(os.path.join(APP_DIR, "fixtures", "server_script.json"), _fixture_files())
		self.assertGreaterEqual(len(rows), 29)
		self.assertTrue(all("allow_guest" in r for r in rows))

	def test_every_server_script_row_has_allow_guest_off(self):
		found = {os.path.relpath(f, APP_DIR): server_script_guest_rows(_fixture_rows(f)) for f in _fixture_files()}
		self.assertEqual({f: names for f, names in found.items() if names}, {})


class TestTheWalkerPositiveControl(unittest.TestCase):
	def test_it_finds_one_guest_function(self):
		src = (
			"import frappe\n"
			"@frappe.whitelist()\n"
			"def a(): pass\n"
			"@frappe.whitelist(allow_guest=True)\n"
			"def b(): pass\n"
			"@frappe.whitelist(allow_guest=False)\n"
			"def c(): pass\n"
		)
		self.assertEqual(guest_whitelists(src), [("<src>", 4)])

	def test_every_form_counts(self):
		cases = {
			"from frappe import whitelist\n@whitelist(allow_guest=True)\ndef f(): pass\n": 1,
			"from frappe import whitelist as wl\n@wl(allow_guest=1)\ndef f(): pass\n": 1,
			"import frappe\ndef f(): pass\nf = frappe.whitelist(allow_guest=True)(f)\n": 1,
			"import frappe\nG = True\n@frappe.whitelist(allow_guest=G)\ndef f(): pass\n": 1,
			"import frappe\n@frappe.whitelist(True)\ndef f(): pass\n": 1,
			"import frappe\nk = {}\n@frappe.whitelist(**k)\ndef f(): pass\n": 1,
			"import frappe\n@frappe.whitelist(methods=['POST'])\ndef f(): pass\n": 0,
			"import frappe\n@frappe.whitelist(allow_guest=None)\ndef f(): pass\n": 0,
		}
		for src, n in cases.items():
			self.assertEqual(len(guest_whitelists(src)), n, src)

	def test_the_backstop_catches_the_evasions(self):
		cases = {
			# 1. assignment alias
			"import frappe\nwl = frappe.whitelist\n@wl(allow_guest=True)\ndef f(): pass\n": [("<src>", 3)],
			# 2. getattr
			"import frappe\n@getattr(frappe, 'whitelist')(allow_guest=True)\ndef f(): pass\n": [("<src>", 2)],
			# 3. functools.partial
			"import frappe, functools\ngw = functools.partial(frappe.whitelist, allow_guest=True)\n"
			"@gw()\ndef f(): pass\n": [("<src>", 2)],
			# non-constant through any callee
			"import frappe\nG = 1\nwl = frappe.whitelist\n@wl(allow_guest=G)\ndef f(): pass\n": [("<src>", 4)],
			# negatives
			"import frappe\nwl = frappe.whitelist\n@wl(allow_guest=False)\ndef f(): pass\n": [],
			"import frappe\n@frappe.whitelist(methods=['POST'])\ndef f(): pass\n": [],
		}
		for src, expected in cases.items():
			self.assertEqual(guest_keyword_calls(src), expected, src)
		# the precise walker alone misses 1-3: the backstop is what catches them
		self.assertEqual(guest_whitelists("import frappe\nwl = frappe.whitelist\n@wl(allow_guest=True)\ndef f(): pass\n"), [])

	def test_guest_methods_reference_is_caught(self):
		# 7. direct registration
		src = "import frappe\ndef f(): pass\nfrappe.whitelisted.add(f)\nfrappe.guest_methods.add(f)\n"
		self.assertEqual(guest_methods_refs(src), [("<src>", 4)])
		self.assertEqual(all_guest_findings(src)["guest_methods"], [("<src>", 4)])
		self.assertEqual(guest_methods_refs("import frappe\nfrappe.whitelisted.add(len)\n"), [])

	def test_a_guest_server_script_row_is_caught(self):
		# 8. a Server Script fixture row with allow_guest set
		rows = [
			{"doctype": "Server Script", "name": "Closed One", "allow_guest": 0},
			{"doctype": "Server Script", "name": "Open One", "allow_guest": 1},
			{"doctype": "Server Script", "name": "Open As Text", "allow_guest": "1"},
			{"doctype": "Server Script", "name": "Closed As Text", "allow_guest": "0"},
			{"doctype": "Server Script", "name": "No Field"},
			{"doctype": "Client Script", "name": "Not A Server Script", "allow_guest": 1},
		]
		self.assertEqual(server_script_guest_rows(rows), ["Open One", "Open As Text"])


if __name__ == "__main__":
	unittest.main()
