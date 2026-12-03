# TASKS-437 item D.1, after the review's finding 1 (option 4), lot app, DB-free: the creator of a Lot locks the
# row of the naming series its new Lot will take BEFORE its look, so that every creator takes its locks in the
# order every other lot insert takes them. Since TASKS-446 item B.2 (decision 569) that order is: the naming
# series' row, the Work Order's row, statement 1, statement 2, the insert.
#
#   * the key is the one Frappe's own naming takes for that document at its insert: pinned against Frappe's
#     functions run for real (`set_name_by_naming_series` with its `getseries` replaced by a recorder), with the
#     app's series, the DocType's own option, a series with a field part and one with an app's parser
#   * the statement: Frappe's `getseries` read of that row, `FOR UPDATE`, with that key
#   * the order: first (TASKS-446 item B.2: before the Work Order's row), before statement 1, in the first attempt
#     and in the second
#   * a refusal of the database there (1213, or 1020 with snapshot isolation on) is the attempt's: the plain
#     look, then the second attempt, or the named refusal, or "press again"; a lock wait that ran out or any
#     other error is handed on
#   * a key with no row yet (the first lot record of a new week): inserted with 0, then locked (TASKS-438 item
#     E.4; its own tests: test_first_lot_of_a_new_week_438)
#
# What two sessions do on a database (who waits, whether a 1213 still happens) is not played here: that is the
# two-session rerun on the scratch site.
#
# Run: python -m unittest amb_w_spc.tests.test_lot_creator_series_lock_437   (no site needed)

import contextlib
import inspect
import unittest
from unittest import mock

import frappe as real_frappe
from frappe.model import naming as real_naming

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_fence_and_index_427 import (
	ALREADY,
	DEADLOCK,
	NO_LOT,
	RECORD_CHANGED,
	TIMEOUT,
	WO,
	TryAgainSite,
	as_frappe_raises,
)
from amb_w_spc.tests.test_hierarchy_button_425 import (
	LOT_AUTONAME,
	LOT_SERIES,
	Site,
	frappe_naming_without_a_site,
	frappes_key,
	work_order,
)
from amb_w_spc.tests.test_lot_quality import Refused
from amb_w_spc.tests.test_lot_quality_hierarchy import Fields

LOCK_WAIT = (1205, "Lock wait timeout exceeded; try restarting transaction")
SERIES_EVENT = ("lock", "Series", "LOTE-26-49-")
WO_EVENT = ("lock", "Work Order", WO)
NEW_EVENT = ("new", "Batch AMB")
LOOK_EVENT = ("lot of", WO)
#: an app's parser of a series part (`naming_series_variables`), as ERPNext's: it is handed the document
PARSER = "test.parser.of.a.part"


def parsed_from_the_document(doc, part):
	return f"{part}{doc.get('company') or 'none'}"


@contextlib.contextmanager
def frappe_naming(parser=False):
	"""Frappe's naming module with no site: a fixed now, and either no app parser or `PARSER` for "WW"."""
	with contextlib.ExitStack() as stack:
		for patch in frappe_naming_without_a_site():
			stack.enter_context(patch)
		if parser:
			stack.enter_context(
				mock.patch(
					"frappe.model.naming.has_custom_parser", lambda part: [PARSER] if part == "WW" else None
				)
			)
			stack.enter_context(
				mock.patch("frappe.get_attr", lambda path: {PARSER: parsed_from_the_document}[path])
			)
		yield


def what_frappe_takes(doc):
	"""The key Frappe 16.17.5 hands `getseries` when it names `doc` by its naming series: Frappe's own
	`set_name_by_naming_series` (frappe/model/naming.py:260), run for real, with `getseries` recording."""
	asked = []

	def getseries(key, digits):
		asked.append(key)
		return "1".zfill(digits)

	with mock.patch("frappe.model.naming.getseries", getseries):
		real_naming.set_name_by_naming_series(doc)
	(key,) = asked
	return key


def computed_here(doc, autoname=LOT_AUTONAME):
	with mock.patch.object(bam, "frappe") as f:
		f.get_meta.return_value = real_frappe._dict(autoname=autoname)
		return bam.naming_series_key(doc)


class TestTheKeyIsFrappesOwn(unittest.TestCase):
	def test_the_apps_series_the_same_key_as_frappes_naming(self):
		with frappe_naming():
			doc = Fields(naming_series=LOT_SERIES)
			self.assertEqual(computed_here(doc), what_frappe_takes(Fields(naming_series=LOT_SERIES)))
		self.assertEqual(computed_here_now(), "LOTE-26-49-")  # NOW is in week 49 of 2026

	def test_other_series_the_same_key_as_frappes_naming(self):
		for series in (
			"LOTE-.#####",  # the DocType's own option, as shipped
			"LOTE-.YY.-.MM.-.DD.-.###",
			"LOTE-.company.-.YY.-.####",  # a part read from the document
			"LOT/.YYYY./",  # no "#" part: Frappe adds one
		):
			with self.subTest(series=series), frappe_naming():
				doc = Fields(naming_series=series, company="CO-TEST")
				self.assertEqual(
					computed_here(doc),
					what_frappe_takes(Fields(naming_series=series, company="CO-TEST")),
				)

	def test_an_apps_parser_is_handed_the_document_as_at_the_insert(self):
		# ERPNext parses YY, WW and others (`naming_series_variables`), from the document where a setting says so
		for company in ("CO-TEST", None):
			with self.subTest(company=company), frappe_naming(parser=True):
				doc = Fields(naming_series=LOT_SERIES, company=company)
				key = computed_here(doc)
				self.assertEqual(key, what_frappe_takes(Fields(naming_series=LOT_SERIES, company=company)))
				self.assertEqual(key, f"LOTE-26-WW{company or 'none'}-")

	def test_no_series_on_the_document_the_doctypes_default_as_frappe_takes_it(self):
		with (
			frappe_naming(),
			mock.patch("frappe.model.naming.get_default_naming_series", lambda doctype: LOT_SERIES),
		):
			self.assertEqual(computed_here(Fields()), what_frappe_takes(Fields()))
			self.assertEqual(computed_here(Fields()), "LOTE-26-49-")

	def test_no_series_at_all_or_another_autoname_nothing_is_locked(self):
		with (
			frappe_naming(),
			mock.patch("frappe.model.naming.get_default_naming_series", lambda doctype: None),
		):
			self.assertIsNone(computed_here(Fields()))
		with frappe_naming():
			for autoname in ("hash", "autoincrement", "format:LOTE-{#####}", "", None):
				with self.subTest(autoname=autoname):
					self.assertIsNone(computed_here(Fields(naming_series=LOT_SERIES), autoname=autoname))
			self.assertEqual(
				computed_here(Fields(naming_series=LOT_SERIES), autoname="Naming_Series:"), "LOTE-26-49-"
			)

	def test_frappes_get_prefix_agrees_and_reads_nothing(self):
		self.assertEqual(frappes_key(), "LOTE-26-49-")
		with frappe_naming(), mock.patch("frappe.model.naming.getseries") as getseries:
			computed_here(Fields(naming_series=LOT_SERIES))
		getseries.assert_not_called()  # the key is computed, no counter is read or moved

	def test_the_statement_is_getseries_read_of_that_row(self):
		source = inspect.getsource(real_naming.getseries)
		self.assertIn('series = DocType("Series")', source)
		self.assertIn('.where(series.name == key).for_update().select("current")', source)
		self.assertEqual(
			bam.SERIES_ROW_LOCK, "SELECT `current` FROM `tabSeries` WHERE `name` = %s FOR UPDATE"
		)


def computed_here_now():
	with frappe_naming():
		return computed_here(Fields(naming_series=LOT_SERIES))


class TestTheLockOrder(unittest.TestCase):
	def test_before_the_work_orders_row_and_before_statement_one(self):
		# TASKS-446 item B.2 (decision 569): the series row first, then the Work Order's row, then the look
		with Site(work_orders=work_order()) as s:
			out = bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(out, {"name": "LOTE-NEW", "level": "1"})
		self.assertEqual(s.events, [NEW_EVENT, SERIES_EVENT, WO_EVENT, LOOK_EVENT])
		# TASKS-438 item E.4: the row is inserted if missing just before it is locked
		(insert, key1), (series, key), (one, _v1), (two, _v2) = (c.args for c in s.f.db.sql.call_args_list)
		self.assertEqual((insert, key1), (bam.SERIES_ROW_INSERT_IF_MISSING, ("LOTE-26-49-",)))
		self.assertEqual((series, key), (bam.SERIES_ROW_LOCK, ("LOTE-26-49-",)))
		self.assertIn("WHERE work_order_ref = %s", one)
		self.assertIn("WHERE work_order = %s", two)

	def test_the_key_is_the_one_of_the_document_that_is_inserted(self):
		with Site(work_orders=work_order()) as s:
			bam.create_hierarchy_record("1", work_order=WO)
			with frappe_naming():
				expected = what_frappe_takes(
					Fields(**{k: v for k, v in vars(s.child).items() if k != "name"})
				)
		self.assertEqual(s.events[1], ("lock", "Series", expected))
		self.assertIsNotNone(s.child.inserted)

	def test_the_same_order_in_the_second_attempt(self):
		for at, first in (
			("series", [NEW_EVENT, SERIES_EVENT]),
			("look", [NEW_EVENT, SERIES_EVENT, WO_EVENT]),
		):
			with self.subTest(at=at), TryAgainSite(refused=(at,), error=as_frappe_raises(DEADLOCK)) as s:
				out = bam.create_hierarchy_record("1", work_order=WO)
			self.assertEqual(out, {"name": "LOTE-NEW", "level": "1"})
			self.assertEqual(s.events, [*first, ("rollback",), NEW_EVENT, SERIES_EVENT, WO_EVENT])
			second = s.statements[s.statements.index("rollback") + 1 :]
			self.assertEqual(second, ["series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE"])

	def test_a_lot_found_the_series_row_was_locked_all_the_same_and_nothing_is_inserted(self):
		with Site(work_orders=work_order(), existing_lot="LOTE-FIRST") as s, self.assertRaises(Refused):
			bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(s.f.throw.call_args.args[0], ALREADY.format(WO, "LOTE-FIRST"))
		self.assertEqual(s.events, [NEW_EVENT, SERIES_EVENT, WO_EVENT, LOOK_EVENT])
		self.assertIsNone(s.child.inserted)

	def test_a_work_order_refused_for_itself_locks_no_series_row(self):
		with Site(work_orders=work_order(docstatus=0, status="Draft")) as s, self.assertRaises(Refused):
			bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(s.events, [])
		s.f.db.sql.assert_not_called()

	def test_the_second_attempt_judges_the_work_order_under_its_lock_after_the_series_row(self):
		# TASKS-446 item B.2: the series row is the first lock of every attempt; the Work Order's row, read under
		# its lock after it, is judged before the look
		with (
			TryAgainSite(second_row={"docstatus": 2, "status": "Cancelled"}) as s,
			self.assertRaises(Refused),
		):
			bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(s.statements[-2:], ["series FOR UPDATE", "row FOR UPDATE"])
		self.assertEqual(s.events.count(SERIES_EVENT), 2)

	def test_the_series_row_is_locked_in_a_function_of_its_own(self):
		attempt = inspect.getsource(bam._attempt_lot_from_work_order).split('"""')[2]
		self.assertEqual(attempt.count("_lock_the_naming_series_row(lot)"), 1)
		self.assertNotIn("tabSeries", attempt)
		# TASKS-446 item B.2: the series row, then the Work Order's row (the first `for_update=True`), then the look
		self.assertLess(attempt.index("_lock_the_naming_series_row(lot)"), attempt.index("for_update=True"))
		self.assertLess(
			attempt.index("for_update=True"),
			attempt.index('lot_of_work_order(wo.get("name"), for_update=True)'),
		)
		# inside the attempt's `try`, so that its refusal is the attempt's
		body = attempt.split("    except _conflict_errors() as refused:")[0]
		self.assertIn("_lock_the_naming_series_row(lot)", body.split("    try:", 1)[1])


class TestARefusalAtTheSeriesRow(unittest.TestCase):
	def outcome(self, **kw):
		with TryAgainSite(**kw) as s:
			try:
				out = bam.create_hierarchy_record("1", work_order=WO)
			except Refused:
				return s, None, s.f.throw.call_args.args[0]
		return s, out, None

	def test_refused_once_the_whole_attempt_again_and_the_lot(self):
		for error in (RECORD_CHANGED, DEADLOCK):
			with self.subTest(error=error[0]):
				s, out, _sentence = self.outcome(refused=("series",), error=as_frappe_raises(error))
				self.assertEqual(out, {"name": "LOTE-NEW", "level": "1"})
				self.assertEqual(
					s.statements,
					[
						*("series FOR UPDATE", "rollback"),  # TASKS-448 item C.1: no plain look
						*("series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE"),
					],
				)
				self.assertEqual(s.rollbacks, [{}])
				self.assertIsNotNone(s.child.inserted)

	def test_refused_a_lot_a_plain_look_would_see_is_not_named(self):
		# TASKS-448 item C.1 (decision 578): no plain look and no name; not safe to try again: "press again"
		s, out, sentence = self.outcome(refused=("series",), plain="LOTE-FIRST", writes=1)
		self.assertIsNone(out)
		self.assertEqual(sentence, NO_LOT)
		self.assertEqual(s.statements, ["series FOR UPDATE"])
		self.assertIsNone(s.child.inserted)

	def test_refused_twice_press_again(self):
		s, out, sentence = self.outcome(refused=("series", "series"))
		self.assertIsNone(out)
		self.assertEqual(sentence, NO_LOT.format(WO))
		self.assertEqual(
			s.statements,
			[
				*("series FOR UPDATE", "rollback"),
				*("series FOR UPDATE", "rollback"),
			],
		)
		self.assertIsNone(s.child.inserted)

	def test_with_earlier_writes_no_second_attempt(self):
		s, out, sentence = self.outcome(refused=("series",), writes=1)
		self.assertIsNone(out)
		self.assertEqual(sentence, NO_LOT.format(WO))
		self.assertEqual(s.statements, ["series FOR UPDATE"])
		self.assertEqual(s.rollbacks, [])

	def test_a_lock_wait_that_ran_out_is_handed_on(self):
		error = as_frappe_raises(LOCK_WAIT, kind=TIMEOUT)
		with TryAgainSite(refused=("series",), error=error) as s, self.assertRaises(TIMEOUT) as raised:
			bam.create_hierarchy_record("1", work_order=WO)
		self.assertIs(raised.exception, error)
		self.assertEqual(s.statements, ["series FOR UPDATE"])
		self.assertEqual(s.rollbacks, [])


class TestASeriesWithNoRowYet(unittest.TestCase):
	def test_the_row_is_inserted_with_0_then_locked_and_the_lot_is_created(self):
		# TASKS-438 item E.4 (decision 527) replaces what this test pinned in TASKS-437 (nothing answered, the
		# row left to Frappe's `getseries`): test_first_lot_of_a_new_week_438
		with Site(work_orders=work_order(), series_row=None) as s:
			out = bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(out, {"name": "LOTE-NEW", "level": "1"})
		self.assertEqual(s.events, [NEW_EVENT, SERIES_EVENT, WO_EVENT, LOOK_EVENT])
		self.assertIsNotNone(s.child.inserted)
		self.assertEqual(s.series_inserts, ["LOTE-26-49-"])
		self.assertEqual(s.series_row, 0)
		s.f.db.sql.assert_any_call(bam.SERIES_ROW_LOCK, ("LOTE-26-49-",))


if __name__ == "__main__":
	unittest.main()
