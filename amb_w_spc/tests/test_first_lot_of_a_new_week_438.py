# TASKS-438 item E.4 (decision 527), lot app, DB-free: the first Lot of a new week.
#
# Until this task the creator of a Lot locked the row of the naming series its Lot will take
# (`SELECT current FROM tabSeries WHERE name = <key> FOR UPDATE`, TASKS-437 item D.1). On the first lot record of
# a week that row does not exist yet ("LOTE-.YY.-.WW.-.####"): the lock then held only a GAP of the primary key,
# gap locks do not exclude each other, and two creators each waited at Frappe's own INSERT of the row on the
# other's gap (review of TASKS-437, finding 4). Now:
#
#   * before the lock, the row is inserted with `current` 0 when it is missing (`SERIES_ROW_INSERT_IF_MISSING`:
#     `INSERT ... VALUES (key, 0) ON DUPLICATE KEY UPDATE current = current`), with Frappe's own key
#   * a row that exists is never changed: its counter stays (the statement run on SQLite, the same upsert)
#   * the order: the Work Order's row, the series row inserted if missing, that row locked, the look
#   * Frappe's `getseries` then reads 0 and numbers the Lot ...0001, as on any first Lot of a week
#   * the insert is a write that Frappe counts; the count is read before the attempt, and a rollback sets it to
#     0: the second attempt's condition is not changed by it
#   * a refusal of the database at that insert is the attempt's: the second attempt, the named refusal, or
#     "press again"; a lock wait that ran out and every other error are handed on
#
# Who waits on whom with two real sessions (no deadlock expected) is not played here: that is the rerun.
#
# Run: python -m unittest amb_w_spc.tests.test_first_lot_of_a_new_week_438   (no site needed)

import inspect
import re
import sqlite3
import unittest
from unittest import mock

import frappe as real_frappe
from frappe.model import naming as real_naming

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_fence_and_index_427 import (
	ALREADY,
	DEADLOCK,
	NO_LOT,
	NO_LOT_TITLE,
	TIMEOUT,
	WO,
	TryAgainSite,
	as_frappe_raises,
)
from amb_w_spc.tests.test_hierarchy_button_425 import LOT_SERIES, Site, frappes_key, work_order
from amb_w_spc.tests.test_lot_creator_series_lock_437 import frappe_naming, what_frappe_takes
from amb_w_spc.tests.test_lot_quality import Refused
from amb_w_spc.tests.test_lot_quality_hierarchy import Fields

SERIES_CHANGED = (1020, "Record has changed since last read in table 'tabSeries'")
LOCK_WAIT = (1205, "Lock wait timeout exceeded; try restarting transaction")
KEY = "LOTE-26-49-"
WO_EVENT = ("lock", "Work Order", WO)
NEW_EVENT = ("new", "Batch AMB")
INSERT_EVENT = ("insert if missing", "Series", KEY)
SERIES_EVENT = ("lock", "Series", KEY)
LOOK_EVENT = ("lot of", WO)
#: TASKS-446 item B.2 (decision 569): the series row (inserted if missing, then locked) before the Work Order's row
ONE_ATTEMPT = ["series insert", "series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE"]


class TestTheStatement(unittest.TestCase):
	def test_its_text(self):
		self.assertEqual(
			bam.SERIES_ROW_INSERT_IF_MISSING,
			"INSERT INTO `tabSeries` (`name`, `current`) VALUES (%s, 0) ON DUPLICATE KEY UPDATE `current` = `current`",
		)

	def test_it_never_changes_an_existing_counter_by_its_text(self):
		insert, update = bam.SERIES_ROW_INSERT_IF_MISSING.split(" ON DUPLICATE KEY UPDATE ")
		self.assertEqual(
			update, "`current` = `current`"
		)  # the stored value, not VALUES(`current`), no + or -
		self.assertNotIn("VALUES(", update.upper().replace(" ", ""))
		self.assertTrue(insert.endswith("VALUES (%s, 0)"))  # a new row starts at 0: no number is guessed
		self.assertNotIn(
			"IGNORE", bam.SERIES_ROW_INSERT_IF_MISSING.upper()
		)  # a duplicate under IGNORE takes S
		self.assertNotIn("REPLACE", bam.SERIES_ROW_INSERT_IF_MISSING.upper())  # would delete and re-insert

	def sqlite(self, *rows):
		db = sqlite3.connect(":memory:")
		self.addCleanup(db.close)
		# Frappe's own table (frappe/database/mariadb/framework_mariadb.sql)
		db.execute(
			"CREATE TABLE `tabSeries` (`name` varchar(100) PRIMARY KEY, `current` int NOT NULL DEFAULT 0)"
		)
		db.executemany("INSERT INTO `tabSeries` VALUES (?, ?)", rows)
		# the same statement in SQLite's upsert words: in both a bare `current` on the right is the STORED value
		statement = bam.SERIES_ROW_INSERT_IF_MISSING.replace(
			"ON DUPLICATE KEY UPDATE", "ON CONFLICT(`name`) DO UPDATE SET"
		).replace("%s", "?")
		return db, statement

	def test_it_never_changes_an_existing_counter_run_on_sqlite(self):
		db, statement = self.sqlite((KEY, 41), ("LOTE-26-48-", 120))
		db.execute(statement, (KEY,))
		db.execute(statement, (KEY,))
		self.assertEqual(
			db.execute("SELECT name, current FROM tabSeries ORDER BY name").fetchall(),
			[("LOTE-26-48-", 120), (KEY, 41)],
		)

	def test_a_missing_row_is_inserted_with_0_once(self):
		db, statement = self.sqlite(("LOTE-26-48-", 120))
		for _ in range(3):
			db.execute(statement, (KEY,))
		self.assertEqual(
			db.execute("SELECT current FROM tabSeries WHERE name = ?", (KEY,)).fetchall(), [(0,)]
		)
		self.assertEqual(db.execute("SELECT count(*) FROM tabSeries").fetchone(), (2,))

	def test_frappe_has_no_function_for_it(self):
		# `NamingSeries.update_counter` reads, then inserts (a concurrent insert of the key would end it with a
		# duplicate-key error), then SETS the counter to the number it is given
		source = inspect.getsource(real_naming.NamingSeries.update_counter)
		self.assertIn('frappe.db.get_value("Series", prefix, "name", order_by="name") is None', source)
		self.assertIn(".set(Series.current, cint(new_count))", source)


class NameColumn:
	def __eq__(self, key):
		return ("name =", key)

	__hash__ = object.__hash__


class SeriesTable:
	name = NameColumn()


class FakeQuery:
	"""What `getseries` builds with `frappe.qb` (`from_(series).where(series.name == key).for_update()
	.select("current")`), answered from a SQLite `tabSeries`."""

	def __init__(self, db):
		self.db, self.key, self.locked = db, None, False

	def DocType(self, doctype):  # the name `frappe.qb` gives it
		assert doctype == "Series", doctype
		return SeriesTable()

	def from_(self, _table):
		return self

	def where(self, criterion):
		column, self.key = criterion  # `series.name == key`
		assert column == "name =", criterion
		return self

	def for_update(self):
		self.locked = True
		return self

	def select(self, field):
		assert field == "current", field
		return self

	def run(self):
		assert self.locked
		return self.db.execute("SELECT current FROM tabSeries WHERE name = ?", (self.key,)).fetchall()


class TestWhatFrappeDoesNextWithARowAt0(unittest.TestCase):
	def test_getseries_takes_the_update_branch_and_names_the_first_lot_0001(self):
		# Frappe 16.17.5's own `getseries`, run for real against a SQLite `tabSeries` after the creator's insert
		db = sqlite3.connect(":memory:")
		self.addCleanup(db.close)
		db.execute(
			"CREATE TABLE `tabSeries` (`name` varchar(100) PRIMARY KEY, `current` int NOT NULL DEFAULT 0)"
		)
		insert = bam.SERIES_ROW_INSERT_IF_MISSING.replace(
			"ON DUPLICATE KEY UPDATE", "ON CONFLICT(`name`) DO UPDATE SET"
		).replace("%s", "?")
		db.execute(insert, (KEY,))
		sent = []

		def sql(query, values=()):
			sent.append(" ".join(query.split()))
			return db.execute(query.replace("%s", "?"), values).fetchall()

		with (
			mock.patch.object(real_naming.frappe, "qb", FakeQuery(db), create=True),
			mock.patch.object(real_naming.frappe, "db", mock.Mock(sql=sql), create=True),
		):
			first = real_naming.getseries(KEY, 4)
			second = real_naming.getseries(KEY, 4)
		self.assertEqual((first, second), ("0001", "0002"))
		self.assertEqual(sent, ["UPDATE `tabSeries` SET `current` = `current` + 1 WHERE `name`=%s"] * 2)
		self.assertEqual(db.execute("SELECT current FROM tabSeries").fetchall(), [(2,)])


class TestTheOrder(unittest.TestCase):
	def test_missing_row_inserted_with_0_then_locked_then_the_look(self):
		with Site(work_orders=work_order(), series_row=None, insert_events=True) as s:
			out = bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(out, {"name": "LOTE-NEW", "level": "1"})
		self.assertEqual(s.events, [NEW_EVENT, INSERT_EVENT, SERIES_EVENT, WO_EVENT, LOOK_EVENT])
		self.assertEqual(s.series_row, 0)
		self.assertIsNotNone(s.child.inserted)

	def test_the_insert_s_key_is_frappes_key_for_the_document_that_is_inserted(self):
		with Site(work_orders=work_order(), series_row=None, insert_events=True) as s:
			bam.create_hierarchy_record("1", work_order=WO)
			with frappe_naming():
				expected = what_frappe_takes(
					Fields(**{k: v for k, v in vars(s.child).items() if k != "name"})
				)
		self.assertEqual(expected, frappes_key(LOT_SERIES))
		self.assertEqual(s.series_inserts, [expected])
		insert, lock = s.f.db.sql.call_args_list[:2]
		self.assertEqual(insert.args, (bam.SERIES_ROW_INSERT_IF_MISSING, (expected,)))
		self.assertEqual(lock.args, (bam.SERIES_ROW_LOCK, (expected,)))

	def test_an_existing_row_keeps_its_counter_and_is_locked(self):
		with Site(work_orders=work_order(), series_row=7, insert_events=True) as s:
			bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(s.series_row, 7)
		self.assertEqual(s.events, [NEW_EVENT, INSERT_EVENT, SERIES_EVENT, WO_EVENT, LOOK_EVENT])

	def test_in_the_second_attempt_the_same_order(self):
		with TryAgainSite(refused=("look",), series_row=None, insert_events=True) as s:
			out = bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(out, {"name": "LOTE-NEW", "level": "1"})
		# TASKS-448 item C.1: no plain look between the attempts
		self.assertEqual(s.statements, [*ONE_ATTEMPT, "rollback", *ONE_ATTEMPT])
		self.assertEqual(s.series_inserts, [KEY, KEY])  # the rollback took the first one away

	def test_a_work_order_refused_for_itself_inserts_nothing(self):
		with Site(work_orders=work_order(docstatus=2, status="Cancelled")) as s, self.assertRaises(Refused):
			bam.create_hierarchy_record("1", work_order=WO)
		s.f.db.sql.assert_not_called()

	def test_the_insert_is_in_the_function_that_locks_and_before_the_lock(self):
		code = inspect.getsource(bam._lock_the_naming_series_row).split('"""')[2]
		self.assertLess(
			code.index("frappe.db.sql(SERIES_ROW_INSERT_IF_MISSING, (key,))"),
			code.index("frappe.db.sql(SERIES_ROW_LOCK, (key,))"),
		)
		self.assertEqual(code.count("frappe.db.sql("), 2)
		self.assertNotIn("SELECT", code)  # no read before the insert: no snapshot opened in a second attempt
		# only the creator's attempt takes it, and (TASKS-444 item A3) the insert of a Lot that names a Work Order,
		# in the creator's order (the button's child and "Duplicate Batch" are named by Frappe's `getseries` at
		# their insert, as before)
		users = [
			name
			for name, fn in inspect.getmembers(bam, inspect.isfunction)
			if fn.__module__ == bam.__name__
			and "_lock_the_naming_series_row(" in "".join(inspect.getsource(fn).split('"""')[2:])
		]
		# TASKS-446 item B.5, second read (finding 1): NOT the save that re-points a Lot to a Work Order, which names
		# nothing and takes its own row first (Frappe's)
		# TASKS-448 item C.3 (decision 584): and every other insert, through `_lock_the_series_row_at_the_insert`
		# (a Sub-lot, a Container, a Lot that names no Work Order, a marked migrated Lot, a copy), which converts a
		# refusal of the database there
		self.assertEqual(
			users,
			[
				"_attempt_lot_from_work_order",
				"_lock_the_series_row_at_the_insert",
				"_refuse_second_lot_at_insert",
			],
		)


class TestARefusalAtTheInsert(unittest.TestCase):
	def outcome(self, **kw):
		with TryAgainSite(insert_events=True, **kw) as s:
			try:
				out = bam.create_hierarchy_record("1", work_order=WO)
			except Refused:
				return s, None, s.f.throw.call_args
		return s, out, None

	def test_refused_once_the_whole_attempt_again_and_the_lot(self):
		for error in (DEADLOCK, SERIES_CHANGED):
			for row in (None, 7):
				with self.subTest(error=error[0], row=row):
					s, out, _said = self.outcome(
						refused=("series insert",), error=as_frappe_raises(error), series_row=row
					)
					self.assertEqual(out, {"name": "LOTE-NEW", "level": "1"})
					self.assertEqual(
						s.statements,
						["series insert", "rollback", *ONE_ATTEMPT],
					)
					self.assertEqual(s.rollbacks, [{}])
					self.assertEqual(s.series_row, 7 if row else 0)

	def test_refused_a_lot_a_plain_look_would_see_is_not_named(self):
		# TASKS-448 item C.1 (decision 578): no plain look; not safe to try again, "press again", no name
		s, out, said = self.outcome(refused=("series insert",), plain="LOTE-FIRST", writes=1)
		self.assertIsNone(out)
		self.assertEqual(said.args[0], NO_LOT)
		self.assertNotIn("LOTE-FIRST", said.args[0])
		self.assertEqual(s.statements, ["series insert"])
		self.assertIsNone(s.child.inserted)

	def test_refused_twice_press_again(self):
		s, out, said = self.outcome(refused=("series insert", "series insert"), series_row=None)
		self.assertIsNone(out)
		self.assertEqual((said.args[0], said.kwargs), (NO_LOT.format(WO), {"title": NO_LOT_TITLE}))
		self.assertEqual(s.rollbacks, [{}, {}])
		self.assertIsNone(s.series_row)  # the row it inserted went with the rollback
		self.assertIsNone(s.child.inserted)

	def test_with_earlier_writes_no_second_attempt(self):
		s, out, said = self.outcome(refused=("series insert",), writes=1)
		self.assertIsNone(out)
		self.assertEqual(said.args[0], NO_LOT.format(WO))
		self.assertEqual((s.statements, s.rollbacks), (["series insert"], []))

	def test_a_lock_wait_that_ran_out_is_handed_on(self):
		error = as_frappe_raises(LOCK_WAIT, kind=TIMEOUT)
		with TryAgainSite(refused=("series insert",), error=error, insert_events=True) as s:
			with self.assertRaises(TIMEOUT) as raised:
				bam.create_hierarchy_record("1", work_order=WO)
		self.assertIs(raised.exception, error)
		self.assertEqual((s.statements, s.rollbacks), (["series insert"], []))


class TestTheCountOfWrites(unittest.TestCase):
	def test_frappe_counts_the_insert_as_a_write(self):
		try:
			from frappe.database import database as dbmod
		except Exception as error:
			self.skipTest(f"frappe's database layer cannot be imported: {error}")
		db = mock.Mock(spec=["transaction_writes", "MAX_WRITES_PER_TRANSACTION", "check_implicit_commit"])
		db.transaction_writes, db.MAX_WRITES_PER_TRANSACTION = 0, 200_000
		with mock.patch.object(dbmod.frappe, "conf", real_frappe._dict(), create=True):
			dbmod.Database.check_transaction_status(db, bam.SERIES_ROW_INSERT_IF_MISSING)
			self.assertEqual(db.transaction_writes, 1)
			dbmod.Database.check_transaction_status(db, bam.SERIES_ROW_LOCK)
			self.assertEqual(db.transaction_writes, 1)  # the lock is not
			dbmod.Database.check_transaction_status(db, "rollback")
			self.assertEqual(db.transaction_writes, 0)

	def test_counted_after_the_condition_was_read_the_second_attempt_is_made(self):
		seen = []
		with TryAgainSite(refused=("look",), insert_events=True) as s:
			refuses = s.refuses

			def noting(what):
				if what == "look":
					seen.append(s.f.db.transaction_writes)
				return refuses(what)

			s.refuses = noting
			out = bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(out, {"name": "LOTE-NEW", "level": "1"})
		# at each look the attempt's own insert had been counted (1): the first was refused there all the same
		# and the second attempt was made, because the count was read (0) before the first attempt
		self.assertEqual(seen, [1, 1])
		self.assertEqual(s.rollbacks, [{}])

	def test_the_condition_is_read_before_the_insert(self):
		code = inspect.getsource(bam.create_lot_from_work_order).split('"""')[2]
		self.assertLess(code.index("_may_make_it_once_more()"), code.index("_attempt_lot_from_work_order("))
		attempt = inspect.getsource(bam._attempt_lot_from_work_order).split('"""')[2]
		self.assertNotIn("_may_make_it_once_more", attempt)
		self.assertNotIn("transaction_writes", attempt)


class TestTheWordsOfTheCode(unittest.TestCase):
	def test_the_docstring_names_the_lock_inno_db_takes(self):
		doc = inspect.getdoc(bam._lock_the_naming_series_row) or ""
		for words in ("exclusive (X) record lock", "shared (S)", "INSERT IGNORE", "`current` 0"):
			self.assertIn(words, re.sub(r"\s+", " ", doc))


if __name__ == "__main__":
	unittest.main()
