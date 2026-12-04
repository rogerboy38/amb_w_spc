# TASKS-461 item K.2 (decision 614), lot app, DB-free: the backfill patch of `custom_minted_from_work_order`
# (`amb_w_spc.patches.v15_12_0.minted_from_work_order_backfill`) on a seeded set, and its place in `patches.txt`.
#
#   * stored level 1 records with a number and a `work_order_ref` and an empty field: "set" where today's reading
#     (`_lot_number_minted_from`) says the number was minted from that Work Order; "empty" where it does not;
#     "ambiguous" (left empty, listed) for a Migrated record or a Work Order another level 1 record also claims;
#     "already set" never written;
#   * one column, `update_modified=False`; the counts printed; no lot number printed;
#   * idempotent: a second run writes nothing and counts the same records as "already set";
#   * `[post_model_sync]` holds only this patch; every older line is in `[pre_model_sync]`, unchanged (Frappe's own
#     parser of `patches.txt`).
#
# Run: python -m unittest amb_w_spc.tests.test_minted_from_work_order_backfill_461   (no site needed)

import contextlib
import importlib
import io
import pathlib
import unittest
from unittest import mock

import frappe as real_frappe
from frappe.modules import patch_handler

from amb_w_spc.patches.v15_12_0 import minted_from_work_order_backfill as patch
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_lot_quality import fake_frappe

PATCHES_TXT = pathlib.Path(bam.__file__).resolve().parents[3] / "patches.txt"
LINE = "amb_w_spc.patches.v15_12_0.minted_from_work_order_backfill"
FIELD = "custom_minted_from_work_order"
#: invented Work Orders (FFF "042", "051", "061", "071", "081", "091") and numbers (item "9999", year "99", plant "9")
WO_A, WO_B, WO_C, WO_D, WO_E, WO_F = (f"WO-TEST-0{n}199" for n in (42, 51, 61, 71, 81, 91))


def lot(name, number, wo, level="1", origin="Native", minted_from=None, item="9999"):
	return {
		"name": name,
		"custom_batch_level": level,
		"custom_golden_number": number,
		"work_order_ref": wo,
		"item_to_manufacture": item,
		"custom_consecutive": None,
		"custom_batch_origin": origin,
		FIELD: minted_from,
	}


def seeded():
	return [
		lot("LOT-TEST-01", "9999042999", WO_A),  # minted from WO_A: set
		lot("LOT-TEST-02", "9999008999", WO_B),  # the counter's number on WO_B: empty
		lot(
			"LOT-TEST-03", "9999061999", WO_C, origin="Migrated"
		),  # a legacy number reading as WO_C's: ambiguous
		lot("LOT-TEST-04", "9999071999", WO_D),  # two Lots whose numbers read as WO_D's: both ambiguous
		lot("LOT-TEST-05", "9999071989", WO_D),
		lot(
			"LOT-TEST-06", "9999001999", WO_E, minted_from=WO_E
		),  # already set (whatever the reading): untouched
		lot(
			"LOT-TEST-07", "9999091999", WO_F
		),  # reads as WO_F's, but LOT-TEST-08 already holds WO_F: ambiguous
		lot("LOT-TEST-08", "9999091989", WO_B, minted_from=WO_F),
		lot("LOT-TEST-09", "9999042999", WO_A, level="2"),  # a Sub-lot: not a candidate
		lot("LOT-TEST-10", "  ", WO_A),  # no number: not a candidate
		lot("LOT-TEST-11", "9999042999", None),  # no Work Order: not a candidate
		lot("LOT-TEST-12", "9999042999", " "),
	]


#: a Lot stored with an empty level (a Lot, as everywhere in the app) and a field of spaces (empty), on WO_A
LOT_13 = lot("LOT-TEST-13", "9999042989", WO_A, level=None, minted_from=" ")


class Table:
	"""A fake frappe over `rows`, answering the patch's two queries (their predicates checked, applied here)."""

	def __init__(self, rows, columns=(FIELD, "custom_batch_origin")):
		self.rows = {row["name"]: dict(row) for row in rows}
		self.columns = set(columns)
		self.writes = []
		f = self.f = fake_frappe()
		f.db.has_column.side_effect = (
			lambda doctype, column: doctype == "Batch AMB" and column in self.columns
		)
		f.db.sql.side_effect = self.sql
		f.db.set_value.side_effect = self.set_value

	@staticmethod
	def level_1(row):
		return row["custom_batch_level"] in (None, "", "1")

	def sql(self, query, values=None, as_dict=False):
		assert as_dict and values is None, query
		text = " ".join(query.split())
		assert "WHERE (custom_batch_level IS NULL OR custom_batch_level IN ('', '1'))" in text, text
		if text.startswith(f"SELECT name, {FIELD} FROM"):
			assert f"AND IFNULL(TRIM({FIELD}), '') != ''" in text
			found = [r for r in self.rows.values() if self.level_1(r) and str(r[FIELD] or "").strip()]
			return [
				real_frappe._dict(name=r["name"], **{FIELD: r[FIELD]})
				for r in sorted(found, key=lambda r: r["name"])
			]
		assert "AND IFNULL(TRIM(custom_golden_number), '') != ''" in text, text
		assert "AND IFNULL(TRIM(work_order_ref), '') != ''" in text, text
		origin = (
			"custom_batch_origin AS custom_batch_origin"
			if "custom_batch_origin" in self.columns
			else "NULL AS"
		)
		assert origin in text, text
		found = [
			r
			for r in self.rows.values()
			if self.level_1(r)
			and str(r["custom_golden_number"] or "").strip()
			and str(r["work_order_ref"] or "").strip()
		]
		out = []
		for r in sorted(found, key=lambda r: r["name"]):
			row = real_frappe._dict(r)
			if "custom_batch_origin" not in self.columns:
				row.custom_batch_origin = None
			out.append(row)
		return out

	def set_value(self, doctype, name, fieldname, value, update_modified=True):
		self.writes.append((doctype, name, fieldname, value, update_modified))
		self.rows[name][fieldname] = value

	@contextlib.contextmanager
	def patched(self):
		with mock.patch.object(patch, "frappe", self.f):
			yield


def run(table):
	out = io.StringIO()
	with table.patched(), contextlib.redirect_stdout(out):
		result = patch.execute()
	return result, out.getvalue()


class TestTheSeededSet(unittest.TestCase):
	def test_counts_writes_and_printout(self):
		t = Table(seeded())
		result, printed = run(t)
		self.assertEqual(result["set"], [("LOT-TEST-01", WO_A)])
		self.assertEqual(result["empty"], ["LOT-TEST-02"])
		self.assertEqual(
			[(name, wo) for name, wo, _reason in result["ambiguous"]],
			[("LOT-TEST-03", WO_C), ("LOT-TEST-04", WO_D), ("LOT-TEST-05", WO_D), ("LOT-TEST-07", WO_F)],
		)
		self.assertEqual(result["already set"], ["LOT-TEST-06", "LOT-TEST-08"])
		self.assertEqual(t.writes, [("Batch AMB", "LOT-TEST-01", FIELD, WO_A, False)])
		lines = printed.splitlines()
		self.assertEqual(lines[0], f"Batch AMB.{FIELD}: set 1, empty 1, ambiguous 4, already set 2")
		self.assertEqual(len(lines), 1 + 4)
		self.assertIn("ambiguous: LOT-TEST-03 (Work Order WO-TEST-061199): a Migrated record", printed)
		self.assertIn(
			"ambiguous: LOT-TEST-07 (Work Order WO-TEST-091199): also claimed by LOT-TEST-08", printed
		)
		for row in seeded():  # no lot number is printed
			if str(row["custom_golden_number"] or "").strip():
				self.assertNotIn(row["custom_golden_number"], printed)

	def test_idempotent(self):
		t = Table(seeded())
		run(t)
		t.writes.clear()
		result, printed = run(t)
		self.assertEqual(t.writes, [])
		self.assertEqual(result["set"], [])
		self.assertEqual(result["already set"], ["LOT-TEST-01", "LOT-TEST-06", "LOT-TEST-08"])
		self.assertEqual(len(result["ambiguous"]), 4)
		self.assertIn("set 0, empty 1, ambiguous 4, already set 3", printed)


class TestTheRules(unittest.TestCase):
	def test_two_claimants_of_one_work_order_are_both_ambiguous(self):
		t = Table([*seeded(), LOT_13])
		result, _printed = run(t)
		# LOT-TEST-01 and LOT-TEST-13 (an empty level is a Lot) both read as WO_A's
		self.assertNotIn(("LOT-TEST-01", WO_A), result["set"])
		self.assertEqual(
			{name for name, wo, _r in result["ambiguous"] if wo == WO_A}, {"LOT-TEST-01", "LOT-TEST-13"}
		)

	def test_an_empty_level_is_a_lot_and_a_field_of_spaces_is_empty(self):
		t = Table([LOT_13])
		result, _printed = run(t)
		self.assertEqual((result["already set"], result["set"]), ([], [("LOT-TEST-13", WO_A)]))

	def test_the_reading_decides(self):
		# the instrument: with the reading saying "not minted from it", nothing is set
		with mock.patch.object(bam, "_lot_number_minted_from", return_value=False):
			t = Table(seeded())
			result, _printed = run(t)
		self.assertEqual((result["set"], result["ambiguous"], t.writes), ([], [], []))
		self.assertEqual(len(result["empty"]), 6)

	def test_a_site_without_the_origin_column(self):
		t = Table(seeded(), columns=(FIELD,))
		result, _printed = run(t)
		# the Migrated record is then judged like any other: it is the only claimant of WO_C
		self.assertIn(("LOT-TEST-03", WO_C), result["set"])

	def test_a_site_without_the_field_writes_nothing(self):
		t = Table(seeded(), columns=("custom_batch_origin",))
		result, printed = run(t)
		self.assertIsNone(result)
		self.assertIn("the column is absent, nothing written", printed)
		t.f.db.sql.assert_not_called()


class TestPatchesTxt(unittest.TestCase):
	def sections(self):
		return {
			kind: patch_handler.parse_as_configfile(str(PATCHES_TXT), kind)
			for kind in (patch_handler.PatchType.pre_model_sync, patch_handler.PatchType.post_model_sync)
		}

	def test_post_model_sync_holds_only_this_patch(self):
		self.assertEqual(self.sections()[patch_handler.PatchType.post_model_sync], [LINE])

	def test_every_older_line_is_pre_model_sync_unchanged(self):
		# what Frappe read before the headers (the old format: every line that is not blank or a comment)
		text = PATCHES_TXT.read_text(encoding="utf-8")
		old = [
			line.strip()
			for line in text.splitlines()
			if line.strip() and not line.strip().startswith("#") and not line.strip().startswith("[")
		]
		self.assertEqual(old[-1], LINE)
		self.assertEqual(self.sections()[patch_handler.PatchType.pre_model_sync], old[:-1])
		headers = [line for line in text.splitlines() if line.startswith("[")]
		self.assertEqual(headers, ["[pre_model_sync]", "[post_model_sync]"])
		self.assertTrue(text.startswith("[pre_model_sync]\n"))

	def test_the_module_runs_by_that_line(self):
		# Frappe runs `<line>.execute` (`patch_handler.run_single`): the module of that line is this one
		self.assertIs(importlib.import_module(LINE).execute, patch.execute)


if __name__ == "__main__":
	unittest.main()
