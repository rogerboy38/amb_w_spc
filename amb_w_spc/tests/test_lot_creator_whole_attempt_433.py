# TASKS-433, lot app, DB-free: the fix after the two-session probe of item C.1.
#
# MEASURED on the scratch site (MariaDB 10.11, two real sessions): with the Search Index on `work_order_ref`
# the look for a Work Order no record names takes only a gap lock, so two creators for two DIFFERENT new Work
# Orders both pass their look; the first one's row insert then waits on the other's gap lock while the other
# waits on the first one's row of the naming series, and the database ends one of them with error 1213 at
# Frappe's series read (`frappe/model/naming.py`, `getseries`), INSIDE `lot.insert()`. With
# `innodb_snapshot_isolation` on, a Lot committed meanwhile for another Work Order refuses the same series read
# with 1020. Until this fix the insert was not wrapped: the user got the database's raw error and no Lot.
#
#   * `create_lot_from_work_order` makes its WHOLE attempt once more when the framework's deadlock class is
#     raised anywhere in it, the insert included, and this request had written nothing before its first
#     locking read: `frappe.db.rollback()`, the failed attempt's messages taken out, a NEW document
#   * refused again: the sentence that names no Lot; never a third attempt, never the raw error
#   * earlier writes, a count that cannot be read, or Frappe's transaction control switched off: no second
#     attempt, and an error inside the insert is handed on as it is
#   * every other error is handed on as it is, at either attempt
#
# What two sessions do on a database is not played here (that is the rerun on the scratch site). Here: which
# statements in which order, what is rolled back, which document is inserted, what the user is told.
#
# Run: python -m unittest amb_w_spc.tests.test_lot_creator_whole_attempt_433   (no site needed)

import inspect
import unittest
import warnings
from unittest import mock

import frappe as real_frappe
import pymysql

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_duplicate_lot_refused_426 import site
from amb_w_spc.tests.test_fence_and_index_427 import (
	ALREADY,
	CONFLICT,
	DEADLOCK,
	NO_LOT,
	NO_LOT_TITLE,
	TIMEOUT,
	WO,
	TryAgainSite,
	as_frappe_raises,
)
from amb_w_spc.tests.test_hierarchy_button_425 import Denied, frappes_key
from amb_w_spc.tests.test_lot_quality import Refused
from amb_w_spc.tests.test_lot_quality_hierarchy import Child

SERIES_CHANGED = (1020, "Record has changed since last read in table 'tabSeries'")
SERIES = "insert: series read FOR UPDATE"
ROW = "insert: row"
#: TASKS-437 item D.1: the naming series' row is locked; since TASKS-446 item B.2 (decision 569) FIRST, then the Work
#: Order's row, then the look
LOOKS = ["series FOR UPDATE", "row FOR UPDATE", "look FOR UPDATE"]
#: one attempt whose insert is refused at the series read, then Frappe's rollback
REFUSED_AT_THE_SERIES = [*LOOKS, SERIES, "rollback"]
EARLIER = {"message": "said before the creator was called"}


def at_the_insert(error=None, at="series", says=()):
	"""What ONE insert does: `error` raised `at` the "series" read (the document has no name yet) or at the
	"row" (it has one); `says`: the messages it puts in the message log before that."""
	return {"error": error, "at": at, "says": tuple(says)}


class LotDocument(Child):
	"""A new lot document of `WholeAttemptSite`: its insert reads the naming series under lock, then writes
	the row, as Frappe's `Document.insert` does (`set_new_name` comes before `db_insert`)."""

	def __init__(self, site_, number):
		super().__init__()
		self.__dict__.update(site_=site_, number=number)

	def insert(self):
		s = self.site_
		plan = s.inserts[self.number - 1] if self.number <= len(s.inserts) else at_the_insert()
		for text in plan["says"]:
			s.f.local.message_log.append({"message": text})
		s.statements.append(SERIES)
		if plan["error"] is not None and plan["at"] == "series":
			raise plan["error"]
		super().insert()  # named "LOTE-NEW", the guard's two lines for real
		self.name = f"LOTE-NEW-{self.number}"
		s.statements.append(ROW)
		if plan["error"] is not None:
			self.inserted = None  # the database has undone the row
			raise plan["error"]


class WholeAttemptSite(TryAgainSite):
	"""The creator's site of TASKS-427 with a NEW document for every `frappe.new_doc` (`docs`, in order) and
	an insert that can be refused: `inserts`, one `at_the_insert(...)` for the 1st, 2nd, ... document; past
	its end an insert succeeds. `refused` (the locking reads) defaults to none. `log`: what is in the message
	log when the creator is called."""

	def __init__(self, inserts=(), refused=(), log=(), **kw):
		super().__init__(refused=refused, **kw)
		self.inserts = list(inserts)
		self.docs = []
		self.f.local.message_log = list(log)

	def new_doc(self, doctype):
		self.events.append(("new", doctype))
		self.docs.append(self.born(LotDocument(self, len(self.docs) + 1)))
		return self.docs[-1]

	@property
	def stored(self):
		return [doc.name for doc in self.docs if doc.inserted is not None]


class Case(unittest.TestCase):
	def created(self, **kw):
		with WholeAttemptSite(**kw) as s:
			out = bam.create_hierarchy_record("1", work_order=WO)
		s.f.throw.assert_not_called()
		return s, out

	def refused(self, **kw):
		with WholeAttemptSite(**kw) as s:
			try:
				bam.create_hierarchy_record("1", work_order=WO)
			except Refused:
				return s, s.f.throw.call_args.args[0], s.f.throw.call_args.kwargs
		raise AssertionError(f"a Lot was created: {s.statements}")

	def raised(self, kind, **kw):
		with WholeAttemptSite(**kw) as s:
			with self.assertRaises(kind) as caught:
				bam.create_hierarchy_record("1", work_order=WO)
			s.f.throw.assert_not_called()
		return s, caught.exception


class TestARefusalInsideTheInsertTheWholeAttemptOnceMore(Case):
	def test_refused_at_the_series_read_one_rollback_and_one_lot_from_a_new_document(self):
		# the measured case (1213: two creators for two different Work Orders) and the measured 1020 on the
		# naming series' row with snapshot isolation on
		for error in (DEADLOCK, SERIES_CHANGED):
			with self.subTest(error=error[0]):
				s, out = self.created(inserts=[at_the_insert(as_frappe_raises(error))])
				self.assertEqual(s.statements, [*REFUSED_AT_THE_SERIES, *LOOKS, SERIES, ROW])
				self.assertEqual(s.rollbacks, [{}])  # once, the whole transaction, no savepoint
				first, second = s.docs  # a NEW document for the second attempt
				self.assertIsNot(first, second)
				self.assertIsNone(first.inserted)
				self.assertIsNone(first.name)
				self.assertEqual(s.stored, ["LOTE-NEW-2"])  # exactly one Lot
				# what a first-attempt success gives: the name of the record that was inserted
				self.assertEqual(out, {"name": "LOTE-NEW-2", "level": "1"})

	def test_refused_at_the_row_the_half_inserted_document_is_dropped(self):
		# the first document already had its name and its number when the database refused the row
		s, out = self.created(inserts=[at_the_insert(as_frappe_raises(DEADLOCK), at="row")])
		self.assertEqual(s.statements, [*LOOKS, SERIES, ROW, "rollback", *LOOKS, SERIES, ROW])
		first, second = s.docs
		self.assertEqual((first.name, first.inserted), ("LOTE-NEW-1", None))
		self.assertEqual(out, {"name": "LOTE-NEW-2", "level": "1"})
		self.assertEqual(s.stored, ["LOTE-NEW-2"])

	def test_the_second_document_is_built_as_the_first_was(self):
		def fields(doc):
			return (
				doc.custom_batch_level,
				doc.is_group,
				doc.work_order_ref,
				doc.item_to_manufacture,
				doc.company,
			)

		plain, _out = self.created()
		s, _out = self.created(inserts=[at_the_insert(as_frappe_raises(DEADLOCK))])
		self.assertEqual(fields(s.docs[1]), fields(plain.docs[0]))
		self.assertEqual(fields(s.docs[1])[:3], ("1", 1, WO))

	def test_the_second_attempt_locks_and_looks_before_it_inserts(self):
		s, _out = self.created(inserts=[at_the_insert(as_frappe_raises(DEADLOCK))])
		lock, new = ("lock", "Work Order", WO), ("new", "Batch AMB")
		series = ("lock", "Series", frappes_key())  # TASKS-437 item D.1
		# TASKS-446 item B.2: the new document (for its series' key), its series row, then the Work Order's row
		self.assertEqual(s.events, [new, series, lock, ("rollback",), new, series, lock])
		self.assertEqual(s.sequence, 2)

	def test_the_work_order_is_judged_again_and_the_lot_carries_the_second_read(self):
		error = as_frappe_raises(DEADLOCK)
		s, sentence, _keywords = self.refused(
			inserts=[at_the_insert(error)], second_row={"docstatus": 2, "status": "Cancelled"}
		)
		self.assertEqual(sentence, f"Work Order {WO} is cancelled: no Lot is created from it.")
		self.assertEqual(s.statements, [*REFUSED_AT_THE_SERIES, "series FOR UPDATE", "row FOR UPDATE"])
		# TASKS-446 item B.2: the second attempt built its document before it read the row; not inserted
		self.assertEqual((len(s.docs), s.stored), (2, []))
		s, _out = self.created(inserts=[at_the_insert(error)], second_row={"production_item": "0999"})
		self.assertEqual(s.docs[1].item_to_manufacture, "0999")

	def test_a_lot_the_second_attempt_finds_after_a_conflict_is_not_named(self):
		# another creator made the Lot of this Work Order between the two attempts. TASKS-450 item D.2 (decision 590
		# d): until then it was named here; after a refusal of the database the answer is only "press again"
		error = as_frappe_raises(DEADLOCK)
		s, sentence, keywords = self.refused(inserts=[at_the_insert(error)], under_lock="LOTE-FIRST")
		self.assertEqual(sentence, NO_LOT.format(WO))
		self.assertEqual(keywords, {"title": NO_LOT_TITLE})
		self.assertNotIn("LOTE-FIRST", sentence)
		# the second attempt ends as a refused one: rolled back too
		self.assertEqual(s.statements, [*REFUSED_AT_THE_SERIES, *LOOKS, "rollback"])
		# TASKS-437 item D.1: the second attempt's document is built before its look, and dropped
		self.assertEqual((len(s.docs), s.stored, s.rollbacks), (2, [], [{}, {}]))

	def test_the_count_is_read_before_the_first_locking_read(self):
		# the failed insert has raised Frappe's count (series update, fence, row): what counts is before
		with WholeAttemptSite(inserts=[at_the_insert(as_frappe_raises(DEADLOCK), at="row")]) as s:
			s.on_lock = lambda site_: setattr(site_.f.db, "transaction_writes", 7)
			out = bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(out, {"name": "LOTE-NEW-2", "level": "1"})


class TestRefusedAgainAtTheSecondAttempt(Case):
	def test_the_sentence_that_names_no_lot_no_lot_and_no_third_attempt(self):
		for first in (DEADLOCK, SERIES_CHANGED):
			for second in (DEADLOCK, SERIES_CHANGED):
				for at in ("series", "row"):
					with self.subTest(first=first[0], second=second[0], at=at):
						# the database would let a third insert pass: none is made
						s, sentence, keywords = self.refused(
							inserts=[
								at_the_insert(as_frappe_raises(first)),
								at_the_insert(as_frappe_raises(second), at=at),
								at_the_insert(),
							]
						)
						self.assertEqual(sentence, NO_LOT.format(WO))
						self.assertEqual(keywords, {"title": NO_LOT_TITLE})
						s.f.throw.assert_called_once()
						for word in ("1020", "1213", "Deadlock", "Record has changed", "LOTE-"):
							self.assertNotIn(word, sentence)
						self.assertEqual((len(s.docs), s.sequence, s.stored), (2, 2, []))
						again = [*LOOKS, SERIES] if at == "series" else [*LOOKS, SERIES, ROW]
						self.assertEqual(s.statements, [*REFUSED_AT_THE_SERIES, *again, "rollback"])
						self.assertEqual(s.rollbacks, [{}, {}])

	def test_a_database_that_refuses_every_insert_is_asked_twice(self):
		s, sentence, _keywords = self.refused(inserts=[at_the_insert(as_frappe_raises(DEADLOCK))] * 9)
		self.assertEqual(sentence, NO_LOT.format(WO))
		self.assertEqual(s.statements, [*REFUSED_AT_THE_SERIES, *REFUSED_AT_THE_SERIES])

	def test_the_first_refusal_at_the_insert_the_second_at_a_locking_read_and_the_other_way_round(self):
		error = as_frappe_raises(DEADLOCK)
		s, sentence, _keywords = self.refused(inserts=[at_the_insert(error)], refused=(None, "look"))
		self.assertEqual(sentence, NO_LOT.format(WO))
		# TASKS-448 item C.1: no plain look after the refused look
		self.assertEqual(s.statements, [*REFUSED_AT_THE_SERIES, *LOOKS, "rollback"])
		# TASKS-437 item D.1: each attempt builds its document before its look; none is stored
		self.assertEqual((len(s.docs), s.stored), (2, []))
		# the first attempt's document (refused at its look) is never inserted: the plan of the 2nd applies
		s, sentence, _keywords = self.refused(
			inserts=[at_the_insert(), at_the_insert(error)], refused=("look",)
		)
		self.assertEqual(sentence, NO_LOT.format(WO))
		self.assertEqual(s.statements, [*LOOKS, "rollback", *REFUSED_AT_THE_SERIES])
		self.assertEqual((len(s.docs), s.stored), (2, []))

	def test_a_lot_a_plain_look_of_the_second_attempt_would_see_is_not_named(self):
		# TASKS-448 item C.1 (decision 578): the second attempt is the same code as the first: its refused look is
		# followed by NO plain look; only "press again"
		with WholeAttemptSite(
			inserts=[at_the_insert(as_frappe_raises(DEADLOCK))], refused=(None, "look")
		) as s:
			s.plain = "LOTE-FIRST"
			with self.assertRaises(Refused):
				bam.create_hierarchy_record("1", work_order=WO)
			self.assertEqual(s.f.throw.call_args.args[0], NO_LOT)
		self.assertEqual(s.statements, [*REFUSED_AT_THE_SERIES, *LOOKS, "rollback"])


class TestNoSecondAttemptWhenItIsNotSafe(Case):
	def test_earlier_writes_the_insert_s_error_is_handed_on_as_it_is(self):
		# the database has undone the caller's writes with the rest: it must see the real error
		for writes in (1, 2, 200):
			for at in ("series", "row"):
				with self.subTest(writes=writes, at=at):
					error = as_frappe_raises(DEADLOCK)
					s, caught = self.raised(CONFLICT, inserts=[at_the_insert(error, at=at)], writes=writes)
					self.assertIs(caught, error)
					self.assertIsNone(caught.__context__)  # not wrapped, not raised from another error
					self.assertEqual((len(s.docs), s.sequence, s.rollbacks, s.stored), (1, 1, [], []))
					self.assertNotIn("look", s.statements)

	def test_a_count_that_cannot_be_read_the_same(self):
		for writes in (..., None, "0", "", 0.0, False, True, -1, [], mock.Mock()):
			with self.subTest(writes=repr(writes)):
				error = as_frappe_raises(SERIES_CHANGED)
				s, caught = self.raised(CONFLICT, inserts=[at_the_insert(error)], writes=writes)
				self.assertIs(caught, error)
				self.assertEqual((len(s.docs), s.rollbacks), (1, []))

	def test_transaction_control_switched_off_the_same(self):
		# inside a `doc_events` hook Frappe raises the switch: `frappe.db.rollback` would only warn there
		for control in (1, 2, ..., None, "0", 0.0, False, True, mock.Mock()):
			with self.subTest(control=repr(control)):
				error = as_frappe_raises(DEADLOCK)
				s, caught = self.raised(CONFLICT, inserts=[at_the_insert(error)], control=control)
				self.assertIs(caught, error)
				self.assertEqual((len(s.docs), s.rollbacks), (1, []))
				# and a refused locking read there: the sentence that names no Lot, as with earlier writes
				s, sentence, _keywords = self.refused(refused=("look", None), control=control)
				self.assertEqual(sentence, NO_LOT.format(WO))
				self.assertEqual((s.statements, s.rollbacks, s.stored), (LOOKS, [], []))
				self.assertEqual(len(s.docs), 1)  # built before the look (TASKS-437 item D.1), not inserted

	def test_a_database_object_without_a_rollback(self):
		with site() as f:
			f.db = mock.Mock(spec=["_disable_transaction_control", "transaction_writes"])
			f.db._disable_transaction_control = 0
			self.assertIs(bam._transaction_control_is_ours(), False)
			f.db = mock.Mock(_disable_transaction_control=0)
			self.assertIs(bam._transaction_control_is_ours(), True)
			for db in (None, object()):
				f.db = db
				self.assertIs(bam._transaction_control_is_ours(), False)

	def test_a_lot_a_plain_look_would_see_is_never_named(self):
		# TASKS-448 item C.1 (decision 578): until then the plain look named "LOTE-FIRST" here and nothing was tried
		# again. Now: not safe (earlier writes), "press again"; safe, the whole attempt again, under lock
		s, sentence, keywords = self.refused(refused=("look",), plain="LOTE-FIRST", writes=3)
		self.assertEqual((sentence, keywords), (NO_LOT, {"title": NO_LOT_TITLE}))
		self.assertEqual((s.statements, s.rollbacks, s.stored), (LOOKS, [], []))
		self.assertEqual(len(s.docs), 1)  # built before the look (TASKS-437 item D.1), not inserted
		s, out = self.created(refused=("look",), plain="LOTE-FIRST", writes=0)
		self.assertEqual(out, {"name": "LOTE-NEW-2", "level": "1"})  # the second attempt's document
		self.assertEqual(s.statements[: len(LOOKS) + 1], [*LOOKS, "rollback"])
		self.assertNotIn("look", s.statements)

	def test_without_an_error_nothing_is_rolled_back(self):
		for writes in (0, 5, ...):
			with self.subTest(writes=writes):
				s, out = self.created(writes=writes, log=[EARLIER])
				self.assertEqual(out, {"name": "LOTE-NEW-1", "level": "1"})
				self.assertEqual((s.statements, s.rollbacks), ([*LOOKS, SERIES, ROW], []))
				self.assertEqual(s.f.local.message_log, [EARLIER])


class TestEveryOtherErrorIsHandedOnAsItIs(Case):
	def others(self):
		return (
			Refused("the fence, or another validation of the insert"),
			Denied("no permission to create a lot record"),
			as_frappe_raises((1205, "Lock wait timeout exceeded; try restarting transaction"), kind=TIMEOUT),
			pymysql.err.OperationalError(2013, "Lost connection to MySQL server during query"),
			RuntimeError("other"),
		)

	def test_at_the_first_insert(self):
		for error in self.others():
			for at in ("series", "row"):
				with self.subTest(error=type(error).__name__, at=at):
					s, caught = self.raised(type(error), inserts=[at_the_insert(error, at=at)], log=[EARLIER])
					self.assertIs(caught, error)
					self.assertEqual((len(s.docs), s.sequence, s.rollbacks), (1, 1, []))
					self.assertEqual(s.f.local.message_log, [EARLIER])

	def test_at_the_second_insert(self):
		for error in self.others():
			with self.subTest(error=type(error).__name__):
				s, caught = self.raised(
					type(error),
					inserts=[
						at_the_insert(as_frappe_raises(DEADLOCK)),
						at_the_insert(error, says=["second"]),
					],
				)
				self.assertIs(caught, error)
				self.assertEqual(
					(len(s.docs), s.sequence, s.rollbacks), (2, 2, [{}])
				)  # no third, no rollback
				# what that insert said goes with its error, as at a first attempt
				self.assertEqual(s.f.local.message_log, [{"message": "second"}])

	def test_the_timeout_class_is_not_the_class_caught(self):
		self.assertFalse(issubclass(TIMEOUT, CONFLICT) or issubclass(CONFLICT, TIMEOUT))
		with WholeAttemptSite():
			self.assertEqual(bam._conflict_errors(), (CONFLICT,))

	def test_the_attempt_s_own_signal_never_leaves_the_creator(self):
		for kind in (CONFLICT, real_frappe.ValidationError):
			self.assertFalse(issubclass(bam._NoLotThisAttempt, kind))
		for kw in (
			{"inserts": [at_the_insert(as_frappe_raises(DEADLOCK))] * 2},
			{"refused": ("look", "look")},
			{"refused": ("look",), "writes": 1},
		):
			with self.subTest(kw=sorted(kw)):
				self.refused(**kw)  # ends with the refusal, not with the signal


class TestWhatTheFailedAttemptSaid(Case):
	def test_its_messages_are_not_left_in_the_log_and_the_earlier_ones_stay(self):
		for at in ("series", "row"):
			with self.subTest(at=at):
				s, out = self.created(
					inserts=[at_the_insert(as_frappe_raises(DEADLOCK), at=at, says=["first", "first again"])],
					log=[EARLIER],
				)
				self.assertEqual(out["name"], "LOTE-NEW-2")
				self.assertEqual(s.f.local.message_log, [EARLIER])
				self.assertIs(s.f.local.message_log[0], EARLIER)

	def test_what_the_second_attempt_says_is_what_a_first_attempt_would_have_said(self):
		plain, _out = self.created(inserts=[at_the_insert(says=["Lot made"])], log=[EARLIER])
		s, _out = self.created(
			inserts=[
				at_the_insert(as_frappe_raises(DEADLOCK), says=["Lot made"]),
				at_the_insert(says=["Lot made"]),
			],
			log=[EARLIER],
		)
		self.assertEqual(s.f.local.message_log, plain.f.local.message_log)
		self.assertEqual(s.f.local.message_log, [EARLIER, {"message": "Lot made"}])

	def test_refused_twice_neither_attempt_s_messages_stay(self):
		s, sentence, _keywords = self.refused(
			inserts=[
				at_the_insert(as_frappe_raises(DEADLOCK), says=["first"]),
				at_the_insert(as_frappe_raises(DEADLOCK), at="row", says=["second"]),
			],
			log=[EARLIER],
		)
		self.assertEqual(sentence, NO_LOT.format(WO))
		self.assertEqual(s.f.local.message_log, [EARLIER])  # the refusal itself is the fake's `throw`

	def test_earlier_writes_the_log_is_left_as_the_error_found_it(self):
		error = as_frappe_raises(DEADLOCK)
		s, _caught = self.raised(
			CONFLICT, inserts=[at_the_insert(error, says=["first"])], writes=1, log=[EARLIER]
		)
		self.assertEqual(s.f.local.message_log, [EARLIER, {"message": "first"}])

	def test_entries_are_told_apart_by_identity_not_by_what_they_say(self):
		earlier, same_words = {"message": "x"}, {"message": "x"}
		with site() as f:
			f.local.message_log = [earlier]
			before = bam._messages_now()
			f.local.message_log.append(same_words)
			f.local.message_log.append({"message": "y"})
			bam._forget_messages_since(before)
			self.assertEqual(len(f.local.message_log), 1)
			self.assertIs(f.local.message_log[0], earlier)
			# Frappe replaces the list at `clear_last_message`: an earlier entry that is gone stays gone
			f.local.message_log = [same_words]
			bam._forget_messages_since(before)
			self.assertEqual(f.local.message_log, [])

	def test_nothing_added_the_list_is_not_replaced_and_no_list_is_no_error(self):
		with site() as f:
			log = f.local.message_log = [EARLIER]
			bam._forget_messages_since(bam._messages_now())
			self.assertIs(f.local.message_log, log)
			bam._forget_messages_since(None)
			self.assertIs(f.local.message_log, log)
			f.local.message_log = mock.Mock(name="no list")
			self.assertIsNone(bam._messages_now())
			bam._forget_messages_since([EARLIER])  # nothing to do, nothing raised
			del f.local
			f.local = None
			self.assertIsNone(bam._messages_now())


class TestWhatTheFrameworkDoesAtARollback(unittest.TestCase):
	"""What the second attempt rests on, read from and run against Frappe 16.17.5's own code (no database:
	`Database.rollback` is run on a stand-in that records the statements)."""

	def setUp(self):
		try:
			from frappe.database import database as dbmod
			from frappe.model import document, naming
			from frappe.utils import CallbackManager
		except Exception as error:
			self.skipTest(f"frappe cannot be imported: {error}")
		self.dbmod, self.naming, self.document, self.callbacks = dbmod, naming, document, CallbackManager

	def database(self, control=0):
		db = mock.Mock(spec=["sql", "begin", "value_cache", "_disable_transaction_control"])
		db._disable_transaction_control = control
		db.value_cache = {"cached": 1}
		self.ran = []
		for queue in ("before_commit", "after_commit", "before_rollback", "after_rollback"):
			manager = self.callbacks()
			manager.add(lambda queue=queue: self.ran.append(queue))
			setattr(db, queue, manager)
		db.sql.side_effect = lambda query: self.ran.append(query)
		db.begin.side_effect = lambda: self.ran.append("begin")
		return db

	def test_a_rollback_drops_the_commit_queues_runs_the_rollback_queues_and_begins_again(self):
		db = self.database()
		self.dbmod.Database.rollback(db)
		# the callbacks queued for the commit are dropped unrun; those for a rollback run, around the statement
		self.assertEqual(self.ran, ["before_rollback", "rollback", "begin", "after_rollback"])
		self.assertEqual(db.value_cache, {})
		for queue in ("before_commit", "after_commit", "before_rollback", "after_rollback"):
			self.assertEqual(len(getattr(db, queue)._functions), 0, queue)

	def test_the_count_of_writes_goes_to_0_with_the_statement(self):
		source = inspect.getsource(self.dbmod.Database.check_transaction_status)
		self.assertIn("if query_type in COMMIT_OR_ROLLBACK:\n\t\t\tself.transaction_writes = 0", source)
		self.assertIn("rollback", self.dbmod.COMMIT_OR_ROLLBACK)

	def test_with_transaction_control_off_it_only_warns(self):
		db = self.database(control=1)
		with warnings.catch_warnings(record=True) as caught:
			warnings.simplefilter("always")
			self.dbmod.Database.rollback(db)
		self.assertEqual(self.ran, [])  # no statement, no queue touched
		self.assertEqual(db.value_cache, {"cached": 1})
		self.assertEqual(len(caught), 1)

	def test_the_switch_is_an_integer_0_on_a_new_connection_and_raised_around_a_hook(self):
		self.assertIn(
			"self._disable_transaction_control = 0", inspect.getsource(self.dbmod.Database.__init__)
		)
		hooks = inspect.getsource(self.document.Document.hook)
		self.assertIn("frappe.db._disable_transaction_control += 1", hooks)
		self.assertIn("frappe.db._disable_transaction_control -= 1", hooks)

	def test_it_does_not_touch_the_message_log_or_the_flags(self):
		# why the creator takes the failed attempt's messages out itself
		source = inspect.getsource(self.dbmod.Database.rollback)
		for name in ("message_log", "flags", "document_cache", "local"):
			self.assertNotIn(name, source)

	def test_the_naming_series_is_read_under_lock_inside_the_insert(self):
		# where the measured 1213 and 1020 were raised: a locking read on `tabSeries`, in `set_new_name`
		self.assertIn(".for_update()", inspect.getsource(self.naming.getseries))
		insert = inspect.getsource(self.document.Document.insert)
		self.assertLess(insert.index("self.set_new_name("), insert.index("self.db_insert("))


class TestOnlyTheCreatorEndsATransaction(unittest.TestCase):
	def test_the_rollback_stands_behind_the_condition_and_nowhere_else_in_the_hierarchy_code(self):
		# TASKS-438 item E.3: the creator's two rollbacks are the shared `_once_more_after_a_conflict`'s, which
		# the creator calls with its condition; the creator itself ends no transaction
		creator = inspect.getsource(bam.create_lot_from_work_order).split('"""')[2]
		self.assertNotIn("frappe.db.rollback", creator)
		self.assertNotIn("frappe.db.commit", creator)
		self.assertEqual(creator.count("_once_more_after_a_conflict("), 1)
		self.assertIn("may_try_again,\n", creator.split("_once_more_after_a_conflict(")[1])
		shared = inspect.getsource(bam._once_more_after_a_conflict).split('"""')[2]
		self.assertEqual(shared.count("frappe.db.rollback()"), 2)
		# the first rollback only after the condition was asked
		self.assertNotIn(
			"frappe.db.rollback(",
			shared.split("if not _ends_an_attempt(error, kinds) or not may_try_again:")[0],
		)
		self.assertLess(
			shared.index("or not may_try_again:\n            raise"), shared.index("frappe.db.rollback(")
		)
		self.assertNotIn("commit(", shared)
		for fn in (bam._attempt_lot_from_work_order, bam.create_hierarchy_record, bam.lot_of_work_order):
			code = inspect.getsource(fn).split('"""')[2]
			self.assertNotIn("rollback", code, fn.__name__)
			self.assertNotIn("commit(", code, fn.__name__)

	def test_the_creator_has_one_caller(self):
		callers = [
			name
			for name, fn in inspect.getmembers(bam, inspect.isfunction)
			if fn.__module__ == bam.__name__
			and name != "create_lot_from_work_order"
			and "create_lot_from_work_order(" in inspect.getsource(fn).split('"""')[-1]
		]
		self.assertEqual(callers, ["create_hierarchy_record"])
		# and that caller does nothing before it but judge the level
		code = inspect.getsource(bam.create_hierarchy_record).split('"""')[2]
		before = code.split("create_lot_from_work_order(")[0]
		for word in ("frappe.db", "get_doc", "savepoint", ".save(", ".insert(", "enqueue"):
			self.assertNotIn(word, before)


if __name__ == "__main__":
	unittest.main()
