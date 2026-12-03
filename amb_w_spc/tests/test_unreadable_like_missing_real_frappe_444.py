# TASKS-444 item N5 (decision 560), second read, finding 1 (and 12), lot app, DB-free but with Frappe's REAL
# permission code: `frappe.has_permission`, `frappe.permissions.has_permission` (with its `print_logs` decorator),
# `frappe.throw` and `frappe.msgprint` run as they are; only what they would read from a database is stubbed (the
# record, the type's meta, the user's role and record permissions, the shares).
#
# A user with no role read on Batch AMB asks the hierarchy dialog's parents (`hierarchy_parents`) from a name that
# exists and from a name that does not. Frappe's record check, when it fails, asks the TYPE check with its default
# `print_logs=True`, which `msgprint`s "User ... does not have doctype access ... Batch AMB", but only for a record
# that exists. So the two answers differed in `frappe.local.message_log` (2 entries against 1) although their
# exception and sentence were the same. Now the message log is noted before the question and taken back after.
#
# Run: python -m unittest amb_w_spc.tests.test_unreadable_like_missing_real_frappe_444   (no site needed)

import unittest
from typing import ClassVar
from unittest import mock

import frappe
import frappe.permissions as perms

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam

SENTENCE = "You may not read lot record {0}, or it does not exist."
USER = "test-clerk"
EXISTS = "LOT-TEST-0001"
MISSING = "LOT-TEST-9999"
EARLIER = frappe._dict(message="an earlier message of this request")
_UNSET = object()


def ident(text, *args, **kwargs):
	return text


class RealFrappe(unittest.TestCase):
	"""Frappe's permission code for real; the database answers from `self.lots` and `self.readable`."""

	#: name -> the lot record's row (`_lot_row`)
	lots: ClassVar[dict] = {
		EXISTS: frappe._dict(name=EXISTS, custom_batch_level="1", parent_batch_amb=None, title=EXISTS),
	}
	#: the names the user holds record read on; the user holds NO role read on the type
	readable = frozenset()

	def setUp(self):
		for key, value in (
			("flags", frappe._dict()),
			("message_log", []),
			("session", frappe._dict(user=USER)),
			("lang", "en"),
		):
			before = getattr(frappe.local, key, _UNSET)
			self.addCleanup(self._restore, key, before)
			setattr(frappe.local, key, value)
		meta = frappe._dict(name="Batch AMB", issingle=0, istable=0)

		def get_doc(doctype, name, *args, **kwargs):
			if name in self.lots:
				return frappe._dict(doctype=doctype, name=name, owner="test-other", flags=frappe._dict())
			frappe.throw(f"{doctype} {name} not found", frappe.DoesNotExistError(doctype=doctype))

		def doc_permissions(doc, user=None, ptype=None, debug=False):
			return {"read": 1 if doc.name in self.readable else 0}

		for patcher in (
			mock.patch.object(frappe, "get_meta", return_value=meta),
			mock.patch.object(frappe, "is_table", return_value=False),
			mock.patch.object(frappe, "get_doc", side_effect=get_doc),
			mock.patch.object(frappe, "get_lazy_doc", side_effect=get_doc),
			mock.patch.object(frappe, "get_system_settings", return_value=0),
			mock.patch.object(perms, "get_doc_permissions", side_effect=doc_permissions),
			mock.patch.object(perms, "get_role_permissions", return_value={"read": 0}),
			mock.patch.object(perms, "get_doctype_ptype_map", return_value={}),
			mock.patch("frappe.share.get_shared", return_value=[]),
			mock.patch.object(perms, "_", side_effect=ident),
			mock.patch("frappe.utils.messages._", side_effect=ident),
			mock.patch("frappe.utils.html_utils.clean_html", side_effect=lambda text: text),
			mock.patch.object(bam, "_", side_effect=ident),
			mock.patch.object(bam, "_lot_row", side_effect=lambda name: self.lots.get(name)),
			mock.patch.object(frappe, "get_list", side_effect=self.children),
		):
			patcher.start()
			self.addCleanup(patcher.stop)

	@staticmethod
	def _restore(key, before):
		if before is _UNSET:
			delattr(frappe.local, key)
		else:
			setattr(frappe.local, key, before)

	def children(self, doctype, filters=None, **kwargs):
		return [
			row
			for row in self.lots.values()
			if row.get("parent_batch_amb") == filters.get("parent_batch_amb")
			and row.get("custom_batch_level") == filters.get("custom_batch_level")
		]

	def answer(self, name, level="2", log=()):
		"""-> (the exception's class, its text, the message log left), the log starting as `log`."""
		frappe.local.message_log = list(log)
		with self.assertRaises(Exception) as caught:
			bam.hierarchy_parents(name, level)
		return type(caught.exception), str(caught.exception), list(frappe.local.message_log)


class TestTheSameAnswerWithFrappesOwnPermissionCode(RealFrappe):
	def test_frappe_itself_says_more_of_a_record_that_exists(self):
		# the instrument: Frappe's real record check, asked without throw, does leave its type message
		frappe.local.message_log = []
		self.assertFalse(frappe.has_permission("Batch AMB", "read", EXISTS))
		self.assertEqual(len(frappe.local.message_log), 1)
		self.assertIn("does not have doctype access", frappe.local.message_log[0].message)
		frappe.local.message_log = []
		with self.assertRaises(frappe.DoesNotExistError):
			frappe.has_permission("Batch AMB", "read", MISSING)

	def test_unreadable_and_missing_leave_the_same_message_log(self):
		for level in ("2", "3"):
			with self.subTest(level=level):
				unreadable = self.answer(EXISTS, level)
				missing = self.answer(MISSING, level)
				self.assertEqual(unreadable[0], frappe.PermissionError)
				self.assertEqual(missing[0], frappe.PermissionError)
				self.assertEqual(unreadable[1], SENTENCE.format(EXISTS))
				self.assertEqual(missing[1], SENTENCE.format(MISSING))
				self.assertEqual([m.message for m in unreadable[2]], [SENTENCE.format(EXISTS)])
				self.assertEqual([m.message for m in missing[2]], [SENTENCE.format(MISSING)])

	def test_an_earlier_message_of_the_request_stays(self):
		for name in (EXISTS, MISSING):
			with self.subTest(name=name):
				_kind, _text, log = self.answer(name, log=[EARLIER])
				self.assertIs(log[0], EARLIER)
				self.assertEqual([m.message for m in log[1:]], [SENTENCE.format(name)])

	def test_with_messages_muted_nothing_is_said_and_no_earlier_message_is_lost(self):
		# finding 12: Frappe appends nothing when `mute_messages` is set; a "clear the last message" would then
		# take an earlier, unrelated one
		frappe.local.flags.mute_messages = 1
		for name in (EXISTS, MISSING):
			with self.subTest(name=name):
				kind, text, log = self.answer(name, log=[EARLIER])
				self.assertEqual((kind, text), (frappe.PermissionError, SENTENCE.format(name)))
				self.assertEqual(len(log), 1)
				self.assertIs(log[0], EARLIER)


class TestAParentTheUserMayNotReadIsNotNamedInTheLog(RealFrappe):
	lots: ClassVar[dict] = {
		"LOT-TEST-0001": frappe._dict(
			name="LOT-TEST-0001", custom_batch_level="1", parent_batch_amb=None, title="LOT-TEST-0001"
		),
		"LOT-TEST-0001-1": frappe._dict(
			name="LOT-TEST-0001-1", custom_batch_level="2", parent_batch_amb="LOT-TEST-0001", title="one"
		),
		"LOT-TEST-0001-2": frappe._dict(
			name="LOT-TEST-0001-2", custom_batch_level="2", parent_batch_amb="LOT-TEST-0001", title="two"
		),
	}
	readable = frozenset({"LOT-TEST-0001", "LOT-TEST-0001-1"})

	def test_the_readable_sub_lot_only_and_no_message(self):
		frappe.local.message_log = []
		out = bam.hierarchy_parents("LOT-TEST-0001", "3")
		self.assertEqual([entry["name"] for entry in out], ["LOT-TEST-0001-1"])
		self.assertEqual(frappe.local.message_log, [])


class TestTheSecondLotRefusalNamesOnlyAReadableLot(RealFrappe):
	"""Second read, finding 5, with Frappe's real read check: the Lot a Work Order already has is named only to a
	user who may read it, and the check leaves no framework message that would name or betray it."""

	def refusal(self):
		frappe.local.message_log = [EARLIER]
		with self.assertRaises(frappe.ValidationError) as caught:
			bam._refuse_second_lot("WO-TEST-001", EXISTS)
		return str(caught.exception), list(frappe.local.message_log)

	def test_unreadable_lot_not_named_and_no_framework_message(self):
		text, log = self.refusal()
		self.assertEqual(
			text, "Work Order WO-TEST-001 already has a Lot, so no second Lot is created for it."
		)
		self.assertIs(log[0], EARLIER)
		self.assertEqual([m.message for m in log[1:]], [text])
		self.assertEqual(log[1].title, "This Work Order already has a Lot")
		self.assertNotIn(EXISTS, repr(log))

	def test_a_lot_only_the_locking_look_sees_is_refused_unnamed(self):
		"""Delta site run, D1: two inserts at once for one Work Order. The second request's locking look finds the
		Lot the first has just committed, but its plain reads (older snapshot) do not: Frappe's read check raises
		"not found". The refusal still comes, without the name, and no "not found" message is left."""
		locked_only = "LOT-TEST-0002"
		self.assertNotIn(locked_only, self.lots)
		frappe.local.message_log = [EARLIER]
		with self.assertRaises(frappe.ValidationError) as caught:
			bam._refuse_second_lot("WO-TEST-001", locked_only)
		self.assertNotIsInstance(caught.exception, frappe.DoesNotExistError)
		text = str(caught.exception)
		log = list(frappe.local.message_log)
		self.assertEqual(
			text, "Work Order WO-TEST-001 already has a Lot, so no second Lot is created for it."
		)
		self.assertIs(log[0], EARLIER)
		self.assertEqual([m.message for m in log[1:]], [text])
		self.assertNotIn(locked_only, repr(log))

	def test_readable_lot_named(self):
		self.readable = frozenset({EXISTS})
		text, log = self.refusal()
		self.assertEqual(
			text,
			f"Work Order WO-TEST-001 already has a Lot: {EXISTS}. Open that Lot, or add a Sub-lot under it.",
		)
		self.assertEqual([m.message for m in log[1:]], [text])


if __name__ == "__main__":
	unittest.main()
