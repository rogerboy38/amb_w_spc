# TASKS-427 item A.9.2 (decision 471), DB-free: ONE stored value for "none" in the two status Selects of a lot
# record, `status_source` and `certificate_status`: the empty string, never NULL.
#
#   * at every write: the lot table's saves and its column write of the containers (the real `LotTable`), and the
#     guard's first line before every save of a lot record by any path
#   * the two links of the deciding certificate keep NULL for "none"
#   * the patch that normalises the rows a site holds: its count, its two statements, nothing when the count is
#     0, safe without the fields, registered once in patches.txt
#
# Run: python -m unittest amb_w_spc.tests.test_status_empty_is_one_value_427   (no site needed)

import decimal
import json
import pathlib
import re
import unittest
from unittest import mock

from amb_w_spc.patches.v15_11_0 import status_fields_empty_is_one_value as patch
from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.tests.test_lot_quality import INTERNAL, Db, Refused, rec, site
from amb_w_spc.tests.test_lot_quality_hierarchy import Fields

APP = pathlib.Path(lq.__file__).resolve().parents[1]
LOT_JSON = pathlib.Path(lq.__file__).resolve().parent / "doctype" / "batch_amb" / "batch_amb.json"
PATCHES_TXT = APP / "patches.txt"
PATCH = "amb_w_spc.patches.v15_11_0.status_fields_empty_is_one_value"
SELECTS = ("status_source", "certificate_status")
LINKS_OF_THE_CERTIFICATE = ("released_by_doctype", "released_by")


def stored(db, name):
	return {f: db.rows[name].get(f) for f in (*SELECTS, *LINKS_OF_THE_CERTIFICATE)}


NONE_AS_STORED = {
	"status_source": "",
	"certificate_status": "",
	"released_by_doctype": None,
	"released_by": None,
}


class TestTheValue(unittest.TestCase):
	def test_it_is_the_empty_string_for_the_two_selects_whose_first_option_is_empty(self):
		self.assertEqual(lq.EMPTY_AS_STORED, {"status_source": "", "certificate_status": ""})
		self.assertIs(lq.BORN_EMPTY, lq.EMPTY_AS_STORED)  # a birth and every other write: one value
		fields = {f["fieldname"]: f for f in json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"]}
		for fieldname in SELECTS:
			self.assertEqual(fields[fieldname]["fieldtype"], "Select")
			self.assertEqual(fields[fieldname]["options"].split("\n")[0], "", fieldname)
		for fieldname in LINKS_OF_THE_CERTIFICATE:
			self.assertNotIn(fieldname, lq.EMPTY_AS_STORED)
			self.assertNotEqual(fields[fieldname]["fieldtype"], "Select")

	def test_values_as_they_are_stored(self):
		given = {
			"quality_status": "Pending",
			"status_source": None,
			"certificate_status": None,
			"released_by_doctype": None,
			"released_by": None,
			"coa_amb": None,
		}
		self.assertEqual(lq._as_stored(given), dict(given, status_source="", certificate_status=""))
		self.assertEqual(given["status_source"], None)  # a new dict
		kept = {"status_source": "Inherited", "certificate_status": "Passed"}
		self.assertEqual(lq._as_stored(kept), kept)
		self.assertEqual(lq._as_stored({"status_source": ""}), {"status_source": ""})
		self.assertEqual(lq._as_stored({}), {})

	def test_a_document_about_to_be_saved(self):
		doc = Fields(status_source=None, certificate_status=None, released_by=None, quality_status=None)
		lq._empty_as_stored(doc)
		self.assertEqual((doc.status_source, doc.certificate_status), ("", ""))
		self.assertEqual((doc.released_by, doc.quality_status), (None, None))
		doc = Fields(status_source="Hold action", certificate_status="Passed")
		lq._empty_as_stored(doc)
		self.assertEqual((doc.status_source, doc.certificate_status), ("Hold action", "Passed"))


class TestEveryWriteOfTheLotTable(unittest.TestCase):
	"""The real `LotTable` against a fake frappe whose documents run the real guard when saved."""

	def family(self):
		return Db(rec("L"), rec("S1", "2", "L"), rec("C1", "3", "S1"))

	def test_a_withdrawal_stores_the_empty_string_on_the_lot_the_sub_lot_and_the_container(self):
		db = self.family()
		with site(frappe=db.frappe()):
			lq.certificate_approved(INTERNAL, "CERT-1", "L", "Pass")
			self.assertEqual(stored(db, "C1")["status_source"], "Inherited")
			lq.certificate_withdrawn(INTERNAL, "CERT-1", "L", reason="ZT reason")
		for name in ("L", "S1", "C1"):
			self.assertEqual(stored(db, name), NONE_AS_STORED, name)
			self.assertEqual(db.rows[name]["quality_status"], "Pending")

	def test_the_column_write_of_the_containers_carries_it(self):
		db = self.family()
		with site(frappe=db.frappe()):
			lq.certificate_approved(INTERNAL, "CERT-1", "L", "Pass")
			db.log.clear()
			lq.certificate_withdrawn(INTERNAL, "CERT-1", "L")
		(write,) = [entry for entry in db.log if entry[0] == "set_value"]
		self.assertEqual({f: write[2][f] for f in NONE_AS_STORED}, NONE_AS_STORED)

	def test_write_columns_alone(self):
		with site() as f:
			lq.LotTable().write_columns(
				["C1"], {"quality_status": "Pending", "status_source": None, "certificate_status": None}
			)
			self.assertEqual(
				f.db.set_value.call_args.args[2],
				{"quality_status": "Pending", "status_source": "", "certificate_status": ""},
			)

	def test_a_save_that_changes_another_field_leaves_no_none_behind(self):
		# a hand hold lifted: the writer names the status and the source only; the record's other Select was NULL
		db = Db(rec("L", status="Hold", source="Hold action"))
		self.assertIsNone(db.rows["L"]["certificate_status"])
		with site(frappe=db.frappe()):
			lq.lift_hand_hold("L", "ZT checked", key=lq._HOLD_KEY)
		self.assertEqual(stored(db, "L"), NONE_AS_STORED)

	def test_a_record_that_holds_null_and_is_given_the_same_none_is_not_saved_for_it(self):
		# to every reader the two are one value (`_norm`): no save, no history row; the patch normalises the row
		db = Db(rec("L"))
		with site(frappe=db.frappe()):
			self.assertFalse(lq.set_lot_quality_status("L", "Pending"))
		self.assertEqual(db.saves(), [])
		self.assertIsNone(db.rows["L"]["status_source"])


class TestEverySaveByAnyOtherPath(unittest.TestCase):
	def doc(self, before=None, **fields):
		doc = Fields(**dict({"name": "LOTE-00001", "quality_status": "Pending"}, **fields))
		doc.get_doc_before_save = lambda: Fields(**before) if before else None
		return doc

	def test_the_guards_first_line_stores_the_empty_string_on_an_insert(self):
		# a Lot from an import file: the framework gives it no default, so the two arrive as None
		doc = self.doc(status_source=None, certificate_status=None)
		with site() as f:
			lq.refuse_hand_change(doc, "before_validate")
			f.throw.assert_not_called()
		self.assertEqual((doc.status_source, doc.certificate_status), ("", ""))
		self.assertIsNone(doc.released_by)

	def test_and_on_a_save_of_a_stored_record_that_holds_null(self):
		before = {"name": "LOTE-00001", "quality_status": "Pending", "status_source": None}
		doc = self.doc(before=before, status_source=None, certificate_status=None, planned_qty=5)
		with site() as f:
			lq.refuse_hand_change(doc, "before_validate")
			f.throw.assert_not_called()  # None to "" is no change of the status
		self.assertEqual((doc.status_source, doc.certificate_status), ("", ""))

	def test_in_the_writers_own_save_too(self):
		doc = self.doc(status_source=None, certificate_status=None)
		doc.flags[lq.WRITER_FLAG] = lq._WRITER
		with site():
			lq.refuse_hand_change(doc, "before_validate")
		self.assertEqual((doc.status_source, doc.certificate_status), ("", ""))

	def test_not_at_the_second_line_which_runs_after_the_write(self):
		doc = self.doc(status_source=None, certificate_status=None)
		with site():
			lq.refuse_hand_change(doc, "on_update")
		self.assertEqual((doc.status_source, doc.certificate_status), (None, None))

	def test_a_value_is_still_judged_as_before(self):
		doc = self.doc(status_source="Inherited", certificate_status=None)
		with site(), self.assertRaises(Refused):
			lq.refuse_hand_change(doc, "before_validate")
		self.assertEqual(doc.status_source, "Inherited")


class Site:
	"""`frappe.db` as the patch uses it: which columns exist, and the NULL rows per field."""

	def __init__(self, nulls, columns=SELECTS, lot_records=120):
		self.nulls, self.columns, self.statements = dict(nulls), set(columns), []
		self.lot_records = lot_records

	def summed(self, fieldname):
		return decimal.Decimal(self.nulls.get(fieldname, 0)) if self.lot_records else None

	def frappe(self):
		f = mock.MagicMock(name="frappe")
		f.db.has_column.side_effect = (
			lambda doctype, column: doctype == "Batch AMB" and column in self.columns
		)
		f.db.sql.side_effect = self.sql
		return f

	def sql(self, query, values=None, as_dict=False):
		self.statements.append((query, values))
		if query == patch.COUNT_QUERY:
			assert as_dict and self.columns >= set(SELECTS), (as_dict, self.columns)
			# as the database answers: SUM is a Decimal, and NULL over an empty table
			return [
				{
					"lot_records": self.lot_records,
					"status_source_null": self.summed("status_source"),
					"certificate_status_null": self.summed("certificate_status"),
				}
			]
		(fieldname,) = set(re.findall(r"`(status_source|certificate_status)`", query))
		if query.startswith("SELECT COUNT(*)"):
			return [(self.nulls.get(fieldname, 0),)]
		assert query == f"UPDATE `tabBatch AMB` SET `{fieldname}` = %s WHERE `{fieldname}` IS NULL", query
		assert values == ("",), values
		self.nulls[fieldname] = 0
		return None

	def run(self):
		with mock.patch.object(patch, "frappe", self.frappe()), mock.patch("builtins.print") as printed:
			out = patch.execute()
		self.printed = [call.args[0] for call in printed.call_args_list]
		return dict(out)

	def updates(self):
		return [query for query, _values in self.statements if query.startswith("UPDATE")]


class TestThePatch(unittest.TestCase):
	def test_rows_with_null_get_the_empty_string_one_statement_per_field(self):
		s = Site({"status_source": 7, "certificate_status": 31})
		self.assertEqual(
			s.run(),
			{
				"status_source": "7 rows: NULL made the empty string",
				"certificate_status": "31 rows: NULL made the empty string",
			},
		)
		self.assertEqual(
			s.updates(),
			[
				"UPDATE `tabBatch AMB` SET `status_source` = %s WHERE `status_source` IS NULL",
				"UPDATE `tabBatch AMB` SET `certificate_status` = %s WHERE `certificate_status` IS NULL",
			],
		)
		self.assertEqual(
			s.printed,
			[
				"Batch AMB: count query: lot_records = 120, status_source_null = 7, certificate_status_null = 31",
				"Batch AMB.status_source: 7 rows: NULL made the empty string",
				"Batch AMB.certificate_status: 31 rows: NULL made the empty string",
			],
		)

	def test_a_count_of_0_writes_nothing(self):
		s = Site({"status_source": 0, "certificate_status": 4})
		self.assertEqual(s.run()["status_source"], "0 rows with NULL: nothing written")
		self.assertEqual(len(s.updates()), 1)
		s = Site({})
		self.assertEqual(set(s.run().values()), {"0 rows with NULL: nothing written"})
		self.assertEqual(s.updates(), [])

	def test_a_second_run_writes_nothing(self):
		s = Site({"status_source": 7, "certificate_status": 31})
		s.run()
		s.statements.clear()
		self.assertEqual(set(s.run().values()), {"0 rows with NULL: nothing written"})
		self.assertEqual(s.updates(), [])

	def test_safe_on_a_site_without_the_fields(self):
		s = Site({"status_source": 7}, columns=())
		self.assertEqual(s.run(), {"status_source": "absent", "certificate_status": "absent"})
		self.assertEqual(s.statements, [])
		self.assertEqual(s.printed[0], "Batch AMB: count query not run (a status column is absent)")

	def test_with_one_field_absent_the_other_is_counted_for_itself(self):
		s = Site({"status_source": 7}, columns=("status_source",))
		self.assertEqual(
			s.run(), {"status_source": "7 rows: NULL made the empty string", "certificate_status": "absent"}
		)
		self.assertEqual(
			[query for query, _values in s.statements],
			[
				"SELECT COUNT(*) FROM `tabBatch AMB` WHERE `status_source` IS NULL",
				"UPDATE `tabBatch AMB` SET `status_source` = %s WHERE `status_source` IS NULL",
			],
		)

	def test_the_documented_count_query_is_the_one_that_runs_first_and_decides(self):
		"""Review of TASKS-427, finding 17: `COUNT_QUERY` was documented and reported, and `execute` ran a
		count of its own per field."""
		s = Site({"status_source": 7, "certificate_status": 0})
		s.run()
		queries = [query for query, _values in s.statements]
		self.assertEqual(
			queries,
			[
				patch.COUNT_QUERY,
				"UPDATE `tabBatch AMB` SET `status_source` = %s WHERE `status_source` IS NULL",
			],
		)
		self.assertTrue(s.printed[0].startswith("Batch AMB: count query: lot_records = 120"), s.printed)

	def test_an_empty_table_counts_0_and_writes_nothing(self):
		s = Site({}, lot_records=0)  # SUM over no row is NULL
		self.assertEqual(set(s.run().values()), {"0 rows with NULL: nothing written"})
		self.assertEqual([query for query, _values in s.statements], [patch.COUNT_QUERY])
		self.assertEqual(
			s.printed[0],
			"Batch AMB: count query: lot_records = 0, status_source_null = 0, certificate_status_null = 0",
		)

	def test_the_file_starts_with_its_description_and_names_no_holder(self):
		source = pathlib.Path(patch.__file__).read_text(encoding="utf-8")
		self.assertTrue(source.startswith('"""TASKS-427 item A.9.2'), source[:60])
		self.assertNotIn("copyright", source.lower())

	def test_it_writes_the_two_selects_and_nothing_else(self):
		self.assertEqual(patch.FIELDS, SELECTS)
		source = pathlib.Path(patch.__file__).read_text(encoding="utf-8")
		for forbidden in ("modified", "DELETE", "frappe.db.commit", "set_value", ".save(", "get_doc"):
			self.assertNotIn(forbidden, source.split('"""', 2)[2], forbidden)

	def test_its_count_query_is_a_read_of_the_two_fields(self):
		flat = " ".join(patch.COUNT_QUERY.split())
		self.assertEqual(
			flat,
			"SELECT COUNT(*) AS lot_records, SUM(status_source IS NULL) AS status_source_null, "
			"SUM(certificate_status IS NULL) AS certificate_status_null FROM `tabBatch AMB`",
		)
		self.assertIn(patch.COUNT_QUERY.splitlines()[1].strip(), patch.__doc__)

	def test_patches_txt_names_it_once_last_and_has_no_section_twice(self):
		text = PATCHES_TXT.read_text(encoding="utf-8")
		lines = [
			line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")
		]
		self.assertEqual(lines.count(PATCH), 1)
		# TASKS-461 item K.2: the file has sections since then; this line is still the LAST that runs before the
		# DocType sync (the last line of [pre_model_sync], read by Frappe's own parser); never a section twice
		from frappe.modules import patch_handler

		pre = patch_handler.parse_as_configfile(str(PATCHES_TXT), patch_handler.PatchType.pre_model_sync)
		self.assertEqual(pre[-1], PATCH)
		for header in ("[pre_model_sync]", "[post_model_sync]"):
			self.assertLessEqual(sum(line.strip() == header for line in text.splitlines()), 1)

	def test_it_runs_after_the_patch_that_creates_the_fields_on_an_older_site(self):
		lines = PATCHES_TXT.read_text(encoding="utf-8").splitlines()
		self.assertLess(
			lines.index("amb_w_spc.patches.v15_9_0.reset_lots_without_certificate"), lines.index(PATCH)
		)


if __name__ == "__main__":
	unittest.main()
