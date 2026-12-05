# TASKS-461 item K.2 (decision 614), lot app, DB-free: the Work Order a lot number was minted from is STORED, in the
# new read-only, "no copy" field `custom_minted_from_work_order` of the DocType JSON (beside the other identity fields
# of a Lot), and written by the server only.
#
#   * the minter writes it in the same save as the number, at every mint: `BatchAMB.set_batch_naming` and its mirror
#     `_run_golden_number_logic` (switch off: the Work Order's consecutive; switch on: the counter), the creator's
#     insert (`create_lot_from_work_order` -> `_new_lot_of` -> insert), any other insert that names a Work Order, the
#     mint of a waiting "Duplicate Batch" copy at the save that names its Work Order, a save that empties the number,
#     and the hook's path for a record loaded without the class (`_set_batch_naming_on_doc`, copied back);
#   * empty for a number that came from no Work Order: the fallback "001" (no `work_order_ref`; the older
#     `work_order` alone is not read by the minter), a kept, typed, copied or Migrated number, a Sub-lot's;
#   * never from a request: what the form, a REST insert or update, `frappe.client.set_value` or a Data Import sends
#     in the field is overwritten at `before_validate` (`_minted_from_work_order_as_stored`, first in
#     `batch_amb_lot_work_order`, which Frappe runs also under `ignore_validate`): an insert gets it empty, a save the
#     stored value, or empty when the save changes or empties the number;
#   * the field and its two Spanish rows (label and description).
#
# Run: python -m unittest amb_w_spc.tests.test_minted_from_work_order_461   (no site needed)

import csv
import inspect
import json
import pathlib
import unittest
from unittest import mock

from amb_w_spc import hooks
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_hierarchy_button_425 import ES_CSV
from amb_w_spc.tests.test_one_lot_at_every_insert_444 import by_a_data_import, by_rest
from amb_w_spc.tests.test_one_lot_at_every_insert_444 import by_the_form as by_the_form_insert
from amb_w_spc.tests.test_stored_number_kept_426 import Lot, Plain, one_save, site
from amb_w_spc.tests.test_work_order_at_a_save_446 import PATHS, saved, stored
from amb_w_spc.tests.test_work_order_at_a_save_446 import site as save_site

LOT_JSON = pathlib.Path(bam.__file__).with_suffix(".json")
FIELD = "custom_minted_from_work_order"
#: invented Work Orders: the minter takes the first three characters of the last part ("042", "051")
WO, OTHER_WO = "MFG-WO-04299", "MFG-WO-05199"
SENT = "MFG-WO-06699"  # what a request sends in the field
#: invented numbers (item "9999", mint year "26" as the test site's clock, plant "1"): minted from WO, from OTHER_WO,
#: from no Work Order, and the counter's next number with the switch on (every register answers 7)
FROM_WO, FROM_OTHER, FROM_NONE, COUNTER = "9999042261", "9999051261", "9999001261", "9999008261"
LABEL = "Minted from Work Order"
DESCRIPTION = (
	"Set by the server only, when the lot number is made from this Work Order. Empty for a number that came from no "
	"Work Order."
)


def a_new_lot(**fields):
	return Lot(new=True, **dict({"item_to_manufacture": "9999", "custom_golden_number": None}, **fields))


def a_stored_lot(stored_fields, **sent):
	"""A stored Lot: Frappe's stored row (`get_doc_before_save`) holds `stored_fields`, the request sends `sent`."""
	row = dict({"item_to_manufacture": "9999", "custom_batch_level": "1"}, **stored_fields)
	doc = Lot(**dict(row, **sent))
	doc.__dict__["_before"] = dict(row)
	return doc


def a_save(doc, switch=False, highest=7):
	"""One save of `doc` from `before_validate` on: the server's value of the field, then the naming of one save."""
	with site(switch=switch, highest=highest) as f:
		bam._minted_from_work_order_as_stored(doc)
		one_save(doc)
	f.throw.assert_not_called()
	return doc


class TestTheFieldInTheDoctypeJson(unittest.TestCase):
	def test_a_read_only_no_copy_link_to_work_order_beside_the_identity_fields(self):
		fields = json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"]
		names = [df["fieldname"] for df in fields]
		(df,) = [df for df in fields if df["fieldname"] == FIELD]
		self.assertEqual(
			(df["fieldtype"], df["options"], df["read_only"], df["no_copy"], df["reqd"], df["hidden"]),
			("Link", "Work Order", 1, 1, 0, 0),
		)
		self.assertEqual((df["label"], df["description"]), (LABEL, DESCRIPTION))
		# right after the lot number, in the same section (TASKS-462 item L.2 moved it up from after the number's
		# parts; the form's order is pinned in test_minted_from_work_order_on_the_form_462)
		self.assertEqual(
			names[names.index("custom_golden_number") : names.index("custom_subfamily") + 1],
			["custom_golden_number", FIELD, "custom_consecutive", "custom_subfamily"],
		)
		self.assertEqual(bam.MINTED_FROM_WORK_ORDER, FIELD)
		self.assertIn(FIELD, bam.LOT_IDENTITY_FIELDS)

	def test_no_fixture_defines_it(self):
		app = LOT_JSON.parents[3]
		for fixture in ("custom_field.json", "property_setter.json"):
			text = (app / "fixtures" / fixture).read_text(encoding="utf-8")
			self.assertNotIn(FIELD, text)

	def test_label_and_description_in_spanish(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		self.assertEqual(shipped[LABEL], "Orden de Trabajo de la que se generó el número")
		self.assertEqual(
			shipped[DESCRIPTION],
			"Lo escribe solo el servidor, cuando el número de lote se genera a partir de esta Orden de Trabajo. "
			"Vacío para un número que no vino de ninguna Orden de Trabajo.",
		)


class TestWrittenAtEveryMint(unittest.TestCase):
	def test_the_class_minter_switch_off_and_on(self):
		for switch, number in ((False, FROM_WO), (True, COUNTER)):
			with self.subTest(switch=switch):
				doc = a_save(a_new_lot(work_order_ref=WO), switch=switch)
				self.assertEqual((doc.custom_golden_number, getattr(doc, FIELD)), (number, WO))

	def test_the_mirror_switch_off_and_on(self):
		for switch, number in ((False, FROM_WO), (True, COUNTER)):
			with self.subTest(switch=switch):
				doc = Plain(item_to_manufacture="9999", work_order_ref=WO, custom_golden_number=None)
				doc.__dict__["_before"] = None
				with site(switch=switch, highest=7) as f:
					bam._run_golden_number_logic(doc)
				f.throw.assert_not_called()
				self.assertEqual((doc.custom_golden_number, getattr(doc, FIELD)), (number, WO))

	def test_the_mirror_of_a_number_from_no_work_order(self):
		doc = Plain(item_to_manufacture="9999", custom_golden_number=None)
		doc.__dict__["_before"] = None
		with site():
			bam._run_golden_number_logic(doc)
		self.assertEqual((doc.custom_golden_number, getattr(doc, FIELD)), (FROM_NONE, None))

	def test_the_creators_lot_at_its_insert(self):
		# create_lot_from_work_order -> _new_lot_of(<the Work Order's row>) -> insert: before_validate, then validate
		lot = a_new_lot(item_to_manufacture=None)
		with site() as f:
			f.new_doc.return_value = lot
			made = bam._new_lot_of({"name": WO, "production_item": "9999", "company": "TEST CO"})
		self.assertIs(made, lot)
		a_save(lot)
		self.assertEqual((lot.custom_golden_number, getattr(lot, FIELD)), (FROM_WO, WO))

	def test_a_waiting_copy_at_the_save_that_names_its_work_order(self):
		# "Duplicate Batch" of a Lot: stored with no number and no Work Order; the save that names one mints
		doc = a_stored_lot({"custom_golden_number": None, "work_order_ref": None}, work_order_ref=OTHER_WO)
		a_save(doc)
		self.assertEqual((doc.custom_golden_number, getattr(doc, FIELD)), (FROM_OTHER, OTHER_WO))

	def test_a_save_that_empties_the_number_mints_again_and_records_that_mint(self):
		doc = a_stored_lot(
			{"custom_golden_number": FROM_WO, "work_order_ref": WO, FIELD: WO},
			custom_golden_number=None,
			work_order_ref=OTHER_WO,
			**{FIELD: SENT},
		)
		a_save(doc)
		self.assertEqual((doc.custom_golden_number, getattr(doc, FIELD)), (FROM_OTHER, OTHER_WO))

	def test_the_hook_path_of_a_record_loaded_without_the_class(self):
		# `_set_batch_naming_on_doc`: the class method runs on a copy loaded from the table; the field is copied back
		plain = Plain(item_to_manufacture="9999", work_order_ref=WO, custom_golden_number=None)
		plain.__dict__["_before"] = {"custom_batch_level": "1", "custom_golden_number": None}
		loaded = a_stored_lot({"custom_golden_number": None, "work_order_ref": WO})
		with site() as f:
			f.db.exists.return_value = True
			f.get_doc.return_value = loaded
			bam._set_batch_naming_on_doc(plain)
		f.throw.assert_not_called()
		self.assertEqual((plain.custom_golden_number, getattr(plain, FIELD)), (FROM_WO, WO))
		self.assertIn("MINTED_FROM_WORK_ORDER", inspect.getsource(bam._set_batch_naming_on_doc))


class TestEmptyForANumberFromNoWorkOrder(unittest.TestCase):
	def test_the_fallback_001_and_the_older_field_alone(self):
		for fields in ({}, {"work_order": WO}):
			with self.subTest(**fields):
				doc = a_save(a_new_lot(**fields))
				self.assertEqual((doc.custom_golden_number, getattr(doc, FIELD)), (FROM_NONE, None))

	def test_a_kept_typed_copied_or_migrated_number(self):
		for fields in (
			{
				"custom_golden_number": FROM_WO,
				"work_order_ref": WO,
			},  # an insert that sends a minted-looking number
			{"custom_golden_number": "LEGACY-TEST-1", "work_order_ref": WO},
			{"custom_golden_number": "9999042991", "custom_batch_origin": "Migrated", "work_order_ref": WO},
		):
			with self.subTest(**fields):
				doc = a_new_lot(**dict(fields, **{FIELD: SENT}))
				a_save(doc)
				self.assertEqual(doc.custom_golden_number, fields["custom_golden_number"])
				self.assertIsNone(getattr(doc, FIELD))

	def test_a_save_that_types_another_number(self):
		doc = a_stored_lot(
			{"custom_golden_number": FROM_WO, "work_order_ref": WO, FIELD: WO},
			custom_golden_number=FROM_OTHER,
		)
		with site(highest=7) as f:
			f.db.sql.side_effect = lambda *a, **k: []
			bam._minted_from_work_order_as_stored(doc)
			one_save(doc)
		self.assertEqual((doc.custom_golden_number, getattr(doc, FIELD)), (FROM_OTHER, None))

	def test_a_sub_lot(self):
		doc = Lot(
			new=True, custom_batch_level="2", work_order_ref=WO, custom_golden_number=None, **{FIELD: SENT}
		)
		with site():
			bam._minted_from_work_order_as_stored(doc)
			doc.set_batch_naming()
		self.assertIsNone(getattr(doc, FIELD))


class TestNeverFromARequest(unittest.TestCase):
	"""Overwritten, not refused: the request's value is replaced at `before_validate`, by every path."""

	def test_every_save_path_keeps_the_stored_value(self):
		for path in PATHS:
			for kept in (WO, None):
				with self.subTest(path=path.__name__, stored=kept), save_site() as s:
					row = stored(custom_golden_number=FROM_WO, **{FIELD: kept})
					doc = saved(path(row, **{FIELD: SENT}))
					s.f.throw.assert_not_called()
					self.assertEqual(doc.get(FIELD), kept)
					self.assertEqual(s.events, [])  # nothing read, nothing locked

	def test_every_save_path_that_changes_the_number_clears_it(self):
		for path in PATHS:
			with self.subTest(path=path.__name__), save_site():
				row = stored(custom_golden_number=FROM_WO, **{FIELD: "WO-TEST-000"})
				doc = saved(path(row, custom_golden_number=FROM_OTHER, **{FIELD: SENT}))
				self.assertIsNone(doc.get(FIELD))

	def test_every_insert_path_gets_it_empty_before_the_minter(self):
		for path in (by_the_form_insert, by_rest, by_a_data_import):
			with self.subTest(path=path.__name__):
				doc = path(**{"custom_batch_level": "1", "work_order_ref": WO, FIELD: SENT})
				self.assertEqual(doc.get(FIELD), SENT)  # Frappe takes the request's value into the document
				doc.set("__islocal", True)  # what Frappe's `insert` sets first
				with save_site():
					saved(doc)
				self.assertIsNone(doc.get(FIELD))

	def test_an_insert_minted_by_the_hooks_records_its_own_work_order_not_the_sent_one(self):
		# a record Frappe loads without the class: the hooks' path, `_run_golden_number_logic` on the document itself
		for path in (by_the_form_insert, by_rest, by_a_data_import):
			with self.subTest(path=path.__name__):
				doc = path(
					**{
						"custom_batch_level": "1",
						"work_order_ref": WO,
						"item_to_manufacture": "9999",
						FIELD: SENT,
					}
				)
				doc.set("__islocal", True)
				with save_site():
					saved(doc)
				with site() as f:
					bam.batch_amb_validate(doc)
				f.throw.assert_not_called()
				self.assertEqual((doc.get("custom_golden_number"), doc.get(FIELD)), (FROM_WO, WO))

	def test_first_in_the_before_validate_hook(self):
		code = inspect.getsource(bam.batch_amb_lot_work_order).split('"""')[2]
		first = next(line.strip() for line in code.splitlines() if line.strip())
		self.assertEqual(first, "_minted_from_work_order_as_stored(doc)")
		path = "amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb.batch_amb_lot_work_order"
		self.assertIn(path, hooks.doc_events["Batch AMB"]["before_validate"])

	def test_it_reads_and_locks_nothing(self):
		body = inspect.getsource(bam._minted_from_work_order_as_stored).split('"""')[2]
		self.assertNotIn("frappe.", body)

	def test_the_stored_row_unknown_clears_it(self):
		doc = Lot(**{"custom_golden_number": FROM_WO, FIELD: SENT})
		doc.__dict__["_before"] = None
		bam._minted_from_work_order_as_stored(doc)
		self.assertIsNone(getattr(doc, FIELD))

	def test_a_number_sent_with_spaces_is_the_stored_number(self):
		doc = a_stored_lot({"custom_golden_number": FROM_WO, FIELD: WO}, custom_golden_number=f" {FROM_WO} ")
		bam._minted_from_work_order_as_stored(doc)
		self.assertEqual(getattr(doc, FIELD), WO)

	def test_a_desk_save_of_a_stored_lot_on_the_desk_paths_is_unchanged_by_the_hook_sequence(self):
		# the whole naming of a save of the holder: nothing minted, the stored value stays
		doc = a_stored_lot({"custom_golden_number": FROM_WO, "work_order_ref": WO, FIELD: WO}, title="T")
		with site() as f, mock.patch.object(bam, "_enforce_l1_golden_fence") as fence:
			bam._minted_from_work_order_as_stored(doc)
			one_save(doc)
		fence.assert_not_called()
		f.throw.assert_not_called()
		self.assertEqual(getattr(doc, FIELD), WO)


if __name__ == "__main__":
	unittest.main()
