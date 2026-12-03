# TASKS-446 item B.3 (decision 573 b), lot app, DB-free: no raw 1020/1213 at the insert of a Lot.
#
# Measured on the scratch site (TASKS-444 site run, fact 2): with `innodb_snapshot_isolation` on, two plain inserts
# for DIFFERENT Work Orders at the same moment: the second waited at the naming series' row, which the first had
# just written, and the database then refused that locking read with 1020; the plain look saw no Lot of its Work
# Order, the hook handed the error on, and the REST user got a raw HTTP 500 with no message. The lock order of B.2
# does not remove that cause (the series row is still the first lock, and it is written by every Lot insert), so:
#
#   * a refusal of the database (1213, or 1020) at the insert check's locking reads, with no Lot seen by the plain
#     look, is ONE sentence: "Another lot record was being created at the same moment; press again." A validation
#     refusal (HTTP 417), with nothing beside it in the message log; no retry inside the hook
#   * TASKS-448 item C.1 (decision 578): NO plain look follows any more, so no Lot is named after such a refusal
#     (until then a Lot the plain look saw was named; measured on the scratch site, it could be a Lot that a save
#     was re-pointing away at that moment)
#   * a lock wait that ran out, and every other error, is handed on as it is
#   * with Frappe's real `throw`: the class, the HTTP status and the one message
#
# Run: python -m unittest amb_w_spc.tests.test_no_raw_conflict_at_the_insert_446   (no site needed)

import csv
import inspect
import unittest
from unittest import mock

import frappe as real_frappe

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_fence_and_index_427 import CONFLICT, DEADLOCK, TIMEOUT, as_frappe_raises
from amb_w_spc.tests.test_hierarchy_button_425 import ES_CSV, Site, work_order
from amb_w_spc.tests.test_lot_quality import Refused
from amb_w_spc.tests.test_one_lot_at_every_insert_444 import (
	ALREADY,
	HELD,
	PATHS,
	WO,
	a_lot,
	by_rest,
	inserted,
	projection_switch,
)

SENTENCE = "Another lot record was being created at the same moment; press again."
TITLE = "No record was created"
#: the site's measured error: 1020 on the naming series' row
SERIES_CHANGED = (1020, "Record has changed since last read in table 'tabSeries'")
LOCK_WAIT = (1205, "Lock wait timeout exceeded; try restarting transaction")
EARLIER = {"message": "said before the insert"}
SAID_BY_THE_FAILED_STATEMENT = {"message": "said by the statement the database refused"}


class ConflictSite(Site):
	"""The site of the insert check, with a database that refuses the first statement of `where` ("series": the
	naming series' row, inserted if missing then locked; "row": a Work Order's row; "look": the look under lock);
	`plain`: the Lot the plain look after it sees. The refused statement leaves a message in the log first."""

	def __init__(self, where, error, plain=None, **kw):
		super().__init__(work_orders=work_order(), **kw)
		self.where, self.error, self.plain = where, error, plain
		self.f.QueryDeadlockError, self.f.QueryTimeoutError = CONFLICT, TIMEOUT
		self.f.local.message_log = [EARLIER]
		as_it_is_value, as_it_is_sql = self.f.db.get_value.side_effect, self.f.db.sql.side_effect

		def get_value(doctype, name, fields, as_dict=False, for_update=False):
			if where == "row" and doctype == "Work Order" and for_update:
				self.refuse()
			return as_it_is_value(doctype, name, fields, as_dict=as_dict, for_update=for_update)

		def sql(query, values=None, **kw):
			if where == "series" and "`tabSeries`" in query:
				self.refuse()
			if where == "look" and "FOR UPDATE" in query and "`tabBatch AMB`" in query:
				self.refuse()
			if "FOR UPDATE" not in query and "`tabBatch AMB`" in query:
				self.events.append(("plain look", values[0]))
				return [[plain]] if plain else []
			return as_it_is_sql(query, values, **kw)

		self.f.db.get_value.side_effect = get_value
		self.f.db.sql.side_effect = sql

	def refuse(self):
		self.f.local.message_log.append(SAID_BY_THE_FAILED_STATEMENT)
		raise self.error


def outcome(where, error, path=by_rest, **kw):
	with ConflictSite(where, error, **kw) as s:
		try:
			inserted(a_lot(path))
		except Exception as raised:
			return s, raised
	return s, None


class TestNoRawErrorAtTheInsert(unittest.TestCase):
	def test_the_sites_case_1020_at_the_series_row_one_sentence(self):
		s, raised = outcome("series", as_frappe_raises(SERIES_CHANGED))
		self.assertIsInstance(raised, Refused)
		self.assertNotIsInstance(raised, CONFLICT)
		self.assertEqual(s.f.throw.call_args.args, (SENTENCE,))
		self.assertEqual(s.f.throw.call_args.kwargs, {"title": TITLE})
		self.assertNotIn(("plain look", WO), s.events)  # TASKS-448 item C.1

	def test_at_every_locking_read_by_every_path_both_errors_projection_on_and_off(self):
		for on in (False, True):
			for path in PATHS:
				for where in ("series", "row", "look"):
					for error in (SERIES_CHANGED, DEADLOCK):
						with (
							self.subTest(path=path.__name__, where=where, error=error[0], projection=on),
							projection_switch(on),
						):
							s, raised = outcome(where, as_frappe_raises(error), path=path)
							self.assertIsInstance(raised, Refused)
							s.f.throw.assert_called_once_with(SENTENCE, title=TITLE)

	def test_nothing_beside_it_and_what_was_said_before_stays(self):
		s, _raised = outcome("series", as_frappe_raises(SERIES_CHANGED))
		self.assertEqual(s.f.local.message_log, [EARLIER])

	def test_no_retry_and_no_rollback_in_the_hook(self):
		s, _raised = outcome("look", as_frappe_raises(DEADLOCK))
		s.f.db.rollback.assert_not_called()
		s.f.db.commit.assert_not_called()
		self.assertEqual(sum(1 for e in s.events if e[0] == "plain look"), 0)  # TASKS-448 item C.1

	def test_a_lot_a_plain_look_would_see_is_not_named(self):
		# TASKS-448 item C.1 (decision 578): until then it was named here
		for where in ("series", "row", "look"):
			with self.subTest(where=where):
				s, raised = outcome(where, as_frappe_raises(SERIES_CHANGED), plain=HELD)
				self.assertIsInstance(raised, Refused)
				self.assertEqual(s.f.throw.call_args.args, (SENTENCE,))
				self.assertNotIn(HELD, repr(s.f.throw.call_args_list))
				self.assertNotIn(ALREADY.format(WO, HELD), repr(s.f.local.message_log))

	def test_a_lock_wait_that_ran_out_is_handed_on(self):
		error = as_frappe_raises(LOCK_WAIT, kind=TIMEOUT)
		s, raised = outcome("series", error)
		self.assertIs(raised, error)
		s.f.throw.assert_not_called()

	def test_another_error_is_handed_on(self):
		error = RuntimeError("other")
		s, raised = outcome("row", error)
		self.assertIs(raised, error)
		s.f.throw.assert_not_called()


class TestWithFrappesRealThrow(unittest.TestCase):
	def test_a_validation_refusal_http_417_with_one_message(self):
		saved = {key: getattr(real_frappe.local, key, None) for key in ("message_log", "flags", "lang")}
		real_frappe.local.message_log, real_frappe.local.flags, real_frappe.local.lang = (
			[],
			real_frappe._dict(),
			"en",
		)
		try:
			with ConflictSite("series", as_frappe_raises(SERIES_CHANGED)) as s:
				s.f.local = real_frappe.local
				real_frappe.local.message_log = [real_frappe._dict(EARLIER)]
				s.f.throw.side_effect = real_frappe.throw
				with (
					mock.patch("frappe.utils.messages._", side_effect=lambda text, *a, **k: text),
					mock.patch("frappe.utils.html_utils.clean_html", side_effect=lambda text: text),
					self.assertRaises(real_frappe.ValidationError) as caught,
				):
					inserted(a_lot(by_rest))
			self.assertEqual(caught.exception.http_status_code, 417)
			self.assertEqual(str(caught.exception), SENTENCE)
			log = real_frappe.local.message_log
			self.assertEqual([entry.get("message") for entry in log], [EARLIER["message"], SENTENCE])
		finally:
			for key, value in saved.items():
				setattr(real_frappe.local, key, value)


class TestTheWords(unittest.TestCase):
	def test_the_sentence_and_its_title_in_spanish(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		for text in (SENTENCE, TITLE):
			self.assertIn(text, shipped)
			self.assertNotEqual(shipped[text], text)

	def test_only_the_insert_check_says_it(self):
		# second read of TASKS-446, finding 5: the save check (B.5) has its own sentence
		# (`_refuse_save_refused_by_the_database`; test_work_order_at_a_save_446)
		def users(of):
			return [
				name
				for name, fn in inspect.getmembers(bam, inspect.isfunction)
				if fn.__module__ == bam.__name__
				and f"{of}(" in "".join(inspect.getsource(fn).split('"""')[2:])
			]

		# TASKS-448 item C.1: also the fence (at an insert, and at a save of a stored record or the copier) and the
		# creator, whose own sentence is gone
		self.assertEqual(
			users("_refuse_insert_refused_by_the_database"),
			[
				"_enforce_l1_golden_fence",
				# TASKS-448 item C.3 (decision 584): the conversion at every insert
				"_lock_the_series_row_at_the_insert",
				"_refuse_second_lot_at_insert",
				"_sibling_titles_or_refused",
				"batch_amb_after_insert",
				"carry_lots_work_order",  # TASKS-448 item C.4: the Lot's row under lock at a child's insert
				"create_lot_from_work_order",
			],
		)
		self.assertEqual(
			users("_refuse_save_refused_by_the_database"),
			[
				"_enforce_l1_golden_fence",
				"_refuse_second_lot_at_save",
				"_sibling_titles_or_refused",
				"batch_amb_carry_work_order_down",  # TASKS-448 item C.4
			],
		)


if __name__ == "__main__":
	unittest.main()
