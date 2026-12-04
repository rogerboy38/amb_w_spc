# TASKS-437 item D.1 (decision 510), lot app, DB-free: a Search Index on Batch AMB's older field `work_order`,
# and the look for a Work Order's Lot reads BOTH fields under lock, each by its own index.
#
#   * the DocType JSON: `search_index` 1 on `work_order` and nothing else of that field changed; no unique key;
#     the migrate's name for it is `work_order_index`
#   * statement 2 (the records that name the Work Order in `work_order` only) is a locking read written like
#     statement 1: the bare indexed column, `FOR UPDATE`, no ORDER BY, no LIMIT, no index named. Statement 1
#     still comes first, so every creator takes its locks in one order
#   * the answer is the same set as before, the first by `creation` then name picked in code over both answers
#     (statement 2 may now return several rows); played on an in-memory SQLite table
#   * what the creator does with statement 2's answer and with a refusal of it: the probe's S1/S2 case (a level
#     1 record that names the Work Order only in `work_order`) is refused by name, or by "press again", never
#     a second Lot
#
# What a database does with the index and the locks (EXPLAIN, gap locks, 1213, 1020) is not played here: that
# is the two-session rerun on the scratch site.
#
# Run: python -m unittest amb_w_spc.tests.test_older_field_under_lock_437   (no site needed)

import importlib.util
import itertools
import json
import pathlib
import random
import re
import unittest
from unittest import mock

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
from amb_w_spc.tests.test_hierarchy_button_425 import OLDER_FIELD_ONLY
from amb_w_spc.tests.test_lot_quality import Refused
from amb_w_spc.tests.test_work_order_index_433 import LEVEL_1, LOCKING, PLAIN, Table, flat

LOT_JSON = pathlib.Path(bam.__file__).with_suffix(".json")
#: statement 2 as sent since this item
OLDER_LOCKING = (
	"SELECT name, creation FROM `tabBatch AMB` WHERE work_order = %s "
	f"AND (work_order_ref IS NULL OR work_order_ref <> %s) AND {LEVEL_1} FOR UPDATE"
)
OTHER = "WO-TEST-002"
LOCK_WAIT = (1205, "Lock wait timeout exceeded; try restarting transaction")


def look(named=(), older=()):
	"""The look under lock over a database that answers statement 1 with `named` and statement 2 with `older`
	(rows of name, creation). -> (the answer, the statements as (flat text, values))."""
	with mock.patch.object(bam, "frappe") as f:
		f.db.sql.side_effect = [named, older]
		answer = bam.lot_of_work_order(WO, for_update=True)
	return answer, [(flat(c.args[0]), c.args[1]) for c in f.db.sql.call_args_list]


class TestTheSearchIndexOnTheOlderField(unittest.TestCase):
	def field(self, fieldname):
		(found,) = [
			f
			for f in json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"]
			if f["fieldname"] == fieldname
		]
		return found

	def test_work_order_carries_a_search_index_and_no_unique_key(self):
		field = self.field("work_order")
		self.assertEqual((field.get("search_index"), int(field.get("unique") or 0)), (1, 0))

	def test_nothing_else_of_the_field_changed(self):
		self.assertEqual(
			self.field("work_order"),
			{
				"fieldname": "work_order",
				"fieldtype": "Link",
				"label": "Work Order",
				"no_copy": 1,  # TASKS-446 item B.5 (decision 570)
				"hidden": 0,
				"permlevel": 0,
				"read_only": 0,
				"reqd": 0,
				"search_index": 1,
				"options": "Work Order",
				"idx": 140,  # TASKS-461 item K.2: one field inserted above it, beside the lot number
			},
		)

	def test_the_four_indexed_fields_and_no_unique_key(self):
		fields = json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"]
		self.assertEqual(
			sorted(f["fieldname"] for f in fields if f.get("search_index")),
			["custom_golden_number", "parent_batch_amb", "work_order", "work_order_ref"],
		)
		self.assertEqual([f["fieldname"] for f in fields if f.get("unique")], [])

	def test_the_migrate_names_it_work_order_index_and_skips_a_column_already_indexed(self):
		# frappe/database/mariadb/schema.py (16.17.5), `alter`: one ADD INDEX per flagged column that has no
		# non-unique index whose first column it is
		schema = pathlib.Path(importlib.util.find_spec("frappe.database.mariadb.schema").origin)
		text = schema.read_text(encoding="utf-8")
		self.assertIn('f"ADD INDEX `{col.fieldname}_index`(`{col.fieldname}`)"', text)
		self.assertIn("if not frappe.db.get_column_index(self.table_name, col.fieldname, unique=False)", text)
		fieldname = "work_order"
		self.assertEqual(
			f"ADD INDEX `{fieldname}_index`(`{fieldname}`)", "ADD INDEX `work_order_index`(`work_order`)"
		)


class TestStatementTwoIsALockingReadByItsIndex(unittest.TestCase):
	def test_the_two_statements_as_sent(self):
		_answer, statements = look()
		self.assertEqual(statements, [(LOCKING, (WO,)), (OLDER_LOCKING, (WO, WO))])

	def test_both_lock_and_neither_is_ordered_or_limited(self):
		_answer, statements = look()
		for statement, _values in statements:
			with self.subTest(statement=statement):
				self.assertTrue(statement.endswith("FOR UPDATE"), statement)
				self.assertNotIn("ORDER BY", statement)  # nothing invites a walk by `creation`
				self.assertNotIn("LIMIT", statement)
				for word in ("FORCE INDEX", "USE INDEX", "IGNORE INDEX", "_index"):
					self.assertNotIn(word, statement)  # runs on a site not yet migrated

	def test_statement_two_compares_the_bare_older_column(self):
		_answer, (_one, (older, values)) = look()
		self.assertIn("WHERE work_order = %s AND", older)
		self.assertIsNone(re.search(r"\w+\(\s*`?work_order\b", older), older)  # no function around it
		self.assertIsNone(
			re.search(r"\bOR\s+`?work_order`?\s*=", older), older
		)  # no OR with the older column
		self.assertIn(OLDER_FIELD_ONLY, older)  # the records statement 1 did not read
		self.assertEqual(values, (WO, WO))

	def test_statement_one_comes_first_so_every_creator_locks_in_one_order(self):
		# the Work Order's row, then the index on `work_order_ref`, then the index on `work_order`
		_answer, ((first, _v1), (second, _v2)) = look()
		self.assertIn("WHERE work_order_ref = %s", first)
		self.assertIn("WHERE work_order = %s", second)

	def test_a_refusal_of_statement_two_is_handed_on_as_it_is(self):
		for error in (as_frappe_raises(RECORD_CHANGED), as_frappe_raises(DEADLOCK)):
			with self.subTest(error=error), mock.patch.object(bam, "frappe") as f:
				f.db.sql.side_effect = [[], error]
				with self.assertRaises(type(error)) as raised:
					bam.lot_of_work_order(WO, for_update=True)
				self.assertIs(raised.exception, error)
				self.assertEqual(f.db.sql.call_count, 2)

	def test_the_plain_look_is_unchanged(self):
		with mock.patch.object(bam, "frappe") as f:
			f.db.sql.return_value = []
			bam.lot_of_work_order(WO)
		self.assertEqual([(flat(c.args[0]), c.args[1]) for c in f.db.sql.call_args_list], [(PLAIN, (WO, WO))])


class TestTheFirstIsPickedOverBothAnswers(unittest.TestCase):
	def test_statement_two_may_answer_several_rows_in_any_order(self):
		rows = [("LOTE-C", 9), ("LOTE-A", 3), ("LOTE-B", 7)]
		for order in itertools.permutations(rows):
			self.assertEqual(look(older=list(order))[0], "LOTE-A")

	def test_the_first_by_creation_whichever_statement_read_it(self):
		self.assertEqual(look(named=[("LOTE-A", 5)], older=[("LOTE-C", 6), ("LOTE-B", 4)])[0], "LOTE-B")
		self.assertEqual(look(named=[("LOTE-A", 3)], older=[("LOTE-C", 6), ("LOTE-B", 4)])[0], "LOTE-A")

	def test_the_same_creation_the_first_by_name_across_both(self):
		self.assertEqual(look(named=[("LOTE-B", 5)], older=[("LOTE-C", 5), ("LOTE-A", 5)])[0], "LOTE-A")
		self.assertEqual(look(named=[("LOTE-A", 5)], older=[("LOTE-C", 5), ("LOTE-B", 5)])[0], "LOTE-A")


class TestTheSameSetOnATable(unittest.TestCase):
	"""The two statements exactly as sent (the lock taken off: a lock is no part of an answer) on an in-memory
	SQLite table: disjoint, together the one statement's set, and the same first record."""

	FIELD = (None, "", WO, OTHER)
	LEVEL = (None, "", "1", "2", "3")

	def kinds(self):
		return list(itertools.product(self.FIELD, self.FIELD, self.LEVEL))

	def sets(self, rows):
		"""-> (what the code's statement 1 answered, what its statement 2 answered, the names the one statement
		reads without its LIMIT, the plain look's answer, the look under lock's answer)."""
		table = Table(rows)
		answers = []

		def sql(query, values=None, **kw):
			answers.append([tuple(r) for r in table.sql(query, values, **kw)])
			return answers[-1]

		try:
			either = {r[0] for r in table.sql(PLAIN.replace(" LIMIT 1", ""), (WO, WO))}
			with mock.patch.object(bam, "frappe") as f:
				f.db.sql.side_effect = table.sql
				plain = bam.lot_of_work_order(WO)
				f.db.sql.side_effect = sql
				locking = bam.lot_of_work_order(WO, for_update=True)
		finally:
			table.close()
		# review of TASKS-437, finding 4: no pin of the statements' text here, so that a change of a WHERE fails
		# the checks of the answer below, not a text pin first (the text: `test_the_code_s_own_statements_ran`)
		named, older = answers
		return named, older, either, plain, locking

	def test_the_code_s_own_statements_ran(self):
		table = Table([("LOTE-01", 1, WO, None, "1")])
		try:
			with mock.patch.object(bam, "frappe") as f:
				f.db.sql.side_effect = table.sql
				bam.lot_of_work_order(WO, for_update=True)
		finally:
			table.close()
		self.assertEqual(table.sent, [LOCKING, OLDER_LOCKING])

	def test_every_kind_of_record_together(self):
		rows = [(f"LOTE-{n:02d}", n, *kind) for n, kind in enumerate(self.kinds())]
		named, older, either, plain, locking = self.sets(rows)
		self.assertEqual({r[0] for r in named} & {r[0] for r in older}, set())
		self.assertEqual({r[0] for r in named} | {r[0] for r in older}, either)
		# statement 2 has no LIMIT now: it answers every record that names the Work Order in the older field
		# only (9 kinds: 3 values of `work_order_ref` that are not WO, at 3 levels that count as level 1)
		self.assertEqual((len(named), len(older)), (12, 9))
		self.assertEqual(locking, plain)

	def test_tables_where_many_records_name_it_in_the_older_field_only(self):
		chooser = random.Random(437)
		older_only = [k for k in self.kinds() if k[1] == WO and k[0] != WO]
		kinds = self.kinds()
		answers = set()
		for _round in range(400):
			size = chooser.randint(2, 12)
			creations = chooser.sample(range(1, 100), size)
			rows = [
				(f"LOTE-{n:02d}", creations[n], *chooser.choice(older_only if n % 2 else kinds))
				for n in range(size)
			]
			named, older, either, plain, locking = self.sets(rows)
			self.assertEqual({r[0] for r in named} | {r[0] for r in older}, either, rows)
			self.assertEqual(len(named) + len(older), len(either), rows)
			self.assertEqual(locking, plain, rows)
			answers.add(locking)
			if len(older) > 1:
				answers.add("several in statement 2")
		self.assertIn("several in statement 2", answers)
		self.assertGreater(len(answers), 5)

	def test_ties_in_creation_go_to_the_first_name_over_both_statements(self):
		chooser = random.Random(4370)
		kinds = self.kinds()
		for _round in range(400):
			size = chooser.randint(2, 9)
			rows = [(f"LOTE-{n:02d}", chooser.randint(1, 3), *chooser.choice(kinds)) for n in range(size)]
			named, older, either, _plain, locking = self.sets(rows)
			expected = min(
				((name, creation) for name, creation, *_rest in rows if name in either),
				key=lambda r: (r[1], r[0]),
				default=(None, None),
			)[0]
			self.assertEqual(locking, expected, rows)


def lot_by_meaning(row):
	"""Whether a lot record (name, creation, work_order_ref, work_order, level) is a Lot of WO, by meaning and in
	Python: level 1 (an empty level counts), naming WO in either field. -> "named" (in `work_order_ref`),
	"older" (in `work_order` only) or None."""
	_name, _creation, ref, older, level = row
	if level not in (None, "", "1"):
		return None
	if ref == WO:
		return "named"
	return "older" if older == WO else None


class TestTheAnswerByMeaning(unittest.TestCase):
	"""Review of TASKS-437, finding 4: the look under lock checked against what it MEANS, computed in Python
	from the rows, with no statement text anywhere: statement 1 answers the records naming the Work Order in
	`work_order_ref`, statement 2 those naming it in `work_order` only, and the answer is the first of both by
	`creation` (a record without one first), then by name. The code's own statements run on SQLite."""

	FIELD = (None, "", WO, OTHER)
	LEVEL = (None, "", "1", "2", "3")

	def run_look(self, rows):
		table = Table(rows)
		answers = []

		def sql(query, values=None, **kw):
			rows_read = table.sql(query, values, **kw)
			answers.append({r[0] for r in rows_read})
			return rows_read

		try:
			with mock.patch.object(bam, "frappe") as f:
				f.db.sql.side_effect = sql
				locking = bam.lot_of_work_order(WO, for_update=True)
		finally:
			table.close()
		return answers, locking

	def expected(self, rows):
		named = {r[0] for r in rows if lot_by_meaning(r) == "named"}
		older = {r[0] for r in rows if lot_by_meaning(r) == "older"}
		lots = [r for r in rows if lot_by_meaning(r)]
		first = min(lots, key=lambda r: (r[1] is not None, r[1] or 0, r[0]))[0] if lots else None
		return [named, older], first

	def check(self, rows):
		answers, locking = self.run_look(rows)
		(named, older), first = self.expected(rows)
		self.assertEqual(answers, [named, older], rows)
		self.assertEqual(locking, first, rows)
		return named, older, first

	def test_each_kind_of_record_alone(self):
		for ref, older, level in itertools.product(self.FIELD, self.FIELD, self.LEVEL):
			with self.subTest(ref=ref, older=older, level=level):
				self.check([("LOTE-1", 1, ref, older, level)])

	def test_tables_of_many_kinds_with_ties_and_records_without_a_creation(self):
		chooser = random.Random(4374)
		kinds = list(itertools.product(self.FIELD, self.FIELD, self.LEVEL))
		seen = set()
		for _round in range(600):
			size = chooser.randint(1, 10)
			rows = [
				(f"LOTE-{n:02d}", chooser.choice((None, 1, 2, 3)), *chooser.choice(kinds))
				for n in range(size)
			]
			named, older, first = self.check(rows)
			seen.add((bool(named), bool(older), first is None))
		self.assertGreaterEqual(len(seen), 4)  # tables with Lots in one field, the other, both, and none

	def test_the_plain_look_names_the_same_lot_with_ties_in_creation(self):
		# review of TASKS-437, finding 5: the refusal after a refused locking read (the plain look) names the
		# Lot the look under lock would have picked: the first by `creation` (a missing one first), then name
		chooser = random.Random(4375)
		kinds = list(itertools.product(self.FIELD, self.FIELD, self.LEVEL))
		tied = 0
		for _round in range(600):
			size = chooser.randint(1, 10)
			rows = [
				(f"LOTE-{n:02d}", chooser.choice((None, 1, 2)), *chooser.choice(kinds)) for n in range(size)
			]
			chooser.shuffle(rows)  # the table's own order is not the answer's
			table = Table(rows)
			try:
				with mock.patch.object(bam, "frappe") as f:
					f.db.sql.side_effect = table.sql
					plain = bam.lot_of_work_order(WO)
			finally:
				table.close()
			_sets, first = self.expected(rows)
			self.assertEqual(plain, first, rows)
			lots = [r for r in rows if lot_by_meaning(r)]
			tied += len(lots) > len({r[1] for r in lots})
		self.assertGreater(tied, 50)


class OlderFieldSite(TryAgainSite):
	"""The creator's site of TASKS-427/433 that also answers, refuses and LISTS statement 2.
	`older`: per locking sequence (1, 2, ...), what statement 2 does: a list of rows, or an error it raises;
	missing: no row."""

	def __init__(self, older=None, **kw):
		kw.setdefault("refused", ())
		super().__init__(**kw)
		self.older = older or {}

	def sql(self, query, values=None, **kw):
		if OLDER_FIELD_ONLY in query:
			assert (flat(query), values) == (OLDER_LOCKING, (WO, WO)), (query, values)
			self.statements.append("older FOR UPDATE")
			answer = self.older.get(self.sequence, [])
			if isinstance(answer, BaseException):
				raise answer
			return answer
		return super().sql(query, values, **kw)


#: the naming series' row (review finding 1, option 4); since TASKS-446 item B.2 before the Work Order's row
ONCE = ["series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE", "older FOR UPDATE"]


class TestTheCreatorWithStatementTwo(unittest.TestCase):
	"""The probe's S1/S2 case: R, a level 1 record that names the Work Order only in `work_order`."""

	def outcome(self, **kw):
		with OlderFieldSite(**kw) as s:
			try:
				out = bam.create_hierarchy_record("1", work_order=WO)
			except Refused:
				return s, None, s.f.throw.call_args.args[0]
		return s, out, None

	def test_nothing_in_either_field_one_lot(self):
		s, out, _sentence = self.outcome()
		self.assertEqual(out, {"name": "LOTE-NEW", "level": "1"})
		self.assertEqual(s.statements, ONCE)
		s.f.new_doc.assert_called_once_with("Batch AMB")

	def test_r_committed_and_read_under_lock_is_named(self):
		# setting 0: R committed before statement 2 (or by the writer B waited for) is read by the locking read
		s, out, sentence = self.outcome(older={1: [["LOTE-R", 1]]})
		self.assertIsNone(out)
		self.assertEqual(sentence, ALREADY.format(WO, "LOTE-R"))
		self.assertEqual(s.statements, ONCE)
		self.assertIsNone(s.child.inserted)
		s.f.db.rollback.assert_not_called()

	def test_r_committed_after_the_snapshot_refuses_statement_two_and_the_second_attempt_does_not_name_it(
		self,
	):
		# setting 1: error 1020 at statement 2. TASKS-448 item C.1 (decision 578): no plain look (it would have
		# named R); the second attempt reads R UNDER LOCK. TASKS-450 item D.2 (decision 590 d): after the conflict,
		# not named either: "press again"
		s, out, sentence = self.outcome(
			older={1: as_frappe_raises(RECORD_CHANGED), 2: [["LOTE-R", 1]]}, plain="LOTE-R"
		)
		self.assertIsNone(out)
		self.assertEqual(sentence, NO_LOT.format(WO))
		self.assertNotIn("LOTE-R", sentence)
		self.assertEqual(s.statements, [*ONCE, "rollback", *ONCE, "rollback"])
		self.assertIsNone(s.child.inserted)

	def test_a_refused_statement_two_with_nothing_seen_is_the_whole_attempt_again(self):
		for error in (RECORD_CHANGED, DEADLOCK):
			with self.subTest(error=error[0]):
				s, out, _sentence = self.outcome(older={1: as_frappe_raises(error)})
				self.assertEqual(out, {"name": "LOTE-NEW", "level": "1"})
				self.assertEqual(s.statements, [*ONCE, "rollback", *ONCE])
				# one document per attempt (built before its look); the last one is inserted
				self.assertEqual(s.f.new_doc.call_args_list, [mock.call("Batch AMB")] * 2)

	def test_the_second_attempt_reads_r_under_lock_and_does_not_name_it(self):
		# TASKS-450 item D.2 (decision 590 d): until then it was named here
		s, out, sentence = self.outcome(older={1: as_frappe_raises(DEADLOCK), 2: [["LOTE-R", 1]]})
		self.assertIsNone(out)
		self.assertEqual(sentence, NO_LOT.format(WO))
		self.assertNotIn("LOTE-R", sentence)
		self.assertEqual(s.statements, [*ONCE, "rollback", *ONCE, "rollback"])
		self.assertIsNone(s.child.inserted)

	def test_refused_twice_press_again_never_a_lot(self):
		error = as_frappe_raises(DEADLOCK)
		s, out, sentence = self.outcome(older={1: error, 2: error})
		self.assertIsNone(out)
		self.assertEqual(sentence, NO_LOT.format(WO))
		self.assertEqual(s.statements, [*ONCE, "rollback", *ONCE, "rollback"])
		self.assertIsNone(s.child.inserted)

	def test_with_earlier_writes_no_second_attempt_and_no_lot(self):
		s, out, sentence = self.outcome(older={1: as_frappe_raises(DEADLOCK)}, writes=1)
		self.assertIsNone(out)
		self.assertEqual(sentence, NO_LOT.format(WO))
		self.assertEqual(s.statements, ONCE)
		self.assertIsNone(s.child.inserted)
		s.f.db.rollback.assert_not_called()

	def test_a_lock_wait_that_ran_out_at_statement_two_is_handed_on(self):
		# R written and not committed for longer than the database waits: not the deadlock class, no retry
		error = as_frappe_raises(LOCK_WAIT, kind=TIMEOUT)
		with OlderFieldSite(older={1: error}) as s, self.assertRaises(TIMEOUT) as raised:
			bam.create_hierarchy_record("1", work_order=WO)
		self.assertIs(raised.exception, error)
		self.assertEqual(s.statements, ONCE)
		self.assertIsNone(s.child.inserted)


if __name__ == "__main__":
	unittest.main()
