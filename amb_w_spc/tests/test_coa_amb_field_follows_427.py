# TASKS-427 item A.9.1 (decision 471), DB-free: the lot's field "COA AMB" (`coa_amb`) is filled when a customer
# certificate (COA AMB) is approved for the record, and taken back at its withdrawal, together with
# "COA Reference" (`coa_reference`): the same save, the same history row, the same rule.
#
# Run: python -m unittest amb_w_spc.tests.test_coa_amb_field_follows_427   (no site needed)

import json
import pathlib
import unittest

from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.tests.test_lot_quality import CUSTOMER, INTERNAL, Table, rec, site
from amb_w_spc.tests.test_lot_quality_hierarchy import Fields

LOT_JSON = pathlib.Path(lq.__file__).resolve().parent / "doctype" / "batch_amb" / "batch_amb.json"
LINKS = ("coa_reference", "coa_amb", "coa_amb2")


def family(**lot_fields):
	return Table(dict(rec("L"), **lot_fields), rec("S1", "2", "L"), rec("C1", "3", "S1"))


def links(table, name):
	return tuple(table.rows[name].get(f) for f in LINKS)


class TestTheField(unittest.TestCase):
	def test_coa_amb_is_the_lots_field_labelled_coa_amb_a_link_to_the_customer_certificate(self):
		fields = {f["fieldname"]: f for f in json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"]}
		field = fields["coa_amb"]
		self.assertEqual(
			(field["label"], field["fieldtype"], field["options"]), ("COA AMB", "Link", CUSTOMER)
		)
		self.assertEqual(fields["coa_reference"]["label"], "COA Reference")

	def test_a_customer_certificate_writes_two_link_fields_an_internal_one_its_own(self):
		self.assertEqual(lq.CERTIFICATE_LINKS, {"COA AMB": "coa_reference", "COA AMB2": "coa_amb2"})
		self.assertEqual(lq._links_of(CUSTOMER), ("coa_reference", "coa_amb"))
		self.assertEqual(lq._links_of(INTERNAL), ("coa_amb2",))
		self.assertEqual(lq._links_of("Quality Hold"), ())
		self.assertEqual(lq.LINK_FIELDS, ("coa_reference", "coa_amb2", "coa_amb"))
		self.assertEqual(lq.RECORD_FIELDS[-3:], lq.LINK_FIELDS)  # read with the record, for the withdrawal
		# a copy and a new child start with none of the three, each named once
		self.assertEqual(sorted(lq.COPY_CLEARED_LINKS), sorted(LINKS))


class TestTheRealTableReadsIt(unittest.TestCase):
	def test_the_record_and_its_children_are_read_with_the_field(self):
		# the withdrawal judges the field as stored: it must be among what is read
		with site() as f:
			lq.LotTable().get("L")
			self.assertIn("coa_amb", f.db.get_value.call_args.args[2])
			lq.LotTable().children(["L"])
			self.assertIn("coa_amb", f.get_all.call_args.kwargs["fields"])


class TestTheApprovalFillsIt(unittest.TestCase):
	def test_with_coa_reference_in_the_same_save_and_the_same_row(self):
		for result, status in (("Pass", "Passed"), ("Fail", "Failed"), ("Partial", "Hold")):
			with self.subTest(result=result):
				t = family()
				with site(t):
					lq.certificate_approved(CUSTOMER, "COA-1", "L", result)
				self.assertEqual(links(t, "L"), ("COA-1", "COA-1", None))
				(row,) = t.rows_of("L")
				self.assertEqual((row.before.get("coa_amb"), row.after["coa_amb"]), (None, "COA-1"))
				self.assertEqual(row.after["quality_status"], status)

	def test_the_history_row_says_so(self):
		before = {"quality_status": "Pending", "coa_reference": None, "coa_amb": "COA-OLD"}
		after = dict(before, quality_status="Passed", coa_reference="COA-1", coa_amb="COA-1")
		with site():
			text = lq._history_text(before, after, "approved", None)
		self.assertIn("certificate link coa_reference: from none to COA-1", text)
		self.assertIn("certificate link coa_amb: from COA-OLD to COA-1", text)

	def test_an_older_value_of_the_field_is_replaced(self):
		t = family(coa_amb="COA-OLD")
		with site(t):
			lq.certificate_approved(CUSTOMER, "COA-1", "L", "Pass")
		self.assertEqual(links(t, "L"), ("COA-1", "COA-1", None))

	def test_an_internal_certificate_leaves_it_alone(self):
		t = family(coa_amb="COA-OLD")
		with site(t):
			lq.certificate_approved(INTERNAL, "CERT-1", "L", "Pass")
		self.assertEqual(links(t, "L"), (None, "COA-OLD", "CERT-1"))

	def test_the_records_that_inherit_get_no_link(self):
		t = family()
		with site(t):
			lq.certificate_approved(CUSTOMER, "COA-1", "L", "Pass")
		for name in ("S1", "C1"):
			self.assertEqual(t.rows[name]["status_source"], "Inherited")
			self.assertEqual(links(t, name), (None, None, None), name)
		for _names, values in t.column_writes:
			self.assertEqual(set(values), set(lq.GUARDED_FIELDS))

	def test_a_sub_lots_customer_certificate_fills_the_sub_lots_field(self):
		t = family()
		with site(t):
			lq.certificate_approved(CUSTOMER, "COA-S", "S1", "Pass")
		self.assertEqual(links(t, "S1"), ("COA-S", "COA-S", None))
		self.assertEqual(links(t, "L"), (None, None, None))

	def test_on_a_record_on_a_hand_hold_too(self):
		t = family(quality_status="Hold", status_source="Hold action")
		with site(t):
			lq.certificate_approved(CUSTOMER, "COA-1", "L", "Pass")
		self.assertEqual(t.rows["L"]["quality_status"], "Hold")
		self.assertEqual(links(t, "L"), ("COA-1", "COA-1", None))

	def test_the_real_table_takes_the_field_in_a_save(self):
		doc = Fields(name="L", quality_status="Pending", current_plant2="1 (Mix)", current_item_code="9907")
		doc.append = lambda table, row: row
		doc.save = lambda **kwargs: None
		with site() as f:
			f.get_doc.return_value = doc
			self.assertTrue(
				lq.LotTable().save(
					"L", {"quality_status": "Passed", "coa_reference": "COA-1", "coa_amb": "COA-1"}
				)
			)
			f.throw.assert_not_called()
		self.assertEqual((doc.coa_reference, doc.coa_amb), ("COA-1", "COA-1"))


class TestTheWithdrawalTakesItBack(unittest.TestCase):
	def test_both_fields_are_emptied_with_the_status_in_one_row(self):
		t = family()
		with site(t):
			lq.certificate_approved(CUSTOMER, "COA-1", "L", "Pass")
			t.history.clear()
			lq.certificate_withdrawn(CUSTOMER, "COA-1", "L", reason="ZT reason")
		self.assertEqual(links(t, "L"), (None, None, None))
		(row,) = t.rows_of("L")
		self.assertEqual((row.before["coa_amb"], row.after["coa_amb"]), ("COA-1", None))
		self.assertEqual((row.before["coa_reference"], row.after["coa_reference"]), ("COA-1", None))
		self.assertEqual(row.after["quality_status"], "Pending")

	def test_each_field_is_judged_for_itself(self):
		# a field that names another certificate (set by hand, or by an older write) is left as it is
		for changed, expected in (
			({"coa_amb": "COA-HAND"}, (None, "COA-HAND", None)),
			({"coa_reference": "COA-HAND"}, ("COA-HAND", None, None)),
		):
			with self.subTest(changed=changed):
				t = family()
				with site(t):
					lq.certificate_approved(CUSTOMER, "COA-1", "L", "Pass")
					t.rows["L"].update(changed)
					lq.certificate_withdrawn(CUSTOMER, "COA-1", "L")
				self.assertEqual(links(t, "L"), expected)

	def test_a_standing_customer_certificate_takes_both_fields(self):
		t = family()
		with site(t):
			lq.certificate_approved(CUSTOMER, "COA-1", "L", "Pass")
			lq.certificate_approved(CUSTOMER, "COA-2", "L", "Fail")
			self.assertEqual(links(t, "L"), ("COA-2", "COA-2", None))
			lq.certificate_withdrawn(
				CUSTOMER, "COA-2", "L", standing={"doctype": CUSTOMER, "name": "COA-1", "result": "Pass"}
			)
		self.assertEqual(links(t, "L"), ("COA-1", "COA-1", None))

	def test_a_standing_internal_certificate_does_not_go_in_them(self):
		t = family()
		with site(t):
			lq.certificate_approved(INTERNAL, "CERT-I", "L", "Pass")
			lq.certificate_approved(CUSTOMER, "COA-1", "L", "Fail")
			lq.certificate_withdrawn(
				CUSTOMER, "COA-1", "L", standing={"doctype": INTERNAL, "name": "CERT-I", "result": "Pass"}
			)
		self.assertEqual(links(t, "L"), (None, None, "CERT-I"))

	def test_the_withdrawal_of_another_certificate_leaves_them(self):
		t = family()
		with site(t):
			lq.certificate_approved(CUSTOMER, "COA-1", "L", "Pass")
			lq.certificate_approved(CUSTOMER, "COA-2", "L", "Pass")
			t.history.clear()
			self.assertEqual(lq.certificate_withdrawn(CUSTOMER, "COA-1", "L"), 0)
			lq.certificate_withdrawn(INTERNAL, "CERT-9", "L")
		self.assertEqual(links(t, "L"), ("COA-2", "COA-2", None))
		self.assertEqual(t.history, [])

	def test_when_only_the_links_still_name_it_they_are_taken_back_in_a_row_of_their_own(self):
		# the status comes from another certificate; `coa_amb` alone still names the withdrawn one
		t = family()
		with site(t):
			lq.certificate_approved(CUSTOMER, "COA-1", "L", "Pass")
			lq.certificate_approved(INTERNAL, "CERT-I", "L", "Pass")
			t.rows["L"]["coa_reference"] = "COA-HAND"
			t.history.clear()
			self.assertEqual(lq.certificate_withdrawn(CUSTOMER, "COA-1", "L"), 1)
		self.assertEqual(links(t, "L"), ("COA-HAND", None, "CERT-I"))
		(row,) = t.rows_of("L")
		self.assertEqual(row.after["coa_amb"], None)
		self.assertNotIn("coa_reference", row.after)


class TestACopyAndABirthStartWithout(unittest.TestCase):
	def test_the_field_is_emptied_once_like_the_other_two(self):
		doc = Fields(coa_amb="COA-1", coa_reference="COA-1", coa_amb2="CERT-1")
		doc.append = lambda table, row: row
		with site():
			lq.born(doc, {})
		self.assertEqual((doc.coa_reference, doc.coa_amb, doc.coa_amb2), (None, None, None))


if __name__ == "__main__":
	unittest.main()
