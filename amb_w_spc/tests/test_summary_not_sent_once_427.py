# TASKS-427 item A.9.3 (decision 471), DB-free: a history row says "summary not sent: mail is muted" ONCE, not
# twice, when an approval is followed by a share.
#
# The approval writes the note on its own row. The share has no row of its own (decision 334): it writes its note
# on the lot's LATEST row, which is that same row. Both notes are written by this app (`lot_quality`); the
# certificates app writes neither.
#
# Run: python -m unittest amb_w_spc.tests.test_summary_not_sent_once_427   (no site needed)

import unittest

from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.tests.test_lot_quality import INTERNAL, Table, site
from amb_w_spc.tests.test_release_mail_muted_and_share import (
	MUTED,
	MUTED_BY_CONF,
	MUTED_BY_FLAG,
	share_frappe,
)
from amb_w_spc.tests.test_release_summary import (
	controller_db,
	controller_site,
	every_recipient_unsubscribed,
	tree,
)

ROW = "Quality status: from Pending to Passed | by quality-approver at 2026-11-26 10:00:00.000000"


class TestAnApprovalFollowedByAShare(unittest.TestCase):
	def share(self, f, mail=MUTED_BY_FLAG):
		with site(Table(*tree()), frappe=f, mail=mail):
			return lq.certificate_shared(INTERNAL, "CERT-L", "L")

	def test_the_row_the_approval_noted_is_not_noted_a_second_time(self):
		for mail in (MUTED_BY_FLAG, MUTED_BY_CONF):
			with self.subTest(mail=mail):
				f = share_frappe(stored=f"{ROW} | {MUTED}")  # as the approval under muted mail left it
				f.db.set_value.side_effect = None
				self.share(f, mail=mail)
				f.db.set_value.assert_not_called()  # nothing is written at all
				self.assertEqual(f.rows["ROW-9"].count(MUTED), 1)
				f.sendmail.assert_not_called()

	def test_the_user_is_still_told_that_the_shares_summary_was_not_sent_and_where_it_says_so(self):
		f = share_frappe(stored=f"{ROW} | {MUTED}")
		self.share(f)
		said = f.msgprint.call_args.args[0]
		self.assertIn("its summary was not sent (mail is muted)", said)
		self.assertIn("This is written in the history of lot record L.", said)
		f.log_error.assert_not_called()

	def test_a_row_that_does_not_say_it_yet_gets_it_once(self):
		# the approval's summary WAS sent (mail was on then); the share's is not
		f = share_frappe(stored=ROW)
		self.share(f)
		self.assertEqual(f.rows["ROW-9"], f"{ROW} | {MUTED}")
		self.share(f)  # and a second share of the same lot does not add it again
		self.assertEqual(f.rows["ROW-9"], f"{ROW} | {MUTED}")

	def test_another_reason_is_another_note(self):
		f = every_recipient_unsubscribed(share_frappe(stored=f"{ROW} | {MUTED}"))
		self.share(f, mail=None)
		self.assertEqual(f.rows["ROW-9"].count(MUTED), 1)
		self.assertIn("summary not sent: no mail queued", f.rows["ROW-9"])


class TestThroughTheRealController(unittest.TestCase):
	"""The approval through the real `LotTable.save`, guard and controller; then the share on the stored row."""

	def test_approve_then_share_under_muted_mail(self):
		db = controller_db()
		with controller_site(db, mail=MUTED_BY_CONF) as f:
			lot_get_value = f.db.get_value.side_effect

			def get_value(dt, name, fields, as_dict=False, order_by=None):
				if dt == lq.HISTORY_DOCTYPE and isinstance(name, dict):  # the lot's latest row
					return db.history[name["parent"]][-1]["name"]
				return lot_get_value(dt, name, fields, as_dict=as_dict)

			f.db.get_value.side_effect = get_value
			lq.certificate_approved(INTERNAL, "CERT-L", "L", "Pass")
			(row,) = db.history["L"]
			self.assertEqual(row["comments"].count(MUTED), 1)
			after_the_approval = row["comments"]
			lq.certificate_shared(INTERNAL, "CERT-L", "L")
			(row,) = db.history["L"]
			self.assertEqual(row["comments"], after_the_approval)
			self.assertEqual(row["comments"].count(MUTED), 1)
			f.sendmail.assert_not_called()


class TestTheOneAppend(unittest.TestCase):
	def append(self, stored, text):
		with site() as f:
			f.db.get_value.return_value = stored
			wrote = lq._append_to_row("ROW-1", text)
			return wrote, f.db.set_value.call_args

	def test_a_part_the_row_already_carries_is_not_appended(self):
		for stored in (MUTED, f"{ROW} | {MUTED}", f"{MUTED} | {ROW}", f"a | {MUTED} | b"):
			with self.subTest(stored=stored):
				self.assertEqual(self.append(stored, MUTED), (False, None))

	def test_a_part_that_only_looks_alike_is_appended(self):
		# the whole part must be the same: a longer or a shorter one is another note
		for stored in (f"{ROW} | {MUTED} for 2 recipient(s)", f"{ROW} | summary not sent", ROW, ""):
			with self.subTest(stored=stored):
				wrote, call = self.append(stored, MUTED)
				self.assertTrue(wrote)
				self.assertEqual(call.args[:3], (lq.HISTORY_DOCTYPE, "ROW-1", "comments"))
				self.assertEqual(call.args[3], f"{stored} | {MUTED}" if stored else MUTED)
				self.assertEqual(call.kwargs, {"update_modified": False})

	def test_the_parts_of_a_row_are_joined_as_they_are_split(self):
		with site():
			text = lq._history_text(
				{"quality_status": "Pending"}, {"quality_status": "Passed"}, "ZT reason", "ZT note"
			)
		self.assertEqual(lq._ROW_PART_SEPARATOR, " | ")
		self.assertEqual(text.split(" | ")[3:5], ["reason: ZT reason", "ZT note"])

	def test_a_release_notes_its_own_row_once_as_before(self):
		t = Table(*tree())
		with site(t, mail=MUTED_BY_FLAG):
			t.written_rows = {}
			t.save("L", {"quality_status": "Passed"}, reason="ZT")
			journal = [{"name": "L"}]
			self.assertEqual(lq._note_on_release_row(t, "L", journal, MUTED), "L")
		(entry,) = t.history
		self.assertEqual(entry.added, [MUTED])


if __name__ == "__main__":
	unittest.main()
