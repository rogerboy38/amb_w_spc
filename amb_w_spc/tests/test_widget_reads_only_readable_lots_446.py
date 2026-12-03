# TASKS-446 item B.7 (decision 573 a), lot part, DB-free with Frappe's REAL permission code for the DocType check:
# the desk's Production Monitor widget (`get_running_batch_announcements`) lists only lot records the user may read.
#
#   * a user with no read on Batch AMB (user B of the TASKS-444 site run: certificates read, no lot read) gets the
#     empty answer, with nothing read, no message and no Error Log row
#   * a reader gets Frappe's permission-aware list query (`frappe.get_list`, not `frappe.get_all`), with the same
#     filter, fields, order and limit as before, and only what that query answers is listed
#   * nothing else of the widget changes: the answer's shape, and the three desk callers (the widget script, twice,
#     and the lot form's announcements), which call the same method with the same arguments
#
# Run: python -m unittest amb_w_spc.tests.test_widget_reads_only_readable_lots_446   (no site needed)

import inspect
import pathlib
import re
from unittest import mock

import frappe
import frappe.permissions as perms

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests import test_unreadable_like_missing_real_frappe_444 as real

APP = pathlib.Path(__file__).resolve().parents[1]
METHOD = "amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb.get_running_batch_announcements"
EMPTY = {
	"success": True,
	"message": "No active batches",
	"announcements": [],
	"grouped_announcements": {},
	"stats": {"total": 0},
}
FIELDS = [
	"name",
	"title",
	"item_to_manufacture",
	"item_code",
	"wo_item_name",
	"quality_status",
	"target_plant",
	"production_plant_name",
	"custom_plant_code",
	"custom_batch_level",
	"barrel_count",
	"total_net_weight",
	"wo_start_date",
	"modified",
	"creation",
	"work_order_ref",
	"custom_golden_number",
]


def row(name, level="1", status="Pending"):
	return frappe._dict(
		{field: None for field in FIELDS},
		name=name,
		title=name,
		custom_batch_level=level,
		quality_status=status,
		item_to_manufacture="ITEM-TEST-A",
		custom_plant_code="1",
	)


class Widget(real.RealFrappe):
	#: what Frappe's permission-aware query answers this user (the records it may read)
	listed = ()

	def setUp(self):
		super().setUp()
		self.get_list = mock.Mock(side_effect=lambda *a, **k: [frappe._dict(r) for r in self.listed])
		for patcher in (
			mock.patch.object(frappe, "get_list", self.get_list),
			mock.patch.object(frappe, "get_all", side_effect=AssertionError("get_all checks no permission")),
			mock.patch.object(frappe, "log_error"),
		):
			patcher.start()
			self.addCleanup(patcher.stop)

	def role_read(self, value):
		patcher = mock.patch.object(
			perms, "get_role_permissions", return_value={"read": value, "select": value}
		)
		patcher.start()
		self.addCleanup(patcher.stop)


class TestAUserWhoMayNotReadLotRecords(Widget):
	listed = (row("LOT-TEST-0001"),)  # would be there if anything were read

	def test_the_empty_answer_and_nothing_read(self):
		frappe.local.message_log = []
		self.assertEqual(bam.get_running_batch_announcements(), EMPTY)
		self.get_list.assert_not_called()
		frappe.log_error.assert_not_called()
		self.assertEqual(frappe.local.message_log, [])

	def test_frappe_itself_says_no(self):
		# the instrument: Frappe's real DocType check for this user
		self.assertFalse(frappe.has_permission("Batch AMB", "read"))


class TestAReader(Widget):
	listed = (row("LOT-TEST-0001"), row("SUB-TEST-0001", level="2", status="Failed"))

	def setUp(self):
		super().setUp()
		self.role_read(1)

	def test_the_permission_aware_query_with_the_same_arguments(self):
		bam.get_running_batch_announcements()
		self.get_list.assert_called_once_with(
			"Batch AMB",
			filters={"docstatus": ["!=", 2]},
			fields=FIELDS,
			order_by="modified desc",
			limit=50,
		)

	def test_only_what_the_query_answers_is_listed(self):
		out = bam.get_running_batch_announcements()
		self.assertEqual([a["name"] for a in out["announcements"]], ["LOT-TEST-0001", "SUB-TEST-0001"])
		self.assertEqual(
			out["stats"], {"total": 2, "high_priority": 1, "quality_check": 1, "container_level": 0}
		)
		self.assertEqual(sorted(out), ["announcements", "grouped_announcements", "stats", "success"])

	def test_a_reader_limited_to_some_records_sees_those_only(self):
		# Frappe's query applies the User Permissions: here it answers one record of the two
		self.listed = (row("LOT-TEST-0001"),)
		out = bam.get_running_batch_announcements()
		self.assertEqual([a["name"] for a in out["announcements"]], ["LOT-TEST-0001"])


class TestNothingElseChanges(real.RealFrappe):
	def test_the_function_never_lists_without_permissions(self):
		code = inspect.getsource(bam.get_running_batch_announcements).split('"""')[2]
		self.assertNotIn("frappe.get_all(", code)
		self.assertNotIn("ignore_permissions", code)
		self.assertEqual(code.count("frappe.get_list("), 1)

	def test_the_desk_callers_are_as_they_were(self):
		calls = {}
		for path in (
			APP / "public" / "js" / "batch_widget.js",
			APP / "sfc_manufacturing" / "doctype" / "batch_amb" / "batch_amb.js",
		):
			calls[path.name] = len(
				re.findall(re.escape(f"method: '{METHOD}'"), path.read_text(encoding="utf-8"))
			)
		self.assertEqual(calls, {"batch_widget.js": 2, "batch_amb.js": 1})
