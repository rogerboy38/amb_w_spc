# TASKS-427 item A.9.4 (decision 471), DB-free: after a cancel or a withdrawal the notice says that the lot is
# back to Pending; no text says "the release stands".
#
# The sentence itself was built in TASKS-422 item B (`lot_quality.lot_outcome`; test_notice_outcome_422 holds its
# cases). What this file adds: the cancel and the return to Draft WITH the reason a withdrawal now carries
# (TASKS-425), for a Lot with a Sub-lot and a Container below it; and a pin over the shipped text of the lot app,
# and of the certificates app when it is on the path, that the old wording is nowhere left.
#
# Run: python -m unittest amb_w_spc.tests.test_withdrawal_notice_says_pending_427   (no site needed)

import csv
import importlib.util
import pathlib
import unittest

from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.tests.test_lot_quality import INTERNAL, Table, rec, site
from amb_w_spc.tests.test_release_mail_muted_and_share import MUTED_BY_CONF, MUTED_BY_FLAG
from amb_w_spc.tests.test_release_summary import summary_frappe

APP = pathlib.Path(lq.__file__).resolve().parents[1]
ES_CSV = APP / "translations" / "es.csv"
OLD_WORDING = "release stands"
SHIPPED_TEXT = (".py", ".js", ".csv", ".json", ".html", ".md")


def released_family():
	"""A Lot, a Sub-lot and a Container, all Passed by CERT-L."""
	return Table(
		rec("L", status="Passed", source="Own certificate", cert="CERT-L"),
		rec("S1", "2", "L", "Passed", "Inherited", cert="CERT-L"),
		rec("C1", "3", "S1", "Passed", "Inherited", cert="CERT-L"),
	)


class TestTheNoticeAfterACancelOrAWithdrawal(unittest.TestCase):
	def notice(self, docstatus, mail, reason="ZT reason: wrong address"):
		table, f = released_family(), summary_frappe(docstatus=docstatus)
		with site(table, frappe=f, mail=mail):
			written = lq.certificate_withdrawn(INTERNAL, "CERT-L", "L", reason=reason)
		self.assertEqual(written, 3)
		self.assertEqual([table.state(name)[0] for name in ("L", "S1", "C1")], ["Pending"] * 3)
		(call,) = f.msgprint.call_args_list  # ONE notice
		return call.args[0]

	def test_it_says_the_lot_is_taken_back_to_pending(self):
		for docstatus, what in ((2, "a shared certificate cancelled"), (0, "a return to Draft")):
			for mail in (MUTED_BY_CONF, MUTED_BY_FLAG):
				with self.subTest(what=what, mail=mail):
					said = self.notice(docstatus, mail)
					self.assertEqual(
						said,
						"COA AMB2 CERT-L: lot record L is taken back to Pending; its summary was not sent "
						"(mail is muted). This is written in the history of lot record L.",
					)
					self.assertNotIn("stands", said)
					self.assertNotIn("released", said)

	def test_with_no_reason_given_the_same(self):
		self.assertIn("lot record L is taken back to Pending;", self.notice(2, MUTED_BY_CONF, reason=None))

	def test_no_outcome_of_a_lot_record_says_that_a_release_stands(self):
		lines = [
			{"name": "L", "from": before, "to": after, "source": source}
			for before in lq.LOT_STATUSES
			for after in lq.LOT_STATUSES
			for source in lq.STATUS_SOURCES
		]
		with site():
			said = {lq.lot_outcome("L", [line]) for line in lines} | {lq.lot_outcome("L", [])}
		self.assertIn("lot record L is taken back to Pending", said)
		self.assertEqual([text for text in said if "stands" in text], [])
		# every line that ends Pending, and is not a hand hold or unchanged, is "taken back to Pending"
		with site():
			for line in lines:
				if line["to"] == "Pending" and line["from"] != "Pending" and line["source"] != lq.HOLD_ACTION:
					self.assertEqual(lq.lot_outcome("L", [line]), "lot record L is taken back to Pending")

	def test_the_spanish_row_of_the_sentence(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		spanish = shipped["lot record {0} is taken back to Pending"]
		# the status word stays as the vocabulary has it (decision 437)
		self.assertEqual(spanish, "el registro de lote {0} vuelve a Pending")


class TestTheOldWordingIsNowhereLeft(unittest.TestCase):
	def holders(self, root):
		return sorted(
			str(path.relative_to(root))
			for path in root.rglob("*")
			if path.is_file()
			and path.suffix in SHIPPED_TEXT
			and "tests" not in path.parts
			and "node_modules" not in path.parts
			and OLD_WORDING in path.read_text(encoding="utf-8", errors="ignore")
		)

	def test_in_the_lot_app(self):
		self.assertEqual(self.holders(APP), [])

	def test_in_the_certificates_app(self):
		spec = importlib.util.find_spec("amb_w_tds")
		if spec is None or not spec.submodule_search_locations:
			self.skipTest("the certificates app is not on the path")
		self.assertEqual(self.holders(pathlib.Path(next(iter(spec.submodule_search_locations)))), [])


if __name__ == "__main__":
	unittest.main()
