# TASKS-422 item B, DB-free: the notice shown when a summary is not sent says what the action did to the lot record.
#
# Before, every approval and every withdrawal said "... the release stands; its summary was not sent (...)": also
# after the approval of a failing certificate (the lot is Failed), after a cancel and after a return to Draft (the
# lot is back to Pending). Now `lot_quality.lot_outcome(lot, journal)` reads the journal line of the certificate's
# lot record (its status before and after the write, and its source) and says, first match:
#   * no line for the lot                          -> "lot record L is unchanged"
#   * source after is "Hold action"                -> "lot record L stays on its hand hold (Hold)"
#   * status after == status before                -> "lot record L is unchanged (<status>)"
#   * Pending                                      -> "lot record L is taken back to Pending"
#   * Hold (a certificate's result Partial)        -> "lot record L is on Hold by a certificate's result"
#   * Failed                                       -> "lot record L is Failed"
#   * Passed                                       -> "lot record L is released (Passed)"
# A share writes no lot status: "the certificate is shared and lot record L is unchanged". A hand hold placed or
# lifted keeps "the hold stands" / "the lift stands" (tested in test_quality_hold). Every notice still says that
# the summary was not sent, and why.
#
# Run: python -m unittest amb_w_spc.tests.test_notice_outcome_422   (no site needed)

from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.tests.test_lot_quality import INTERNAL, Table, rec, site
from amb_w_spc.tests.test_release_mail_muted_and_share import (
	MUTED_BY_CONF,
	MutedCase,
	ShareCase,
	share_frappe,
)
from amb_w_spc.tests.test_release_summary import no_outgoing_account, summary_frappe, tree

NOT_SENT = "; its summary was not sent (mail is muted). This is written in the history of lot record L."


def own(name, status, cert):
	return rec(name, status=status, source="Own certificate", cert=cert)


def cert(name, result):
	return {"doctype": INTERNAL, "name": name, "result": result}


class NoticeCase(MutedCase):
	def notice(self, f):
		(call,) = f.msgprint.call_args_list  # ONE notice per action
		self.assertEqual(call.kwargs, {"indicator": "orange", "alert": True})
		self.assertNotIn("stands", call.args[0])  # never "the release stands" again
		return call.args[0]

	def approved(self, table, result, others=None, certificate="CERT-L"):
		f = summary_frappe()
		with site(table, frappe=f, mail=MUTED_BY_CONF):
			lq.certificate_approved(INTERNAL, certificate, "L", result, others=others)
		return self.notice(f)

	def withdrawn(self, table, standing=None, docstatus=0, certificate="CERT-L"):
		f = summary_frappe(docstatus=docstatus)
		with site(table, frappe=f, mail=MUTED_BY_CONF):
			lq.certificate_withdrawn(INTERNAL, certificate, "L", standing)
		return self.notice(f)


class TestTheNoticeOfAnApproval(NoticeCase):
	def test_a_passing_certificate_the_lot_is_released(self):
		t = Table(*tree())
		self.assertEqual(
			self.approved(t, "Pass"), "COA AMB2 CERT-L: lot record L is released (Passed)" + NOT_SENT
		)
		self.assertEqual(t.state("L")[0], "Passed")

	def test_a_failing_certificate_the_lot_is_failed(self):
		t = Table(*tree())
		self.assertEqual(self.approved(t, "Fail"), "COA AMB2 CERT-L: lot record L is Failed" + NOT_SENT)
		self.assertEqual(t.state("L")[0], "Failed")

	def test_a_partial_certificate_the_lot_is_held_by_the_result(self):
		t = Table(*tree())
		self.assertEqual(
			self.approved(t, "Partial"),
			"COA AMB2 CERT-L: lot record L is on Hold by a certificate's result" + NOT_SENT,
		)
		self.assertEqual(t.state("L")[:2], ("Hold", "Own certificate"))

	def test_a_passing_certificate_while_a_failing_one_stands_the_lot_is_failed(self):
		# decision 338: the worst result wins; the notice says the status the lot took, not this certificate's
		t = Table(rec("L"))
		self.assertEqual(
			self.approved(t, "Pass", others=[cert("CERT-F", "Fail")]),
			"COA AMB2 CERT-L: lot record L is Failed" + NOT_SENT,
		)
		self.assertEqual(t.state("L")[0], "Failed")

	def test_a_passing_certificate_on_a_lot_already_failed_by_another_the_lot_is_unchanged(self):
		t = Table(own("L", "Failed", "CERT-F"))
		self.assertEqual(
			self.approved(t, "Pass", others=[cert("CERT-F", "Fail")]),
			"COA AMB2 CERT-L: lot record L is unchanged (Failed)" + NOT_SENT,
		)
		self.assertEqual(t.state("L")[0], "Failed")

	def test_a_lot_on_a_hand_hold_stays_on_it(self):
		t = Table(rec("L", status="Hold", source="Hold action"))
		self.assertEqual(
			self.approved(t, "Pass"),
			"COA AMB2 CERT-L: lot record L stays on its hand hold (Hold)" + NOT_SENT,
		)
		self.assertEqual(t.state("L")[:2], ("Hold", "Hold action"))


class TestTheNoticeOfAWithdrawal(NoticeCase):
	def test_a_return_to_draft_and_a_cancel_take_the_lot_back_to_pending(self):
		for docstatus in (0, 2):  # rejected back to Draft; a shared certificate cancelled
			for status in ("Passed", "Failed", "Hold"):
				with self.subTest(docstatus=docstatus, status=status):
					t = Table(own("L", status, "CERT-L"))
					self.assertEqual(
						self.withdrawn(t, docstatus=docstatus),
						"COA AMB2 CERT-L: lot record L is taken back to Pending" + NOT_SENT,
					)
					self.assertEqual(t.state("L")[0], "Pending")

	def test_another_certificate_with_the_same_status_still_decides_the_lot_is_unchanged(self):
		t = Table(own("L", "Passed", "CERT-L"))
		self.assertEqual(
			self.withdrawn(t, standing=cert("CERT-P", "Pass")),
			"COA AMB2 CERT-L: lot record L is unchanged (Passed)" + NOT_SENT,
		)
		self.assertEqual(t.state("L"), ("Passed", "Own certificate", "CERT-P", "Passed"))

	def test_another_certificate_that_still_stands_gives_the_lot_its_status(self):
		for result, was, text in (
			("Fail", "Passed", "lot record L is Failed"),
			("Partial", "Passed", "lot record L is on Hold by a certificate's result"),
			("Pass", "Failed", "lot record L is released (Passed)"),
		):
			with self.subTest(result=result):
				t = Table(own("L", was, "CERT-L"))
				self.assertEqual(
					self.withdrawn(t, standing=cert("CERT-O", result)), "COA AMB2 CERT-L: " + text + NOT_SENT
				)

	def test_a_lot_on_a_hand_hold_stays_on_it(self):
		held = dict(own("L", "Hold", "CERT-L"), status_source="Hold action", certificate_status="Passed")
		t = Table(held)
		self.assertEqual(
			self.withdrawn(t), "COA AMB2 CERT-L: lot record L stays on its hand hold (Hold)" + NOT_SENT
		)
		self.assertEqual(t.state("L")[:2], ("Hold", "Hold action"))

	def test_a_withdrawal_that_wrote_only_records_elsewhere_leaves_the_lot_unchanged(self):
		# the lot's status comes from another certificate; CERT-L still speaks for a sub-lot moved under M
		t = Table(
			own("L", "Passed", "CERT-0"),
			rec("M"),
			rec("X", "2", "M", status="Passed", source="Own certificate", cert="CERT-L"),
		)
		self.assertEqual(
			self.withdrawn(t),
			"COA AMB2 CERT-L: lot record L is unchanged; its summary was not sent (mail is muted). "
			"This is written in the history of lot record X.",
		)
		self.assertEqual(t.state("L"), ("Passed", "Own certificate", "CERT-0", "Passed"))


class TestTheOutcomeIsReadFromTheJournal(NoticeCase):
	def line(self, name, old, new, source="Own certificate"):
		return {"name": name, "level": "1", "from": old, "to": new, "source": source, "how": "saved"}

	def test_each_case_by_the_line_of_the_lot_and_no_other_line(self):
		with site():
			for journal, text in (
				([], "lot record L is unchanged"),
				(None, "lot record L is unchanged"),
				([self.line("S", "Pending", "Passed")], "lot record L is unchanged"),
				(
					[self.line("S", "Passed", "Pending"), self.line("L", "Pending", "Passed")],
					"released (Passed)",
				),
				([self.line("L", "Pending", "Failed")], "lot record L is Failed"),
				([self.line("L", "Passed", "Hold")], "lot record L is on Hold by a certificate's result"),
				([self.line("L", "Failed", "Pending", "")], "lot record L is taken back to Pending"),
				([self.line("L", "Passed", "Passed")], "lot record L is unchanged (Passed)"),
				([self.line("L", "Pending", "Pending", "")], "lot record L is unchanged (Pending)"),
				(
					[self.line("L", "Hold", "Hold", "Hold action")],
					"lot record L stays on its hand hold (Hold)",
				),
				(
					[self.line("L", "Passed", "Hold", "Hold action")],
					"lot record L stays on its hand hold (Hold)",
				),
			):
				with self.subTest(journal=journal):
					self.assertIn(text, lq.lot_outcome("L", journal))

	def test_the_reason_is_still_said_for_every_cause_of_a_summary_not_sent(self):
		t, f = Table(*tree()), no_outgoing_account(summary_frappe())
		with site(t, frappe=f):
			lq.certificate_approved(INTERNAL, "CERT-L", "L", "Fail")
		self.assertEqual(
			self.notice(f),
			"COA AMB2 CERT-L: lot record L is Failed; its summary was not sent (no outgoing email account "
			"(OutgoingEmailError)). This is written in the history of lot record L.",
		)


class TestTheNoticeOfAShare(ShareCase):
	def test_a_share_leaves_the_lot_unchanged_and_says_so(self):
		f = share_frappe()
		self.share(f, mail=MUTED_BY_CONF)
		(call,) = f.msgprint.call_args_list
		self.assertEqual(
			call.args[0],
			"COA AMB2 CERT-L: the certificate is shared and lot record L is unchanged" + NOT_SENT,
		)
