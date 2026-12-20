"""TASKS-553 (ruling 107, "Remove the whole chain"), DB-free.

1. The bot chain is gone from system_integration/scripts/automation_scripts.py: bot_authenticate (the only
   guest method), bot_submit_data, check_bot_rate_limit, generate_bot_session_token,
   validate_bot_session_token, create_audit_trail, add_to_date. The module still imports and its other
   whitelisted methods keep their decorators.
2. The whole app (amb_w_spc/, tests excluded) has ZERO methods whitelisted for a Guest. An AST walk finds
   frappe.whitelist / whitelist (also an alias from `from frappe import whitelist as ...`) called with a truthy
   allow_guest, by keyword or as the first positional argument, in decorator or call form
   (whitelist(allow_guest=True)(fn)). A non-constant allow_guest, or a **kwargs splat, counts as a guest.
   A later commit that adds one fails this suite. A positive control runs the same walker on small sources."""

import ast
import os
import unittest

import frappe

from amb_w_spc.system_integration.scripts import automation_scripts as auto

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # .../amb_w_spc (the package)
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


def _app_sources():
	for root, dirs, files in os.walk(APP_DIR):
		dirs[:] = sorted(d for d in dirs if d not in ("tests", "__pycache__", "node_modules"))
		for f in sorted(files):
			if f.endswith(".py") and not f.startswith("test_"):
				yield os.path.join(root, f)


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
	def test_the_walker_covers_the_app(self):
		files = list(_app_sources())
		self.assertGreater(len(files), 100)
		self.assertIn(os.path.join(APP_DIR, "system_integration", "scripts", "automation_scripts.py"), files)
		self.assertIn(os.path.join(APP_DIR, "www", "sfc_dashboard.py"), files)

	def test_zero_guest_whitelisted_functions(self):
		found = []
		for path in _app_sources():
			with open(path, encoding="utf-8") as fh:
				found += guest_whitelists(fh.read(), os.path.relpath(path, APP_DIR))
		self.assertEqual(found, [])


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


if __name__ == "__main__":
	unittest.main()
