"""TASKS-553 (ruling 106), DB-free: /sfc_dashboard needs a login and the Work Order read right.

The page is rendered by the framework's own www renderer (frappe.website.page_renderers.template_page
TemplatePage, whose get_html carries frappe.website.utils.cache_html). get_context refuses with
frappe.PermissionError, Frappe's idiom for a login-only www page (frappe/www/me.py,
frappe/www/third_party_apps.py); frappe.website.serve.handle_exception turns that into NotPermittedPage:
HTTP 403, the "message" page with a Login button to /login?redirect-to=<path>.

Here the real TemplatePage.get_html (cache decorator included), the real serve.get_response /
handle_exception / NotPermittedPage.render run; only what needs a site is faked: the installed apps list,
Website Settings, the redis cache (a spy), the base template and build version lookups, PathResolver.resolve
(it reads redirects and routes from the DB; here it returns the TemplatePage of the path), the message
page's own Jinja render (NotPermittedPage.get_html), and frappe.db / frappe.has_permission (spies)."""

import unittest
from unittest import mock

import frappe
from frappe.website import serve
from frappe.website.page_renderers.not_permitted_page import NotPermittedPage
from frappe.website.page_renderers.template_page import TemplatePage

from amb_w_spc.www import sfc_dashboard as sfc

LOGGED_IN = "line.lead@example.invalid"
DATA = {
	"active_work_orders": [{"name": "MFG-WO-T-0001", "production_item": "ITEM-T-1", "qty": 10,
	                        "produced_qty": 5, "status": "In Process", "completion_percentage": 50.0}],
	"active_operators": [{"name": "OP-T-1", "operator_name": "Ada Example", "workstation": "WS-T-1",
	                      "clock_in_time": "2026-12-20 07:00:00"}],
	"recent_transactions": [{"name": "SFC-T-1", "work_order": "MFG-WO-T-0001", "operation": "Mix",
	                         "operator": "OP-T-1", "workstation": "WS-T-1", "transaction_type": "Start",
	                         "timestamp": "2026-12-20 07:05:00", "status": "In Progress"}],
	"workstation_utilization": [{"name": "WS-T-1", "workstation_name": "Mixer", "active_operations": 1,
	                             "total_operations_today": 1}],
	"production_metrics": {"work_orders_active": 1, "operations_started": 1, "operations_completed": 0,
	                       "avg_operation_time": None},
}


class _Site:
	"""frappe.local just enough for the www renderer, as the given user; restored afterwards.

	cache: a spy standing in for frappe.cache (redis). db: a spy standing in for frappe.db; any query the
	page runs is recorded there. has_permission: the value frappe.has_permission returns (a spy)."""

	KEYS = ("session", "form_dict", "lang", "request", "flags", "message_log", "conf", "response",
	        "response_headers", "preload_assets", "message", "message_title", "no_cache")

	def __init__(self, user, has_permission=True, request=None):
		self.user, self.perm, self.req = user, has_permission, request

	def __enter__(self):
		self.saved = {k: getattr(frappe.local, k, None) for k in self.KEYS}
		frappe.local.flags = frappe._dict()
		frappe.local.message_log = []
		frappe.local.conf = frappe._dict()
		frappe.local.session = frappe._dict(user=self.user)
		frappe.local.form_dict = frappe._dict()
		frappe.local.lang = "en"
		frappe.local.request = self.req
		frappe.local.response = frappe._dict()
		frappe.local.response_headers = {}
		frappe.local.preload_assets = {"style": [], "script": [], "icons": []}
		frappe.local.no_cache = 0
		self.cache = mock.Mock()
		self.cache.get_value.return_value = None
		self.cache.hget.return_value = {}  # translations: none, the source string is used
		self.db = mock.Mock()
		self.has_permission = mock.Mock(return_value=self.perm)
		self.patches = [
			mock.patch.object(frappe, "get_installed_apps", return_value=["frappe", "amb_w_spc"]),
			mock.patch("frappe.website.page_renderers.base_template_page.get_website_settings", return_value={}),
			mock.patch("frappe.website.page_renderers.template_page.get_base_template",
			           return_value="templates/web.html"),
			mock.patch("frappe.utils.get_build_version", return_value="t553"),
			mock.patch("frappe.website.utils.get_build_version", return_value="t553"),
			mock.patch.object(frappe, "cache", self.cache),
			mock.patch.object(frappe, "db", self.db),
			mock.patch.object(frappe, "has_permission", self.has_permission),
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

	def cache_writes(self):
		return [c for c in self.cache.mock_calls if c[0] == "set_value"]


def _page():
	page = TemplatePage("sfc_dashboard")
	assert page.can_render() and page.app == "amb_w_spc" and page.template_path == "www/sfc_dashboard.html"
	return page


def _rendered_up_to_html(page):
	"""The renderer's later steps (template source, Jinja, sidebar, user info) need a site; they are not
	what this change touches. get_html and its cache decorator still run for real."""
	return [
		mock.patch.object(page, "setup_template_source", lambda: None),
		mock.patch.object(page, "load_colocated_files", lambda: None),
		mock.patch.object(page, "set_properties_from_source", lambda: None),
		mock.patch.object(page, "post_process_context", lambda: None),
		mock.patch.object(page, "render_template", lambda: "<html>dashboard</html>"),
	]


class TestTheDecision(unittest.TestCase):
	def test_the_page_module_sets_no_cache(self):
		self.assertEqual(sfc.no_cache, 1)

	def test_the_right_checked_is_work_order_read(self):
		with _Site(LOGGED_IN) as site, mock.patch.object(sfc, "get_dashboard_data", return_value=DATA):
			sfc.get_context(frappe._dict())
		site.has_permission.assert_called_once_with("Work Order", "read")


class TestGuestThroughTheRenderer(unittest.TestCase):
	def test_guest_is_refused_and_no_query_runs(self):
		# has_permission says yes here on purpose: the login check alone must refuse a Guest
		with _Site("Guest", has_permission=True) as site, \
				mock.patch.object(sfc, "get_dashboard_data", wraps=sfc.get_dashboard_data) as spy:
			with self.assertRaises(frappe.PermissionError) as cm:
				_page().get_html()
		self.assertEqual(str(cm.exception), "You need to be logged in to access this page")
		spy.assert_not_called()
		self.assertEqual(site.db.mock_calls, [])
		site.has_permission.assert_not_called()
		self.assertEqual(site.cache_writes(), [])

	def test_guest_gets_the_frameworks_403_not_permitted_page(self):
		seen = {}

		def message_page_html(page):
			seen.update(path=page.path, template=page.template_path, message=frappe.local.message,
			            title=frappe.local.message_title, context=frappe.local.response.get("context"))
			return "<html>not permitted</html>"

		req = mock.Mock(path="/sfc_dashboard", query_string=b"", cache_control=mock.Mock(no_cache=None))
		with _Site("Guest", request=req) as site, \
				mock.patch.object(sfc, "get_dashboard_data", wraps=sfc.get_dashboard_data) as spy, \
				mock.patch.object(serve.PathResolver, "resolve", lambda self: ("sfc_dashboard", _page())), \
				mock.patch.object(NotPermittedPage, "get_html", message_page_html):
			response = serve.get_response("/sfc_dashboard")
		self.assertEqual(response.status_code, 403)
		self.assertEqual(response.headers["X-Page-Name"], "message")
		self.assertEqual(seen, {
			"path": "message", "template": "www/message.html",
			"message": "You need to be logged in to access this page", "title": "Not Permitted",
			"context": {"indicator_color": "red", "primary_action": "/login?redirect-to=%2Fsfc_dashboard",
			            "primary_label": "Login", "fullpage": True}})
		spy.assert_not_called()
		self.assertEqual(site.db.mock_calls, [])
		# the dashboard's render was refused, so nothing is stored under its cache key
		self.assertEqual(site.cache_writes(), [])


class TestLoggedInWithoutTheRight(unittest.TestCase):
	def test_refused_with_permission_error_and_no_query_runs(self):
		with _Site(LOGGED_IN, has_permission=False) as site, \
				mock.patch.object(sfc, "get_dashboard_data", wraps=sfc.get_dashboard_data) as spy:
			with self.assertRaises(frappe.PermissionError) as cm:
				_page().get_html()
		self.assertEqual(str(cm.exception), "You are not permitted to access this page.")
		site.has_permission.assert_called_once_with("Work Order", "read")
		spy.assert_not_called()
		self.assertEqual(site.db.mock_calls, [])
		self.assertEqual(site.cache_writes(), [])

	def test_it_gets_the_same_403_page(self):
		req = mock.Mock(path="/sfc_dashboard", query_string=b"", cache_control=mock.Mock(no_cache=None))
		seen = {}

		def message_page_html(page):
			seen.update(message=frappe.local.message)
			return "<html>not permitted</html>"

		with _Site(LOGGED_IN, has_permission=False, request=req) as site, \
				mock.patch.object(sfc, "get_dashboard_data", wraps=sfc.get_dashboard_data) as spy, \
				mock.patch.object(serve.PathResolver, "resolve", lambda self: ("sfc_dashboard", _page())), \
				mock.patch.object(NotPermittedPage, "get_html", message_page_html):
			response = serve.get_response("/sfc_dashboard")
		self.assertEqual(response.status_code, 403)
		self.assertEqual(seen, {"message": "You are not permitted to access this page."})
		spy.assert_not_called()
		self.assertEqual(site.db.mock_calls, [])
		self.assertEqual(site.cache_writes(), [])


class TestWithTheRight(unittest.TestCase):
	def test_the_context_carries_the_data_as_before(self):
		# the five queries of get_dashboard_data, answered in order; the page's data is what they return
		answers = [DATA["active_work_orders"], DATA["active_operators"], DATA["recent_transactions"],
		           DATA["workstation_utilization"], [DATA["production_metrics"]]]
		with _Site(LOGGED_IN) as site:
			site.db.sql.side_effect = answers
			context = frappe._dict()
			out = sfc.get_context(context)
		self.assertIs(out, context)
		self.assertEqual(context.title, "SFC Production Dashboard")
		self.assertEqual(context.dashboard_data, DATA)
		self.assertEqual(site.db.sql.call_count, 5)
		self.assertEqual(context.no_cache, 1)

	def test_rendered_by_the_framework_and_never_cached(self):
		with _Site(LOGGED_IN) as site, mock.patch.object(sfc, "get_dashboard_data", return_value=DATA):
			page = _page()
			patches = _rendered_up_to_html(page)
			for p in patches:
				p.start()
			try:
				html = page.get_html()
			finally:
				for p in reversed(patches):
					p.stop()
		self.assertEqual(html, "<html>dashboard</html>")
		self.assertIs(page.pymodule, sfc)
		self.assertEqual(page.context.dashboard_data, DATA)
		self.assertEqual(page.context.no_cache, 1)
		self.assertEqual(site.cache_writes(), [])

	def test_positive_control_the_cache_spy_sees_a_cached_page(self):
		"""Without no_cache (module and context) the same render IS stored: the spy above can see it."""
		real = sfc.get_context

		def without_no_cache(context):
			real(context)
			context.no_cache = 0
			return context

		with _Site(LOGGED_IN) as site, mock.patch.object(sfc, "get_dashboard_data", return_value=DATA), \
				mock.patch.object(sfc, "no_cache", 0), mock.patch.object(sfc, "get_context", without_no_cache):
			page = _page()
			patches = _rendered_up_to_html(page)
			for p in patches:
				p.start()
			try:
				page.get_html()
			finally:
				for p in reversed(patches):
					p.stop()
		writes = site.cache_writes()
		self.assertEqual(len(writes), 1)
		self.assertEqual(writes[0][1][0], "website_page::sfc_dashboard")
		self.assertEqual(writes[0][1][1], {"en": "<html>dashboard</html>"})


if __name__ == "__main__":
	unittest.main()
