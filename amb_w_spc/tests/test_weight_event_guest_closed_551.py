"""TASKS-551 (decision 205), DB-free: the weight-event endpoint refuses a caller who is not logged in.

receive_weight_event is whitelisted without allow_guest. A Guest call goes through the framework's own gate
(frappe.handler.execute_cmd -> frappe.is_whitelisted) and is refused with the framework's PermissionError
before the method runs, so nothing is written. A logged-in caller passes the same gate and the method answers
as it did at c479aadf. Scope: frappe.get_doc is faked, so the Weight Event controller (its validate and
after_insert) does not run here; that code is not touched by this change (the module diff is the decorator
line and its comment). The site run covers the real insert over HTTP."""

import ast
import json
import os
import unittest
from unittest import mock

import frappe
import frappe.handler

from amb_w_spc.system_integration.doctype.weight_event import weight_event as we

CMD = "amb_w_spc.system_integration.doctype.weight_event.weight_event.receive_weight_event"
SRC = os.path.join(os.path.dirname(we.__file__), "weight_event.py")
GOOD = {"barrel_serial": "jar0001261-1-c1-001", "gross_weight": "21.5", "device_id": "SCALE-T1", "tara_weight": "1.5"}


def _decorator(fn_name):
	tree = ast.parse(open(SRC, encoding="utf-8").read())
	(fn,) = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == fn_name]
	(dec,) = [d for d in fn.decorator_list if "whitelist" in ast.unparse(d)]
	return dec


class _Session:
	"""frappe.local just enough for the framework's gate, the given user; restored afterwards."""

	def __init__(self, user, form, body=None):
		self.user, self.form, self.body = user, form, body

	def __enter__(self):
		self.saved = {k: getattr(frappe.local, k, None)
		              for k in ("session", "form_dict", "lang", "request", "flags", "message_log", "conf")}
		frappe.local.flags = frappe._dict()
		frappe.local.message_log = []
		frappe.local.conf = frappe._dict()
		frappe.local.session = frappe._dict(user=self.user)
		frappe.local.form_dict = frappe._dict(self.form)
		frappe.local.lang = "en"
		# None: console-like, the method reads kwargs (form_dict); else a request whose raw body is JSON
		frappe.local.request = None if self.body is None else mock.Mock(data=self.body)
		self.patches = [
			mock.patch.object(frappe, "override_whitelisted_method", side_effect=lambda c: c),
			mock.patch.object(frappe, "get_installed_apps", return_value=["frappe", "amb_w_spc"]),
			mock.patch.object(we, "now", return_value="2026-12-20 10:00:00"),  # no site timezone DB-free
			mock.patch.object(frappe.handler, "get_server_script_map", return_value={}),
			mock.patch.object(frappe.handler, "is_valid_http_method", return_value=None),
			mock.patch.object(frappe, "_", side_effect=lambda s, *a, **k: s),
			mock.patch("frappe.handler._", side_effect=lambda s, *a, **k: s),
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


class _Doc:
	"""Stands in for the Weight Event the method inserts; records every write."""

	def __init__(self, data, log):
		self.data, self.log = data, log
		self.name = "WE-0001"
		self.barrel_serial = data["barrel_serial"]
		self.gross_weight = data["gross_weight"]
		self.net_weight = data["gross_weight"] - (data["tara_weight"] or 0)
		self.quality_status = None

	def insert(self, **kw):
		self.log.append(("insert", self.data["doctype"], kw))
		_Doc.last = self.data


class TestDecorator(unittest.TestCase):
	def test_receive_weight_event_has_no_allow_guest(self):
		dec = _decorator("receive_weight_event")
		self.assertEqual(ast.unparse(dec), "frappe.whitelist()")

	def test_it_is_whitelisted_and_not_a_guest_method(self):
		self.assertIn(we.receive_weight_event, frappe.whitelisted)
		self.assertNotIn(we.receive_weight_event, frappe.guest_methods)

	def test_the_other_methods_keep_their_decorators(self):
		for name in ("bulk_receive_weight_events", "get_weight_events_by_barrel", "get_weight_stats_by_batch"):
			self.assertEqual(ast.unparse(_decorator(name)), "frappe.whitelist()", name)

	def test_no_guest_method_left_in_the_module(self):
		guests = {f.__name__ for f in frappe.guest_methods if f.__module__ == we.__name__}
		self.assertEqual(guests, set())


class TestThroughTheFrameworkGate(unittest.TestCase):
	def setUp(self):
		self.log = []
		self.p_get_doc = mock.patch.object(frappe, "get_doc", side_effect=lambda d: _Doc(d, self.log))
		self.p_commit = mock.patch.object(frappe, "db", mock.Mock(commit=lambda: self.log.append(("commit",))))
		self.p_log_error = mock.patch.object(frappe, "log_error", side_effect=lambda *a, **k: self.log.append(("log_error",)))
		for p in (self.p_get_doc, self.p_commit, self.p_log_error):
			p.start()

	def tearDown(self):
		for p in (self.p_log_error, self.p_commit, self.p_get_doc):
			p.stop()

	def test_guest_is_refused_by_the_framework_and_nothing_is_written(self):
		with _Session("Guest", GOOD):
			with self.assertRaises(frappe.PermissionError):
				frappe.handler.execute_cmd(CMD)
		self.assertEqual(self.log, [])

	def test_guest_bulk_is_refused_too(self):
		with _Session("Guest", {"events": json.dumps([GOOD])}):
			with self.assertRaises(frappe.PermissionError):
				frappe.handler.execute_cmd(CMD.replace("receive_weight_event", "bulk_receive_weight_events"))
		self.assertEqual(self.log, [])

	def test_a_logged_in_caller_still_records_the_event(self):
		with _Session("scale.device@example.invalid", GOOD):
			out = frappe.handler.execute_cmd(CMD)
		self.assertEqual(out, {
			"status": "success", "event_id": "WE-0001", "barrel_serial": "JAR0001261-1-C1-001",
			"weight": 20.0, "quality_status": None, "message": "Weight event recorded"})
		self.assertEqual(self.log, [("insert", "Weight Event", {"ignore_permissions": True}), ("commit",)])
		d = _Doc.last
		self.assertEqual(
			(d["event_type"], d["event_timestamp"], d["device_id"], d["barrel_serial"], d["gross_weight"],
			 d["tara_weight"], d["weight_unit"], d["sync_status"], json.loads(d["raw_payload"])),
			("Weight Capture", "2026-12-20 10:00:00", "SCALE-T1", "JAR0001261-1-C1-001", 21.5, 1.5, "kg", "Pending",
			 GOOD))

	def test_a_logged_in_device_posting_a_json_body_is_read_from_the_body(self):
		body = json.dumps(dict(GOOD, station="ST-1")).encode("utf-8")
		with _Session("scale.device@example.invalid", {}, body=body):
			out = frappe.handler.execute_cmd(CMD)
		self.assertEqual(out["status"], "success")
		d = _Doc.last
		self.assertEqual((d["barrel_serial"], d["gross_weight"], d["station"], json.loads(d["raw_payload"])),
		                 ("JAR0001261-1-C1-001", 21.5, "ST-1", dict(GOOD, station="ST-1")))

	def test_administrator_passes_the_gate(self):
		with _Session("Administrator", GOOD):
			self.assertEqual(frappe.handler.execute_cmd(CMD)["status"], "success")


class TestTheMethodsOwnChecksAreUnchanged(unittest.TestCase):
	"""Called logged in: the method's own early answers (before any insert), word for word."""

	def _call(self, **data):
		log = []
		with _Session("scale.device@example.invalid", data), \
				mock.patch.object(frappe, "get_doc", side_effect=lambda d: _Doc(d, log)), \
				mock.patch.object(frappe, "db", mock.Mock(commit=lambda: log.append(("commit",)))):
			return frappe.handler.execute_cmd(CMD), log

	def test_barrel_serial_is_required(self):
		out, log = self._call(gross_weight="5")
		self.assertEqual(out, {"status": "error", "message": "barrel_serial is required"})
		self.assertEqual(log, [])

	def test_gross_weight_must_be_positive(self):
		for g in ("0", "-1"):
			out, log = self._call(barrel_serial="JAR0001261-1-C1-001", gross_weight=g)
			self.assertEqual(out, {"status": "error", "message": "gross_weight must be positive"}, g)
			self.assertEqual(log, [])

	def test_a_validation_error_is_returned_as_before(self):
		def boom(d=None, **kw):
			raise frappe.ValidationError("Invalid barrel serial format. Expected: JAR0001261-1-C1-001")
		with _Session("scale.device@example.invalid", dict(GOOD, barrel_serial="bad")), \
				mock.patch.object(frappe, "get_doc", side_effect=boom), \
				mock.patch.object(frappe, "db", mock.Mock()):
			out = frappe.handler.execute_cmd(CMD)
		self.assertEqual(out, {"status": "error",
		                       "message": "Invalid barrel serial format. Expected: JAR0001261-1-C1-001"})


if __name__ == "__main__":
	unittest.main()
