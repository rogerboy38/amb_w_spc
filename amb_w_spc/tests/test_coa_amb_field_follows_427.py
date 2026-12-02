# TASKS-427 item A.9.1 (decision 471), DB-free: the lot's field "COA AMB" (`coa_amb`) is filled when a customer
# certificate (COA AMB) RELEASES the record, and cleared at its withdrawal, in the same save and the same history
# row as "COA Reference" (`coa_reference`).
#
# Review of TASKS-427, finding 10: not "at any result". The field names a customer certificate only while that
# certificate releases the record (it stands with the result Pass and no certificate standing for the record
# says Fail or Hold). `coa_reference` keeps its rule: the customer certificate approved for the record, at any
# result.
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

	def test_the_link_of_each_type_and_the_field_that_follows_the_release(self):
		self.assertEqual(lq.CERTIFICATE_LINKS, {"COA AMB": "coa_reference", "COA AMB2": "coa_amb2"})
		self.assertEqual((lq.RELEASE_LINK, lq.RELEASE_LINK_TYPE), ("coa_amb", CUSTOMER))
		self.assertEqual(lq._link_at_approval(CUSTOMER, "COA-1"), {"coa_reference": "COA-1"})
		self.assertEqual(lq._link_at_approval(INTERNAL, "CERT-1"), {"coa_amb2": "CERT-1"})
		self.assertEqual(lq._link_at_approval("Quality Hold", "QH-1"), {})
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
	def test_a_pass_fills_it_with_coa_reference_in_the_same_save_and_the_same_row(self):
		t = family()
		with site(t):
			lq.certificate_approved(CUSTOMER, "COA-1", "L", "Pass")
		self.assertEqual(links(t, "L"), ("COA-1", "COA-1", None))
		(row,) = t.rows_of("L")
		self.assertEqual((row.before.get("coa_amb"), row.after["coa_amb"]), (None, "COA-1"))
		self.assertEqual(row.after["quality_status"], "Passed")

	def test_a_result_that_does_not_release_does_not_fill_it(self):
		"""Review finding 10 (before it: filled at any result, so a new Sample Request on the lot was prefilled
		with a failed certificate). `coa_reference` is written as before."""
		for result, status in (("Fail", "Failed"), ("Partial", "Hold")):
			with self.subTest(result=result):
				t = family()
				with site(t):
					lq.certificate_approved(CUSTOMER, "COA-1", "L", result)
				self.assertEqual(links(t, "L"), ("COA-1", None, None))
				(row,) = t.rows_of("L")
				self.assertNotIn("coa_amb", row.after)  # not written at all
				self.assertEqual(row.after["quality_status"], status)

	def test_a_certificate_that_no_longer_releases_the_record_is_taken_out_in_the_same_write(self):
		for result in ("Fail", "Partial"):
			for others in (None, [{"doctype": CUSTOMER, "name": "COA-1", "result": "Pass"}]):
				with self.subTest(result=result, others=others):
					t = family()
					with site(t):
						lq.certificate_approved(CUSTOMER, "COA-1", "L", "Pass")
						t.history.clear()
						lq.certificate_approved(CUSTOMER, "COA-2", "L", result, others=others)
					self.assertEqual(links(t, "L"), ("COA-2", None, None))
					(row,) = t.rows_of("L")
					self.assertEqual((row.before["coa_amb"], row.after["coa_amb"]), ("COA-1", None))

	def test_a_pass_beside_a_certificate_that_fails_does_not_fill_it(self):
		# the worst result wins: the record is Failed, so no customer certificate releases it
		t = family()
		with site(t):
			lq.certificate_approved(INTERNAL, "CERT-I", "L", "Fail")
			lq.certificate_approved(
				CUSTOMER,
				"COA-1",
				"L",
				"Pass",
				others=[{"doctype": INTERNAL, "name": "CERT-I", "result": "Fail"}],
			)
			self.assertEqual(t.rows["L"]["quality_status"], "Failed")
			self.assertEqual(links(t, "L"), ("COA-1", None, "CERT-I"))
			# ... and once the failing one is withdrawn the customer certificate releases the record: filled
			lq.certificate_withdrawn(
				INTERNAL, "CERT-I", "L", standing=[{"doctype": CUSTOMER, "name": "COA-1", "result": "Pass"}]
			)
		self.assertEqual(t.rows["L"]["quality_status"], "Passed")
		self.assertEqual(links(t, "L"), ("COA-1", "COA-1", None))

	def test_an_internal_certificate_that_fails_takes_the_releasing_customer_certificate_out(self):
		t = family()
		with site(t):
			lq.certificate_approved(CUSTOMER, "COA-1", "L", "Pass")
			lq.certificate_approved(
				INTERNAL,
				"CERT-I",
				"L",
				"Fail",
				others=[{"doctype": CUSTOMER, "name": "COA-1", "result": "Pass"}],
			)
		self.assertEqual(links(t, "L"), ("COA-1", None, "CERT-I"))

	def test_an_internal_certificate_that_passes_beside_it_leaves_it(self):
		t = family()
		with site(t):
			lq.certificate_approved(CUSTOMER, "COA-1", "L", "Pass")
			lq.certificate_approved(
				INTERNAL,
				"CERT-I",
				"L",
				"Pass",
				others=[{"doctype": CUSTOMER, "name": "COA-1", "result": "Pass"}],
			)
		self.assertEqual(t.rows["L"]["released_by"], "CERT-I")  # on a tie the one approved holds the status
		self.assertEqual(links(t, "L"), ("COA-1", "COA-1", "CERT-I"))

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

	def test_a_value_the_module_did_not_write_is_left_alone(self):
		"""The field is editable by hand and older lots carry older values: one that names no certificate this
		module knows for the record is replaced only by a customer certificate that releases the record."""
		for doctype, name, result, expected in (
			(INTERNAL, "CERT-1", "Pass", (None, "COA-OLD", "CERT-1")),
			(INTERNAL, "CERT-1", "Fail", (None, "COA-OLD", "CERT-1")),
			(CUSTOMER, "COA-1", "Fail", ("COA-1", "COA-OLD", None)),
			(CUSTOMER, "COA-1", "Pass", ("COA-1", "COA-1", None)),
		):
			with self.subTest(doctype=doctype, result=result):
				t = family(coa_amb="COA-OLD")
				with site(t):
					lq.certificate_approved(doctype, name, "L", result)
				self.assertEqual(links(t, "L"), expected)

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

	def test_on_a_record_on_a_hand_hold_it_follows_what_the_certificates_say(self):
		"""A CHOICE, reported: the status stays Hold (the hand hold), and the field is judged by the certificate's
		verdict, as the hold itself leaves the field alone when it is set and when it is lifted."""
		for result, expected in (("Pass", ("COA-1", "COA-1", None)), ("Fail", ("COA-1", None, None))):
			with self.subTest(result=result):
				t = family(quality_status="Hold", status_source="Hold action")
				with site(t):
					lq.certificate_approved(CUSTOMER, "COA-1", "L", result)
				self.assertEqual(t.rows["L"]["quality_status"], "Hold")
				self.assertEqual(links(t, "L"), expected)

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

	def test_a_standing_customer_certificate_that_releases_the_record_takes_both_fields(self):
		t = family()
		with site(t):
			lq.certificate_approved(CUSTOMER, "COA-1", "L", "Pass")
			lq.certificate_approved(CUSTOMER, "COA-2", "L", "Fail")
			self.assertEqual(links(t, "L"), ("COA-2", None, None))
			lq.certificate_withdrawn(
				CUSTOMER, "COA-2", "L", standing={"doctype": CUSTOMER, "name": "COA-1", "result": "Pass"}
			)
		self.assertEqual(links(t, "L"), ("COA-1", "COA-1", None))

	def test_a_standing_customer_certificate_that_does_not_release_takes_coa_reference_only(self):
		"""Review finding 10, at a withdrawal: the customer certificate that still RELEASES the record, else
		empty (before: the standing customer certificate at any result)."""
		for result in ("Fail", "Partial"):
			with self.subTest(result=result):
				t = family()
				with site(t):
					lq.certificate_approved(CUSTOMER, "COA-1", "L", "Pass")
					self.assertEqual(links(t, "L"), ("COA-1", "COA-1", None))
					lq.certificate_withdrawn(
						CUSTOMER,
						"COA-1",
						"L",
						standing={"doctype": CUSTOMER, "name": "COA-2", "result": result},
					)
				self.assertEqual(links(t, "L"), ("COA-2", None, None))

	def test_of_two_that_release_the_one_that_stays_takes_the_field(self):
		t = family()
		two = [{"doctype": CUSTOMER, "name": "COA-1", "result": "Pass"}]
		with site(t):
			lq.certificate_approved(CUSTOMER, "COA-1", "L", "Pass")
			lq.certificate_approved(CUSTOMER, "COA-2", "L", "Pass", others=two)
			self.assertEqual(links(t, "L"), ("COA-2", "COA-2", None))
			lq.certificate_withdrawn(CUSTOMER, "COA-2", "L", standing=two)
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


class TestTheRuleOfTheField(unittest.TestCase):
	"""`_release_link`, pure: (stored value, the event's certificate, the record's own certificate that holds
	its status after the event, what stands after it) -> the write."""

	def ask(self, current, this, holder, stands, approved=False, **record):
		return lq._release_link(dict(record, coa_amb=current), this, holder, stands, approved=approved)

	def test_the_table(self):
		c1, c2 = (CUSTOMER, "COA-1", "Pass", "Passed"), (CUSTOMER, "COA-2", "Pass", "Passed")
		i_pass, i_fail = (INTERNAL, "CERT-I", "Pass", "Passed"), (INTERNAL, "CERT-I", "Fail", "Failed")
		c1_hold = (CUSTOMER, "COA-1", "Partial", "Hold")

		def held_by(stand):
			return (stand[0], stand[1], stand[3])

		fill, empty, leave = {"coa_amb": "COA-1"}, {"coa_amb": None}, {}
		for case, current, this, holder, stands, approved, expected in (
			("a pass fills", None, c1, c1, [c1], True, fill),
			("already there: no write", "COA-1", c1, c1, [c1], True, leave),
			("a hold result fills nothing", None, c1_hold, c1_hold, [c1_hold], True, leave),
			("a pass beside a fail fills nothing", None, c1, i_fail, [c1, i_fail], True, leave),
			("an internal pass alone fills nothing", None, i_pass, i_pass, [i_pass], True, leave),
			("an internal pass beside a customer pass", None, i_pass, i_pass, [i_pass, c1], True, fill),
			("... the one named stays", "COA-2", i_pass, i_pass, [i_pass, c1, c2], True, leave),
			("an internal fail empties", "COA-1", i_fail, i_fail, [i_fail, c1], True, empty),
			("the newer of two that pass takes it", "COA-2", c1, c1, [c1, c2], True, fill),
			("withdrawn, nothing stands", "COA-1", c1, None, [], False, empty),
			("withdrawn, an internal one stands", "COA-1", c1, i_pass, [i_pass], False, empty),
			("withdrawn, the record follows one above", "COA-1", c1, None, [], False, empty),
			("another withdrawn, this one releases", None, i_fail, c1, [c1], False, fill),
			("another withdrawn, this one holds", "COA-1", i_pass, c1_hold, [c1_hold], False, empty),
			("typed by hand, left", "COA-HAND", c1, None, [], False, leave),
			("typed by hand, left at a hold", "COA-HAND", c1_hold, c1_hold, [c1_hold], True, leave),
			(
				"typed by hand, left by an internal pass",
				"COA-HAND",
				i_pass,
				i_pass,
				[i_pass, c1],
				True,
				leave,
			),
			("typed by hand, left at a withdrawal", "COA-HAND", c2, c1, [c1], False, leave),
			("typed by hand, replaced by a release", "COA-HAND", c1, c1, [c1], True, fill),
		):
			with self.subTest(case=case):
				self.assertEqual(
					self.ask(current, this[:2], held_by(holder) if holder else None, stands, approved),
					expected,
				)

	def test_withdrawn_while_another_customer_certificate_releases(self):
		c2 = (CUSTOMER, "COA-2", "Pass", "Passed")
		i_pass = (INTERNAL, "CERT-I", "Pass", "Passed")
		this = (CUSTOMER, "COA-1")
		self.assertEqual(self.ask("COA-1", this, c2[:2] + ("Passed",), [c2]), {"coa_amb": "COA-2"})
		# the status is held by an internal certificate: the customer certificate that stands with a Pass
		self.assertEqual(
			self.ask("COA-1", this, (INTERNAL, "CERT-I", "Passed"), [i_pass, c2]), {"coa_amb": "COA-2"}
		)

	def test_the_certificate_the_status_came_from_is_known(self):
		# the caller named no other: the one in `released_by` is still a value this module wrote
		was = {"released_by_doctype": CUSTOMER, "released_by": "COA-1"}
		fail = (CUSTOMER, "COA-2", "Fail", "Failed")
		asked = ("COA-1", fail[:2], (CUSTOMER, "COA-2", "Failed"), [fail], True)
		self.assertEqual(self.ask(*asked, **was), {"coa_amb": None})
		self.assertEqual(self.ask(*asked), {})
		# ... but while the record is released by an internal certificate it is kept: a caller that names no
		# other certificate has not said that it no longer stands
		self.assertEqual(
			self.ask("COA-1", (INTERNAL, "CERT-I"), (INTERNAL, "CERT-I", "Passed"), [], True, **was), {}
		)

	def test_what_stands_after(self):
		approved = (CUSTOMER, "COA-2", "Pass", "Passed")
		others = [
			{"doctype": INTERNAL, "name": "CERT-I", "result": "Partial"},
			{"doctype": CUSTOMER, "name": "X"},
		]
		self.assertEqual(
			lq._stands_after(others, approved),
			[approved, (INTERNAL, "CERT-I", "Partial", "Hold"), (CUSTOMER, "X", None, None)],
		)
		self.assertEqual(lq._stands_after([]), [])

	def test_the_own_certificate_that_holds_a_record(self):
		own = dict(
			rec("S1", "2", "L", "Passed", "Own certificate", cert="COA-1"), released_by_doctype=CUSTOMER
		)
		t = Table(rec("L", "1", None, "Passed", "Own certificate", cert="CERT-L"), own)
		self.assertEqual(lq._own_holder(t, own), (CUSTOMER, "COA-1", "Passed"))
		self.assertIsNone(lq._own_holder(t, rec("S2", "2", "L")))
		self.assertIsNone(lq._own_holder(t, rec("S2", "2", "L", "Passed", "Inherited", cert="CERT-L")))
		# underneath a hand hold: its own, or the record above's
		held = dict(own, quality_status="Hold", status_source="Hold action")
		self.assertEqual(lq._own_holder(t, held), (CUSTOMER, "COA-1", "Passed"))
		follows = rec("S2", "2", "L", "Hold", "Hold action", cert="CERT-L", says="Passed")
		self.assertIsNone(lq._own_holder(t, follows))


class TestACopyAndABirthStartWithout(unittest.TestCase):
	def test_the_field_is_emptied_once_like_the_other_two(self):
		doc = Fields(coa_amb="COA-1", coa_reference="COA-1", coa_amb2="CERT-1")
		doc.append = lambda table, row: row
		with site():
			lq.born(doc, {})
		self.assertEqual((doc.coa_reference, doc.coa_amb, doc.coa_amb2), (None, None, None))


if __name__ == "__main__":
	unittest.main()
