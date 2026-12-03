# TASKS-448 item C.3 (decision 584), lot app, DB-free: the conversion of a refusal of the database (1213, or 1020
# with snapshot isolation on) into ONE sentence at EVERY insert of a lot record, not only at the insert of a Lot that
# names a Work Order (TASKS-446 item B.3).
#
# Where such a refusal can arise at an insert, and how it is caught now:
#   * Frappe's naming (`getseries`, a locking read of the naming series' row, right after `before_insert`): the row
#     is now taken by the insert's own hook first (`_lock_the_series_row_at_the_insert`, or the Work Order check of
#     A3, which took it already), where a refusal is converted; Frappe then reads a row this request holds;
#   * the parent's group flag (`batch_amb_after_insert`, an UPDATE of the parent's row): converted there;
#   * the sibling titles' locking read (`compose_title` at `before_save`): converted there;
#   * the golden number fence (a Lot only): converted since TASKS-427 A.8, with no plain look since TASKS-448 C.1.
# The conversion is Frappe's validation refusal (HTTP 417) with the insert's sentence, marked
# (`REFUSED_BY_THE_DATABASE`) and raised from the database's error. No retry inside a hook. The callers that make a
# whole attempt once more (the hierarchy button's child, "Duplicate Batch", the creator) read the mark and make it
# once more, as they did for the raw error; when that is not safe the marked refusal goes to the user as it is,
# with no Error Log row.
#
# Run: python -m unittest amb_w_spc.tests.test_conversion_at_every_insert_448   (no site needed)

import unittest
from unittest import mock

import frappe as real_frappe

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_child_and_copy_once_more_438 import (
	NO_CHILD,
	NO_COPY,
	ROW,
	SERIES,
	SERIES_CHANGED,
	ConflictWorld,
	by_the_button,
)
from amb_w_spc.tests.test_child_copy_is_a_sibling_427 import sub_lot, tree
from amb_w_spc.tests.test_child_rules_at_insert_426 import lot
from amb_w_spc.tests.test_fence_and_index_427 import CONFLICT, DEADLOCK, TIMEOUT, as_frappe_raises
from amb_w_spc.tests.test_lot_quality import Refused

PRESS_AGAIN = "Another lot record was being created at the same moment; press again."
SAVE_AGAIN = "Another lot record was being saved or created at the same moment; save again."
TITLE = "No record was created"
HOOK_SERIES = "hook: series row FOR UPDATE"


class World(ConflictWorld):
	"""The insert tests' world, where the hook's own lock of the naming series' row is a statement too
	(`series`: for the 1st, 2nd, ... such lock, the error it gets, or None), and the parent's group flag write
	(`group_flag`) and the sibling titles' read (`titles`) can be refused the same way."""

	def __init__(self, *lots, series=(), group_flag=(), titles=(), **kw):
		super().__init__(*lots, **kw)
		self.plans = {"series": list(series), "group flag": list(group_flag), "titles": list(titles)}
		self.seen = {"series": 0, "group flag": 0, "titles": 0}
		set_value = self.f.db.set_value.side_effect

		def refused_set_value(doctype, name, fieldname, value):
			if fieldname == "is_group":
				self.statements.append("parent's group flag")
				self.refuse("group flag")
			return set_value(doctype, name, fieldname, value)

		self.f.db.set_value.side_effect = refused_set_value

	def refuse(self, what):
		self.seen[what] += 1
		plan = self.plans[what]
		error = plan[self.seen[what] - 1] if self.seen[what] <= len(plan) else None
		if error is not None:
			self.f.local.message_log.append({"message": f"left by the refused {what}"})
			raise error

	def lock_series(self, doc):
		self.statements.append(HOOK_SERIES)
		self.refuse("series")
		return "LOTE-26-49-"

	def sql(self, query, values=None, **kwargs):
		if "title" in query:
			self.statements.append("titles FOR UPDATE")
			self.refuse("titles")
		return super().sql(query, values, **kwargs)

	def __enter__(self):
		super().__enter__()
		self.patch = mock.patch.object(bam, "_lock_the_naming_series_row", side_effect=self.lock_series)
		self.patch.__enter__()
		return self

	def __exit__(self, *exc):
		self.patch.__exit__(*exc)
		return super().__exit__(*exc)


def refusal(error=DEADLOCK):
	return as_frappe_raises(error)


def plain_insert(world, **fields):
	"""An insert by any path that makes no attempt of its own (the form, REST, a Data Import, another app)."""
	return world.new(**fields).insert()


def a_new_sub_lot(**more):
	row = sub_lot("ignored", 3, **more)
	row.pop("name")
	row.pop("title")
	row.pop("batch_id")
	return row


def a_new_container(**more):
	row = lot("ignored", "3", "SUB-1", **more)
	row.pop("name")
	row.pop("title")
	return row


def a_lot_without_a_work_order(**more):
	row = lot(
		"ignored", work_order_ref=None, custom_golden_number=None, custom_generated_batch_name=None, **more
	)
	row.pop("name")
	row.pop("title")
	return row


class TestAPlainInsertGetsTheSentence(unittest.TestCase):
	"""No attempt is made again by the insert itself: the sentence, marked, from the database's error."""

	def outcome(self, fields, mark_migrated=False, **kw):
		with World(*tree(), **kw) as world:
			doc = world.new(**fields)
			doc.__dict__["is_new"] = lambda: True  # Frappe's `is_new` during an insert
			if mark_migrated:
				doc.flags[bam.MIGRATED_LOT_FLAG] = True
			with self.assertRaises(Refused) as caught:
				doc.insert()
			return world, caught.exception

	def assert_converted(self, world, raised, error):
		self.assertEqual(world.f.throw.call_args.args, (PRESS_AGAIN,))
		self.assertEqual(world.f.throw.call_args.kwargs, {"title": TITLE})
		world.f.throw.assert_called_once()
		self.assertTrue(bam._refused_by_the_database(raised))
		self.assertIs(raised.__cause__, error)
		self.assertNotIsInstance(raised, CONFLICT)
		world.f.db.rollback.assert_not_called()  # no retry inside a hook
		world.f.log_error.assert_not_called()
		self.assertEqual(world.f.local.message_log, [])  # what the refused statement left is taken out

	def test_at_the_series_row_of_a_sub_lot_a_container_a_lot_with_no_work_order_and_a_migrated_lot(self):
		cases = {
			"Sub-lot": (a_new_sub_lot(), False),
			"Container": (a_new_container(), False),
			"Lot with no Work Order": (a_lot_without_a_work_order(item_to_manufacture=None), False),
			"marked migrated Lot": (
				a_lot_without_a_work_order(custom_batch_origin="Migrated", item_to_manufacture=None),
				True,
			),
		}
		for what, (fields, migrated) in cases.items():
			for code in (DEADLOCK, SERIES_CHANGED):
				with self.subTest(what=what, error=code[0]):
					error = refusal(code)
					world, raised = self.outcome(fields, mark_migrated=migrated, series=[error])
					self.assert_converted(world, raised, error)
					self.assertEqual(world.statements[-1], HOOK_SERIES)  # before Frappe's naming
					self.assertEqual(world.attempts, 0)  # no name was taken

	def test_at_the_parents_group_flag(self):
		error = refusal(SERIES_CHANGED)
		world, raised = self.outcome(a_new_container(), group_flag=[error])
		self.assert_converted(world, raised, error)
		self.assertEqual(world.statements[-1], "parent's group flag")

	def test_at_the_sibling_titles(self):
		error = refusal()
		world, raised = self.outcome(a_new_sub_lot(), titles=[error])
		self.assert_converted(world, raised, error)
		self.assertEqual(world.statements[-1], "titles FOR UPDATE")

	def test_at_the_sibling_titles_of_a_stored_record_save_again(self):
		error = refusal()
		with World(*tree(), titles=[error]) as world:
			doc = world.new(**dict(world.lots["SUB-2"], title=None))
			with self.assertRaises(Refused) as caught:
				bam.compose_title(doc)  # a stored record: `is_new` is not true
		self.assertEqual(world.f.throw.call_args.args, (SAVE_AGAIN,))
		self.assertIs(caught.exception.__cause__, error)

	def test_the_series_row_is_taken_in_the_hook_before_frappes_naming(self):
		with World(*tree()) as world:
			plain_insert(world, **a_new_container())
		self.assertEqual(world.statements[:2], [HOOK_SERIES, SERIES])
		self.assertIn("parent's group flag", world.statements)

	def test_a_lock_wait_that_ran_out_and_other_errors_are_handed_on_as_they_are(self):
		for error in (
			as_frappe_raises((1205, "Lock wait timeout exceeded"), kind=TIMEOUT),
			RuntimeError("x"),
		):
			for where in ("series", "group_flag", "titles"):
				with (
					self.subTest(error=type(error).__name__, where=where),
					World(*tree(), **{where: [error]}) as w,
				):
					with self.assertRaises(type(error)) as caught:
						plain_insert(w, **a_new_container())
					self.assertIs(caught.exception, error)
					w.f.throw.assert_not_called()


class TestTheAttemptIsMadeOnceMoreAsForTheRawError(unittest.TestCase):
	"""The hierarchy button's child and "Duplicate Batch" make their WHOLE attempt once more after the hook's
	conversion, as after the raw error (TASKS-438 item E.3)."""

	def made(self, run, **kw):
		with World(*tree(), **kw) as world:
			before = set(world.lots)
			name = run()
			# the one sentence the hook's conversion threw, caught by the attempt's caller, which made the attempt
			# again; its message was taken out of the log
			# (this world's documents have no `is_new`, so the sibling titles' conversion says "save again" here)
			world.f.throw.assert_called_once()
			self.assertIn(world.f.throw.call_args.args[0], (PRESS_AGAIN, SAVE_AGAIN))
			world.f.log_error.assert_not_called()
		return world, name, sorted(set(world.lots) - before)

	def test_the_buttons_sub_lot_and_container_at_each_place(self):
		for level in ("2", "3"):
			for where in ("series", "group_flag", "titles"):
				if (level, where) == ("2", "group_flag"):
					continue  # the Lot above is a group already in this tree
				with self.subTest(level=level, where=where):
					world, name, new = self.made(
						lambda level=level: by_the_button(level), **{where: [refusal()]}
					)
					self.assertEqual(new, [name])
					self.assertEqual(world.rollbacks, [{}])  # once, then the second attempt
					self.assertEqual(world.f.local.message_log, [])

	def test_duplicate_batch_of_a_sub_lot_and_of_a_lot(self):
		for source in ("SUB-1", "LOT-1"):
			with self.subTest(source=source):
				world, name, new = self.made(
					lambda source=source: bam.duplicate_batch(source), series=[refusal()]
				)
				self.assertEqual(new, [name])
				self.assertEqual(world.rollbacks, [{}])
				self.assertEqual(world.statements.count(HOOK_SERIES), 2)

	def test_refused_twice_the_callers_own_sentence_no_error_log_row(self):
		for run, sentence in (
			(lambda: by_the_button("3"), NO_CHILD.format("Container", "SUB-1")),
			(lambda: bam.duplicate_batch("SUB-1"), NO_COPY.format("SUB-1")),
			(lambda: bam.duplicate_batch("LOT-1"), NO_COPY.format("LOT-1")),
		):
			with self.subTest(sentence=sentence), World(*tree(), series=[refusal(), refusal()]) as world:
				with self.assertRaises(Refused):
					run()
				self.assertEqual(world.f.throw.call_args.args[0], sentence)
				self.assertEqual(world.rollbacks, [{}, {}])
				world.f.log_error.assert_not_called()

	def test_not_safe_to_try_again_the_marked_refusal_as_it_is_no_error_log_row(self):
		for run in (
			lambda: by_the_button("3"),
			lambda: bam.duplicate_batch("SUB-1"),
			lambda: bam.duplicate_batch("LOT-1"),
		):
			with World(*tree(), series=[refusal()], writes=1) as world:
				with self.assertRaises(Refused) as caught:
					run()
				self.assertTrue(bam._refused_by_the_database(caught.exception))
				self.assertEqual(world.f.throw.call_args.args[0], PRESS_AGAIN)
				world.f.throw.assert_called_once()
				world.f.db.rollback.assert_not_called()
				world.f.log_error.assert_not_called()


class TestTheCreator(unittest.TestCase):
	def test_a_conversion_inside_its_insert_ends_the_attempt_and_the_second_one_is_made(self):
		from amb_w_spc.tests.test_fence_and_index_427 import WO, TryAgainSite

		converted = Refused(PRESS_AGAIN)
		setattr(converted, bam.REFUSED_BY_THE_DATABASE, True)
		with TryAgainSite(refused=()) as s:
			s.child.insert = mock.Mock(side_effect=[converted, None])
			bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(s.child.insert.call_count, 2)
		self.assertIn("rollback", s.statements)
		# not safe: the insert is not wrapped, the refusal reaches the user as it is
		with TryAgainSite(refused=(), writes=1) as s:
			s.child.insert = mock.Mock(side_effect=converted)
			with self.assertRaises(Refused) as caught:
				bam.create_hierarchy_record("1", work_order=WO)
		self.assertIs(caught.exception, converted)
		self.assertNotIn("rollback", s.statements)

	def test_a_refusal_that_is_not_a_conversion_is_not_an_attempts_end(self):
		self.assertFalse(bam._ends_an_attempt(Refused("a rule"), (CONFLICT,)))
		self.assertTrue(bam._ends_an_attempt(as_frappe_raises(DEADLOCK), (CONFLICT,)))
		marked = Refused("x")
		setattr(marked, bam.REFUSED_BY_THE_DATABASE, True)
		self.assertTrue(bam._ends_an_attempt(marked, (CONFLICT,)))


class TestWithFrappesRealThrow(unittest.TestCase):
	def test_a_validation_refusal_http_417_marked_from_the_databases_error(self):
		saved = {key: getattr(real_frappe.local, key, None) for key in ("message_log", "flags", "lang")}
		real_frappe.local.message_log, real_frappe.local.flags, real_frappe.local.lang = (
			[],
			real_frappe._dict(),
			"en",
		)
		error = as_frappe_raises(SERIES_CHANGED)
		try:
			with (
				mock.patch.object(bam, "frappe", real_frappe),
				mock.patch.object(bam, "_", lambda s: s),
				mock.patch("frappe.utils.messages._", side_effect=lambda text, *a, **k: text),
				mock.patch("frappe.utils.html_utils.clean_html", side_effect=lambda text: text),
				mock.patch.object(bam, "_lock_the_naming_series_row", side_effect=error),
				self.assertRaises(real_frappe.ValidationError) as caught,
			):
				bam._lock_the_series_row_at_the_insert(object())
			self.assertEqual(caught.exception.http_status_code, 417)
			self.assertEqual(str(caught.exception), PRESS_AGAIN)
			self.assertTrue(bam._refused_by_the_database(caught.exception))
			self.assertIs(caught.exception.__cause__, error)
			self.assertEqual([e.get("message") for e in real_frappe.local.message_log], [PRESS_AGAIN])
		finally:
			for key, value in saved.items():
				setattr(real_frappe.local, key, value)


class TestTheBeforeInsertOrder(unittest.TestCase):
	def test_the_series_row_first_of_a_childs_locks_and_none_for_the_creators_own_insert(self):
		# TASKS-448 item C.4: the series row before the Lot's row (`carry_lots_work_order(..., lock_the_lot=True)`)
		import inspect

		hook = inspect.getsource(bam.batch_amb_before_insert).split('"""')[2]
		self.assertLess(
			hook.index("_lock_the_series_row_at_the_insert(doc)"),
			hook.index("carry_lots_work_order(doc, lock_the_lot=True)"),
		)
		check = inspect.getsource(bam._refuse_second_lot_at_insert).split('"""')[2]
		self.assertLess(
			check.index("names == [marked]"), check.index("_lock_the_series_row_at_the_insert(doc)")
		)

	def test_the_creators_lot_takes_nothing_in_the_hook(self):
		with World() as world:
			doc = world.new(custom_batch_level="1", work_order_ref="WO-TEST-001")
			doc.flags[bam.LOOKED_UNDER_LOCK_FLAG] = "WO-TEST-001"
			bam._refuse_second_lot_at_insert(doc)
		self.assertEqual(world.statements, [])


if __name__ == "__main__":
	unittest.main()
