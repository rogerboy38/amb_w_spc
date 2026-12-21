"""TASKS-554 (ruling 113), DB-free: the three data methods behind /sfc_dashboard ask the page's own right.

get_real_time_data, get_operator_performance and get_workstation_status are whitelisted (login-only). Each now
calls require_dashboard_right() first, the same helper the page's get_context calls: a login and read permission
on Work Order, refused with the framework's PermissionError (403). The calls go through the framework's real
gate (frappe.handler.execute_cmd -> frappe.is_whitelisted); frappe.has_permission is decided per invented user
(a Website User with no roles, a System Manager without a Work Order right, a Manufacturing User), and
frappe.db.sql is a spy, so "no query runs for a refused caller" is observed, not assumed. An admitted caller
gets exactly what the method returned at 7f15bfb: the bodies after the check are pinned by AST digest
(computed on 7f15bfb under this bench's Python)."""

import ast
import hashlib
import os
import unittest
from unittest import mock

import frappe
import frappe.handler

from amb_w_spc.www import sfc_dashboard as dash

MOD = "amb_w_spc.www.sfc_dashboard"
SRC = os.path.join(os.path.dirname(dash.__file__), "sfc_dashboard.py")
METHODS = {
	"get_real_time_data": {},
	"get_operator_performance": {"operator_id": "OP-551-T", "date_range": "week"},
	"get_workstation_status": {"workstation_id": "ZT554-WS-01"},
}
ENTRY_POINTS = ("get_context",) + tuple(METHODS)

# The users (invented) and whether frappe.has_permission("Work Order", "read") answers True for them, as on a
# standard ERPNext 16 site (Work Order read: Manufacturing User, Stock User).
WEB = "web.visitor@example.invalid"  # Website User, no roles
SM = "sys.manager@example.invalid"  # System Manager only
MFG = "line.lead@example.invalid"  # Manufacturing User
WO_READ = {WEB: False, SM: False, MFG: True}
ROLES = {WEB: [], SM: ["System Manager", "All", "Guest"], MFG: ["Manufacturing User", "All", "Guest"],
         "Guest": ["Guest"]}

# Each method's signature and decorator at 7f15bfb.
BASE_SIGNATURES = {
	"get_real_time_data": ("", ["frappe.whitelist()"]),
	"get_operator_performance": ("operator_id, date_range='today'", ["frappe.whitelist()"]),
	"get_workstation_status": ("workstation_id", ["frappe.whitelist()"]),
}

# AST digests of each function's body at 7f15bfb (the docstring included; the new check excluded).
BASE_BODIES = {
	"get_dashboard_data": "995fa193fd9ea35f0d4765b0c0dbfe705269849107880cf92c7c11964c433785",
	"get_real_time_data": "f9fbf6da24f6a5277a2ff3a574cf756092adc6cacebc1f1fc0cebf0a25af140c",
	"get_operator_performance": "95143a848a5546798b5b6daec82e43e5aea133b169cd1a32c29c62865dd3fae6",
	"get_workstation_status": "cf035e3de67899728e9fdb1b967adf2a8341fe4e705cab600f4eb3eb3fb819ae",
}


def _fn_nodes():
	return {n.name: n for n in ast.parse(open(SRC, encoding="utf-8").read()).body if isinstance(n, ast.FunctionDef)}


def _is_check(stmt):
	return (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
	        and isinstance(stmt.value.func, ast.Name) and stmt.value.func.id == "require_dashboard_right"
	        and not stmt.value.args and not stmt.value.keywords)


def _body_without_docstring(fn):
	b = list(fn.body)
	if b and isinstance(b[0], ast.Expr) and isinstance(b[0].value, ast.Constant) and isinstance(b[0].value.value, str):
		b = b[1:]
	return b


class _Session:
	"""frappe.local just enough for the framework's gate, as the given user; restored afterwards."""

	def __init__(self, user, form):
		self.user, self.form = user, form

	def __enter__(self):
		self.saved = {k: getattr(frappe.local, k, None)
		              for k in ("session", "form_dict", "lang", "request", "flags", "message_log", "conf")}
		frappe.local.flags = frappe._dict()
		frappe.local.message_log = []
		frappe.local.conf = frappe._dict()
		frappe.local.session = frappe._dict(user=self.user)
		frappe.local.form_dict = frappe._dict(self.form)
		frappe.local.lang = "en"
		frappe.local.request = None
		self.patches = [
			mock.patch.object(frappe, "get_installed_apps", return_value=["frappe", "amb_w_spc"]),
			mock.patch.object(frappe, "override_whitelisted_method", side_effect=lambda c: c),
			mock.patch.object(frappe.handler, "get_server_script_map", return_value={}),
			mock.patch.object(frappe.handler, "is_valid_http_method", return_value=None),
			mock.patch.object(frappe, "_", side_effect=lambda s, *a, **k: s),
			mock.patch("frappe.handler._", side_effect=lambda s, *a, **k: s),
			mock.patch.object(dash, "_", side_effect=lambda s, *a, **k: s),
		]
		for p in self.patches:
			p.start()
		return self

	def __exit__(self, *exc):
		for p in reversed(self.patches):
			p.stop()
		for k, v in self.saved.items():
			setattr(frappe.local, k, v)
		return False


def _canned_sql(query, *args, **kwargs):
	"""Rows for each query the module runs, keyed by a word in its SQL; records every call."""
	_canned_sql.calls.append(query)
	q = " ".join(query.split())
	if "COUNT(*) as count" in q:
		return [frappe._dict(count=3)]
	if "operations_completed" in q and "days_worked" in q:
		return [frappe._dict(operations_completed=4, avg_time_per_operation=1.5, total_hours=6.0, days_worked=2)]
	if "t.timestamp as start_time" in q:
		return [frappe._dict(work_order="MFG-WO-554", operation="Mix", operator="OP-551-T", start_time="2026-12-20 08:00")]
	if "FROM `tabWork Order`" in q:
		return [frappe._dict(name="MFG-WO-554", production_item="ITEM-554", qty=10, produced_qty=5,
		                     status="In Process", completion_percentage=50.0)]
	if "tabSFC Operator`" in q:
		return [frappe._dict(name="OP-551-T", operator_name="Operadora Inventada", workstation="ZT554-WS-01",
		                     clock_in_time="2026-12-20 07:00")]
	if "work_orders_active" in q:
		return [frappe._dict(work_orders_active=1, operations_started=2, operations_completed=1, avg_operation_time=1.5)]
	if "w.workstation_name" in q:
		return [frappe._dict(name="ZT554-WS-01", workstation_name="Linea Inventada", active_operations=1,
		                     total_operations_today=2)]
	if "FROM `tabSFC Transaction` t" in q:
		return [frappe._dict(name="SFC-T-1", work_order="MFG-WO-554", operation="Mix", operator="OP-551-T",
		                     workstation="ZT554-WS-01", transaction_type="Start", timestamp="2026-12-20 08:00",
		                     status="In Progress")]
	raise AssertionError("unexpected query: " + q[:80])


_canned_sql.calls = []

EXPECTED = {
	"get_operator_performance": {"operations_completed": 4, "avg_time_per_operation": 1.5, "total_hours": 6.0,
	                             "days_worked": 2},
	"get_workstation_status": {
		"active_operations": [{"work_order": "MFG-WO-554", "operation": "Mix", "operator": "OP-551-T",
		                       "start_time": "2026-12-20 08:00"}],
		"completed_today": 3, "status": "Busy"},
}


class _Base(unittest.TestCase):
	def setUp(self):
		_canned_sql.calls = []
		self.perm_calls = []

		def has_permission(doctype, ptype="read", *a, **k):
			self.perm_calls.append((doctype, ptype))
			return WO_READ.get(frappe.session.user, False) if (doctype, ptype) == ("Work Order", "read") else False

		self.db = mock.Mock(sql=mock.Mock(side_effect=_canned_sql))
		self.p = [mock.patch.object(frappe, "db", self.db),
		          mock.patch.object(frappe, "has_permission", side_effect=has_permission),
		          # roles modelled per user, so a role-based shortcut in the check is seen by the right test
		          mock.patch.object(frappe, "get_roles", side_effect=lambda user=None: list(ROLES.get(user or frappe.session.user, []))),
		          mock.patch.object(frappe, "log_error", side_effect=AssertionError("log_error called"))]
		for p in self.p:
			p.start()

	def tearDown(self):
		for p in reversed(self.p):
			p.stop()

	def call(self, user, name):
		with _Session(user, METHODS[name]):
			return frappe.handler.execute_cmd(f"{MOD}.{name}")


class TestRefused(_Base):
	def test_guest_is_refused_and_no_query_runs(self):
		for name in METHODS:
			with self.subTest(name), self.assertRaises(frappe.PermissionError):
				self.call("Guest", name)
		self.assertEqual(_canned_sql.calls, [])
		self.assertEqual(self.db.method_calls, [])  # no read of any kind, no commit

	def test_a_website_user_with_no_roles_is_refused_and_no_query_runs(self):
		for name in METHODS:
			with self.subTest(name):
				with self.assertRaises(frappe.PermissionError) as cm:
					self.call(WEB, name)
				self.assertIn("You are not permitted to access this page.", str(cm.exception))
		self.assertEqual(_canned_sql.calls, [])
		self.assertEqual(self.db.method_calls, [])
		self.assertEqual(self.perm_calls, [("Work Order", "read")] * 3)

	def test_a_system_manager_without_the_right_is_refused_and_no_query_runs(self):
		for name in METHODS:
			with self.subTest(name), self.assertRaises(frappe.PermissionError):
				self.call(SM, name)
		self.assertEqual(_canned_sql.calls, [])
		self.assertEqual(self.db.method_calls, [])


class TestAdmitted(_Base):
	def test_a_manufacturing_user_gets_the_same_answers(self):
		self.assertEqual(self.call(MFG, "get_operator_performance"), EXPECTED["get_operator_performance"])
		self.assertEqual(self.call(MFG, "get_workstation_status"), EXPECTED["get_workstation_status"])
		data = self.call(MFG, "get_real_time_data")
		self.assertEqual(set(data), {"active_work_orders", "active_operators", "recent_transactions",
		                             "workstation_utilization", "production_metrics"})
		self.assertEqual(data["active_operators"][0]["operator_name"], "Operadora Inventada")
		self.assertEqual(self.perm_calls, [("Work Order", "read")] * 3)

	def test_the_date_range_still_shapes_the_query(self):
		self.call(MFG, "get_operator_performance")
		self.assertIn("INTERVAL 7 DAY", _canned_sql.calls[-1])


class TestOneCheckForAll(unittest.TestCase):
	def test_every_entry_point_calls_the_shared_check_first(self):
		fns = _fn_nodes()
		for name in ENTRY_POINTS:
			with self.subTest(name):
				self.assertTrue(_is_check(_body_without_docstring(fns[name])[0]), name)

	def test_the_check_lives_once_and_asks_work_order_read(self):
		fns = _fn_nodes()
		helper = ast.unparse(fns["require_dashboard_right"])
		self.assertIn("frappe.session.user == 'Guest'", helper)
		self.assertIn("frappe.has_permission('Work Order', 'read')", helper)
		self.assertIn("frappe.PermissionError", helper)
		others = "\n".join(ast.unparse(f) for n, f in fns.items() if n != "require_dashboard_right")
		self.assertNotIn("has_permission", others)
		self.assertNotIn("PermissionError", others)

	def test_the_bodies_after_the_check_are_those_of_7f15bfb(self):
		fns = _fn_nodes()
		for name, digest in BASE_BODIES.items():
			body = [s for s in fns[name].body if not _is_check(s)]
			got = hashlib.sha256("\n".join(ast.dump(s) for s in body).encode()).hexdigest()
			with self.subTest(name):
				self.assertEqual(got, digest)

	def test_the_signatures_and_decorators_are_those_of_7f15bfb(self):
		fns = _fn_nodes()
		for name, (args, decs) in BASE_SIGNATURES.items():
			with self.subTest(name):
				self.assertEqual(ast.unparse(fns[name].args), args)
				self.assertEqual([ast.unparse(d) for d in fns[name].decorator_list], decs)

	def test_the_three_stay_whitelisted_and_not_guest(self):
		for name in METHODS:
			fn = getattr(dash, name)
			self.assertIn(fn, frappe.whitelisted)
			self.assertNotIn(fn, frappe.guest_methods)
		self.assertNotIn(dash.require_dashboard_right, frappe.whitelisted)


if __name__ == "__main__":
	unittest.main()
