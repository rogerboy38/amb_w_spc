# TASKS-426 item E (decision 453), DB-free: the rules of a new Sub-lot or Container apply at ITS INSERT, by any
# path.
#
#   * the hierarchy button (`create_hierarchy_record` -> `create_child_batch` -> `lot_quality.insert_child`), a
#     direct call of `create_child_batch`, the form's own Duplicate (a client copy, then a plain insert), a
#     hand-filled form, an import or API insert that carries values of its own: the SAME stored child, field by
#     field
#   * Pending, or inherited for a container directly under a certified lot or sub-lot (decision 344); no
#     certificate link; the history row as `insert_child` writes it; the parent's group flag
#   * a status that arrives with a child is discarded (born Pending), one set during the insert is refused; a Lot
#     with a status of its own is refused as before
#   * the parent is judged at the insert (exists, readable, exactly one level above); a refusal takes no name
#     from the series and leaves the parent untouched, group flag included
#   * "Duplicate Batch" (`insert_copy`) keeps its ruled row "copied from <source>"
#
# How it runs: the document here does what Frappe 16.17.5 `Document.insert` does around the hooks, in its order
# (defaults, `before_insert`, the name, `before_validate`, the row is written, `after_insert`, `on_update`), and
# calls the hooks that hooks.py REGISTERS for Batch AMB, for real, over an in-memory set of lot records. The
# controller's `validate` and `before_save` (the minter, the title, the Work Order reads) need a site and are not
# run; neither is the batch projection (switch-gated).
#
# Run: python -m unittest amb_w_spc.tests.test_child_rules_at_insert_426   (no site needed)

import importlib
import json
import pathlib
import unittest
from unittest import mock

import frappe as real_frappe

from amb_w_spc import hooks
from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_lot_quality import INTERNAL, USER, Refused, fake_frappe, site
from amb_w_spc.tests.test_lot_quality_hierarchy import Fields

APP = pathlib.Path(__file__).resolve().parents[1]
LOT_JSON = json.loads(
	(APP / "sfc_manufacturing" / "doctype" / "batch_amb" / "batch_amb.json").read_text(encoding="utf-8")
)
LOT_FIELDS = {f["fieldname"]: f for f in LOT_JSON["fields"]}


def static_default(field):
	"""Frappe 16.17.5 `frappe.model.create_new.get_static_default_value`, as far as the lot DocType uses it: the
	field's default; with none, a Select takes its FIRST option, which is the empty string where the options
	start with an empty line (site run of TASKS-426, defect 5: the stand-in knew the `default` only, so it stored
	None where a site stores the empty string, and the path comparison could not see the difference)."""
	if field.get("default"):
		return field["default"]
	if (
		field["fieldtype"] == "Select"
		and field.get("options")
		and field["options"] not in ("[Select]", "Loading...")
	):
		return field["options"].split("\n", 1)[0]
	return None


# what a blank new form shows, and what Frappe's `_set_defaults` puts on an insert (`update_if_missing`: on every
# field that is None, every default that is not None)
DEFAULTS = {name: static_default(f) for name, f in LOT_FIELDS.items() if static_default(f) is not None}
# what the form's own Duplicate leaves out (frappe.model.copy_doc: "no copy" fields and the name)
NO_COPY = {name for name, f in LOT_FIELDS.items() if f.get("no_copy")}
LINKS = ("coa_reference", "coa_amb", "coa_amb2")
GUARDED = lq.GUARDED_FIELDS
# the four guarded fields after the status, empty as a birth stores them (site run of TASKS-426, defect 5)
EMPTY = ["", None, None, ""]
EVENTS = hooks.doc_events["Batch AMB"]
HOOK = "amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb."
NOT_RUN = ("amb_w_spc.sfc_manufacturing.batch_projection.project_batch_amb_outputs",)


class Denied(Exception):
	pass


def run_hooks(doc, event):
	for path in EVENTS.get(event, []):
		if path in NOT_RUN:
			continue
		module, name = path.rsplit(".", 1)
		getattr(importlib.import_module(module), name)(doc, event)


class Record(Fields):
	"""A lot document whose insert runs the registered hooks in Frappe's order and writes a row of `world`."""

	def __init__(self, world, **fields):
		super().__init__(**fields)
		self.__dict__["_world"] = world
		self.__dict__["_between"] = {}  # {event: callable(doc)} run right after that event's hooks
		self.__dict__["_in_import"] = False  # a Data Import: `Document._set_defaults` does nothing

	def append(self, table, row):
		self.__dict__[table] = [*(self.__dict__.get(table) or []), row]

	def get_doc_before_save(self):
		return None  # an insert

	def stored(self):
		return {
			k: v for k, v in self.__dict__.items() if k not in ("flags", "_world", "_between", "_in_import")
		}

	def insert(self):
		world = self._world
		for (
			fieldname,
			default,
		) in DEFAULTS.items():  # Document._set_defaults (not under `frappe.flags.in_import`)
			if self.get(fieldname) is None and not self._in_import:
				self.set(fieldname, default)
		self._step("before_insert")
		self.name = world.take_name()  # set_new_name: only now is a name taken from the series
		self._step("before_validate")
		world.lots[self.name] = self.stored()  # db_insert
		self._step("after_insert")
		try:
			self._step("on_update")
		except Exception:
			del world.lots[self.name]  # the request fails: the write is rolled back
			raise
		world.lots[self.name] = self.stored()
		return self

	def _step(self, event):
		run_hooks(self, event)
		if event in self._between:
			self._between[event](self)


class World:
	"""`batch_amb` and `lot_quality` with one fake frappe over an in-memory set of lot records."""

	def __init__(self, *lots, unreadable=()):
		self.lots = {row["name"]: dict(row) for row in lots}
		self.unreadable = set(unreadable)
		self.names_taken = 0
		self.column_writes = []
		self.made = []
		f = self.f = fake_frappe()
		f.PermissionError = Denied
		f.db.get_value.side_effect = self.get_value
		f.get_all.side_effect = self.get_all
		f.db.set_value.side_effect = self.set_value
		f.db.sql.side_effect = self.sql
		f.has_permission.side_effect = self.has_permission
		f.get_doc.side_effect = self.get_doc
		f.new_doc.side_effect = lambda doctype: self.new()
		f.get_meta.side_effect = lambda doctype: mock.Mock(
			get_field=lambda name: mock.Mock(default=LOT_FIELDS.get(name, {}).get("default"))
		)

	def take_name(self):
		self.names_taken += 1
		return f"LOTE-NEW-{self.names_taken}"

	def new(self, **fields):
		doc = Record(self, **fields)
		self.made.append(doc)
		return doc

	def get_value(self, doctype, name, fields, as_dict=False, for_update=False):
		if doctype == "Work Order":
			# TASKS-444 item A3: the insert of a Lot that names a Work Order locks that Work Order's row
			assert fields == "name" and for_update, (fields, for_update)
			return name
		assert doctype == "Batch AMB", doctype
		if isinstance(name, dict):  # filters: the first record that matches
			found = [r for r in self.lots.values() if all(r.get(k) == v for k, v in name.items())]
			row = found[0] if found else None
		else:
			row = self.lots.get(name) if isinstance(name, str) else None
		if isinstance(fields, str):
			return row.get(fields) if row else None
		return real_frappe._dict({f: row.get(f) for f in fields}) if row else None

	# the order `frappe.get_all` answers in: the DocType's sort is by `modified`, which these rows do not carry
	newest_first = False

	def get_all(self, doctype, filters=None, pluck=None):
		assert doctype == "Batch AMB" and pluck, (doctype, pluck)
		found = [r for r in self.lots.values() if all(r.get(k) == v for k, v in (filters or {}).items())]
		return [r.get(pluck) for r in (reversed(found) if self.newest_first else found)]

	def sql(self, query, values=None, **kwargs):
		"""TASKS-444 item A3: what the insert of a Lot that names a Work Order reads: the naming series' row (no
		row here: the DocType's `autoname` is not read from this world, so no key and no statement), and the two
		statements of the look for the Work Order's Lot, answered from the records of this world. Any other
		statement: no rows."""
		if "FROM `tabBatch AMB`" in query and "FOR UPDATE" in query and "creation" in query:
			column = "work_order_ref" if "WHERE work_order_ref = %s" in query else "work_order"
			return [
				(name, row.get("creation"))
				for name, row in self.lots.items()
				if row.get(column) == values[0]
				and (column == "work_order_ref" or row.get("work_order_ref") != values[0])
				and str(row.get("custom_batch_level") or "") in ("", "1")
			]
		return []

	def set_value(self, doctype, name, fieldname, value):
		assert doctype == "Batch AMB", doctype
		self.column_writes.append((name, fieldname, value))
		self.lots[name][fieldname] = value

	def has_permission(self, doctype, ptype="read", doc=None, throw=False):
		allowed = doc not in self.unreadable
		if throw and not allowed:
			raise Denied(doc)
		return allowed

	def get_doc(self, doctype, name):
		assert doctype == "Batch AMB", doctype
		if name not in self.lots:
			raise Refused(f"{name} not found")
		return Fields(**self.lots[name])

	def __enter__(self):
		self.stack = [
			mock.patch.object(bam, "frappe", self.f),
			mock.patch.object(bam, "_", lambda s: s),
			site(frappe=self.f),
		]
		for cm in self.stack:
			cm.__enter__()
		return self

	def __exit__(self, *exc):
		for cm in reversed(self.stack):
			cm.__exit__(*exc)


def lot(name, level="1", parent=None, **more):
	"""A stored lot record of an invented product, at plant "1 (Mix)" (not the field's default plant)."""
	fields = {
		"name": name,
		"title": name,
		"custom_batch_level": level,
		"parent_batch_amb": parent,
		"is_group": 0,
		"work_order_ref": "WO-TEST-001",
		"item_to_manufacture": "9907",
		"current_item_code": "9907",
		"company": "TEST CO",
		"planned_qty": 250.0,
		"custom_golden_number": "9907001261",
		"custom_generated_batch_name": "9907001261",
		"custom_product_family": "99",
		"custom_subfamily": "07",
		"custom_consecutive": "001",
		"custom_plant_code": "1",
		"current_plant2": "1 (Mix)",
		"target_plant": "1 (Mix)",
		"wo_start_date": "2026-11-20",
		"expiry_date": "2028-11-19",
		"quality_status": "Pending",
	}
	return dict(fields, **more)


def certified(row, status="Passed", source="Own certificate"):
	return dict(
		row,
		quality_status=status,
		status_source=source,
		released_by_doctype=INTERNAL,
		released_by="CERT-1",
		certificate_status=status,
		coa_amb2="CERT-1",
		coa_reference="CERT-OLD",
	)


# the three places a child is born in
def plain_tree():
	return [lot("LOT-1"), lot("SUB-1", "2", "LOT-1", title="9907001261-1")]


def certified_tree():
	return [
		certified(lot("LOT-1", is_group=1)),
		certified(lot("SUB-1", "2", "LOT-1", title="9907001261-1"), source="Inherited"),
	]


CASES = {
	# case: (the records there, the new record's level, its parent)
	"a Sub-lot under a Lot with no certificate": (plain_tree, "2", "LOT-1"),
	"a Sub-lot under a certified Lot": (certified_tree, "2", "LOT-1"),
	"a Container under a certified Sub-lot": (certified_tree, "3", "SUB-1"),
	"a Container under a Sub-lot with no certificate": (plain_tree, "3", "SUB-1"),
}


def by_the_button(world, level, parent):
	return bam.create_hierarchy_record(level, parent=parent)["name"]


def by_a_direct_call(world, level, parent):
	out = bam.create_child_batch(parent, level)
	assert out["success"], out
	return out["name"]


def by_a_hand_filled_form(world, level, parent):
	# the user chose the level, the parent and the (mandatory) Work Order; the rest is the blank form's
	doc = world.new(custom_batch_level=level, parent_batch_amb=parent, work_order_ref="WO-TEST-001")
	return doc.insert().name


def by_the_forms_duplicate(world, level, parent):
	# a sibling made by the button, then the form's own Duplicate of it: every field but the "no copy" ones
	source = world.lots[by_the_button(world, level, parent)]
	copy = {k: v for k, v in source.items() if k not in NO_COPY and k != "name"}
	return world.new(**copy).insert().name


def by_an_import_with_values_of_its_own(world, level, parent):
	# an import file or an API call that carries a status, certificate fields, links and a lot number
	doc = world.new(
		custom_batch_level=level,
		parent_batch_amb=parent,
		quality_status="Failed",
		status_source="Own certificate",
		released_by_doctype=INTERNAL,
		released_by="CERT-OTHER",
		certificate_status="Failed",
		coa_reference="CERT-OTHER",
		coa_amb="CERT-OTHER",
		coa_amb2="CERT-OTHER",
		custom_golden_number="1111111111",
		custom_consecutive="111",
	)
	return doc.insert().name


# Site run of TASKS-426 (defect 3): history rows that ARRIVE with a new record. A typed row, as a person or a file
# could send it (not the module's: no `system_generated`).
TYPED_ROW = {
	"date": "2026-11-01",
	"plant": "1 (Mix)",
	"item_code": "9907",
	"batch_reference": "LOT-ELSEWHERE",
	"quality_status": "Passed",
	"processing_action": "Quality Status Changed",
	"changed_by": "someone",
	"comments": "typed by hand",
}


def by_a_copy_that_brings_every_table(world, level, parent):
	# what the scratch-site run did for "the form's Duplicate": the server's `frappe.copy_doc`, whose
	# `ignore_no_copy` is True by default, so EVERY field of the source arrives, "no copy" or not: its status
	# fields, its links and its history rows, whose `batch_reference` names the source. The desk's own Duplicate
	# brings the same where the table's "no copy" is off on the site (a Custom Field or a Property Setter).
	source = world.lots[by_the_button(world, level, parent)]
	rows = [dict(row) for row in source.get("processing_history") or []]
	copy = {k: v for k, v in source.items() if k != "name"}
	copy["processing_history"] = [*rows, dict(TYPED_ROW, batch_reference=source["name"])]
	return world.new(**copy).insert().name


def by_a_hand_filled_form_with_history_rows_typed_in(world, level, parent):
	doc = world.new(
		custom_batch_level=level,
		parent_batch_amb=parent,
		work_order_ref="WO-TEST-001",
		processing_history=[dict(TYPED_ROW), dict(TYPED_ROW, comments="and a second one")],
	)
	return doc.insert().name


def by_a_data_import(world, level, parent):
	# the importer inserts under `frappe.flags.in_import`: the framework's defaults are not run at that insert
	# (`Document._set_defaults` returns at once), so nothing but the rules themselves fills an empty field
	doc = world.new(custom_batch_level=level, parent_batch_amb=parent, work_order_ref="WO-TEST-001")
	doc.__dict__["_in_import"] = True
	return doc.insert().name


PATHS = (
	by_the_button,
	by_a_direct_call,
	by_a_hand_filled_form,
	by_the_forms_duplicate,
	by_an_import_with_values_of_its_own,
	by_a_copy_that_brings_every_table,
	by_a_hand_filled_form_with_history_rows_typed_in,
)


def comparable(row):
	"""A stored child without what differs by nature: its name, and its name inside its own history row. An
	empty value and a zero are the same stored thing (Frappe writes 0 for an empty number); `batch_viewer` is
	the form's own script text, a default of the DocType, not data."""
	out = {k: v for k, v in row.items() if k not in ("name", "batch_viewer") and v not in (None, "", [], 0)}
	out["processing_history"] = [
		{k: v for k, v in r.items() if k != "batch_reference"} for r in row.get("processing_history") or []
	]
	return out


def born(path, case):
	"""-> (the stored child, the world) of one path in one case."""
	tree, level, parent = CASES[case]
	with World(*tree()) as world:
		name = path(world, level, parent)
		return world.lots[name], world


class TestEveryPathGivesTheSameStoredChild(unittest.TestCase):
	def test_field_by_field(self):
		for case in CASES:
			expected, _w = born(by_the_button, case)
			for path in PATHS[1:]:
				with self.subTest(case=case, path=path.__name__):
					child, _w = born(path, case)
					self.assertEqual(comparable(child), comparable(expected))

	def test_what_that_child_is(self):
		# so that "the same" is not "the same wrong thing": the button's child, spelled out
		child, _w = born(by_the_button, "a Sub-lot under a Lot with no certificate")
		self.assertEqual(
			comparable(child),
			{
				"custom_batch_level": "2",
				"parent_batch_amb": "LOT-1",
				"is_group": "0",
				"naming_series": "LOTE-.#####",  # the two Selects with no default: their first option
				"cost_calculation_method": "Manual",
				"work_order_ref": "WO-TEST-001",
				"item_to_manufacture": "9907",
				"original_item_code": "9907",
				"current_item_code": "9907",
				"company": "TEST CO",
				"planned_qty": 250.0,
				"custom_golden_number": "9907001261",
				"custom_generated_batch_name": "9907001261",
				"custom_product_family": "99",
				"custom_subfamily": "07",
				"custom_consecutive": "001",
				"custom_plant_code": "1",
				"current_plant2": "1 (Mix)",
				"target_plant": "1 (Mix)",
				"wo_start_date": "2026-11-20",
				"expiry_date": "2028-11-19",
				"batch_status": "Draft",
				"quality_status": "Pending",
				"processing_history": [],
			},
		)

	def test_pending_with_no_certificate_and_no_link_under_a_parent_with_none(self):
		for path in PATHS:
			for case in (
				"a Sub-lot under a Lot with no certificate",
				"a Container under a Sub-lot with no certificate",
			):
				with self.subTest(case=case, path=path.__name__):
					child, _w = born(path, case)
					self.assertEqual(child["quality_status"], "Pending")
					self.assertEqual([child.get(f) for f in GUARDED[1:]], EMPTY)
					self.assertEqual([child.get(f) for f in LINKS], [None] * 3)
					self.assertEqual(child.get("processing_history") or [], [])  # as insert_child: no row

	def test_a_sub_lot_under_a_certified_lot_is_pending_with_the_one_row(self):
		for path in PATHS:
			with self.subTest(path=path.__name__):
				child, _w = born(path, "a Sub-lot under a certified Lot")
				self.assertEqual(child["quality_status"], "Pending")
				self.assertEqual([child.get(f) for f in GUARDED[1:]], EMPTY)
				self.assertEqual([child.get(f) for f in LINKS], [None] * 3)
				(row,) = child["processing_history"]
				self.assertEqual(
					(row["processing_action"], row["quality_status"], row["plant"], row["item_code"]),
					("Quality Status Changed", "Pending", "1 (Mix)", "9907"),
				)
				self.assertEqual((row["changed_by"], row["batch_reference"]), (USER, child["name"]))
				self.assertIn(
					"created after approval of COA AMB2 CERT-1: Pending until certified", row["comments"]
				)
				self.assertIn("created under LOT-1", row["comments"])

	def test_a_container_under_a_certified_sub_lot_inherits_with_the_one_row(self):
		# decision 344; the letter's E.6 names the duplicated one
		for path in PATHS:
			with self.subTest(path=path.__name__):
				child, _w = born(path, "a Container under a certified Sub-lot")
				self.assertEqual(
					{f: child.get(f) for f in GUARDED},
					{
						"quality_status": "Passed",
						"status_source": "Inherited",
						"released_by_doctype": INTERNAL,
						"released_by": "CERT-1",
						"certificate_status": "Passed",
					},
				)
				self.assertEqual([child.get(f) for f in LINKS], [None] * 3)
				(row,) = child["processing_history"]
				self.assertIn(
					"created after approval of COA AMB2 CERT-1: inherits from SUB-1", row["comments"]
				)
				self.assertEqual(row["batch_reference"], child["name"])

	def test_the_parent_becomes_a_group_once_the_child_exists(self):
		for path in PATHS:
			with self.subTest(path=path.__name__):
				_child, world = born(path, "a Sub-lot under a Lot with no certificate")
				self.assertEqual(world.lots["LOT-1"]["is_group"], 1)
				self.assertIn(("LOT-1", "is_group", 1), world.column_writes)

	def test_a_parent_that_is_a_group_already_is_not_written(self):
		for path in PATHS:
			with self.subTest(path=path.__name__):
				_child, world = born(path, "a Sub-lot under a certified Lot")
				self.assertEqual(world.column_writes, [])

	def test_no_pass_is_left_on_the_document(self):
		for path in PATHS:
			for case in CASES:
				with self.subTest(case=case, path=path.__name__):
					_child, world = born(path, case)
					for doc in world.made:
						self.assertEqual(doc.flags, {})


class TestEveryPathStoresTheSameEmptyValue(unittest.TestCase):
	"""Site run of TASKS-426 (defect 5): `certificate_status` and `status_source` were stored as the empty string
	by the button and as NULL by every other path. Compared here WITHOUT folding an empty string and None (the
	field-by-field comparison above folds them, as Frappe does for a number)."""

	EVERY_PATH = (*PATHS, by_a_data_import)

	def guarded(self, path, case):
		child, _w = born(path, case)
		return {f: child.get(f, "<absent>") for f in GUARDED}

	def test_the_five_fields_are_stored_the_same_by_every_path(self):
		for case in CASES:
			expected = self.guarded(by_the_button, case)
			for path in self.EVERY_PATH[1:]:
				with self.subTest(case=case, path=path.__name__):
					self.assertEqual(repr(self.guarded(path, case)), repr(expected))

	def test_what_is_stored_is_what_the_ruled_writer_always_stored(self):
		# `insert_child` as it was before TASKS-426 (for the button's child): the two Selects empty strings (the
		# framework's default, put back at the insert), the deciding certificate NULL
		for path in self.EVERY_PATH:
			for case in ("a Sub-lot under a Lot with no certificate", "a Sub-lot under a certified Lot"):
				with self.subTest(case=case, path=path.__name__):
					self.assertEqual(
						self.guarded(path, case),
						{
							"quality_status": "Pending",
							"status_source": "",
							"released_by_doctype": None,
							"released_by": None,
							"certificate_status": "",
						},
					)

	def test_the_rules_set_it_themselves_whatever_the_framework_does_before_or_after(self):
		with World(*plain_tree()) as world:
			doc = world.new(custom_batch_level="2", parent_batch_amb="LOT-1", status_source=None)
			lq.born(doc, world.lots["LOT-1"])
			self.assertEqual([doc.__dict__[f] for f in GUARDED], ["Pending", "", None, None, ""])

	def test_the_two_fields_are_the_guarded_selects_whose_first_option_is_empty(self):
		empty_first = {
			name
			for name in GUARDED
			if LOT_FIELDS[name]["fieldtype"] == "Select" and static_default(LOT_FIELDS[name]) == ""
		}
		self.assertEqual(set(lq.BORN_EMPTY), empty_first)
		self.assertEqual(set(lq.BORN_EMPTY.values()), {""})
		self.assertEqual(static_default(LOT_FIELDS["quality_status"]), "Pending")
		for name in ("released_by_doctype", "released_by"):
			self.assertIsNone(static_default(LOT_FIELDS[name]))

	def test_the_guard_and_the_readers_take_both_alike(self):
		# nothing reads the difference: an inherited birth and the guard's comparison are as before
		for path in self.EVERY_PATH:
			with self.subTest(path=path.__name__):
				child = self.guarded(path, "a Container under a certified Sub-lot")
				self.assertEqual(
					(child["status_source"], child["certificate_status"]), ("Inherited", "Passed")
				)
		self.assertEqual(lq._norm("status_source", ""), lq._norm("status_source", None))


class TestNoHistoryRowButTheOneTheBirthWrites(unittest.TestCase):
	"""Site run of TASKS-426 (defect 3; the letter's E.1 "the history row as `insert_child` writes it" and E.6 "a
	duplicated Container under a certified Sub-lot inherits"): on the scratch site the duplicated Container had
	TWO rows, its own and the source's, which names the source record."""

	ARRIVING = (by_a_copy_that_brings_every_table, by_a_hand_filled_form_with_history_rows_typed_in)

	def test_a_duplicated_container_under_a_certified_sub_lot_has_its_one_row(self):
		"""A copy that arrives as an ORDINARY insert (the form's own Duplicate: no `copied_from`) follows the rule
		of any new child: under a certified Sub-lot it inherits (decision 344). REPORTED FOR A RULING after the
		review of TASKS-427 (finding 1): the copy "Duplicate Batch" makes is always Pending since then
		(decision 461), this one is not changed."""
		child, world = born(by_a_copy_that_brings_every_table, "a Container under a certified Sub-lot")
		(row,) = child["processing_history"]
		self.assertIn("created after approval of COA AMB2 CERT-1: inherits from SUB-1", row["comments"])
		self.assertEqual(row["batch_reference"], child["name"])
		self.assertEqual((child["quality_status"], child["status_source"]), ("Passed", "Inherited"))
		# the record it was copied from keeps its own row, untouched
		(source,) = [
			r for n, r in world.lots.items() if r.get("custom_batch_level") == "3" and n != child["name"]
		]
		self.assertEqual([r["batch_reference"] for r in source["processing_history"]], [source["name"]])

	def test_no_row_names_another_record(self):
		for path in self.ARRIVING:
			for case in CASES:
				with self.subTest(case=case, path=path.__name__):
					child, _w = born(path, case)
					rows = child.get("processing_history") or []
					self.assertEqual([r["batch_reference"] for r in rows], [child["name"]] * len(rows))
					self.assertNotIn("typed by hand", " ".join(r["comments"] for r in rows))

	def test_the_number_of_rows_is_the_buttons_in_every_case(self):
		for case, expected in (
			("a Sub-lot under a Lot with no certificate", 0),
			("a Container under a Sub-lot with no certificate", 0),
			("a Sub-lot under a certified Lot", 1),
			("a Container under a certified Sub-lot", 1),
		):
			for path in PATHS:
				with self.subTest(case=case, path=path.__name__):
					child, _w = born(path, case)
					self.assertEqual(len(child.get("processing_history") or []), expected)

	def test_the_rules_empty_the_table_themselves(self):
		# the one place: `born`, whoever calls it (the button's own emptying of its blank child is not what holds)
		with World(*certified_tree()) as world:
			doc = world.new(
				custom_batch_level="3", parent_batch_amb="SUB-1", processing_history=[dict(TYPED_ROW)]
			)
			for fieldname in ("current_plant2", "current_item_code"):
				doc.set(fieldname, world.lots["SUB-1"][fieldname])
			self.assertTrue(lq.born(doc, world.lots["SUB-1"]))
			(row,) = doc.processing_history
			self.assertIn("inherits from SUB-1", row["comments"])
		with World(*plain_tree()) as world:
			doc = world.new(
				custom_batch_level="2", parent_batch_amb="LOT-1", processing_history=[dict(TYPED_ROW)]
			)
			self.assertFalse(lq.born(doc, world.lots["LOT-1"]))
			self.assertEqual(doc.processing_history, [])

	def test_duplicate_batch_keeps_its_one_copied_from_row(self):
		# decisions 346 to 357 are untouched: `insert_copy` empties the copy and `born` writes "copied from"
		with World(*certified_tree()) as world:
			source = world.lots[by_the_button(world, "3", "SUB-1")]
			copy = world.new(**{k: v for k, v in source.items() if k != "name"})
			lq.insert_copy(copy, source["name"])
			(row,) = world.lots[copy.name]["processing_history"]
			self.assertIn("copied from " + source["name"], row["comments"])
			self.assertEqual(row["batch_reference"], copy.name)

	def test_the_other_tables_that_arrive_are_left_as_they_arrive(self):
		"""NOT RULED, pinned as it is so that a change is seen: only the history table is emptied at a birth. The
		record tables a copy or a file may bring (barrels, output products, test results) and the setup table
		(`batch_parameters`) are stored as they arrive on every path but the two that make their own record: the
		button's child is blank, and "Duplicate Batch" empties the record tables (decision 353)."""
		arriving = {
			"container_barrels": [{"barrel_serial_number": "ZT-BARREL-1"}],
			"output_products": [{"item_code": "9907"}],
			"batch_output_products": [{"item_code": "9907"}],
			"quality_test_results": [{"parameter": "invented"}],
			"batch_parameters": [{"parameter": "invented"}],
		}
		with World(*plain_tree()) as world:
			doc = world.new(custom_batch_level="2", parent_batch_amb="LOT-1", work_order_ref="WO-TEST-001")
			for table, rows in arriving.items():
				doc.set(table, [dict(row) for row in rows])
			doc.insert()
			self.assertEqual({t: world.lots[doc.name].get(t) for t in arriving}, arriving)


class TestAStatusOfItsOwn(unittest.TestCase):
	def test_a_hand_filled_sub_lot_with_a_status_typed_in_is_born_pending(self):
		with World(*plain_tree()) as world:
			doc = world.new(
				custom_batch_level="2",
				parent_batch_amb="LOT-1",
				work_order_ref="WO-TEST-001",
				quality_status="Passed",
			)
			doc.insert()
			self.assertEqual(world.lots[doc.name]["quality_status"], "Pending")
			self.assertEqual([world.lots[doc.name].get(f) for f in GUARDED[1:]], EMPTY)

	def test_a_status_set_during_the_insert_is_refused_at_either_line_of_the_guard(self):
		# what a hook or a Server Script could do after the rules ran: the guard still refuses it
		for event, case in (
			("before_insert", "a Sub-lot under a Lot with no certificate"),  # caught at before_validate
			("before_validate", "a Sub-lot under a Lot with no certificate"),  # caught at on_update
			("before_validate", "a Container under a certified Sub-lot"),  # an inherited birth too
			("before_insert", "a Container under a certified Sub-lot"),
		):
			tree, level, parent = CASES[case]
			with self.subTest(after=event, case=case), World(*tree()) as world:
				doc = world.new(
					custom_batch_level=level, parent_batch_amb=parent, work_order_ref="WO-TEST-001"
				)
				doc._between[event] = lambda d: d.set("quality_status", "Failed")
				with self.assertRaises(Refused):
					doc.insert()
				self.assertNotIn(doc.name, world.lots)
				(message,) = world.f.throw.call_args.args[:1]
				self.assertIn("nothing else may set it during the insert", message)
				self.assertIn("to Failed", message)

	def test_a_container_cannot_be_given_a_certificate_other_than_the_one_it_inherits(self):
		tree, level, parent = CASES["a Container under a certified Sub-lot"]
		with World(*tree()) as world:
			doc = world.new(custom_batch_level=level, parent_batch_amb=parent, work_order_ref="WO-TEST-001")
			doc._between["before_validate"] = lambda d: d.set("released_by", "CERT-OTHER")
			with self.assertRaises(Refused):
				doc.insert()

	def test_a_lot_with_a_status_of_its_own_is_refused_as_before(self):
		with World(*plain_tree()) as world:
			doc = world.new(custom_batch_level="1", work_order_ref="WO-TEST-002", quality_status="Passed")
			with self.assertRaises(Refused):
				doc.insert()
			(message,) = world.f.throw.call_args.args[:1]
			self.assertIn("A new lot record starts with the quality status Pending", message)

	def test_a_pass_cannot_arrive_as_data(self):
		values = {
			"quality_status": "Passed",
			"status_source": "Inherited",
			"released_by_doctype": INTERNAL,
			"released_by": "CERT-1",
			"certificate_status": "Passed",
		}
		for forged in ({"values": values}, values, "lot_quality_birth", True, mock.Mock(values=values)):
			with self.subTest(forged=type(forged).__name__), World(*plain_tree()) as world:
				# on a Lot, which does not pass through the rules: the forged pass must not open the guard
				doc = world.new(custom_batch_level="1", work_order_ref="WO-TEST-002", **values)
				doc.flags[lq.BIRTH_FLAG] = forged
				self.assertIsNone(lq._birth_of(doc))
				with self.assertRaises(Refused):
					doc.insert()

	def test_the_pass_does_not_open_a_later_save_of_the_same_document(self):
		with World(*certified_tree()) as world:
			doc = world.new(custom_batch_level="3", parent_batch_amb="SUB-1", work_order_ref="WO-TEST-001")
			doc.insert()
			stored = Fields(**world.lots[doc.name])
			doc.get_doc_before_save = lambda: stored  # a save of a stored record
			doc.set("quality_status", "Failed")
			with self.assertRaises(Refused):
				lq.refuse_hand_change(doc, "before_validate")
			# and a pass left on a stored record's document (it never is) would not be read for a save
			doc.flags[lq.BIRTH_FLAG] = lq._Birth({f: doc.get(f) for f in GUARDED})
			with self.assertRaises(Refused):
				lq.refuse_hand_change(doc, "before_validate")


class TestWhatAChildTakesFromItsParent(unittest.TestCase):
	def insert(self, world=None, **fields):
		with world or World(*plain_tree()) as w:
			doc = w.new(**dict({"custom_batch_level": "2", "parent_batch_amb": "LOT-1"}, **fields))
			doc.insert()
			return w.lots[doc.name]

	def test_the_lot_number_is_the_parents_whatever_arrived(self):
		child = self.insert(
			work_order_ref="WO-TEST-001",
			custom_golden_number="1111111111",
			custom_generated_batch_name="1111111111",
			custom_product_family="11",
			custom_subfamily="11",
			custom_consecutive="111",
		)
		self.assertEqual(
			[child[f] for f in bam.CHILD_IDENTITY_FROM_PARENT],
			["9907001261", "9907001261", "99", "07", "001"],
		)

	def test_a_migrated_record_keeps_the_number_it_came_with(self):
		child = self.insert(
			work_order_ref="WO-TEST-001", custom_batch_origin="Migrated", custom_golden_number="LEG-0042"
		)
		self.assertEqual(child["custom_golden_number"], "LEG-0042")

	def test_a_parent_with_no_number_does_not_empty_the_childs(self):
		world = World(lot("LOT-1", custom_golden_number=None, custom_consecutive=None))
		child = self.insert(world, work_order_ref="WO-TEST-001", custom_golden_number="9907002261")
		self.assertEqual(child["custom_golden_number"], "9907002261")

	def test_what_a_person_chose_on_the_form_is_kept(self):
		# the Work Order is the Lot's: since TASKS-427 item A.6 (decision 464) another one is refused
		# (test_child_on_its_lots_work_order_427); every other field a person chose is kept
		child = self.insert(
			work_order_ref="WO-TEST-001",
			item_to_manufacture="9908",
			current_item_code="9908",
			current_plant2="2 (Dry)",
			planned_qty=40.0,
			company="OTHER TEST CO",
		)
		self.assertEqual(
			[
				child[f]
				for f in (
					"work_order_ref",
					"item_to_manufacture",
					"current_item_code",
					"current_plant2",
					"planned_qty",
					"company",
				)
			],
			["WO-TEST-001", "9908", "9908", "2 (Dry)", 40.0, "OTHER TEST CO"],
		)
		# what it left empty is the parent's
		self.assertEqual(
			(child["custom_plant_code"], child["wo_start_date"], child["original_item_code"]),
			("1", "2026-11-20", "9907"),
		)

	def test_a_value_the_blank_form_shows_untouched_is_not_taken_as_chosen(self):
		# the DocType's own defaults: a blank form shows them in these three fields
		self.assertEqual(
			(DEFAULTS["current_plant2"], DEFAULTS["target_plant"], DEFAULTS["planned_qty"]),
			("3 (Juice)", "2 (Dry)", "1"),
		)
		child = self.insert(work_order_ref="WO-TEST-001")
		self.assertEqual(
			(child["current_plant2"], child["target_plant"], child["planned_qty"]),
			("1 (Mix)", "1 (Mix)", 250.0),
		)

	def test_the_button_takes_every_listed_field_from_the_parent(self):
		with World(*plain_tree()):
			child = Fields(current_plant2="2 (Dry)", work_order_ref="WO-TEST-009", custom_golden_number="X")
			bam._take_from_parent(child, Fields(**lot("LOT-1")), keep_what_was_sent=False)
		self.assertEqual(
			(child.current_plant2, child.work_order_ref, child.custom_golden_number),
			("1 (Mix)", "WO-TEST-001", "9907001261"),
		)

	def test_the_list_is_what_the_button_always_copied(self):
		self.assertEqual(
			set(bam.CHILD_FIELDS_FROM_PARENT),
			{
				"work_order_ref", "sales_order_related", "item_to_manufacture", "original_item_code",
				"current_item_code", "company", "planned_qty", "bom_formula", "tds_link", "sample_request_ref",
				"lote_amb_reference", "stock_entry_reference", "custom_golden_number",
				"custom_generated_batch_name", "custom_product_family", "custom_subfamily", "custom_consecutive",
				"custom_consecutive_number", "custom_sublot_consecutive", "production_plant_name",
				"production_plant", "custom_plant_code", "current_plant2", "target_plant", "wo_start_date",
				"expiry_date", "tds_item_name", "item_code", "tds_info",
			},
		)  # fmt: skip
		self.assertFalse(set(bam.CHILD_FIELDS_FROM_PARENT) & {*GUARDED, *LINKS, "title", "is_group"})


class TestTheTitleOfADuplicate(unittest.TestCase):
	def test_a_title_a_sibling_holds_is_emptied_so_that_the_controller_composes_one(self):
		with World(*plain_tree()) as world:
			doc = world.new(
				custom_batch_level="2",
				parent_batch_amb="LOT-1",
				work_order_ref="WO-TEST-001",
				title="9907001261-1",
			)
			doc.insert()
			self.assertIsNone(world.lots[doc.name].get("title"))

	def test_a_title_no_sibling_holds_is_kept(self):
		with World(*plain_tree()) as world:
			doc = world.new(
				custom_batch_level="2",
				parent_batch_amb="LOT-1",
				work_order_ref="WO-TEST-001",
				title="ZT invented title",
			)
			doc.insert()
			self.assertEqual(world.lots[doc.name]["title"], "ZT invented title")

	def test_a_server_copy_starts_with_no_title(self):
		copy = Fields(title="9907001261-1", quality_status="Passed")
		lq.reset_for_copy(copy)
		self.assertIsNone(copy.title)


WRONG_PARENTS = (
	("2", "SUB-1"),  # a Sub-lot under a Sub-lot
	("3", "LOT-1"),  # a Container directly under a Lot
	("3", "CON-1"),  # a Container under a Container
	("4", "SUB-1"),  # a barrel record under a Sub-lot
	("2", "GONE"),  # a record that does not exist
	("2", None),  # no parent
	("3", ""),
)


def refusal_tree():
	return [*plain_tree(), lot("CON-1", "3", "SUB-1", title="9907001261-1-C001")]


class TestARefusalLeavesTheParentUntouched(unittest.TestCase):
	def refused(self, world, attempt, error=Refused):
		before = json.dumps(world.lots, sort_keys=True, default=str)
		with self.assertRaises(error):
			attempt()
		self.assertEqual(json.dumps(world.lots, sort_keys=True, default=str), before)
		self.assertEqual(world.column_writes, [])
		self.assertEqual(world.names_taken, 0)  # refused before a name is taken from the series
		world.f.db.set_value.assert_not_called()

	def test_a_wrong_parent_by_a_plain_insert(self):
		for level, parent in WRONG_PARENTS:
			with self.subTest(level=level, parent=parent), World(*refusal_tree()) as world:
				doc = world.new(
					custom_batch_level=level, parent_batch_amb=parent, work_order_ref="WO-TEST-001"
				)
				self.refused(world, doc.insert)

	def test_a_wrong_parent_by_the_button(self):
		for level, parent in WRONG_PARENTS:
			with self.subTest(level=level, parent=parent), World(*refusal_tree()) as world:
				self.refused(world, lambda: bam.create_hierarchy_record(level, parent=parent))

	def test_a_direct_call_of_create_child_batch_is_judged_too(self):
		# it reports a refusal as a result (its contract, LOOP-4), and the request then commits: nothing may
		# have been written by then
		for level, parent in (("2", "SUB-1"), ("3", "LOT-1"), ("3", "CON-1")):
			with self.subTest(level=level, parent=parent), World(*refusal_tree()) as world:
				before = json.dumps(world.lots, sort_keys=True, default=str)
				out = bam.create_child_batch(parent, level)
				self.assertEqual((out["success"], out["consumed_name"]), (False, None))
				# (the fake `frappe.throw` raises without the text: read what it was called with)
				self.assertIn("cannot be the parent of a", world.f.throw.call_args.args[0])
				self.assertEqual(json.dumps(world.lots, sort_keys=True, default=str), before)
				self.assertEqual((world.column_writes, world.names_taken), ([], 0))
				world.f.db.commit.assert_not_called()

	def test_the_refusal_says_which_record_and_both_levels(self):
		with World(*refusal_tree()) as world:
			doc = world.new(custom_batch_level="3", parent_batch_amb="LOT-1", work_order_ref="WO-TEST-001")
			with self.assertRaises(Refused):
				doc.insert()
			self.assertEqual(
				world.f.throw.call_args.args[0],
				"LOT-1 cannot be the parent of a Container: it is a Lot, and a Container goes under a Sub-lot.",
			)

	def test_a_parent_the_user_may_not_read(self):
		for path in (by_a_hand_filled_form, by_a_direct_call, by_the_button):
			with self.subTest(path=path.__name__), World(*refusal_tree(), unreadable={"LOT-1"}) as world:
				self.refused(world, lambda: path(world, "2", "LOT-1"), error=Denied)
				world.f.log_error.assert_not_called()  # a refusal, not a defect: no Error Log row

	def test_an_insert_made_with_ignore_permissions_is_not_asked_for_read(self):
		with World(*refusal_tree(), unreadable={"LOT-1"}) as world:
			doc = world.new(custom_batch_level="2", parent_batch_amb="LOT-1", work_order_ref="WO-TEST-001")
			doc.flags["ignore_permissions"] = True
			doc.insert()
			self.assertEqual(world.lots[doc.name]["quality_status"], "Pending")

	def test_a_child_refused_by_the_guard_after_its_row_was_written_takes_the_flag_back_with_it(self):
		# the group flag is written after the child's row, inside the same request: a refusal after that point
		# fails the request, which rolls both back (here: the row is removed; the flag write is the one the
		# database would undo). What matters: no flag is written BEFORE the child exists.
		with World(*plain_tree()) as world:
			order = []
			world.f.db.set_value.side_effect = lambda *a: order.append("group flag")
			doc = world.new(custom_batch_level="2", parent_batch_amb="LOT-1", work_order_ref="WO-TEST-001")
			doc._between["before_validate"] = lambda d: order.append("row about to be written")
			doc.insert()
			self.assertEqual(order, ["row about to be written", "group flag"])

	def test_a_lot_is_left_alone_by_the_insert_hooks(self):
		with World(*plain_tree()) as world:
			doc = world.new(custom_batch_level="1", work_order_ref="WO-TEST-002", custom_golden_number="X")
			doc.insert()
			self.assertEqual(world.lots[doc.name]["custom_golden_number"], "X")
			self.assertEqual(world.column_writes, [])
			world.f.get_doc.assert_not_called()


class TestDuplicateBatchKeepsItsRuledRow(unittest.TestCase):
	"""Decisions 346 to 357: the server copy goes through the same rules and says "copied from"."""

	def copy_of(self, source, tree):
		with World(*tree) as world:
			copy = world.new(**{k: v for k, v in world.lots[source].items() if k != "name"})
			lq.insert_copy(copy, source)
			return world.lots[copy.name], world

	def test_a_copied_sub_lot_is_pending_with_one_row_that_names_its_source(self):
		copy, world = self.copy_of("SUB-1", certified_tree())
		self.assertEqual(copy["quality_status"], "Pending")
		self.assertEqual([copy.get(f) for f in (*GUARDED[1:], *LINKS)], [*EMPTY, None, None, None])
		(row,) = copy["processing_history"]
		self.assertIn("Pending until certified", row["comments"])
		self.assertIn("copied from SUB-1", row["comments"])
		self.assertEqual(copy["parent_batch_amb"], "LOT-1")
		self.assertEqual(world.made[0].flags, {})

	def test_a_copied_container_under_a_certified_sub_lot_is_pending(self):
		"""Decision 461 (review of TASKS-427, finding 1; before it this copy inherited): always Pending."""
		tree = [*certified_tree(), certified(lot("CON-1", "3", "SUB-1"), source="Inherited")]
		copy, _world = self.copy_of("CON-1", tree)
		self.assertEqual(copy["quality_status"], "Pending")
		self.assertEqual([copy.get(f) for f in (*GUARDED[1:], *LINKS)], [*EMPTY, None, None, None])
		(row,) = copy["processing_history"]
		self.assertIn("a copy is born Pending and does not inherit", row["comments"])
		self.assertNotIn("inherits from", row["comments"])
		self.assertIn("copied from CON-1", row["comments"])

	def test_a_copied_lot_has_the_one_row_and_the_rules_run_once(self):
		# a copy of a Lot names no Work Order, as `duplicate_batch` empties both fields: since TASKS-444 item A3 a
		# second Lot of the same Work Order is refused at its insert (test_one_lot_at_every_insert_444)
		tree = [dict(row, work_order_ref=None) if row["name"] == "LOT-1" else row for row in plain_tree()]
		copy, world = self.copy_of("LOT-1", tree)
		(row,) = copy["processing_history"]
		self.assertIn("copied from LOT-1", row["comments"])
		self.assertEqual(world.column_writes, [])  # a lot has no parent to flag

	def test_the_copy_of_a_child_makes_its_parent_a_group(self):
		_copy, world = self.copy_of("SUB-1", plain_tree())
		self.assertEqual(world.lots["LOT-1"]["is_group"], 1)

	def test_what_duplicate_batch_emptied_on_the_copy_is_not_filled_from_the_parent(self):
		# the insert hook leaves a record that came through `insert_child` as its caller prepared it: what the
		# caller of `insert_copy` emptied stays empty. (Since TASKS-427 item A.4 `duplicate_batch` prepares the
		# copy of a Sub-lot or Container with its Lot's number and Work Order: test_child_copy_is_a_sibling_427.)
		with World(*plain_tree()) as world:
			fields = {k: v for k, v in world.lots["SUB-1"].items() if k != "name"}
			copy = world.new(**dict(fields, work_order_ref=None, custom_golden_number=None))
			lq.insert_copy(copy, "SUB-1")
			stored = world.lots[copy.name]
			# ... except the Work Order: since TASKS-427 item A.6 an EMPTY one is the Lot's, by every path
			self.assertEqual(
				(stored["work_order_ref"], stored["custom_golden_number"]), ("WO-TEST-001", None)
			)

	def test_the_rules_are_not_applied_a_second_time_by_the_insert_hook(self):
		with World(*certified_tree()) as world, mock.patch.object(lq, "born", wraps=lq.born) as rules:
			copy = world.new(**{k: v for k, v in world.lots["SUB-1"].items() if k != "name"})
			lq.insert_copy(copy, "SUB-1")
			self.assertEqual(rules.call_count, 1)
			by_the_button(world, "3", "SUB-1")
			self.assertEqual(rules.call_count, 2)
			by_a_hand_filled_form(world, "3", "SUB-1")
			self.assertEqual(rules.call_count, 3)


class TestOnePlaceHoldsTheRules(unittest.TestCase):
	def test_the_hooks_are_registered_for_the_lot_record(self):
		self.assertEqual(EVENTS["before_insert"], [HOOK + "batch_amb_before_insert"])
		self.assertEqual(EVENTS["after_insert"][0], HOOK + "batch_amb_after_insert")
		for event in ("before_validate", "on_update"):
			self.assertEqual(EVENTS[event][0], HOOK + "batch_amb_quality_status_guard")

	def test_the_button_no_longer_writes_the_group_flag_or_the_links_itself(self):
		import ast
		import inspect

		tree = ast.parse(inspect.getsource(bam.create_child_batch))
		calls = {
			n.func.attr
			for n in ast.walk(tree)
			if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
		}
		self.assertNotIn("db_set", calls)
		self.assertNotIn("set_value", calls)
		assigned = {
			t.attr
			for n in ast.walk(tree)
			if isinstance(n, ast.Assign)
			for t in n.targets
			if isinstance(t, ast.Attribute)
		}
		self.assertFalse(assigned & {*GUARDED, *LINKS, "is_group"})

	def test_insert_child_only_prepares_and_inserts(self):
		import inspect

		source = inspect.getsource(lq.insert_child)
		self.assertIn("born(child, parent, copied_from)", source)
		for rule in ("_inherits_at_birth", "_history_row", "PENDING", "COPY_CLEARED_LINKS"):
			self.assertNotIn(rule, source.split('"""')[2])


class TestTheRefusalIsInSpanishToo(unittest.TestCase):
	def test_the_new_refusal_of_the_guard_has_its_translation(self):
		import csv
		import inspect

		with open(APP / "translations" / "es.csv", encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		text = (
			"The quality status of a new lot record is given by the rules of its level at its insert, and "
			"nothing else may set it during the insert ({0}: {1})."
		)
		self.assertIn(f'"{text}"', inspect.getsource(lq.refuse_hand_change))
		self.assertIn("({0}: {1})", shipped[text])
		self.assertNotEqual(shipped[text], text)


if __name__ == "__main__":
	unittest.main()
