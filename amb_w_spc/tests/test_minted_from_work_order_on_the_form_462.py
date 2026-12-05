# TASKS-462 (decisions 617, 619), lot app, DB-free: the field `custom_minted_from_work_order` of the DocType JSON
#
#   * item L.1 (decision 617): it stays a Link to Work Order, with `ignore_user_permissions` = 1, so a user's
#     User Permissions on Work Order do not filter or refuse the stored value of a Lot;
#   * item L.2 (decision 619): the field shows right after the lot number `custom_golden_number`, in the same tab,
#     section and column of the form. The form's order is not the JSON's: the shipped field-order Property Setter
#     `Batch AMB-main-field_order` (fixtures/property_setter.json, decision 586: shipped until prod-hardening) decides
#     it. The setter does not list the field, so Frappe 16.17.5 `Meta.sort_fields` (frappe/model/meta.py) puts it
#     right after the field that precedes it in the DocType's own order (`insertion_map.setdefault(self.fields[index
#     - 1].fieldname, [])`). The JSON therefore places it right after `custom_golden_number` (idx 91 -> 92). The
#     tests below run Frappe's REAL `Meta.sort_fields` on the shipped JSON, Custom Fields and setter.
#
# Run: python -m unittest amb_w_spc.tests.test_minted_from_work_order_on_the_form_462   (no site needed)

import importlib.util
import json
import pathlib
import unittest

import frappe
from frappe.model.meta import Meta

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam

LOT_JSON = pathlib.Path(bam.__file__).with_suffix(".json")
FIXTURES = LOT_JSON.parents[3] / "fixtures"
FIELD = "custom_minted_from_work_order"
LOT_NUMBER = "custom_golden_number"
SETTER = "Batch AMB-main-field_order"


def json_field(fieldname):
	(found,) = [
		f for f in json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"] if f["fieldname"] == fieldname
	]
	return found


def shipped_setter():
	(found,) = [
		ps
		for ps in json.loads((FIXTURES / "property_setter.json").read_text(encoding="utf-8"))
		if ps["name"] == SETTER
	]
	return found


def stored_fields():
	"""The DocType's own fields in the order Frappe's meta reads them: the import keeps a field's `idx`, a field
	without one gets its list position (base_document.py `append`), and the meta reads DocField ORDER BY idx; then the
	shipped Custom Fields of Batch AMB, ORDER BY idx (meta.py `add_custom_fields`)."""
	fields = json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"]
	order = sorted(range(len(fields)), key=lambda pos: (fields[pos].get("idx") or pos + 1, pos))
	standard = [frappe._dict(fields[pos], is_custom_field=0) for pos in order]
	custom = sorted(
		(
			cf
			for cf in json.loads((FIXTURES / "custom_field.json").read_text(encoding="utf-8"))
			if cf["dt"] == "Batch AMB"
		),
		key=lambda cf: cf.get("idx") or 0,
	)
	return standard + [frappe._dict(cf, is_custom_field=1) for cf in custom]


class _Meta:
	"""Only what `Meta.sort_fields` reads and writes; the two methods are Frappe's own."""

	sort_fields = Meta.sort_fields
	_update_fields_based_on_order = Meta._update_fields_based_on_order

	def __init__(self, fields, field_order=None):
		self.fields = fields
		self._fields = {f.fieldname: f for f in fields}
		if field_order is not None:
			self.field_order = field_order


def form_order(with_setter=True):
	"""[(fieldname, tab, section, column)] as the form lays them out after Frappe's `Meta.sort_fields`."""
	meta = _Meta(stored_fields(), shipped_setter()["value"] if with_setter else None)
	meta.sort_fields()
	tab, section, column, out = "__details", None, 1, []
	for df in meta.fields:
		if df.fieldtype == "Tab Break":
			tab, section, column = df.fieldname, None, 1
		elif df.fieldtype == "Section Break":
			section, column = df.fieldname, 1
		elif df.fieldtype == "Column Break":
			column += 1
		out.append((df.fieldname, tab, section, column))
	return out


def column_of(order, fieldname):
	"""The fields of `fieldname`'s column, in order."""
	(where,) = [row[1:] for row in order if row[0] == fieldname]
	return [row[0] for row in order if row[1:] == where and row[0] != where[1]]


class TestIgnoreUserPermissions(unittest.TestCase):
	def test_the_field_ignores_user_permissions(self):
		self.assertEqual(json_field(FIELD)["ignore_user_permissions"], 1)

	def test_it_stays_a_read_only_no_copy_link_to_work_order(self):
		df = json_field(FIELD)
		self.assertEqual(
			(df["fieldtype"], df["options"], df["read_only"], df["no_copy"], df["reqd"], df["hidden"]),
			("Link", "Work Order", 1, 1, 0, 0),
		)


class TestBesideTheLotNumberOnTheForm(unittest.TestCase):
	def test_right_after_the_lot_number_in_the_same_tab_section_and_column(self):
		order = form_order()
		names = [row[0] for row in order]
		at = names.index(LOT_NUMBER)
		self.assertEqual(names[at + 1], FIELD)
		self.assertEqual(order[at + 1][1:], order[at][1:])

	def test_the_column_on_the_main_batch_tab(self):
		# the lot number's column: tab "Main Batch", the tab's first (unnamed) section, column 1
		order = form_order()
		(where,) = [row[1:] for row in order if row[0] == LOT_NUMBER]
		self.assertEqual(where, ("main_batch_tab", None, 1))
		self.assertEqual(
			column_of(order, LOT_NUMBER),
			[
				"main_batch_tab",
				"planned_qty",
				LOT_NUMBER,
				FIELD,
				"erpnext_batches",
				"custom_product_family",
				"custom_subfamily",
				"custom_consecutive",
			],
		)

	def test_the_first_view_is_the_details_tab_and_does_not_show_the_lot_number(self):
		# the setter's first field is not a Tab Break, so the form adds its own first tab "Details" (layout.js)
		order = form_order()
		self.assertNotEqual(json_field_or_custom(order[0][0])["fieldtype"], "Tab Break")
		self.assertEqual([row[1] for row in order if row[0] in (LOT_NUMBER, FIELD)], ["main_batch_tab"] * 2)

	def test_the_setter_does_not_list_it_and_the_json_puts_it_after_the_lot_number(self):
		self.assertNotIn(FIELD, json.loads(shipped_setter()["value"]))
		self.assertIn(LOT_NUMBER, json.loads(shipped_setter()["value"]))
		standard = [f.fieldname for f in stored_fields() if not f.is_custom_field]
		self.assertEqual(standard[standard.index(FIELD) - 1], LOT_NUMBER)
		self.assertEqual(json_field(FIELD)["idx"], json_field(LOT_NUMBER)["idx"] + 1)

	def test_frappes_rule_for_a_standard_field_missing_from_the_setter(self):
		meta = pathlib.Path(importlib.util.find_spec("frappe.model.meta").origin).read_text(encoding="utf-8")
		self.assertIn(
			"insertion_map.setdefault(self.fields[index - 1].fieldname, []).append(field.fieldname)", meta
		)

	def test_idx_stays_unique_and_the_fields_below_keep_theirs(self):
		fields = json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"]
		idx = [f["idx"] for f in fields if f.get("idx")]
		self.assertEqual(len(idx), len(set(idx)))
		self.assertEqual(
			[json_field(n)["idx"] for n in (LOT_NUMBER, FIELD, "custom_consecutive", "custom_subfamily")],
			[91, 92, 93, 94],
		)
		self.assertEqual((json_field("actual_completion")["idx"], json_field("work_order")["idx"]), (95, 140))


class TestWithoutTheSetter(unittest.TestCase):
	"""Decision 586 removes the setter at prod-hardening. Removed alone, the JSON's order applies: the field stays in
	the lot number's section and column, but the shipped Custom Field `erpnext_batches` (insert_after the lot number)
	comes between them. 586 must carry the form's order into the JSON and re-anchor that Custom Field to keep it."""

	def test_same_section_and_column_with_only_the_custom_field_anchored_to_the_lot_number_between(self):
		order = form_order(with_setter=False)
		names = [row[0] for row in order]
		at = names.index(LOT_NUMBER)
		self.assertEqual(names[at + 1 : at + 3], ["erpnext_batches", FIELD])
		self.assertEqual(order[at + 2][1:], order[at][1:])


def json_field_or_custom(fieldname):
	(found,) = [f for f in stored_fields() if f.fieldname == fieldname]
	return found


if __name__ == "__main__":
	unittest.main()
