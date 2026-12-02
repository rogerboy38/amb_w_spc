# TASKS-425 items D and E (decisions 442, 447), DB-free: what an approval or a withdrawal WOULD do, without doing it.
#
# `lot_quality.preview_approval` / `preview_withdrawal` take the arguments of `certificate_approved` /
# `certificate_withdrawn` and return {"lot", "becomes", "outcome", "records": [{"record", "level", "from", "to",
# "source_to"}]}. They run the same `_approve` / `_withdraw` against a `PreviewTable`, which reads the lot table and
# keeps every write to itself. Each case below asks the preview first and then makes the real call on the same
# table, and checks:
#   * the preview wrote nothing: the table is as it was, no history row, no column write, no mail, no notice;
#   * its "records" are the records the real call then writes, in the order written, with each record's status
#     before and after and its source after, read from the TABLE (not from the real call's own journal);
#   * its "becomes" is the status the lot record then has, its "outcome" what `lot_outcome` then says;
#   * the real call, on the same fake site, did write and did queue its one summary (the detector sees a write).
#
# Run: python -m unittest amb_w_spc.tests.test_release_preview_425   (no site needed)

import copy
import inspect
import unittest
from unittest import mock

from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.tests.test_lot_quality import CUSTOMER, INTERNAL, Db, Refused, Table, rec, site
from amb_w_spc.tests.test_release_summary import summary_frappe

KEYS = ("record", "level", "from", "to", "source_to")


class Logged(Table):
	"""The in-memory table, which also keeps the ORDER in which records are written (saves and column writes)."""

	def __init__(self, *records):
		super().__init__(*records)
		self.order = []

	def save(self, name, values, reason=None, note=None, always=False):
		saved = super().save(name, values, reason=reason, note=note, always=always)
		if saved:
			self.order.append(name)
		return saved

	def write_columns(self, names, values):
		super().write_columns(names, values)
		self.order.extend(names)


def tree(*changed):
	"""L (lot) > S1, S2 (sub-lots) > C11, C12 under S1, C21 under S2 (containers), all Pending; `changed` records
	replace their namesakes or are added."""
	records = {
		r["name"]: r
		for r in (
			rec("L"),
			rec("S1", "2", "L"),
			rec("S2", "2", "L"),
			rec("C11", "3", "S1"),
			rec("C12", "3", "S1"),
			rec("C21", "3", "S2"),
		)
	}
	for r in changed:
		records[r["name"]] = r
	return Logged(*records.values())


def own(name, status, cert, level="1", parent=None, cert_type=INTERNAL):
	return rec(name, level, parent, status=status, source="Own certificate", cert=cert, cert_type=cert_type)


def follows(name, level, parent, status, cert, cert_type=INTERNAL):
	return rec(name, level, parent, status=status, source="Inherited", cert=cert, cert_type=cert_type)


def cert(name, result, doctype=INTERNAL):
	return {"doctype": doctype, "name": name, "result": result}


def approved_tree(result="Pass", certificate="CERT-L"):
	"""The tree after CERT-L was approved for L: every record carries it."""
	t = tree()
	with site(t, frappe=summary_frappe()):
		lq.certificate_approved(INTERNAL, certificate, "L", result)
	t.history.clear()
	t.column_writes.clear()
	t.order.clear()
	t.written_rows.clear()
	return t


class PreviewCase(unittest.TestCase):
	def both(self, t, preview, real, *args, lot="L", **kwargs):
		"""Ask `preview`, check that it wrote nothing, make the `real` call on the same table and check that the
		preview said what the table then shows. -> (the preview, the table)."""
		stored = copy.deepcopy(t.rows)
		f = summary_frappe()
		with site(t, frappe=f):
			said = preview(INTERNAL, "CERT-L", lot, *args, **kwargs)
		# the preview wrote nothing and sent nothing
		self.assertEqual(t.rows, stored)
		self.assertEqual((t.history, t.column_writes, t.order, t.written_rows), ([], [], [], {}))
		f.sendmail.assert_not_called()
		f.msgprint.assert_not_called()
		f.get_doc.assert_not_called()
		f.db.set_value.assert_not_called()
		self.assertEqual(sorted(said), ["becomes", "lot", "outcome", "records"])
		for line in said["records"]:
			self.assertEqual(tuple(line), KEYS)

		with (
			site(t, frappe=f),
			mock.patch.object(lq, "send_release_summary", wraps=lq.send_release_summary) as summary,
		):
			written = real(INTERNAL, "CERT-L", lot, *args, **kwargs)
			outcome = lq.lot_outcome(lot, summary.call_args.args[3])
		# what the real call wrote, read from the table
		wrote = [
			{
				"record": name,
				"level": str(stored[name]["custom_batch_level"]),
				"from": stored[name]["quality_status"] or "Pending",
				"to": t.rows[name]["quality_status"] or "Pending",
				"source_to": t.rows[name]["status_source"] or "",
			}
			for name in t.order
		]
		self.assertEqual(said["records"], wrote)
		self.assertEqual(len(wrote), written)
		self.assertEqual(
			len(set(t.order)), len(t.order)
		)  # each record written once: "from"/"to" are its two ends
		# every record the real call changed is in the list
		changed = sorted(name for name in t.rows if t.rows[name] != stored[name])
		self.assertLessEqual(set(changed), {line["record"] for line in said["records"]})
		self.assertEqual(said["lot"], lot)
		self.assertEqual(said["becomes"], t.state(lot)[0])
		self.assertEqual(said["outcome"], outcome)
		# the detector's positive: on this fake site the real call saved and queued its one summary
		if written:
			self.assertEqual(len(f.sendmail.call_args_list), 1)
			self.assertTrue(t.history)
		return said, t

	def approval(self, t, result, others=None, **kwargs):
		return self.both(t, lq.preview_approval, lq.certificate_approved, result, others=others, **kwargs)

	def withdrawal(self, t, standing=None, **kwargs):
		return self.both(t, lq.preview_withdrawal, lq.certificate_withdrawn, standing=standing, **kwargs)

	def names(self, said):
		return [line["record"] for line in said["records"]]


class TestThePreviewOfAnApproval(PreviewCase):
	def test_each_result_with_sub_lots_and_containers(self):
		for result, status, outcome in (
			("Pass", "Passed", "lot record L is released (Passed)"),
			("Fail", "Failed", "lot record L is Failed"),
			("Partial", "Hold", "lot record L is on Hold by a certificate's result"),
		):
			with self.subTest(result=result):
				said, _t = self.approval(tree(), result)
				self.assertEqual((said["becomes"], said["outcome"]), (status, outcome))
				# the lot first, then each sub-lot followed by its containers
				self.assertEqual(self.names(said), ["L", "S1", "C11", "C12", "S2", "C21"])
				self.assertEqual(
					said["records"][0],
					{
						"record": "L",
						"level": "1",
						"from": "Pending",
						"to": status,
						"source_to": "Own certificate",
					},
				)
				self.assertEqual(
					said["records"][2],
					{
						"record": "C11",
						"level": "3",
						"from": "Pending",
						"to": status,
						"source_to": "Inherited",
					},
				)

	def test_a_record_with_a_certificate_of_its_own_is_left_alone_with_what_is_below_it(self):
		t = tree(own("S1", "Failed", "CERT-S1", "2", "L"), follows("C11", "3", "S1", "Failed", "CERT-S1"))
		said, t = self.approval(t, "Pass")
		# C12 (Pending under S1) is not reached either: what is below a record with its own certificate follows it
		self.assertEqual(self.names(said), ["L", "S2", "C21"])
		self.assertEqual(t.state("S1")[0], "Failed")

	def test_a_lot_on_a_hand_hold_stays_on_hold_and_the_records_below_are_written(self):
		t = tree(rec("L", status="Hold", source="Hold action"))
		said, t = self.approval(t, "Pass")
		self.assertEqual(
			(said["becomes"], said["outcome"]), ("Hold", "lot record L stays on its hand hold (Hold)")
		)
		self.assertEqual(
			said["records"][0],
			{"record": "L", "level": "1", "from": "Hold", "to": "Hold", "source_to": "Hold action"},
		)
		self.assertEqual(self.names(said), ["L", "S1", "C11", "C12", "S2", "C21"])
		self.assertEqual(said["records"][1]["to"], "Passed")
		self.assertEqual(t.state("L"), ("Hold", "Hold action", "CERT-L", "Passed"))

	def test_a_sub_lot_on_a_hand_hold_keeps_hold_and_its_containers_take_the_verdict(self):
		t = tree(rec("S1", "2", "L", status="Hold", source="Hold action"))
		said, _t = self.approval(t, "Pass")
		by_name = {line["record"]: line for line in said["records"]}
		self.assertEqual((by_name["S1"]["to"], by_name["S1"]["source_to"]), ("Hold", "Hold action"))
		self.assertEqual((by_name["C11"]["to"], by_name["C11"]["source_to"]), ("Passed", "Inherited"))

	def test_the_worst_result_wins_with_others(self):
		said, t = self.approval(tree(), "Pass", others=[cert("CERT-F", "Fail", CUSTOMER)])
		self.assertEqual((said["becomes"], said["outcome"]), ("Failed", "lot record L is Failed"))
		self.assertEqual({line["to"] for line in said["records"]}, {"Failed"})
		self.assertEqual(t.state("L"), ("Failed", "Own certificate", "CERT-F", "Failed"))

	def test_a_lot_another_certificate_already_failed_is_unchanged_and_still_listed(self):
		# the record is saved again (its link field now names this certificate): "from" == "to"
		t = Logged(own("L", "Failed", "CERT-F"))
		said, _t = self.approval(t, "Pass", others=[cert("CERT-F", "Fail")])
		self.assertEqual((said["becomes"], said["outcome"]), ("Failed", "lot record L is unchanged (Failed)"))
		self.assertEqual(
			said["records"],
			[{"record": "L", "level": "1", "from": "Failed", "to": "Failed", "source_to": "Own certificate"}],
		)

	def test_a_sub_lot_certificate_writes_the_sub_lot_and_its_containers_only(self):
		said, _t = self.approval(tree(), "Fail", lot="S1")
		self.assertEqual(self.names(said), ["S1", "C11", "C12"])
		self.assertEqual((said["lot"], said["becomes"]), ("S1", "Failed"))

	def test_what_the_real_call_refuses_the_preview_refuses(self):
		for lot, result in (
			("L", "No Tests"),
			("L", "Pending"),
			("L", None),
			("NO-SUCH", "Pass"),
			("C11", "Pass"),
		):
			with self.subTest(lot=lot, result=result):
				t = tree()
				with site(t), self.assertRaises(Refused):
					lq.preview_approval(INTERNAL, "CERT-L", lot, result)
				with site(t), self.assertRaises(Refused):
					lq.certificate_approved(INTERNAL, "CERT-L", lot, result)
				self.assertEqual(t.history, [])


class TestThePreviewOfAWithdrawal(PreviewCase):
	def test_back_to_pending_with_sub_lots_and_containers(self):
		for result, status in (("Pass", "Passed"), ("Fail", "Failed"), ("Partial", "Hold")):
			with self.subTest(result=result):
				said, _t = self.withdrawal(approved_tree(result))
				self.assertEqual(
					(said["becomes"], said["outcome"]), ("Pending", "lot record L is taken back to Pending")
				)
				self.assertEqual(self.names(said), ["L", "S1", "C11", "C12", "S2", "C21"])
				self.assertEqual(
					said["records"][0],
					{"record": "L", "level": "1", "from": status, "to": "Pending", "source_to": ""},
				)

	def test_a_standing_certificate_gives_the_lot_its_status(self):
		for standing, becomes, outcome in (
			(cert("CERT-O", "Fail"), "Failed", "lot record L is Failed"),
			(cert("CERT-O", "Pass", CUSTOMER), "Passed", "lot record L is unchanged (Passed)"),
			(
				[cert("CERT-P", "Pass"), cert("CERT-H", "Partial")],
				"Hold",
				"lot record L is on Hold by a certificate's result",
			),
		):
			with self.subTest(standing=standing):
				said, t = self.withdrawal(approved_tree(), standing=standing)
				self.assertEqual((said["becomes"], said["outcome"]), (becomes, outcome))
				self.assertEqual(self.names(said), ["L", "S1", "C11", "C12", "S2", "C21"])
				self.assertEqual(said["records"][0]["source_to"], "Own certificate")
				self.assertEqual(said["records"][1]["source_to"], "Inherited")
				self.assertNotEqual(t.state("L")[2], "CERT-L")

	def test_a_sub_lot_with_a_certificate_of_its_own_is_not_reset(self):
		t = approved_tree()
		t.rows["S1"].update(own("S1", "Failed", "CERT-S1", "2", "L"))
		t.rows["C11"].update(follows("C11", "3", "S1", "Failed", "CERT-S1"))
		t.rows["C12"].update(follows("C12", "3", "S1", "Failed", "CERT-S1"))
		said, t = self.withdrawal(t)
		self.assertEqual(self.names(said), ["L", "S2", "C21"])
		self.assertEqual(t.state("S1")[0], "Failed")

	def test_records_reset_elsewhere_are_listed_after_the_walk_down(self):
		# a container and a sub-lot moved under another lot (before the guard refused such a move), and a container
		# left below a sub-lot that got a certificate of its own: the walk down from L reaches none of them
		t = approved_tree()
		for r in (rec("M"), rec("MS", "2", "M")):
			t.rows[r["name"]] = r
		t.rows["C21"]["parent_batch_amb"] = "MS"
		t.rows["S1"]["parent_batch_amb"] = "M"
		said, t = self.withdrawal(t)
		self.assertEqual(self.names(said), ["L", "S2", "S1", "C11", "C12", "C21"])
		self.assertEqual({line["to"] for line in said["records"]}, {"Pending"})
		self.assertEqual(said["becomes"], "Pending")

	def test_a_record_reset_elsewhere_takes_its_nearest_certified_ancestor(self):
		t = approved_tree()
		t.rows["M"] = own("M", "Failed", "CERT-M")
		t.rows["S2"]["parent_batch_amb"] = "M"
		said, t = self.withdrawal(t)
		by_name = {line["record"]: line for line in said["records"]}
		self.assertEqual(self.names(said), ["L", "S1", "C11", "C12", "S2", "C21"])
		self.assertEqual((by_name["S2"]["to"], by_name["S2"]["source_to"]), ("Failed", "Inherited"))
		self.assertEqual((by_name["C21"]["to"], by_name["C21"]["source_to"]), ("Failed", "Inherited"))
		self.assertEqual(t.state("S2"), ("Failed", "Inherited", "CERT-M", "Failed"))

	def test_only_records_elsewhere_the_lot_is_unchanged(self):
		# the lot's status comes from another certificate; a moved sub-lot still names the withdrawn one
		t = tree(own("L", "Failed", "CERT-F"), rec("M"), follows("S1", "2", "M", "Passed", "CERT-L"))
		said, _t = self.withdrawal(t)
		self.assertEqual((said["becomes"], said["outcome"]), ("Failed", "lot record L is unchanged"))
		self.assertEqual(
			said["records"],
			[{"record": "S1", "level": "2", "from": "Passed", "to": "Pending", "source_to": ""}],
		)

	def test_only_the_certificate_link_is_taken_back(self):
		t = Logged(dict(own("L", "Failed", "CERT-F"), coa_amb2="CERT-L"))
		said, t = self.withdrawal(t)
		self.assertEqual((said["becomes"], said["outcome"]), ("Failed", "lot record L is unchanged (Failed)"))
		self.assertEqual(
			said["records"],
			[{"record": "L", "level": "1", "from": "Failed", "to": "Failed", "source_to": "Own certificate"}],
		)
		self.assertIsNone(t.rows["L"]["coa_amb2"])

	def test_a_lot_on_a_hand_hold_stays_on_hold(self):
		t = approved_tree()
		t.rows["L"].update(quality_status="Hold", status_source="Hold action")
		said, t = self.withdrawal(t)
		self.assertEqual(
			(said["becomes"], said["outcome"]), ("Hold", "lot record L stays on its hand hold (Hold)")
		)
		self.assertEqual(said["records"][0]["source_to"], "Hold action")
		self.assertEqual(said["records"][1]["to"], "Pending")
		self.assertEqual(t.state("L"), ("Hold", "Hold action", None, None))

	def test_a_certificate_that_wrote_nothing_changes_nothing(self):
		said, _t = self.withdrawal(tree())
		self.assertEqual(
			said, {"lot": "L", "becomes": "Pending", "outcome": "lot record L is unchanged", "records": []}
		)

	def test_what_the_real_call_refuses_the_preview_refuses(self):
		for lot, standing in (
			("NO-SUCH", None),
			("L", cert("CERT-L", "Pass")),
			("L", cert("CERT-O", "No Tests")),
		):
			with self.subTest(lot=lot, standing=standing):
				t = approved_tree()
				with site(t), self.assertRaises(Refused):
					lq.preview_withdrawal(INTERNAL, "CERT-L", lot, standing)
				with site(t), self.assertRaises(Refused):
					lq.certificate_withdrawn(INTERNAL, "CERT-L", lot, standing)
				self.assertEqual(t.history, [])


class TestNoLot(unittest.TestCase):
	def test_a_certificate_with_no_lot_changes_no_lot_record_and_reads_nothing(self):
		empty = {
			"lot": None,
			"becomes": None,
			"outcome": "no lot record changes: the certificate names no lot record",
			"records": [],
		}
		for lot in (None, ""):
			t = tree()
			with site(t) as f:
				self.assertEqual(lq.preview_approval(INTERNAL, "CERT-L", lot, "Pass"), empty)
				self.assertEqual(lq.preview_withdrawal(INTERNAL, "CERT-L", lot), empty)
				# also for a result the real call would refuse: there is no lot to refuse it for
				self.assertEqual(lq.preview_approval(INTERNAL, "CERT-L", lot, "No Tests"), empty)
			self.assertEqual((t.reads, t.history), ([], []))
			f.sendmail.assert_not_called()


class TestTheSameCodeAsTheRealCall(unittest.TestCase):
	def test_the_previews_take_the_arguments_of_the_real_calls(self):
		self.assertEqual(
			list(inspect.signature(lq.preview_approval).parameters),
			["certificate_doctype", "certificate", "lot", "result", "others"],
		)
		self.assertEqual(
			list(inspect.signature(lq.preview_withdrawal).parameters),
			["certificate_doctype", "certificate", "lot", "standing"],
		)
		self.assertEqual(
			list(inspect.signature(lq.certificate_approved).parameters),
			list(inspect.signature(lq.preview_approval).parameters),
		)
		self.assertEqual(
			list(inspect.signature(lq.certificate_withdrawn).parameters)[:4],
			list(inspect.signature(lq.preview_withdrawal).parameters),
		)

	def test_the_previews_are_not_whitelisted(self):
		for function in (lq.preview_approval, lq.preview_withdrawal):
			source = inspect.getsource(function)
			self.assertTrue(source.startswith("def preview_"), source[:40])

	def test_the_preview_and_the_real_call_run_the_same_function(self):
		for preview, real, runs in (
			(lq.preview_approval, lq.certificate_approved, "_approve"),
			(lq.preview_withdrawal, lq.certificate_withdrawn, "_withdraw"),
		):
			with self.subTest(runs=runs):
				t = tree()
				with site(t), mock.patch.object(lq, runs, return_value=0) as planned:
					preview(INTERNAL, "CERT-L", "L", *(("Pass",) if runs == "_approve" else ()))
					self.assertIsInstance(planned.call_args.args[0], lq.PreviewTable)
					real(INTERNAL, "CERT-L", "L", *(("Pass",) if runs == "_approve" else ()))
					self.assertIs(planned.call_args.args[0], t)
				self.assertEqual(planned.call_count, 2)

	def test_the_preview_table_never_writes_through(self):
		under = mock.MagicMock()
		under.get.return_value = rec("L")
		table = lq.PreviewTable(under)
		with site():
			self.assertTrue(table.save("L", {"quality_status": "Passed"}))
			self.assertFalse(table.save("L", {"quality_status": "Passed"}))  # already so, as it now sees it
			self.assertTrue(table.save("L", {"quality_status": "Passed"}, always=True))
			table.write_columns(["L"], {"status_source": "Inherited"})
		self.assertEqual(table.get("L")["quality_status"], "Passed")
		self.assertEqual(table.get("L")["status_source"], "Inherited")
		self.assertEqual({call[0] for call in under.method_calls}, {"get"})

	def test_the_real_save_and_the_preview_decide_by_one_function(self):
		for owner in (lq.LotTable.save, lq.PreviewTable.save):
			self.assertIn("_save_decision(before, values, always)", inspect.getsource(owner))
		before = {f: None for f in lq.GUARDED_FIELDS}
		with site():
			self.assertIsNone(lq._save_decision(before, {"quality_status": "Pending"}, False))
			self.assertEqual(lq._save_decision(before, {"quality_status": "Pending"}, True), before)
			self.assertEqual(
				lq._save_decision(before, {"quality_status": "Passed"}, False)["quality_status"], "Passed"
			)

	def test_the_preview_table_lists_by_certificate_as_the_kept_writes_leave_it(self):
		t = Table(own("L", "Passed", "CERT-L"), own("M", "Passed", "CERT-L"), rec("N"))
		table = lq.PreviewTable(t)
		with site():
			table.save("L", {"released_by_doctype": None, "released_by": None, "quality_status": "Pending"})
			table.save("N", {"released_by_doctype": INTERNAL, "released_by": "CERT-L"})
			self.assertEqual([r["name"] for r in table.released_by(INTERNAL, "CERT-L")], ["M", "N"])
		self.assertEqual([r["name"] for r in t.released_by(INTERNAL, "CERT-L")], ["L", "M"])
		self.assertEqual(t.history, [])


class TestAgainstTheRealTable(unittest.TestCase):
	"""The real seam (`LotTable`) against a fake frappe whose documents run the real guard when saved."""

	def db(self):
		# S1 already follows CERT-L (as after an approval), its containers do not yet: its save changes nothing of
		# its own and is made all the same, for the row that names the containers (`always`)
		return Db(
			rec("L"),
			follows("S1", "2", "L", "Passed", "CERT-L"),
			rec("S2", "2", "L"),
			rec("C11", "3", "S1"),
			rec("C12", "3", "S1"),
			rec("C21", "3", "S2"),
		)

	def test_the_preview_loads_no_document_writes_no_column_and_reads_what_the_real_call_reads(self):
		db = self.db()
		stored = copy.deepcopy(db.rows)
		with site(frappe=db.frappe()) as f:
			said = lq.preview_approval(INTERNAL, "CERT-L", "L", "Pass")
		self.assertEqual((db.rows, db.docs, db.history), (stored, [], {}))
		self.assertEqual([e for e in db.log if e[0] != "get_all"], [])
		f.get_doc.assert_not_called()
		f.db.set_value.assert_not_called()
		# TASKS-427 item A.5: ONE statement of raw SQL, a read without a lock, as in the real call: the barrels of
		# the containers the approval would release
		(barrels,) = f.db.sql.call_args_list
		self.assertTrue(barrels.args[0].lstrip().startswith("SELECT"))
		self.assertNotIn("FOR UPDATE", barrels.args[0].upper())
		self.assertEqual(barrels.args[1]["names"], ("C11", "C12", "C21"))
		f.db.commit.assert_not_called()
		f.sendmail.assert_not_called()
		f.msgprint.assert_not_called()
		# no lock: every read is a plain `get_all` / `get_value` (no `for_update`)
		for call in (*f.get_all.call_args_list, *f.db.get_value.call_args_list):
			self.assertNotIn("for_update", call.kwargs)
		previewed = list(db.log)
		record_reads = [c for c in f.db.get_value.call_args_list if c.args[0] == "Batch AMB"]

		with site(frappe=db.frappe()) as g:
			written = lq.certificate_approved(INTERNAL, "CERT-L", "L", "Pass")
		# the same tree queries, in the same order, as the real call
		self.assertEqual([e for e in db.log[len(previewed) :] if e[0] == "get_all"], previewed)
		real_reads = [
			c
			for c in g.db.get_value.call_args_list
			if c.args[0] == "Batch AMB" and c.args[2] != "work_order_ref"
		]
		self.assertEqual(len(real_reads), 1)
		# the preview makes that one read too and no other (what it "saves" it has read before)
		self.assertEqual([c.args[:2] for c in record_reads], [("Batch AMB", "L")])
		self.assertEqual([line["record"] for line in said["records"]], ["L", "S1", "C11", "C12", "S2", "C21"])
		self.assertEqual(written, 6)
		self.assertEqual(
			said["records"][1],
			{"record": "S1", "level": "2", "from": "Passed", "to": "Passed", "source_to": "Inherited"},
		)
		for line in said["records"]:
			self.assertEqual(line["to"], db.rows[line["record"]]["quality_status"], line)
			self.assertEqual(line["source_to"], db.rows[line["record"]]["status_source"], line)
		self.assertEqual(said["becomes"], db.rows["L"]["quality_status"])

	def test_the_real_save_is_still_made_for_a_record_that_only_speaks_for_its_containers(self):
		db = self.db()
		with site(frappe=db.frappe()):
			lq.certificate_approved(INTERNAL, "CERT-L", "L", "Pass")
		self.assertEqual([d.name for d in db.docs], ["L", "S1", "S2"])
		self.assertEqual([e[1] for e in db.saves()], ["L", "S1", "S2"])
		(row,) = db.history["S1"]
		self.assertIn("Quality status: from Passed to Passed", row["comments"])
		self.assertIn("2 from Pending to Passed: C11, C12", row["comments"])

	def test_the_real_save_of_a_record_that_already_has_the_values_is_not_made(self):
		db = Db(own("L", "Passed", "CERT-L"))
		db.rows["L"]["coa_amb2"] = "CERT-L"
		with site(frappe=db.frappe()):
			self.assertEqual(lq.certificate_approved(INTERNAL, "CERT-L", "L", "Pass"), 0)
			said = lq.preview_approval(INTERNAL, "CERT-L", "L", "Pass")
		self.assertEqual((db.saves(), db.history), ([], {}))
		self.assertEqual(
			said, {"lot": "L", "becomes": "Passed", "outcome": "lot record L is unchanged", "records": []}
		)


if __name__ == "__main__":
	unittest.main()
