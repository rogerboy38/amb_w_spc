# TASKS-425 item D (decisions 442, 446), DB-free: the reason of a withdrawal reaches each lot record's history row.
#
# `lot_quality.certificate_withdrawn(certificate_doctype, certificate, lot, standing=None, reason=None)`: the
# certificates app asks the user why a release is taken away, refuses without an answer, and passes it here. When
# given, EVERY history row the withdrawal adds carries a part of its own, "withdrawal reason: <reason>": the lot's
# row, each sub-lot's, each record reset elsewhere in the tree, the row that only takes back the certificate link.
# A container written by a column write has no row: the row of the record above it carries the reason once. Without
# a reason (not passed, None, empty, only spaces) every row is exactly what it was before; nothing is refused here.
#
# Run: python -m unittest amb_w_spc.tests.test_withdrawal_reason_425   (no site needed)

import inspect
import unittest

from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.tests.test_lot_quality import INTERNAL, USER, Db, Table, rec, site
from amb_w_spc.tests.test_release_summary import summary_frappe

WHY = "wrong lot on the certificate"
PART = "withdrawal reason: " + WHY
CONTAINERS = "containers written with this row, without a row of their own: "


def own(name, status, cert, level="1", parent=None):
	return rec(name, level, parent, status=status, source="Own certificate", cert=cert)


def follows(name, level, parent, status="Passed", cert="CERT-L"):
	return rec(name, level, parent, status=status, source="Inherited", cert=cert)


def released():
	"""L (lot) > S1 > C11, C12 and S2 (no container), all released by CERT-L."""
	return (
		own("L", "Passed", "CERT-L"),
		follows("S1", "2", "L"),
		follows("S2", "2", "L"),
		follows("C11", "3", "S1"),
		follows("C12", "3", "S1"),
	)


def withdraw(t, *args, **kwargs):
	with site(t):
		return lq.certificate_withdrawn(INTERNAL, "CERT-L", "L", *args, **kwargs)


def rows(t):
	return [(h.lot, h.reason, h.note) for h in t.history]


class TestTheReasonInEveryRow(unittest.TestCase):
	def test_the_lot_and_each_sub_lot_carry_it_and_a_container_has_no_row(self):
		t = Table(*released())
		self.assertEqual(withdraw(t, None, WHY), 5)
		self.assertEqual([h.lot for h in t.history], ["L", "S1", "S2"])
		self.assertEqual(t.rows_of("L")[0].note, PART)
		self.assertEqual(t.rows_of("S2")[0].note, PART)
		# the row of the sub-lot speaks for its containers: the reason once, before the list of containers
		self.assertEqual(
			t.rows_of("S1")[0].note, PART + " | " + CONTAINERS + "2 from Passed to Pending: C11, C12"
		)
		for h in t.history:
			self.assertEqual(h.note.count("withdrawal reason"), 1, h.lot)
			self.assertNotIn(WHY, h.reason)  # a part of its own: the row's "reason:" part is what it was
		self.assertEqual(t.rows_of("L")[0].reason, "certificate COA AMB2 CERT-L withdrawn")
		self.assertEqual(t.rows_of("S1")[0].reason, "follows L: certificate COA AMB2 CERT-L withdrawn")

	def test_as_a_keyword_and_as_the_fifth_argument(self):
		for call in (lambda t: withdraw(t, reason=WHY), lambda t: withdraw(t, None, WHY)):
			t = Table(*released())
			call(t)
			self.assertEqual([h.note.split(" | ")[0] for h in t.history], [PART] * 3)

	def test_with_a_certificate_that_still_stands(self):
		t = Table(*released())
		withdraw(t, {"doctype": INTERNAL, "name": "CERT-O", "result": "Fail"}, reason=WHY)
		self.assertEqual(t.state("L"), ("Failed", "Own certificate", "CERT-O", "Failed"))
		self.assertEqual([h.lot for h in t.history], ["L", "S1", "S2"])
		for h in t.history:
			self.assertEqual(h.note.split(" | ")[0], PART, h.lot)
		self.assertIn("CERT-O still stands with result Fail", t.rows_of("L")[0].reason)

	def test_records_reset_elsewhere_in_the_tree_carry_it(self):
		# a sub-lot with its container and a lone container, moved under another lot before the guard refused it
		t = Table(*released(), rec("M"), rec("MS", "2", "M"), follows("C21", "3", "S2"))
		t.rows["S1"]["parent_batch_amb"] = "M"
		t.rows["C21"]["parent_batch_amb"] = "MS"
		withdraw(t, reason=WHY)
		self.assertEqual([h.lot for h in t.history], ["L", "S2", "S1", "C21"])
		for h in t.history:
			self.assertEqual(h.note.split(" | ")[0], PART, h.lot)
		for name in ("S1", "C21"):
			self.assertIn("found by its certificate, outside the walk down from L", t.rows_of(name)[0].reason)
		self.assertIn("C11, C12", t.rows_of("S1")[0].note)

	def test_only_records_elsewhere_and_the_lot_not_written(self):
		t = Table(own("L", "Failed", "CERT-F"), rec("M"), follows("S1", "2", "M"))
		self.assertEqual(withdraw(t, reason=WHY), 1)
		self.assertEqual(rows(t)[0][0], "S1")
		self.assertEqual(t.rows_of("S1")[0].note, PART)

	def test_the_row_that_only_takes_back_the_certificate_link_carries_it(self):
		t = Table(dict(own("L", "Failed", "CERT-F"), coa_amb2="CERT-L"))
		self.assertEqual(withdraw(t, reason=WHY), 1)
		(row,) = t.history
		self.assertEqual(row.note, PART)
		self.assertIn("the status comes from another certificate", row.reason)
		self.assertIsNone(t.rows["L"]["coa_amb2"])

	def test_a_lot_on_a_hand_hold_carries_it(self):
		t = Table(*released())
		t.rows["L"].update(quality_status="Hold", status_source="Hold action")
		withdraw(t, reason=WHY)
		self.assertEqual(t.state("L"), ("Hold", "Hold action", None, None))
		self.assertEqual(t.rows_of("L")[0].note, PART)

	def test_line_breaks_and_runs_of_spaces_become_one_space_and_the_words_stay(self):
		t = Table(own("L", "Passed", "CERT-L"))
		withdraw(t, reason="  wrong lot:\n\tsee  the | weighing sheet  ")
		self.assertEqual(t.history[0].note, "withdrawal reason: wrong lot: see the | weighing sheet")

	def test_a_withdrawal_that_writes_nothing_adds_no_row_for_the_reason(self):
		t = Table(rec("L"))
		self.assertEqual(withdraw(t, reason=WHY), 0)
		self.assertEqual(t.history, [])


class TestWithoutAReasonAsBefore(unittest.TestCase):
	def test_not_passed_none_empty_or_only_spaces_the_rows_are_what_they_were(self):
		before = [
			("L", "certificate COA AMB2 CERT-L withdrawn", None),
			(
				"S1",
				"follows L: certificate COA AMB2 CERT-L withdrawn",
				CONTAINERS + "2 from Passed to Pending: C11, C12",
			),
			("S2", "follows L: certificate COA AMB2 CERT-L withdrawn", None),
		]
		for kwargs in ({}, {"reason": None}, {"reason": ""}, {"reason": "  \n "}, {"reason": 0}):
			with self.subTest(kwargs=kwargs):
				t = Table(*released())
				self.assertEqual(withdraw(t, **kwargs), 5)
				self.assertEqual(rows(t), before)

	def test_nothing_is_refused_here_without_a_reason(self):
		t = Table(*released())
		withdraw(t)  # the certificates app enforces the reason; an older one passes none
		self.assertEqual(t.state("L")[0], "Pending")

	def test_the_link_only_row_and_the_rows_elsewhere_without_a_reason(self):
		t = Table(dict(own("L", "Failed", "CERT-F"), coa_amb2="CERT-L"), rec("M"), follows("S1", "2", "M"))
		withdraw(t)
		self.assertEqual([(h.lot, h.note) for h in t.history], [("L", None), ("S1", None)])

	def test_the_summary_is_the_same_with_and_without_a_reason(self):
		mails = []
		for kwargs in ({}, {"reason": WHY}):
			f = summary_frappe()
			with site(Table(*released()), frappe=f):
				lq.certificate_withdrawn(INTERNAL, "CERT-L", "L", **kwargs)
			(call,) = f.sendmail.call_args_list
			mails.append(call.kwargs)
		self.assertEqual(mails[0], mails[1])
		self.assertNotIn(WHY, mails[1]["message"])


class TestTheSignature(unittest.TestCase):
	def test_reason_is_the_last_argument_and_optional(self):
		parameters = inspect.signature(lq.certificate_withdrawn).parameters
		self.assertEqual(
			list(parameters), ["certificate_doctype", "certificate", "lot", "standing", "reason"]
		)
		self.assertIsNone(parameters["reason"].default)
		self.assertIsNone(parameters["standing"].default)

	def test_an_approval_takes_no_reason(self):
		self.assertNotIn("reason", inspect.signature(lq.certificate_approved).parameters)
		self.assertNotIn("reason", inspect.signature(lq.preview_withdrawal).parameters)

	def test_the_part(self):
		self.assertEqual(lq._withdrawal_reason(WHY), PART)
		for nothing in (None, "", "   ", "\n"):
			self.assertIsNone(lq._withdrawal_reason(nothing))


class TestTheStoredRow(unittest.TestCase):
	"""The real seam (`LotTable`) against a fake frappe: the text that is stored in the row's `comments`."""

	def test_the_reason_sits_between_the_rows_reason_and_its_containers(self):
		db = Db(*released())
		with site(frappe=db.frappe()):
			lq.certificate_withdrawn(INTERNAL, "CERT-L", "L", reason=WHY)
		self.assertEqual(sorted(db.history), ["L", "S1", "S2"])
		at = f" | by {USER} at 2026-11-26 10:00:00.000000"
		self.assertEqual(
			db.history["L"][0]["comments"],
			"Quality status: from Passed to Pending | source: from Own certificate to none | "
			"certificate: from COA AMB2 CERT-L (says Passed) to none | "
			"reason: certificate COA AMB2 CERT-L withdrawn | " + PART + at,
		)
		self.assertEqual(
			db.history["S1"][0]["comments"],
			"Quality status: from Passed to Pending | source: from Inherited to none | "
			"certificate: from COA AMB2 CERT-L (says Passed) to none | "
			"reason: follows L: certificate COA AMB2 CERT-L withdrawn | "
			+ PART
			+ " | "
			+ CONTAINERS
			+ "2 from Passed to Pending: C11, C12"
			+ at,
		)
		for name in ("L", "S1", "S2"):
			(row,) = db.history[name]
			self.assertEqual(row["comments"].count(PART), 1, name)
		# the containers were column-written: no row of their own
		self.assertNotIn("C11", db.history)

	def test_without_a_reason_the_stored_row_has_no_such_part(self):
		db = Db(*released())
		with site(frappe=db.frappe()):
			lq.certificate_withdrawn(INTERNAL, "CERT-L", "L")
		at = f" | by {USER} at 2026-11-26 10:00:00.000000"
		self.assertEqual(
			db.history["L"][0]["comments"],
			"Quality status: from Passed to Pending | source: from Own certificate to none | "
			"certificate: from COA AMB2 CERT-L (says Passed) to none | "
			"reason: certificate COA AMB2 CERT-L withdrawn" + at,
		)
		for name in ("L", "S1", "S2"):
			self.assertNotIn("withdrawal reason", db.history[name][0]["comments"], name)


if __name__ == "__main__":
	unittest.main()


class TestAReasonWithMarkupCannotCutTheRow(unittest.TestCase):
	"""Review of TASKS-425, item D. The history row's `comments` is a Text Editor field: Frappe cleans it as HTML
	when the lot record is saved (`BaseDocument._sanitize_content` -> `sanitize_html`). The row text the module
	builds (`_history_text`, with the note of a real withdrawal) is put through the REAL `sanitize_html` here: it
	must come out as it went in, so that nothing after the reason is lost."""

	TAIL = f"by {USER} at 2026-11-26 10:00:00.000000"

	def row_text(self, reason):
		"""The `comments` of the row of sub-lot S1 (the one that also lists its containers), as built."""
		t = Table(*released())
		with site(t):
			lq.certificate_withdrawn(INTERNAL, "CERT-L", "L", reason=reason)
			(h,) = t.rows_of("S1")
			return lq._history_text(h.before, h.after, h.reason, h.note)

	def test_the_field_is_one_that_frappe_cleans_as_html(self):
		import json
		import pathlib

		path = pathlib.Path(lq.__file__).resolve().parent / "doctype" / "batch_processing_history"
		fields = json.loads((path / "batch_processing_history.json").read_text(encoding="utf-8"))["fields"]
		(comments,) = [f for f in fields if f["fieldname"] == "comments"]
		self.assertEqual(comments["fieldtype"], "Text Editor")

	def test_the_whole_row_survives_the_real_sanitizer(self):
		from frappe.utils.html_utils import sanitize_html

		for reason, written in (
			("a<b and c>d", "a&lt;b and c&gt;d"),
			("value<limit and other>ok", "value&lt;limit and other&gt;ok"),
			("<img src=x onerror=alert(1)>", "&lt;img src=x onerror=alert(1)&gt;"),
			("<script>alert(1)</script>", "&lt;script&gt;alert(1)&lt;/script&gt;"),
			("fat & protein < 3", "fat &amp; protein &lt; 3"),
		):
			with self.subTest(reason=reason):
				text = self.row_text(reason)
				self.assertIn(f" | withdrawal reason: {written} | {CONTAINERS}", text)
				cleaned = sanitize_html(text)
				self.assertEqual(cleaned, text)
				self.assertIn("2 from Passed to Pending: C11, C12", cleaned)
				self.assertTrue(cleaned.endswith(self.TAIL), cleaned)
				self.assertNotIn("<", cleaned)

	def test_a_plain_reason_is_written_as_typed(self):
		from frappe.utils.html_utils import sanitize_html

		for reason in (WHY, 'the "second" sheet, not the first', "it's the other lot"):
			with self.subTest(reason=reason):
				self.assertEqual(lq._withdrawal_reason(reason), "withdrawal reason: " + reason)
				text = self.row_text(reason)
				self.assertEqual(sanitize_html(text), text)
