# TASKS-427 item A.7 (decision 465), DB-free: the legacy Batch AMB -> Lote AMB sync is switched off.
#
#   * no save and no submit of a lot record inserts or updates a Lote AMB row, asks a permission on that DocType
#     or writes an Error Log row; the hook's function and its wrapper answer False and touch nothing
#   * nothing in the app's code makes a Lote AMB any more
#   * what stays: the lot's link field `lote_amb_reference` (a Link to Lote AMB) and the value a record holds,
#     the form's "View Lote AMB" button for a record that has a link, a new child's copy of its parent's link;
#     no patch touches the table or the field
#
# The form script runs under node with a stubbed `frappe` (skipped when node is not installed).
#
# Run: python -m unittest amb_w_spc.tests.test_legacy_lote_sync_off_427   (no site needed)

import ast
import json
import pathlib
import unittest
from unittest import mock

from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_child_rules_at_insert_426 import World, by_a_hand_filled_form, by_the_button, lot
from amb_w_spc.tests.test_lot_quality import fake_frappe
from amb_w_spc.tests.test_lot_quality_hierarchy import Fields
from amb_w_spc.tests.test_one_script_on_the_lot_form_425 import FormCase
from amb_w_spc.tests.test_release_summary import (
	ControllerDoc,
	controller_db,
	controller_site,
	lote_amb_inserts,
)

APP = pathlib.Path(lq.__file__).resolve().parents[1]
LOT_PY = pathlib.Path(bam.__file__)
LOT_JSON = LOT_PY.with_suffix(".json")
LEGACY = "Lote AMB"


def legacy_touched(f):
	"""Every call of the fake frappe that names the legacy DocType: an insert, a read, a permission check."""
	return [call for call in f.mock_calls if LEGACY in repr(call)]


class TestNoSaveSyncs(unittest.TestCase):
	def test_an_ordinary_save_through_the_real_controller_touches_no_legacy_row(self):
		for link in (None, "LEGACY-ROW-1"):
			with self.subTest(link=link):
				db = controller_db()
				with controller_site(db) as f:
					doc = ControllerDoc(db, "L")
					doc.fields["lote_amb_reference"] = link
					doc.fields["batch_status"] = "Completed"
					doc.save()
				self.assertEqual(lote_amb_inserts(f), [])
				self.assertEqual(legacy_touched(f), [])
				f.log_error.assert_not_called()
				# the link a record holds is left as it is; a record without one gets none
				self.assertEqual(db.rows["L"]["lote_amb_reference"], link)

	def test_on_update_calls_nothing_at_all(self):
		f = fake_frappe()
		doc = Fields(name="LOTE-00001", lote_amb_reference=None, item_to_manufacture="9907", planned_qty=5)
		with mock.patch.object(bam, "frappe", f):
			self.assertIsNone(bam.BatchAMB.on_update(doc))
		self.assertEqual(f.mock_calls, [])
		self.assertIsNone(doc.lote_amb_reference)

	def test_a_submit_creates_no_legacy_row(self):
		f = fake_frappe()
		doc = Fields(name="LOTE-00001", lote_amb_reference=None)
		steps = []
		for step in (
			"create_stock_entry",
			"update_batch_status",
			"update_work_order_on_completion",
			"notify_manager_on_quantity_variance",
			"notify_stakeholders",
		):
			doc.set(step, lambda *a, _step=step: steps.append(_step))
		doc.set("create_lote_amb_if_needed", lambda: steps.append("create_lote_amb_if_needed"))
		doc.set("sync_with_lote_amb", lambda: steps.append("sync_with_lote_amb"))
		with mock.patch.object(bam, "frappe", f):
			bam.BatchAMB.on_submit(doc)
		self.assertEqual(
			steps,
			[
				"create_stock_entry",
				"update_batch_status",
				"update_work_order_on_completion",
				"notify_manager_on_quantity_variance",
				"notify_stakeholders",
			],
		)
		self.assertEqual(f.mock_calls, [])


class TestTheTwoFunctionsAreOff(unittest.TestCase):
	def test_they_answer_false_and_touch_nothing(self):
		for link in (None, "LEGACY-ROW-1"):
			f = fake_frappe()
			doc = Fields(
				name="LOTE-00001", lote_amb_reference=link, item_to_manufacture="9907", planned_qty=5
			)
			doc.set("sync_with_lote_amb", lambda _doc=doc: bam.BatchAMB.sync_with_lote_amb(_doc))
			before = dict(doc.__dict__)
			with mock.patch.object(bam, "frappe", f):
				self.assertIs(bam.BatchAMB.sync_with_lote_amb(doc), False)
				self.assertIs(bam.BatchAMB.create_lote_amb_if_needed(doc), False)
			self.assertEqual(f.mock_calls, [])
			self.assertEqual(doc.__dict__, before)

	def test_no_code_of_the_app_calls_them_or_makes_a_legacy_row(self):
		for path in sorted(APP.rglob("*.py")):
			if "tests" in path.parts:
				continue
			tree = ast.parse(path.read_text(encoding="utf-8"))
			for node in ast.walk(tree):
				if not isinstance(node, ast.Call):
					continue
				called = ast.unparse(node.func)
				where = f"{path.relative_to(APP)}:{node.lineno}"
				# the wrapper may still name the function it wraps; nothing else calls either
				if called.endswith("sync_with_lote_amb"):
					self.assertEqual(
						(path, self.enclosing(tree, node)), (LOT_PY, "create_lote_amb_if_needed"), where
					)
				self.assertFalse(called.endswith("create_lote_amb_if_needed"), where)
				texts = [
					a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)
				]
				self.assertNotIn(LEGACY, texts, where)  # new_doc / get_doc / db calls on the legacy DocType

	def enclosing(self, tree, node):
		for fn in ast.walk(tree):
			if isinstance(fn, ast.FunctionDef) and node in list(ast.walk(fn)):
				inner = [f for f in ast.walk(fn) if isinstance(f, ast.FunctionDef) and f is not fn]
				if not any(node in list(ast.walk(f)) for f in inner):
					return fn.name
		return None

	def test_no_error_log_title_of_the_sync_is_left(self):
		source = LOT_PY.read_text(encoding="utf-8")
		tree = ast.parse(source)
		logged = [
			ast.unparse(node)
			for node in ast.walk(tree)
			if isinstance(node, ast.Call) and ast.unparse(node.func) == "frappe.log_error"
		]
		self.assertTrue(logged)  # the file does log other things
		self.assertEqual([call for call in logged if "Lote" in call or "Batch AMB Sync" in call], [])


class TestWhatStays(unittest.TestCase):
	def test_the_link_field_is_still_a_link_to_the_legacy_doctype(self):
		fields = {f["fieldname"]: f for f in json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"]}
		field = fields["lote_amb_reference"]
		self.assertEqual((field["fieldtype"], field["options"]), ("Link", LEGACY))
		self.assertFalse(field.get("hidden"))

	def test_a_new_lot_has_the_field_empty_and_a_new_child_its_parents_link(self):
		self.assertIn("lote_amb_reference", bam.CHILD_FIELDS_FROM_PARENT)
		tree = [lot("LOT-1", lote_amb_reference="LEGACY-ROW-1"), lot("SUB-1", "2", "LOT-1")]
		with World(*tree) as world:
			for path in (by_the_button, by_a_hand_filled_form):
				self.assertEqual(world.lots[path(world, "2", "LOT-1")]["lote_amb_reference"], "LEGACY-ROW-1")
			new_lot = world.new(custom_batch_level="1", work_order_ref="WO-TEST-002").insert()
			self.assertIsNone(world.lots[new_lot.name].get("lote_amb_reference"))
			self.assertEqual(legacy_touched(world.f), [])

	def test_no_patch_touches_the_legacy_table_or_the_link(self):
		for path in sorted((APP / "patches").rglob("*.py")):
			text = path.read_text(encoding="utf-8")
			self.assertNotIn("tabLote AMB", text, path.name)
			self.assertNotIn("lote_amb_reference", text, path.name)


class TestTheFormsButton(FormCase):
	def buttons(self, **doc):
		out = self.run_js(
			run=["refresh"],
			doc=dict({"name": "LOTE-00001", "docstatus": 0, "custom_batch_level": "1"}, **doc),
			click="View Lote AMB",
		)
		return [label for label, _group in out["buttons"]], out["routes"]

	def test_a_record_with_a_link_still_has_view_lote_amb(self):
		labels, routes = self.buttons(lote_amb_reference="LEGACY-ROW-1")
		self.assertIn("View Lote AMB", labels)
		self.assertIn(["Form", LEGACY, "LEGACY-ROW-1"], routes)

	def test_a_record_without_a_link_does_not(self):
		labels, routes = self.buttons()
		self.assertNotIn("View Lote AMB", labels)
		self.assertEqual(routes, [])


if __name__ == "__main__":
	unittest.main()
