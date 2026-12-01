# TASKS-426 item C (decision 451), DB-free: the dates of a lot record.
#
#   * `expiry_date` has no `fetch_from` any more: it is derived ONCE, when it is empty, as start + the Item's
#     shelf life in days, and is then kept (a typed expiry survives a save)
#   * `wo_start_date` keeps following the Work Order's actual start at an ordinary save
#   * inside a release save (a certificate's approval or withdrawal, a hand hold placed or lifted) both dates
#     stay at their stored values: the person who approves never appears as the author of a date
#
# A save is played as Frappe 16.17.5 runs one (`Document._save`): the record as stored is kept aside
# (`check_if_latest` -> `load_doc_before_save`), then `_validate_links` fetches every field of the DocType that
# has a `fetch_from` on the Work Order link and is not "fetch if empty" (read here from batch_amb.json itself,
# so the test follows the DocType), then the `validate` hook runs, then the record is written. The release save
# is made by the real `lot_quality.LotTable.save`, with the flags it sets.
#
# Run: python -m unittest amb_w_spc.tests.test_lot_dates_426   (no site needed)

import contextlib
import datetime
import json
import pathlib
import unittest
from unittest import mock

from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_lot_quality import fake_frappe, site

LOT_JSON = pathlib.Path(bam.__file__).with_suffix(".json")
DATES = ("wo_start_date", "expiry_date")
SHELF_LIFE = 730


def d(text):
	return datetime.date.fromisoformat(text) if text else None


def field(fieldname):
	(found,) = [
		f for f in json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"] if f["fieldname"] == fieldname
	]
	return found


def fetched_from_the_work_order():
	"""{fieldname: Work Order field} of the fields Frappe fetches again at every save of a lot record."""
	out = {}
	for f in json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"]:
		source = f.get("fetch_from") or ""
		if source.startswith("work_order_ref.") and not f.get("fetch_if_empty"):
			out[f["fieldname"]] = source.split(".", 1)[1]
	return out


class Row:
	"""The record as stored when the save began: what `get_doc_before_save` answers."""

	def __init__(self, fields):
		self.fields = dict(fields)

	def get(self, key, default=None):
		value = self.fields.get(key)
		return default if value is None else value


OWN = (
	"name",
	"flags",
	"work_order",
	"site_fetches",
	"stored",
	"fields",
	"before",
	"saves",
	"release_flag_at_save",
)


class Lot:
	"""A lot record over an in-memory row and an in-memory Work Order; `save` is one Frappe save."""

	def __init__(self, work_order=None, **stored):
		self.name = "LOTE-TEST-1"
		self.flags = {}
		self.work_order = work_order  # {Work Order field: value}, or None: the record names no Work Order
		self.site_fetches = {}  # what a site's Property Setter adds to the fields fetched: {fieldname: source}
		self.stored = dict({"item_to_manufacture": "9907", "quality_status": "Pending"}, **stored)
		self.fields = dict(self.stored)
		self.before = None
		self.saves = 0
		self.release_flag_at_save = []

	def __getattr__(self, name):
		if name.startswith("__") or name in ("fields", "stored"):
			raise AttributeError(name)
		return self.fields.get(name)

	def __setattr__(self, name, value):
		if name in OWN:
			object.__setattr__(self, name, value)
		else:
			self.fields[name] = value

	def get(self, key, default=None):
		value = self.fields.get(key)
		return default if value is None else value

	def set(self, key, value):
		self.fields[key] = value

	def append(self, table, row):
		return row

	def get_doc_before_save(self):
		return self.before

	def save(self, ignore_permissions=None):
		self.before = Row(self.stored)  # check_if_latest -> load_doc_before_save
		if self.work_order is not None:  # _validate_links
			for fieldname, source in {**fetched_from_the_work_order(), **self.site_fetches}.items():
				if source in self.work_order:
					self.fields[fieldname] = self.work_order[source]
		self.release_flag_at_save.append(lq.is_release_save(self))
		bam.batch_amb_expiry_hook(self)  # the `validate` hook
		self.stored = dict(self.fields)  # db_update
		self.saves += 1


@contextlib.contextmanager
def bench(shelf_life=SHELF_LIFE):
	f = fake_frappe()
	f.db.get_value.side_effect = (
		lambda doctype, name, fieldname, **kw: shelf_life if doctype == "Item" else None
	)
	with mock.patch.object(bam, "frappe", f), mock.patch.object(bam, "_", lambda s: s), site(frappe=f):
		yield f


def release_save(lot, values, release=("COA AMB2", "COA-TEST-1")):
	"""One save by the real writer of the quality status. `release`: what `_approve` / `_withdraw` (a certificate)
	or the Quality Hold controller (a tuple that names it) put on the table; None: a writer's save that is not a
	release."""
	table = lq.LotTable()
	table.release = release
	with mock.patch.object(lq, "_history_row", return_value={}):
		return table.save(lot.name, values)


class TestTheDocType(unittest.TestCase):
	def test_the_expiry_date_is_not_fetched(self):
		self.assertFalse(field("expiry_date").get("fetch_from"))
		self.assertNotIn("expiry_date", fetched_from_the_work_order())
		self.assertEqual(field("expiry_date")["fieldtype"], "Date")

	def test_the_start_date_follows_the_work_orders_actual_start(self):
		start = field("wo_start_date")
		self.assertEqual(start["fetch_from"], "work_order_ref.actual_start_date")
		self.assertEqual(start["fetch_if_empty"], 0)  # at every save, not only when empty
		self.assertEqual(fetched_from_the_work_order()["wo_start_date"], "actual_start_date")


class TestAnOrdinarySave(unittest.TestCase):
	def test_an_expiry_typed_by_hand_survives_a_save(self):
		lot = Lot(work_order={"actual_start_date": d("2026-11-18")}, wo_start_date=d("2026-11-18"))
		with bench():
			lot.expiry_date = d("2028-06-30")  # typed in the form
			lot.save()
			lot.save()
		self.assertEqual(lot.stored["expiry_date"], d("2028-06-30"))
		self.assertEqual(lot.stored["wo_start_date"], d("2026-11-18"))

	def test_an_empty_expiry_is_derived_once_and_then_kept(self):
		lot = Lot(work_order={"actual_start_date": d("2026-11-20")})
		with bench():
			lot.save()
			self.assertEqual(lot.stored["wo_start_date"], d("2026-11-20"))
			self.assertEqual(lot.stored["expiry_date"], d("2028-11-19"))  # 2026-11-20 + 730 days
			# the Work Order's actual start is corrected: the Start Date follows, the expiry is not rewritten
			lot.work_order["actual_start_date"] = d("2026-11-18")
			lot.save()
		self.assertEqual(lot.stored["wo_start_date"], d("2026-11-18"))
		self.assertEqual(lot.stored["expiry_date"], d("2028-11-19"))

	def test_no_start_yet_no_expiry_and_it_is_derived_at_the_save_that_first_sees_one(self):
		lot = Lot(work_order={"actual_start_date": None})
		with bench() as f:
			lot.save()
			self.assertIsNone(lot.stored.get("expiry_date"))
			self.assertIn("no manufacturing date", f.msgprint.call_args.args[0])
			lot.work_order["actual_start_date"] = d("2026-11-20")
			lot.save()
		self.assertEqual(lot.stored["expiry_date"], d("2028-11-19"))

	def test_no_shelf_life_no_expiry_and_a_message_says_so(self):
		lot = Lot(work_order={"actual_start_date": d("2026-11-20")})
		with bench(shelf_life=0) as f:
			lot.save()
		self.assertIsNone(lot.stored.get("expiry_date"))
		self.assertEqual(lot.stored["wo_start_date"], d("2026-11-20"))
		self.assertIn("has no Shelf Life", f.msgprint.call_args.args[0])

	def test_the_work_orders_start_is_used_before_the_legacy_production_date(self):
		both = Lot(work_order={"actual_start_date": d("2026-11-20")}, production_start_date=d("2025-01-01"))
		legacy = Lot(production_start_date=d("2026-11-10"))  # no Work Order
		with bench():
			both.save()
			legacy.save()
		self.assertEqual(both.stored["expiry_date"], d("2028-11-19"))
		self.assertEqual(legacy.stored["expiry_date"], d("2028-11-09"))

	def test_a_start_that_was_emptied_on_the_work_order_empties_the_start_date_and_keeps_the_expiry(self):
		lot = Lot(
			work_order={"actual_start_date": None}, wo_start_date=d("2026-11-18"), expiry_date=d("2028-11-17")
		)
		with bench():
			lot.save()
		self.assertIsNone(lot.stored["wo_start_date"])
		self.assertEqual(lot.stored["expiry_date"], d("2028-11-17"))


class TestAReleaseSave(unittest.TestCase):
	def run_release(self, lot, values, **kw):
		with bench() as f:
			f.get_doc.side_effect = lambda doctype, name: lot
			self.assertTrue(release_save(lot, values, **kw))
		self.assertEqual(lot.saves, 1)
		return f

	def test_an_approval_writes_neither_date(self):
		# scratch-site case A of TASKS-425: both dates empty, the Work Order started since the last save
		lot = Lot(work_order={"actual_start_date": d("2026-11-20")})
		f = self.run_release(lot, {"quality_status": "Passed"})
		self.assertEqual(lot.release_flag_at_save, [True])
		self.assertEqual(lot.stored["quality_status"], "Passed")
		for fieldname in DATES:
			self.assertIsNone(lot.stored.get(fieldname), fieldname)
		f.msgprint.assert_not_called()  # and nothing is said about an expiry to the person who approves

	def test_a_withdrawal_keeps_stored_dates_when_the_work_order_moved_or_lost_its_start(self):
		for now in (d("2026-11-25"), None):
			with self.subTest(work_order_start=now):
				lot = Lot(
					work_order={"actual_start_date": now},
					wo_start_date=d("2026-11-18"),
					expiry_date=d("2028-11-17"),
					quality_status="Passed",
				)
				self.run_release(lot, {"quality_status": "Pending"})
				self.assertEqual(lot.stored["wo_start_date"], d("2026-11-18"))
				self.assertEqual(lot.stored["expiry_date"], d("2028-11-17"))

	def test_a_hold_placed_and_a_hold_lifted_keep_them_too(self):
		lot = Lot(work_order={"actual_start_date": d("2026-11-25")}, wo_start_date=d("2026-11-18"))
		with bench() as f:
			f.get_doc.side_effect = lambda doctype, name: lot
			release_save(lot, {"quality_status": "Hold"}, release=("Quality Hold", "QH-TEST-1"))
			release_save(lot, {"quality_status": "Pending"}, release=("Quality Hold", "QH-TEST-1"))
		self.assertEqual(lot.release_flag_at_save, [True, True])
		self.assertEqual(lot.stored["wo_start_date"], d("2026-11-18"))
		self.assertIsNone(lot.stored.get("expiry_date"))

	def test_on_a_site_whose_property_setter_still_fetches_the_expiry_a_release_save_keeps_it(self):
		# a Property Setter on expiry_date / fetch_from with a value wins over the DocType (Frappe applies it
		# over the DocField); the app ships none and removes none
		lot = Lot(
			work_order={"actual_start_date": d("2026-11-25")},
			wo_start_date=d("2026-11-18"),
			expiry_date=d("2028-11-17"),
		)
		lot.site_fetches = {"expiry_date": "actual_start_date"}
		self.run_release(lot, {"quality_status": "Passed"})
		self.assertEqual(lot.stored["expiry_date"], d("2028-11-17"))
		self.assertEqual(lot.stored["wo_start_date"], d("2026-11-18"))

	def test_the_ordinary_save_after_it_brings_the_work_orders_start_and_derives_the_expiry(self):
		lot = Lot(work_order={"actual_start_date": d("2026-11-20")})
		with bench() as f:
			f.get_doc.side_effect = lambda doctype, name: lot
			release_save(lot, {"quality_status": "Passed"})
			lot.save()
		self.assertEqual(lot.release_flag_at_save, [True, False])
		self.assertEqual(lot.stored["wo_start_date"], d("2026-11-20"))
		self.assertEqual(lot.stored["expiry_date"], d("2028-11-19"))

	def test_a_writers_save_that_is_not_a_release_is_an_ordinary_save(self):
		lot = Lot(work_order={"actual_start_date": d("2026-11-20")})
		with bench() as f:
			f.get_doc.side_effect = lambda doctype, name: lot
			release_save(lot, {"quality_status": "Passed"}, release=None)
		self.assertEqual(lot.release_flag_at_save, [False])
		self.assertEqual(lot.stored["wo_start_date"], d("2026-11-20"))

	def test_nothing_that_arrives_as_data_makes_a_save_a_release_save(self):
		lot = Lot(work_order={"actual_start_date": d("2026-11-20")})
		lot.flags = {lq.WRITER_FLAG: True, lq.RELEASE_FLAG: True}  # flags a caller could set
		with bench():
			lot.save()
		self.assertEqual(lot.stored["wo_start_date"], d("2026-11-20"))

	def test_the_two_dates_held(self):
		self.assertEqual(bam.RELEASE_HELD_DATES, DATES)


if __name__ == "__main__":
	unittest.main()
