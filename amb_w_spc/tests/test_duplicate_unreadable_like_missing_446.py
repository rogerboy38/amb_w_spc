# TASKS-446 item B.4 (decision 570), lot part, DB-free but with Frappe's REAL permission code: "Duplicate Batch"
# (`duplicate_batch`) of a source the user may not read and of a source that does not exist gives the SAME answer:
# the same sentence, the same `frappe.PermissionError` (HTTP 403) and the same message log. `frappe.has_permission`,
# `frappe.permissions.has_permission` (with its `print_logs` decorator), `frappe.throw` and `frappe.msgprint` run as
# they are; only what they would read from a database is stubbed (as in test_unreadable_like_missing_real_frappe_444).
#
# Until this task a missing name got Frappe's "not found" (`frappe.get_doc`, HTTP 404) and an unreadable one
# Frappe's own permission refusal, with "User ... does not have doctype access ..." in the log for a record that
# exists and a user with no role read on Batch AMB.
#
# Run: python -m unittest amb_w_spc.tests.test_duplicate_unreadable_like_missing_446   (no site needed)

from unittest import mock

import frappe
import frappe.permissions as perms

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests import test_unreadable_like_missing_real_frappe_444 as real

SENTENCE = "You may not read lot record {0}, or it does not exist."
#: what a message of the log carries to the user (Frappe adds a random `id` to each)
KEPT = ("message", "title", "indicator", "raise_exception", "exc")


class DuplicateWithRealFrappe(real.RealFrappe):
	def setUp(self):
		super().setUp()
		for patcher in (
			mock.patch.object(frappe, "log_error"),
			mock.patch.object(frappe, "copy_doc"),
		):
			self.addCleanup(patcher.stop)
			patcher.start()

	def answer(self, name, log=()):
		"""-> (the exception's class, its text with the name masked, the message log left, masked)."""
		frappe.local.message_log = list(log)
		with self.assertRaises(Exception) as caught:
			bam.duplicate_batch(name)
		masked = [
			{key: str(entry.get(key)).replace(name, "<name>") for key in KEPT if key in entry}
			for entry in frappe.local.message_log
		]
		return type(caught.exception), str(caught.exception).replace(name, "<name>"), masked


class TestNoRoleReadOnTheType(DuplicateWithRealFrappe):
	def test_frappe_itself_would_tell_them_apart(self):
		# the instrument: Frappe's record check, asked as is, leaves its type message for a record that exists
		frappe.local.message_log = []
		self.assertFalse(frappe.has_permission("Batch AMB", "read", real.EXISTS))
		self.assertEqual(len(frappe.local.message_log), 1)

	def test_unreadable_and_missing_the_same_answer(self):
		unreadable = self.answer(real.EXISTS)
		missing = self.answer(real.MISSING)
		self.assertEqual(unreadable, missing)
		kind, text, log = unreadable
		self.assertIs(kind, frappe.PermissionError)
		self.assertEqual(kind.http_status_code, 403)
		self.assertEqual(text, SENTENCE.format("<name>"))
		self.assertEqual([entry["message"] for entry in log], [SENTENCE.format("<name>")])

	def test_an_earlier_message_stays_in_both(self):
		unreadable = self.answer(real.EXISTS, log=[real.EARLIER])
		missing = self.answer(real.MISSING, log=[real.EARLIER])
		self.assertEqual(unreadable, missing)
		self.assertEqual(unreadable[2][0]["message"], real.EARLIER.message)

	def test_a_row_its_snapshot_cannot_load_the_same_answer(self):
		# the row is read, but Frappe's record check cannot load it (gone meanwhile, or not in this request's
		# snapshot): counted as not readable, the same refusal, no "not found"
		ghost = "LOT-TEST-0002"
		row = frappe._dict(name=ghost, custom_batch_level="1", parent_batch_amb=None, title=ghost)
		with mock.patch.object(bam, "_lot_row", side_effect=lambda name: row if name == ghost else None):
			self.assertEqual(self.answer(ghost), self.answer(real.MISSING))

	def test_nothing_copied_and_no_error_log(self):
		for name in (real.EXISTS, real.MISSING):
			with self.subTest(name=name):
				self.answer(name)
		frappe.copy_doc.assert_not_called()
		frappe.log_error.assert_not_called()


class TestRoleReadButNotThisRecord(DuplicateWithRealFrappe):
	"""A user who reads the type but not this record (a User Permission, for one)."""

	def setUp(self):
		super().setUp()
		patcher = mock.patch.object(perms, "get_role_permissions", return_value={"read": 1})
		self.addCleanup(patcher.stop)
		patcher.start()

	def test_unreadable_and_missing_the_same_answer(self):
		unreadable = self.answer(real.EXISTS)
		missing = self.answer(real.MISSING)
		self.assertEqual(unreadable, missing)
		self.assertIs(unreadable[0], frappe.PermissionError)
		self.assertEqual([entry["message"] for entry in unreadable[2]], [SENTENCE.format("<name>")])


class TestTheCallersNameIsEscaped(DuplicateWithRealFrappe):
	"""Second read of TASKS-446, finding 8: the desk shows a thrown message as markup, and the name is the caller's
	(`_refuse_unreadable_or_missing_lot`, reached by "Duplicate Batch" and by `hierarchy_parents`)."""

	MARKUP = '<img src="x" onerror="go()">LOT-TEST-&'
	ESCAPED = "&lt;img src=&quot;x&quot; onerror=&quot;go()&quot;&gt;LOT-TEST-&amp;"

	def test_duplicate_batch(self):
		kind, text, log = self.answer(self.MARKUP)
		self.assertIs(kind, frappe.PermissionError)
		self.assertEqual(text, SENTENCE.format(self.ESCAPED))
		self.assertEqual([entry["message"] for entry in log], [SENTENCE.format(self.ESCAPED)])

	def test_hierarchy_parents(self):
		frappe.local.message_log = []
		with self.assertRaises(frappe.PermissionError) as caught:
			bam.hierarchy_parents(self.MARKUP, "2")
		self.assertEqual(str(caught.exception), SENTENCE.format(self.ESCAPED))
		self.assertNotIn("<", str(caught.exception))

	def test_a_plain_name_is_unchanged(self):
		self.assertEqual(self.answer(real.MISSING)[1], SENTENCE.format("<name>"))


class TestAReaderIsNotRefused(DuplicateWithRealFrappe):
	readable = frozenset({real.EXISTS})

	def test_the_check_passes_and_the_copy_is_attempted(self):
		frappe.local.message_log = []
		with (
			mock.patch.object(bam, "_may_make_it_once_more", return_value=False),
			mock.patch.object(bam, "_once_more_after_a_conflict", return_value="LOT-COPY") as copied,
		):
			self.assertEqual(bam.duplicate_batch(real.EXISTS), "LOT-COPY")
		copied.assert_called_once()
		self.assertEqual(frappe.local.message_log, [])
