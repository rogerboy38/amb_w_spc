# TASKS-433 item C.1 (decision 484), lot app, DB-free: Search Index on `work_order_ref`, and a look for a Work
# Order's Lot that the index can serve.
#
#   * the DocType JSON: `search_index` 1 on `work_order_ref` (a migrate adds `work_order_ref_index`), on no other
#     Work Order field, and no unique key
#   * the look under lock is two statements: a locking read on `work_order_ref` alone, then a read of the
#     records that name the Work Order in the older `work_order` only (a plain read until TASKS-437 item D.1,
#     decision 510, which made it a locking read by its own index: test_older_field_under_lock_437)
#   * the answer is the one statement's answer (played on an in-memory SQLite table): the first by `creation`
#   * `create_lot_from_work_order`: the statements in order, with and without a refusal of the database; the
#     one more attempt of TASKS-427 is as it was
#
# What a database does with the index (EXPLAIN, the locks, error 1020 with `innodb_snapshot_isolation` on) is
# not played here: that is the run on the scratch site.
#
# Run: python -m unittest amb_w_spc.tests.test_work_order_index_433   (no site needed)

import importlib.util
import inspect
import itertools
import json
import pathlib
import random
import re
import sqlite3
import unittest
from unittest import mock

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_fence_and_index_427 import (
	ALREADY,
	DEADLOCK,
	NO_LOT,
	RECORD_CHANGED,
	WO,
	TryAgainSite,
	as_frappe_raises,
)
from amb_w_spc.tests.test_hierarchy_button_425 import OLDER_FIELD_ONLY, Site, frappes_key, work_order
from amb_w_spc.tests.test_lot_quality import Refused

LOT_JSON = pathlib.Path(bam.__file__).with_suffix(".json")
LEVEL_1 = "(custom_batch_level IS NULL OR custom_batch_level IN ('', '1'))"
LOCKING = f"SELECT name, creation FROM `tabBatch AMB` WHERE work_order_ref = %s AND {LEVEL_1} FOR UPDATE"
#: since TASKS-437 item D.1 a locking read, like LOCKING (test_older_field_under_lock_437)
OLDER = (
	"SELECT name, creation FROM `tabBatch AMB` WHERE work_order = %s "
	f"AND (work_order_ref IS NULL OR work_order_ref <> %s) AND {LEVEL_1} FOR UPDATE"
)
PLAIN = (
	"SELECT name FROM `tabBatch AMB` WHERE (work_order_ref = %s OR work_order = %s) "
	f"AND {LEVEL_1} ORDER BY creation ASC, name ASC LIMIT 1"  # name: review of TASKS-437, finding 5
)
OTHER = "WO-TEST-002"


def flat(query):
	return " ".join(query.split())


def look(named=(), older=(), for_update=True):
	"""`lot_of_work_order` over a database that answers the locking read with `named` and the read of the older
	field with `older` (rows of name, creation). -> (the answer, the statements as (flat text, values))."""
	with mock.patch.object(bam, "frappe") as f:
		f.db.sql.side_effect = [named, older]
		answer = bam.lot_of_work_order(WO, for_update=for_update)
	return answer, [(flat(c.args[0]), c.args[1]) for c in f.db.sql.call_args_list]


class TestTheSearchIndex(unittest.TestCase):
	def fields(self):
		return json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"]

	def test_work_order_ref_carries_a_search_index(self):
		flags = {
			f["fieldname"]: (int(f.get("search_index") or 0), int(f.get("unique") or 0))
			for f in self.fields()
		}
		self.assertEqual(flags["work_order_ref"], (1, 0))
		# TASKS-437 item D.1 (decision 510) indexes the older field too: test_older_field_under_lock_437
		self.assertEqual(flags["work_order"], (1, 0))

	def test_it_is_the_only_index_this_round_adds(self):
		# and the one of TASKS-437 item D.1, on `work_order`
		self.assertEqual(
			sorted(f["fieldname"] for f in self.fields() if f.get("search_index")),
			["custom_golden_number", "parent_batch_amb", "work_order", "work_order_ref"],
		)
		self.assertEqual([f["fieldname"] for f in self.fields() if f.get("unique")], [])

	def test_it_is_a_column_an_index_can_be_made_on(self):
		kinds = {f["fieldname"]: f["fieldtype"] for f in self.fields()}
		self.assertEqual(kinds["work_order_ref"], "Link")  # varchar: not a text column, which gets no index

	def test_the_name_a_migrate_gives_it(self):
		# frappe/database/mariadb/schema.py: one "ADD INDEX `<fieldname>_index`(`<fieldname>`)" per flagged
		# column that has no non-unique index yet -> `work_order_ref_index`
		schema = pathlib.Path(importlib.util.find_spec("frappe.database.mariadb.schema").origin)
		self.assertIn(
			'f"ADD INDEX `{col.fieldname}_index`(`{col.fieldname}`)"', schema.read_text(encoding="utf-8")
		)


class TestTheLookUnderLockIsTwoStatements(unittest.TestCase):
	def test_the_two_statements_as_sent(self):
		_answer, statements = look()
		self.assertEqual(statements, [(LOCKING, (WO,)), (OLDER, (WO, WO))])

	def test_the_locking_read_compares_the_bare_indexed_column_and_nothing_else_of_a_work_order(self):
		_answer, ((locking, _values), _older) = look()
		self.assertTrue(locking.endswith("FOR UPDATE"))
		self.assertNotIn(" OR work_order", locking)  # an OR with the older column: no index could serve it
		self.assertEqual(len(re.findall(r"\bwork_order\b", locking)), 0)
		self.assertIsNone(re.search(r"\w+\(\s*`?work_order_ref", locking), locking)  # no function around it
		# nothing that invites a walk of the table by `creation`: the first is chosen in Python
		self.assertNotIn("ORDER BY", locking)
		self.assertNotIn("LIMIT", locking)

	def test_no_index_is_named_so_that_it_runs_on_a_site_not_yet_migrated(self):
		_answer, statements = look()
		for statement, _values in statements:
			for word in ("FORCE INDEX", "USE INDEX", "IGNORE INDEX", "work_order_ref_index"):
				self.assertNotIn(word, statement)

	def test_the_read_of_the_older_field_locks_since_437(self):
		# it took no lock until TASKS-437 item D.1 (decision 510): test_older_field_under_lock_437
		_answer, (_locking, (older, _values)) = look()
		self.assertTrue(older.endswith("FOR UPDATE"), older)
		self.assertIn(OLDER_FIELD_ONLY, older)

	def test_both_read_level_1_as_the_fence_does_and_any_docstatus(self):
		_answer, statements = look()
		for statement, _values in statements:
			self.assertIn(LEVEL_1, statement)
			self.assertNotIn("docstatus", statement)

	def test_the_locking_read_comes_first_and_its_error_is_handed_on_before_anything_else_is_read(self):
		error = as_frappe_raises(RECORD_CHANGED)
		with mock.patch.object(bam, "frappe") as f:
			f.db.sql.side_effect = error
			with self.assertRaises(type(error)) as raised:
				bam.lot_of_work_order(WO, for_update=True)
		self.assertIs(raised.exception, error)
		self.assertEqual(f.db.sql.call_count, 1)
		self.assertTrue(flat(f.db.sql.call_args.args[0]).endswith("FOR UPDATE"))

	def test_a_caller_that_only_asks_sends_the_one_statement_as_before(self):
		with mock.patch.object(bam, "frappe") as f:
			f.db.sql.return_value = [["LOTE-00001"]]
			self.assertEqual(bam.lot_of_work_order(WO), "LOTE-00001")
			f.db.sql.return_value = []
			self.assertIsNone(bam.lot_of_work_order(WO))
		self.assertEqual(
			[(flat(c.args[0]), c.args[1]) for c in f.db.sql.call_args_list], [(PLAIN, (WO, WO))] * 2
		)


class TestTheAnswerIsTheFirstByCreation(unittest.TestCase):
	def test_no_record_in_either(self):
		self.assertIsNone(look()[0])
		self.assertIsNone(look(named=None, older=None)[0])

	def test_one_in_either(self):
		self.assertEqual(look(named=[("LOTE-A", 5)])[0], "LOTE-A")
		self.assertEqual(look(older=[("LOTE-B", 5)])[0], "LOTE-B")

	def test_the_older_of_the_two_whichever_statement_read_it(self):
		self.assertEqual(look(named=[("LOTE-A", 5)], older=[("LOTE-B", 4)])[0], "LOTE-B")
		self.assertEqual(look(named=[("LOTE-A", 4)], older=[("LOTE-B", 5)])[0], "LOTE-A")

	def test_the_locking_read_is_not_ordered_by_the_database(self):
		rows = [("LOTE-C", 9), ("LOTE-A", 3), ("LOTE-B", 7)]
		for order in itertools.permutations(rows):
			self.assertEqual(look(named=order)[0], "LOTE-A")

	def test_the_same_creation_the_first_by_name(self):
		self.assertEqual(look(named=[("LOTE-B", 5), ("LOTE-A", 5)])[0], "LOTE-A")
		self.assertEqual(look(named=[("LOTE-B", 5)], older=[("LOTE-A", 5)])[0], "LOTE-A")
		self.assertEqual(look(named=[("LOTE-A", 5)], older=[("LOTE-B", 5)])[0], "LOTE-A")

	def test_a_row_without_a_creation_does_not_break_it(self):
		self.assertEqual(look(named=[("LOTE-B", 5), ("LOTE-A", None)])[0], "LOTE-A")
		self.assertEqual(look(named=[("LOTE-B", None), ("LOTE-A", None)])[0], "LOTE-A")


class Table:
	"""`frappe.db.sql` over an in-memory SQLite table with the five columns the look reads. A lock is no part of
	an answer: `FOR UPDATE` is taken off the statement (and listed)."""

	def __init__(self, rows):
		self.db = sqlite3.connect(":memory:")
		self.db.execute(
			"CREATE TABLE `tabBatch AMB` (name TEXT PRIMARY KEY, creation INTEGER, work_order_ref TEXT, "
			"work_order TEXT, custom_batch_level TEXT)"
		)
		self.db.executemany("INSERT INTO `tabBatch AMB` VALUES (?, ?, ?, ?, ?)", rows)
		self.sent = []

	def sql(self, query, values=None, **kw):
		self.sent.append(flat(query))
		query = flat(query).removesuffix(" FOR UPDATE").replace("%s", "?")
		return [list(row) for row in self.db.execute(query, values or ())]

	def close(self):
		self.db.close()


class TestTheSameAnswerAsTheOneStatement(unittest.TestCase):
	"""Every way a record can name (or not name) the Work Order in the two fields, at every level, in tables of
	a few records with distinct creations: the look under lock answers what the one statement answers."""

	FIELD = (None, "", WO, OTHER)
	LEVEL = (None, "", "1", "2", "3")

	def kinds(self):
		return list(itertools.product(self.FIELD, self.FIELD, self.LEVEL))

	def both(self, rows):
		table = Table(rows)
		try:
			with mock.patch.object(bam, "frappe") as f:
				f.db.sql.side_effect = table.sql
				return bam.lot_of_work_order(WO), bam.lot_of_work_order(WO, for_update=True), table.sent
		finally:
			table.close()

	def test_each_kind_of_record_alone(self):
		found = 0
		for ref, older, level in self.kinds():
			with self.subTest(ref=ref, older=older, level=level):
				plain, locking, sent = self.both([("LOTE-1", 1, ref, older, level)])
				self.assertEqual(locking, plain)
				is_lot = level in (None, "", "1")
				self.assertEqual(plain, "LOTE-1" if is_lot and WO in (ref, older) else None)
				self.assertEqual(len(sent), 3)  # the one statement, then the two
				found += bool(plain)
		self.assertEqual(found, 21)  # 7 of the 16 pairs name it, at 3 of the 5 levels

	def test_tables_of_several_records(self):
		chooser = random.Random(433)
		kinds = self.kinds()
		answers = set()
		for _round in range(400):
			size = chooser.randint(2, 9)
			creations = chooser.sample(range(1, 100), size)
			rows = [(f"LOTE-{n:02d}", creations[n], *chooser.choice(kinds)) for n in range(size)]
			plain, locking, _sent = self.both(rows)
			self.assertEqual(locking, plain, rows)
			answers.add(plain)
		self.assertIn(None, answers)
		self.assertGreater(len(answers), 5)  # the rounds did find Lots, and not always the same one

	def test_the_two_statements_never_read_the_same_record(self):
		rows = [(f"LOTE-{n:02d}", n, *kind) for n, kind in enumerate(self.kinds())]
		table = Table(rows)
		try:
			named = {row[0] for row in table.sql(LOCKING, (WO,))}
			older = {row[0] for row in table.sql(OLDER.replace(" LIMIT 1", ""), (WO, WO))}
			either = {row[0] for row in table.sql(PLAIN.replace(" LIMIT 1", ""), (WO, WO))}
		finally:
			table.close()
		self.assertEqual(named & older, set())
		self.assertEqual(named | older, either)
		self.assertEqual((len(named), len(older)), (12, 9))


class EveryStatement(TryAgainSite):
	"""The creator's site of TASKS-427 that also LISTS the second statement of an answered look under lock (there
	it is part of "look FOR UPDATE"). `older_only`: the Lot that names the Work Order in the older field only."""

	def __init__(self, older_only=None, **kw):
		super().__init__(**kw)
		self.older_only = older_only

	def sql(self, query, values=None, **kw):
		if OLDER_FIELD_ONLY in query:
			# a locking read since TASKS-437 item D.1
			assert flat(query).endswith("FOR UPDATE") and values == (WO, WO), (query, values)
			self.statements.append("older field FOR UPDATE")
			return [[self.older_only, 1]] if self.older_only else []
		return super().sql(query, values, **kw)


#: TASKS-437 item D.1: the naming series' row; since TASKS-446 item B.2 before the Work Order's row, then the look
ONCE = ["series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE", "older field FOR UPDATE"]


class TestTheCreatorsStatements(unittest.TestCase):
	def refused(self, **kw):
		with EveryStatement(**kw) as s:
			try:
				bam.create_hierarchy_record("1", work_order=WO)
			except Refused:
				return s, s.f.throw.call_args.args[0]
		raise AssertionError(f"a Lot was created: {s.statements}")

	def test_no_refusal_of_the_database_three_statements_one_lot_and_no_second_attempt(self):
		# with the index the locking read meets the records of this Work Order only: an unrelated lot record
		# committed meanwhile is not read, so nothing refuses the look and the one more attempt does not fire
		with EveryStatement(refused=()) as s:
			out = bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(out, {"name": "LOTE-NEW", "level": "1"})
		self.assertEqual(s.statements, ONCE)
		self.assertEqual(s.sequence, 1)
		self.assertNotIn("look", s.statements)  # no plain look: that one follows a refusal only
		s.f.new_doc.assert_called_once_with("Batch AMB")
		s.f.throw.assert_not_called()

	def test_the_statements_as_the_database_gets_them(self):
		with Site(work_orders=work_order()) as s:
			bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(
			[(flat(c.args[0]), c.args[1]) for c in s.f.db.sql.call_args_list],
			[
				# TASKS-438 item E.4: the naming series' row inserted if missing, then locked
				(bam.SERIES_ROW_INSERT_IF_MISSING, (frappes_key(),)),
				(bam.SERIES_ROW_LOCK, (frappes_key(),)),
				(LOCKING, (WO,)),
				(OLDER, (WO, WO)),
			],
		)

	def test_a_lot_that_names_the_work_order_in_the_older_field_only_is_found_and_named(self):
		s, sentence = self.refused(refused=(), older_only="LOTE-OLD")
		self.assertEqual(sentence, ALREADY.format(WO, "LOTE-OLD"))
		self.assertEqual(s.statements, ONCE)
		self.assertIsNone(s.child.inserted)  # built before the look (TASKS-437 item D.1), not inserted

	def test_a_refused_look_is_followed_by_no_plain_look_and_not_by_the_read_of_the_older_field(self):
		# TASKS-448 item C.1 (decision 578): no plain look any more after a refusal
		for error in (RECORD_CHANGED, DEADLOCK):
			with self.subTest(error=error[0]):
				with EveryStatement(refused=("look",), error=as_frappe_raises(error)) as s:
					out = bam.create_hierarchy_record("1", work_order=WO)
				self.assertEqual(out, {"name": "LOTE-NEW", "level": "1"})
				self.assertEqual(
					s.statements,
					["series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE", "rollback", *ONCE],
				)
				self.assertEqual(s.sequence, 2)
				# one document per attempt (built before its look, TASKS-437 item D.1); the last one is inserted
				self.assertEqual(s.f.new_doc.call_args_list, [mock.call("Batch AMB")] * 2)

	def test_the_one_more_attempt_is_as_it_was(self):
		# TASKS-448 item C.1 (decision 578): a Lot a plain look would see is not looked for and not named; earlier
		# writes in the transaction: no second sequence, the sentence that names no Lot
		s, sentence = self.refused(plain="LOTE-FIRST", refused=("look", None), writes=1)
		self.assertEqual(sentence, NO_LOT)
		self.assertEqual(s.statements, ["series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE"])
		# refused twice: no third. Since the fix of TASKS-433 the second attempt is the whole attempt: Frappe's
		# rollback before it, and a rollback after its refusal too
		s, sentence = self.refused(refused=("look", "look", None))
		self.assertEqual(sentence, NO_LOT)
		self.assertEqual(
			s.statements,
			[
				*("series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE", "rollback"),
				*("series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE", "rollback"),
			],
		)
		self.assertEqual(s.sequence, 2)

	def test_the_second_sequence_reads_the_older_field_too(self):
		# TASKS-450 item D.2 (decision 590 d): the Lot it finds after the conflict is not named: "press again"
		s, sentence = self.refused(older_only="LOTE-OLD")
		self.assertEqual(sentence, NO_LOT.format(WO))
		self.assertNotIn("LOTE-OLD", sentence)
		self.assertEqual(
			s.statements,
			["series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE", "rollback", *ONCE, "rollback"],
		)
		self.assertIsNone(s.child.inserted)  # built before the look (TASKS-437 item D.1), not inserted

	def test_the_creator_asks_through_the_one_look(self):
		# item C.1 changed the look, not how the creator asks. Since the fix after the probe, the creator's
		# work is one attempt made at most twice (`_attempt_lot_from_work_order`): one look under lock in it and,
		# since TASKS-448 item C.1, NO plain look; neither the creator nor the attempt reads the lot table by a
		# statement of its own
		attempt = inspect.getsource(bam._attempt_lot_from_work_order)
		self.assertEqual(attempt.count('lot_of_work_order(wo.get("name"), for_update=True)'), 1)
		self.assertEqual(attempt.count('lot_of_work_order(wo.get("name"))'), 0)
		creator = inspect.getsource(bam.create_lot_from_work_order)
		# TASKS-438 item E.3: the attempt is made at most twice by the shared `_once_more_after_a_conflict`
		self.assertEqual(creator.split('"""')[2].count("_attempt_lot_from_work_order("), 1)
		self.assertEqual(creator.count("_once_more_after_a_conflict("), 1)
		for source in (attempt, creator):
			code = source.split('"""')[2]
			self.assertNotIn("_lot_of_work_order_under_lock", code)
			self.assertNotIn("frappe.db.sql", code)


if __name__ == "__main__":
	unittest.main()
