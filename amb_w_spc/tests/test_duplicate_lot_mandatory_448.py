# TASKS-448 site run, defect 3 (decision 580, ruling C.2), lot app, DB-free but with Frappe's REAL mandatory check:
# "Duplicate Batch" of a Lot SAVES.
#
#   * The copy names no Work Order, no number and no batch id of its source (C.2). On the scratch site of the run
#     `work_order_ref` is mandatory (`reqd` 1, the DocType JSON; no Property Setter on it there), and Frappe's server
#     check (`Document._validate_mandatory`, which reads `reqd` only, never `mandatory_depends_on`) refused the
#     copy: HTTP 417 "Error duplicating batch: [Batch AMB, ...]: work_order_ref", and an Error Log row.
#   * Now Frappe's own check, at its own place, does not ask THAT insert for the fields the copy leaves empty
#     (`LOT_COPY_EMPTIES`); it asks for every other mandatory field, and asks for all of them, the Work Order too,
#     at every later save of the copy and at every other insert (a Lot sent by REST with no Work Order).
#
# Why the DB-free tests of C.2 missed it: their document double runs the registered hooks in Frappe's order, but
# not Frappe's `Document._validate`, so no mandatory check ran. Here a double of the insert runs Frappe's REAL
# `Document._validate_mandatory` and `BaseDocument._get_missing_mandatory_fields` over a meta as the site has it,
# right after the save hooks, where Frappe runs it.
#
# Run: python -m unittest amb_w_spc.tests.test_duplicate_lot_mandatory_448   (no site needed)

import unittest
from unittest import mock

import frappe as real_frappe
from frappe.model.base_document import BaseDocument
from frappe.model.document import Document

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_child_copy_is_a_sibling_427 import SavingWorld, tree
from amb_w_spc.tests.test_child_rules_at_insert_426 import LOT_FIELDS, Record
from amb_w_spc.tests.test_lot_quality import Refused

_UNSET = object()

#: the field the patch `w1_batch_origin` adds (a Custom Field, `reqd` 1): one mandatory field the copy does NOT
#: leave empty, so the check is seen asking for it still
ORIGIN = {"fieldname": "custom_batch_origin", "label": "Batch Origin", "fieldtype": "Select", "reqd": 1}


def ident(text, *args, **kwargs):
	return text


class SiteMeta:
	"""The Batch AMB meta as `BaseDocument._get_missing_mandatory_fields` reads it: `meta.get("fields", {"reqd":
	("=", 1)})` and `meta.istable`. `w1_setters`: with the two Property Setters of `w1_batch_origin` on
	`work_order_ref` (`reqd` 0, `mandatory_depends_on`); without them (the scratch site of the run), the JSON's."""

	istable = 0

	def __init__(self, w1_setters=False):
		fields = [dict(f) for f in LOT_FIELDS.values()] + [dict(ORIGIN)]
		for f in fields:
			f.setdefault("parent", "Batch AMB")
			if w1_setters and f["fieldname"] == "work_order_ref":
				f["reqd"] = 0
				f["mandatory_depends_on"] = 'eval:doc.custom_batch_origin!=="Migrated"'
		self.fields = [real_frappe._dict(f) for f in fields]

	def get(self, key, filters=None):
		assert key == "fields" and filters == {"reqd": ("=", 1)}, (key, filters)
		return [f for f in self.fields if f.get("reqd") == 1]


class RealMandatory(unittest.TestCase):
	"""What Frappe's `msgprint` and `_` read, for the length of a test."""

	def setUp(self):
		for key, value in (("flags", real_frappe._dict()), ("message_log", []), ("lang", "en")):
			before = getattr(real_frappe.local, key, _UNSET)
			self.addCleanup(self._restore, key, before)
			setattr(real_frappe.local, key, value)
		for patcher in (
			mock.patch("frappe.model.base_document._", side_effect=ident),
			mock.patch("frappe.utils.messages._", side_effect=ident),
			mock.patch("frappe.utils.html_utils.clean_html", side_effect=lambda text: text),
		):
			patcher.start()
			self.addCleanup(patcher.stop)

	@staticmethod
	def _restore(key, before):
		if before is _UNSET:
			if hasattr(real_frappe.local, key):
				delattr(real_frappe.local, key)
		else:
			setattr(real_frappe.local, key, before)


def site_tree():
	"""The C.2 tree, its records as a site stores them: of type Batch AMB, "Native" (the patch's default)."""
	lots = tree()
	for row in lots:
		row.update(doctype="Batch AMB", custom_batch_origin="Native")
	return lots


def lot_document(meta, marked, **fields):
	"""A REAL `BatchAMB` object (the controller class), built without a database: its fields, its flags and the
	meta given, nothing read."""
	doc = bam.BatchAMB.__new__(bam.BatchAMB)
	values = dict(
		doctype="Batch AMB",
		name="LOTE-NEW-1",
		custom_batch_level="1",
		custom_batch_origin="Native",
		item_to_manufacture="9907",
	)
	values.update(fields)
	doc.__dict__.update(
		values, meta=meta, _table_fieldnames={}, _non_computed_table_fieldnames={}, flags=real_frappe._dict()
	)
	if marked:
		doc.flags[bam.LOT_COPY_WAITS_FOR_ITS_WORK_ORDER] = True
	return doc


class TestFrappesOwnCheckOnTheControllerClass(RealMandatory):
	def missing(self, doc):
		with self.assertRaises(real_frappe.MandatoryError) as raised:
			doc._validate_mandatory()
		return str(raised.exception).rsplit(": ", 1)[1].split(", ")

	def test_the_site_refused_the_copy_and_any_lot_with_no_work_order(self):
		# the scratch site: `reqd` 1 from the JSON, no mark (a REST Lot; the copy as it was before this fix)
		self.assertEqual(self.missing(lot_document(SiteMeta(), marked=False)), ["work_order_ref"])

	def test_the_copy_of_a_lot_at_its_insert_is_not_asked_for_what_it_leaves_empty(self):
		doc = lot_document(SiteMeta(), marked=True)
		doc._validate_mandatory()  # no error
		self.assertEqual(real_frappe.local.message_log, [])

	def test_every_other_mandatory_field_is_still_asked_of_the_copy(self):
		doc = lot_document(SiteMeta(), marked=True, custom_batch_origin=None)
		self.assertEqual(self.missing(doc), ["custom_batch_origin"])

	def test_only_the_fields_the_copy_leaves_empty(self):
		# every field of the meta made mandatory: the copy is asked for all of them but those
		meta = SiteMeta()
		for f in meta.fields:
			f["reqd"] = 1
		doc = lot_document(meta, marked=True)
		missing = set(self.missing(doc))
		empty = {f.fieldname for f in meta.fields if doc.__dict__.get(f.fieldname) is None}
		self.assertGreater(len(empty - set(bam.LOT_COPY_EMPTIES)), 100)
		self.assertEqual(missing, empty - set(bam.LOT_COPY_EMPTIES))
		self.assertEqual(
			set(bam.LOT_COPY_EMPTIES), {"work_order_ref", "work_order", *bam.LOT_IDENTITY_FIELDS}
		)

	def test_a_later_save_of_the_copy_is_asked_for_its_work_order(self):
		# the mark lives only during the insert (`duplicate_batch` takes it off in `finally`)
		self.assertEqual(
			self.missing(lot_document(SiteMeta(), marked=False, title="LOTE-NEW-1")), ["work_order_ref"]
		)
		lot_document(SiteMeta(), marked=False, work_order_ref="WO-TEST-002")._validate_mandatory()

	def test_with_the_w1_setters_the_server_does_not_ask_at_all(self):
		# why the reading of the meta matters: `mandatory_depends_on` is read by the desk form only
		lot_document(SiteMeta(w1_setters=True), marked=False)._validate_mandatory()


class MandatoryRecord(Record):
	"""The insert double of the C.2 tests, plus Frappe's REAL mandatory check where Frappe runs it (`_validate`,
	right after `before_validate` / `validate` / `before_save`), over the site's meta, through the controller's own
	`_get_missing_mandatory_fields`."""

	meta = SiteMeta()
	_validate_mandatory = Document._validate_mandatory
	_get_missing_mandatory_fields = bam.BatchAMB._get_missing_mandatory_fields

	def __init__(self, world, **fields):
		super().__init__(world, **fields)
		self.__dict__["flags"] = real_frappe._dict(self.flags)

	def get_all_children(self):
		return []

	def _step(self, event):
		super()._step(event)
		if event == "before_validate":
			self._validate_mandatory()


class MandatoryWorld(SavingWorld):
	def new(self, **fields):
		doc = MandatoryRecord(self, **fields)
		self.made.append(doc)
		doc._between["before_validate"] = bam.batch_amb_before_save
		return doc


class TestDuplicateBatchOfALotOnTheSitesMeta(RealMandatory):
	def test_the_copy_saves_with_no_number_work_order_or_batch_id_of_the_source(self):
		lots = site_tree()
		lots[0].update(batch_id="9999999903", title="9999999903", work_order="WO-TEST-001")
		with MandatoryWorld(*lots) as world:
			name = bam.duplicate_batch("LOT-1")
			world.f.throw.assert_not_called()
			world.f.log_error.assert_not_called()
			made = world.lots[name]
			for fieldname in bam.LOT_COPY_EMPTIES:
				self.assertIsNone(made.get(fieldname), fieldname)
			self.assertEqual(world.made[-1].flags, {})  # the mark is used up at the insert
			# its next save, still with no Work Order: asked for it, as any save
			with self.assertRaises(real_frappe.MandatoryError):
				world.made[-1]._validate_mandatory()

	def test_a_lot_sent_with_no_work_order_is_still_refused(self):
		# the same double, an insert that is not "Duplicate Batch" (no mark): the site's refusal, as before
		with MandatoryWorld() as world:
			doc = world.new(
				doctype="Batch AMB",
				custom_batch_level="1",
				custom_batch_origin="Native",
				item_to_manufacture="9907",
			)
			with (
				mock.patch.object(bam, "_lock_the_series_row_at_the_insert"),
				self.assertRaises(real_frappe.MandatoryError),
			):
				doc.insert()


class TestTheInstrumentSeesTheDefect(RealMandatory):
	def test_without_the_controllers_rule_the_copy_is_refused_as_on_the_site(self):
		lots = site_tree()
		with (
			mock.patch.object(
				MandatoryRecord, "_get_missing_mandatory_fields", BaseDocument._get_missing_mandatory_fields
			),
			MandatoryWorld(*lots) as world,
			self.assertRaises(Refused),
		):
			bam.duplicate_batch("LOT-1")
		said = world.f.throw.call_args.args[0]
		self.assertTrue(said.startswith("Error duplicating batch: [Batch AMB, "), said)
		self.assertTrue(said.endswith("]: work_order_ref"), said)
		world.f.log_error.assert_called_once()


if __name__ == "__main__":
	unittest.main()
