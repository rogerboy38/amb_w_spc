# TASKS-438 item E.3 (decision 526), lot app, DB-free: the hierarchy button's Sub-lot and Container
# (`create_hierarchy_record` -> `create_child_batch`) and "Duplicate Batch" (`duplicate_batch`, `duplicate_child`)
# make their WHOLE attempt once more when the database refuses a statement of it, then say "press again".
#
# MEASURED on the scratch site (report of the TASKS-437 site run, defect 1): with `innodb_snapshot_isolation` on,
# a Container made by the button while a "create Lot" commits was refused at Frappe's naming series read
# (`getseries`, inside the insert) with 1020 in 10 of 10 pairs; the user got HTTP 500 and an Error Log row
# "Unhandled error creating child batch". Now, as for the creator (TASKS-433):
#
#   * the framework's deadlock class (1213, 1020) anywhere in the attempt, the insert included: ONE whole
#     second attempt after `frappe.db.rollback()`, from a NEW document and a parent / source read again, and the
#     failed attempt's messages taken out (`_once_more_after_a_conflict`, shared with the creator)
#   * refused again: one sentence, "No ... was created ... press the button again", a ValidationError, no raw
#     error, no Error Log row, no third attempt
#   * only when the request had written nothing before and the transaction control is ours, read BEFORE the
#     attempt (`_may_make_it_once_more`); otherwise the error goes where it went before this task
#   * every other error: as before this task
#
# Doubles: the in-memory lot records whose inserts run the hooks that hooks.py registers
# (test_child_rules_at_insert_426.World, test_child_copy_is_a_sibling_427.SavingWorld), with a database that can
# refuse the naming series' read or the row of an insert, and a rollback that undoes what the request wrote
# (its rows, the parent's group flag, the series counter).
#
# Run: python -m unittest amb_w_spc.tests.test_child_and_copy_once_more_438   (no site needed)

import copy as copy_module
import csv
import inspect
import pathlib
import unittest
from unittest import mock

import pymysql

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_child_copy_is_a_sibling_427 import SavingWorld, tree
from amb_w_spc.tests.test_child_rules_at_insert_426 import Denied
from amb_w_spc.tests.test_fence_and_index_427 import (
	CONFLICT,
	DEADLOCK,
	TIMEOUT,
	as_frappe_raises,
)
from amb_w_spc.tests.test_lot_quality import Refused

ES_CSV = pathlib.Path(bam.__file__).resolve().parents[3] / "translations" / "es.csv"
SERIES_CHANGED = (1020, "Record has changed since last read in table 'tabSeries'")
SERIES = "insert: series read FOR UPDATE"
ROW = "insert: row"
EARLIER = {"message": "said before the button was pressed"}
NO_CHILD = (
	"No {0} was created under {1}, because another lot record was being created or saved at the same moment. "
	"Nothing was changed; press the button again."
)
NO_COPY = (
	"No copy of lot record {0} was created, because another lot record was being created or saved at the same "
	"moment. Nothing was changed; press the button again."
)
NO_RECORD_TITLE = "No record was created"
LEVELS = {"2": ("Sub-lot", "LOT-1"), "3": ("Container", "SUB-1")}


def at_the_insert(error=None, at="series", says=()):
	"""What ONE insert does: `error` raised `at` the naming "series" read (before a name is taken) or at the
	"row" (named, the row written, then refused); `says`: messages it leaves in the log before that."""
	return {"error": error, "at": at, "says": tuple(says)}


class ConflictWorld(SavingWorld):
	"""The lot records of the insert tests with a database that refuses inserts by plan (`inserts`: one
	`at_the_insert` for the 1st, 2nd, ... insert; past its end an insert passes), Frappe's count of writes
	(`writes`, `...` = not set) and its transaction-control switch (`control`), and a `frappe.db.rollback` that
	undoes the request: the records, the parent's group flag and the series counter as they were committed."""

	def __init__(self, *lots, inserts=(), writes=0, control=0, log=(), **kw):
		super().__init__(*lots, **kw)
		self.inserts = list(inserts)
		self.attempts = 0
		self.statements = []
		self.rollbacks = []
		f = self.f
		f.QueryDeadlockError, f.QueryTimeoutError = CONFLICT, TIMEOUT
		if writes is not ...:
			f.db.transaction_writes = writes
		if control is not ...:
			f.db._disable_transaction_control = control
		f.db.rollback.side_effect = self.rollback
		f.db.commit.side_effect = self.commit
		f.local.message_log = list(log)
		self.commit()

	def commit(self):
		self.committed = (copy_module.deepcopy(self.lots), self.names_taken)
		if hasattr(self, "statements") and self.attempts:
			self.statements.append("commit")

	def rollback(self, *args, **kw):
		assert not args, args
		self.rollbacks.append(kw)
		self.statements.append("rollback")
		lots, self.names_taken = self.committed
		self.lots = copy_module.deepcopy(lots)

	def plan(self):
		return self.inserts[self.attempts - 1] if self.attempts <= len(self.inserts) else at_the_insert()

	def take_name(self):
		# Frappe's `set_new_name` -> `getseries`: the naming series' row read under lock, then the counter
		self.attempts += 1
		plan = self.plan()
		self.f.local.message_log.extend({"message": text} for text in plan["says"])
		self.statements.append(SERIES)
		if plan["error"] is not None and plan["at"] == "series":
			raise plan["error"]
		return super().take_name()

	def new(self, **fields):
		doc = super().new(**fields)
		doc._between["after_insert"] = self.row_written
		return doc

	def row_written(self, doc):
		self.statements.append(ROW)
		plan = self.plan()
		if plan["error"] is not None and plan["at"] == "row":
			raise plan["error"]

	def children_of(self, parent):
		return sorted(name for name, row in self.lots.items() if row.get("parent_batch_amb") == parent)


# ---- the three ways in -----------------------------------------------------------------------------------------
def by_the_button(level):
	"""-> the name the hierarchy button's call answers with (Sub-lot under LOT-1, Container under SUB-1)."""
	return bam.create_hierarchy_record(level, parent=LEVELS[level][1])["name"]


def copy_of_a_sub_lot():
	return bam.duplicate_batch("SUB-1")


class Case(unittest.TestCase):
	def made(self, run, **kw):
		with ConflictWorld(*tree(), **kw) as world:
			before = set(world.lots)
			name = run()
			world.f.throw.assert_not_called()
		return world, name, sorted(set(world.lots) - before)

	def refused(self, run, **kw):
		with ConflictWorld(*tree(), **kw) as world:
			before = copy_module.deepcopy(world.lots)
			with self.assertRaises(Refused):
				run()
			self.assertEqual(world.lots, before)  # nothing was written
		return world, world.f.throw.call_args.args[0], world.f.throw.call_args.kwargs

	def raised(self, kind, run, **kw):
		with ConflictWorld(*tree(), **kw) as world:
			with self.assertRaises(kind) as caught:
				run()
		return world, caught.exception


class TestTheButtonsChildOnceMore(Case):
	def test_refused_at_the_series_read_one_rollback_and_one_child_from_a_new_document(self):
		for level, (_label, parent) in LEVELS.items():
			for error in (DEADLOCK, SERIES_CHANGED):
				with self.subTest(level=level, error=error[0]):
					world, name, new = self.made(
						lambda level=level: by_the_button(level),
						inserts=[at_the_insert(as_frappe_raises(error))],
					)
					self.assertEqual(new, [name])  # exactly one record
					self.assertEqual(world.lots[name]["parent_batch_amb"], parent)
					self.assertEqual(world.lots[name]["custom_batch_level"], level)
					self.assertEqual(world.statements, [SERIES, "rollback", SERIES, ROW, "commit"])
					self.assertEqual(world.rollbacks, [{}])  # once, the whole transaction, no savepoint
					first, second = world.made  # a NEW document for the second attempt
					self.assertIsNot(first, second)
					self.assertIsNone(first.name)
					self.assertEqual(second.name, name)
					world.f.log_error.assert_not_called()

	def test_refused_at_the_row_the_first_row_is_undone_and_the_series_value_is_taken_again(self):
		world, name, new = self.made(
			lambda: by_the_button("3"), inserts=[at_the_insert(as_frappe_raises(DEADLOCK), at="row")]
		)
		self.assertEqual(world.statements, [SERIES, ROW, "rollback", SERIES, ROW, "commit"])
		self.assertEqual(new, [name])
		# the database undid the first row and its counter: the second takes the same value
		self.assertEqual(name, "LOTE-NEW-1")
		self.assertEqual(world.made[0].name, "LOTE-NEW-1")
		self.assertIsNot(world.made[0], world.made[1])

	def test_the_parent_is_read_again_for_the_second_attempt(self):
		reads = {}
		for refusals in (0, 1):
			inserts = [at_the_insert(as_frappe_raises(DEADLOCK))] * refusals
			with ConflictWorld(*tree(), inserts=inserts) as world:
				read = reads[refusals] = []
				get_doc = world.f.get_doc.side_effect
				world.f.get_doc.side_effect = lambda doctype, name: read.append(name) or get_doc(
					doctype, name
				)
				with mock.patch.object(bam, "_refuse_wrong_parent"):  # the button's own judgement: once
					by_the_button("3")
		# refused at its naming, the first attempt had read the parent once (its own read, before the insert);
		# the second attempt reads it again, and then makes every read a first attempt makes
		self.assertEqual(reads[1], ["SUB-1", *reads[0]])
		self.assertEqual(reads[0][0], "SUB-1")

	def test_refused_twice_the_sentence_no_record_no_error_log_row_no_third_attempt(self):
		for level, (label, parent) in LEVELS.items():
			for first in (DEADLOCK, SERIES_CHANGED):
				for second in (DEADLOCK, SERIES_CHANGED):
					for at in ("series", "row"):
						with self.subTest(level=level, first=first[0], second=second[0], at=at):
							world, sentence, keywords = self.refused(
								lambda level=level: by_the_button(level),
								inserts=[
									at_the_insert(as_frappe_raises(first)),
									at_the_insert(as_frappe_raises(second), at=at),
									at_the_insert(),  # the database would let a third pass: none is made
								],
							)
							self.assertEqual(sentence, NO_CHILD.format(label, parent))
							self.assertEqual(keywords, {"title": NO_RECORD_TITLE})
							world.f.throw.assert_called_once()
							world.f.log_error.assert_not_called()
							for word in ("1020", "1213", "Deadlock", "Record has changed", "LOTE-NEW"):
								self.assertNotIn(word, sentence)
							self.assertEqual(world.attempts, 2)
							again = [SERIES] if at == "series" else [SERIES, ROW]
							self.assertEqual(world.statements, [SERIES, "rollback", *again, "rollback"])
							self.assertNotIn("commit", world.statements)

	def test_a_direct_call_of_the_old_endpoint_says_the_same(self):
		world, sentence, _keywords = self.refused(
			lambda: bam.create_child_batch("SUB-1", "3"),
			inserts=[at_the_insert(as_frappe_raises(DEADLOCK))] * 2,
		)
		self.assertEqual(sentence, NO_CHILD.format("Container", "SUB-1"))
		world.f.log_error.assert_not_called()

	def test_the_count_is_read_before_the_attempt(self):
		# the failed insert raised Frappe's count (series update, row): what counts is what it was before
		with ConflictWorld(*tree(), inserts=[at_the_insert(as_frappe_raises(DEADLOCK), at="row")]) as world:
			take_name = world.take_name

			def counting():
				world.f.db.transaction_writes += 2
				return take_name()

			world.take_name = counting
			name = by_the_button("3")
		self.assertEqual(world.rollbacks, [{}])
		self.assertIn(name, world.lots)


class TestTheButtonsChildWhenItIsNotSafe(Case):
	def test_earlier_writes_or_control_not_ours_no_second_attempt_and_the_handler_as_before(self):
		for setting in ({"writes": 1}, {"writes": 200}, {"writes": ...}, {"control": 1}, {"control": ...}):
			for at in ("series", "row"):
				with self.subTest(setting=setting, at=at):
					error = as_frappe_raises(DEADLOCK)
					world, caught = self.raised(
						CONFLICT,
						lambda: by_the_button("3"),
						inserts=[at_the_insert(error, at=at)],
						**setting,
					)
					self.assertIs(caught, error)  # the database's own error, unchanged
					self.assertEqual((world.attempts, world.rollbacks), (1, []))
					# as before this task: one Error Log row, from the generic handler
					logged = world.f.log_error.call_args.args[0]
					self.assertTrue(logged.startswith("Unhandled error creating child batch"), logged)
					world.f.log_error.assert_called_once()
					world.f.throw.assert_not_called()


class TestTheButtonsChildEveryOtherError(Case):
	def test_a_validation_refusal_of_the_insert_is_reported_as_before(self):
		refusal = Refused("refused by a rule of the insert")
		with ConflictWorld(*tree(), inserts=[at_the_insert(refusal, at="row")]) as world:
			out = bam.create_child_batch("SUB-1", "3")
		self.assertFalse(out["success"])
		self.assertEqual(out["consumed_name"], "LOTE-NEW-1")
		self.assertEqual((world.attempts, world.rollbacks), (1, []))
		world.f.log_error.assert_called_once()

	def test_other_errors_are_logged_and_raised_as_before_with_no_second_attempt(self):
		others = (
			as_frappe_raises((1205, "Lock wait timeout exceeded; try restarting transaction"), kind=TIMEOUT),
			pymysql.err.OperationalError(2013, "Lost connection to MySQL server during query"),
			RuntimeError("other"),
		)
		for error in others:
			for at in ("series", "row"):
				with self.subTest(error=type(error).__name__, at=at):
					world, caught = self.raised(
						type(error), lambda: by_the_button("3"), inserts=[at_the_insert(error, at=at)]
					)
					self.assertIs(caught, error)
					self.assertEqual((world.attempts, world.rollbacks), (1, []))
					logged = world.f.log_error.call_args.args[0]
					self.assertTrue(logged.startswith("Unhandled error creating child batch"), logged)

	def test_another_error_at_the_second_attempt_goes_where_it_went_before(self):
		error = RuntimeError("other")
		world, caught = self.raised(
			RuntimeError,
			lambda: by_the_button("3"),
			inserts=[at_the_insert(as_frappe_raises(DEADLOCK)), at_the_insert(error)],
		)
		self.assertIs(caught, error)
		self.assertEqual((world.attempts, world.rollbacks), (2, [{}]))  # no third, no second rollback
		world.f.log_error.assert_called_once()

	def test_a_parent_the_user_may_not_read_is_raised_as_before(self):
		with ConflictWorld(*tree(), unreadable=("SUB-1",)) as world, self.assertRaises(Denied):
			bam.create_child_batch("SUB-1", "3")
		self.assertEqual((world.attempts, world.rollbacks), (0, []))
		world.f.log_error.assert_not_called()

	def test_an_invalid_level_is_answered_as_before(self):
		with ConflictWorld(*tree()) as world:
			out = bam.create_child_batch("SUB-1", "9")
		self.assertEqual(out, {"success": False, "message": "Invalid child level. Must be '2' or '3'"})
		self.assertEqual((world.attempts, world.rollbacks, world.made), (0, [], []))


class TestWhatTheFailedAttemptSaid(Case):
	def test_its_messages_are_taken_out_and_the_earlier_ones_stay(self):
		for run in (lambda: by_the_button("3"), copy_of_a_sub_lot):
			for at in ("series", "row"):
				with self.subTest(run=run, at=at):
					world, _name, _new = self.made(
						run,
						inserts=[at_the_insert(as_frappe_raises(DEADLOCK), at=at, says=["first", "again"])],
						log=[EARLIER],
					)
					self.assertEqual(world.f.local.message_log, [EARLIER])
					self.assertIs(world.f.local.message_log[0], EARLIER)

	def test_refused_twice_neither_attempt_s_messages_stay(self):
		for run in (lambda: by_the_button("3"), copy_of_a_sub_lot):
			with self.subTest(run=run):
				world, _sentence, _keywords = self.refused(
					run,
					inserts=[
						at_the_insert(as_frappe_raises(DEADLOCK), says=["first"]),
						at_the_insert(as_frappe_raises(DEADLOCK), at="row", says=["second"]),
					],
					log=[EARLIER],
				)
				self.assertEqual(world.f.local.message_log, [EARLIER])


class TestDuplicateBatchOfASubLotOrAContainerOnceMore(Case):
	def test_refused_once_one_copy_from_a_new_document(self):
		for source, parent in (("SUB-1", "LOT-1"), ("SUB-2", "LOT-1")):
			for error in (DEADLOCK, SERIES_CHANGED):
				for at in ("series", "row"):
					with self.subTest(source=source, error=error[0], at=at):
						world, name, new = self.made(
							lambda source=source: bam.duplicate_batch(source),
							inserts=[at_the_insert(as_frappe_raises(error), at=at)],
						)
						self.assertEqual(new, [name])
						self.assertEqual(world.lots[name]["parent_batch_amb"], parent)
						self.assertEqual(world.rollbacks, [{}])
						first, second = world.made
						self.assertIsNot(first, second)
						self.assertEqual(second.name, name)
						world.f.log_error.assert_not_called()
						self.assertEqual(world.f.copy_doc.call_count, 2)  # copied again from the source

	def test_refused_twice_the_sentence(self):
		world, sentence, keywords = self.refused(
			copy_of_a_sub_lot, inserts=[at_the_insert(as_frappe_raises(DEADLOCK))] * 3
		)
		self.assertEqual(sentence, NO_COPY.format("SUB-1"))
		self.assertEqual(keywords, {"title": NO_RECORD_TITLE})
		self.assertEqual((world.attempts, world.rollbacks), (2, [{}, {}]))
		world.f.log_error.assert_not_called()

	def test_not_safe_the_database_s_error_as_before(self):
		for setting in ({"writes": 1}, {"writes": ...}, {"control": 1}):
			with self.subTest(setting=setting):
				error = as_frappe_raises(DEADLOCK)
				world, caught = self.raised(
					CONFLICT, copy_of_a_sub_lot, inserts=[at_the_insert(error)], **setting
				)
				self.assertIs(caught, error)
				self.assertEqual((world.attempts, world.rollbacks), (1, []))
				world.f.log_error.assert_not_called()  # this path never logged
				world.f.throw.assert_not_called()

	def test_other_errors_as_before(self):
		for error in (
			Refused("a rule"),
			RuntimeError("other"),
			as_frappe_raises((1205, "timeout"), kind=TIMEOUT),
		):
			with self.subTest(error=type(error).__name__):
				world, caught = self.raised(type(error), copy_of_a_sub_lot, inserts=[at_the_insert(error)])
				self.assertIs(caught, error)
				self.assertEqual((world.attempts, world.rollbacks), (1, []))
		# TASKS-446 item B.4: refused by `duplicate_batch`'s N5 check (a sentence with Frappe's permission error),
		# before any attempt
		world, _caught = self.raised(Refused, copy_of_a_sub_lot, unreadable=("SUB-1",))
		self.assertEqual((world.attempts, world.rollbacks), (0, []))


class LotCopy:
	"""`lot_quality.insert_copy` for a copy of a Lot (level 1), by plan: refused, or the copy stored. (The
	Lot's own insert, its golden number and fence, is not this item's; its path is tested in
	test_child_copy_is_a_sibling_427.TestALotIsCopiedAsBefore.)"""

	def __init__(self, world):
		self.world = world
		self.copies = []

	def __call__(self, copy, source):
		world = self.world
		self.copies.append(copy)
		copy.name = world.take_name()  # raises when the plan says "series"
		world.lots[copy.name] = {"name": copy.name, "custom_batch_level": "1", "copied_from": source}
		world.row_written(copy)
		return copy


class TestDuplicateBatchOfALotOnceMore(unittest.TestCase):
	def run_copy(self, **kw):
		world = ConflictWorld(*tree(), **kw)
		with world, mock.patch.object(bam.lot_quality, "insert_copy", LotCopy(world)) as insert:
			before = copy_module.deepcopy(world.lots)
			try:
				return world, insert, bam.duplicate_batch("LOT-1"), before
			except Refused:
				return world, insert, None, before

	def test_refused_once_one_copy_from_a_new_document(self):
		for at in ("series", "row"):
			with self.subTest(at=at):
				world, insert, name, before = self.run_copy(
					inserts=[at_the_insert(as_frappe_raises(SERIES_CHANGED), at=at, says=["first"])],
					log=[EARLIER],
				)
				self.assertEqual(sorted(set(world.lots) - set(before)), [name])
				first, second = insert.copies
				self.assertIsNot(first, second)
				self.assertEqual(world.rollbacks, [{}])
				self.assertEqual(world.f.local.message_log, [EARLIER])
				world.f.throw.assert_not_called()
				world.f.log_error.assert_not_called()

	def test_refused_twice_the_sentence_not_error_duplicating_batch(self):
		world, _insert, name, before = self.run_copy(inserts=[at_the_insert(as_frappe_raises(DEADLOCK))] * 3)
		self.assertIsNone(name)
		self.assertEqual(world.lots, before)
		world.f.throw.assert_called_once_with(NO_COPY.format("LOT-1"), title=NO_RECORD_TITLE)
		world.f.log_error.assert_not_called()
		self.assertEqual((world.attempts, world.rollbacks), (2, [{}, {}]))

	def test_not_safe_or_another_error_error_duplicating_batch_as_before(self):
		deadlock = as_frappe_raises(DEADLOCK)
		cases = (
			({"writes": 1}, deadlock),
			({"control": 1}, deadlock),
			({}, RuntimeError("other")),
			({}, Refused("a rule")),
		)
		for setting, error in cases:
			with self.subTest(setting=setting, error=type(error).__name__):
				world, _insert, name, _before = self.run_copy(inserts=[at_the_insert(error)], **setting)
				self.assertIsNone(name)
				world.f.throw.assert_called_once_with(f"Error duplicating batch: {error}")
				world.f.log_error.assert_called_once_with(f"Batch Duplication Error: {error}")
				self.assertEqual((world.attempts, world.rollbacks), (1, []))


class TestTheSharedFunction(unittest.TestCase):
	"""`_once_more_after_a_conflict` by itself, with a fake frappe."""

	def run_it(self, outcomes, may_try_again=True, refused=None):
		calls = []
		f = mock.MagicMock(name="frappe")
		f.QueryDeadlockError = CONFLICT
		f.local.message_log = [EARLIER]

		def attempt(again):
			calls.append(again)
			outcome = outcomes[len(calls) - 1]
			if isinstance(outcome, BaseException):
				f.local.message_log.append({"message": f"attempt {len(calls)}"})
				raise outcome
			return outcome

		with mock.patch.object(bam, "frappe", f):
			try:
				out = bam._once_more_after_a_conflict(attempt, may_try_again, [EARLIER], refused=refused)
			except BaseException as error:  # the test looks at what came out
				out = error
		return out, calls, f

	def test_first_attempt_passes_nothing_else(self):
		out, calls, f = self.run_it(["made"])
		self.assertEqual((out, calls), ("made", [False]))
		f.db.rollback.assert_not_called()

	def test_refused_once_then_made(self):
		out, calls, f = self.run_it([as_frappe_raises(DEADLOCK), "made"])
		self.assertEqual((out, calls), ("made", [False, True]))
		f.db.rollback.assert_called_once_with()
		self.assertEqual(f.local.message_log, [EARLIER])

	def test_refused_twice_the_second_error_rolled_back_and_raised(self):
		second = as_frappe_raises(SERIES_CHANGED)
		out, calls, f = self.run_it([as_frappe_raises(DEADLOCK), second, "never"])
		self.assertIs(out, second)
		self.assertEqual(calls, [False, True])
		self.assertEqual(f.db.rollback.call_count, 2)
		self.assertEqual(f.local.message_log, [EARLIER])

	def test_not_safe_the_first_error_as_it_is(self):
		first = as_frappe_raises(DEADLOCK)
		out, calls, f = self.run_it([first, "never"], may_try_again=False)
		self.assertIs(out, first)
		self.assertEqual(calls, [False])
		f.db.rollback.assert_not_called()
		self.assertEqual(len(f.local.message_log), 2)  # left as the error found it

	def test_other_errors_as_they_are(self):
		for outcomes in ([RuntimeError("x")], [as_frappe_raises(DEADLOCK), RuntimeError("x")]):
			with self.subTest(n=len(outcomes)):
				out, calls, f = self.run_it(outcomes)
				self.assertIs(out, outcomes[-1])
				self.assertEqual(f.db.rollback.call_count, len(outcomes) - 1)

	def test_the_classes_it_ends_an_attempt_on_can_be_given(self):
		class Signal(Exception):
			pass

		out, calls, _f = self.run_it([Signal(), "made"], refused=(Signal,))
		self.assertEqual((out, calls), ("made", [False, True]))
		deadlock = as_frappe_raises(DEADLOCK)
		out, calls, _f = self.run_it([deadlock], refused=(Signal,))
		self.assertIs(out, deadlock)


class TestTheWords(unittest.TestCase):
	def test_the_sentences_and_their_spanish(self):
		with open(ES_CSV, encoding="utf-8", newline="") as handle:
			shipped = {row[0]: row[1] for row in csv.reader(handle) if row}
		expected = {
			NO_CHILD: (
				"No se creó ningún {0} bajo {1}, porque en ese mismo momento se estaba creando o guardando otro "
				"registro de lote. No se cambió nada; presione el botón de nuevo."
			),
			NO_COPY: (
				"No se creó ninguna copia del registro de lote {0}, porque en ese mismo momento se estaba creando "
				"o guardando otro registro de lote. No se cambió nada; presione el botón de nuevo."
			),
			NO_RECORD_TITLE: "No se creó ningún registro",
		}
		for english, spanish in expected.items():
			self.assertEqual(shipped.get(english), spanish, english)
			self.assertEqual(spanish.count("{0}"), english.count("{0}"))
			self.assertEqual(spanish.count("{1}"), english.count("{1}"))
		self.assertEqual(list(shipped).count(NO_RECORD_TITLE), 1)

	def test_the_sentences_go_through_the_translation(self):
		# the code's own text: `_()` is handed the sentence, then it is formatted
		for fn in (bam.create_child_batch, bam._refuse_copy_refused_twice):
			code = inspect.getsource(fn)
			self.assertIn('title=_("No record was created")', code)
			self.assertIn('press the button again."\n        ).format(', code)


if __name__ == "__main__":
	unittest.main()
