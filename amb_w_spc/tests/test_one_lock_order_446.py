# TASKS-446 item B.2 (decision 569), lot app, DB-free: ONE lock order everywhere a Lot is judged against its Work
# Order: the naming series' row, then the Work Order's row(s), then the look. In the insert's own check
# (`_refuse_second_lot_at_insert`) and in the creator (`_attempt_lot_from_work_order`, both attempts).
#
# The deadlock of the review of TASKS-444 (finding 4): one transaction that inserts Lots for two Work Orders
# (`frappe.client.insert_many`, or a loop like the agent app's migration) against a button press or a plain insert
# for the second Work Order. The locks each request takes are recorded from the code itself (the fake site's
# events), and every interleaving of two such requests is played on exclusive row locks held to the end of the
# transaction (a lock already held by the same transaction is granted again, as InnoDB does). With the order of
# TASKS-444 (the Work Order's row first) the review's cycle is found; with this order there is none. Gap locks of
# the look and the row's own INSERT are not modelled: the two-session site run measures the database itself.
#
# Second read of TASKS-446, finding 1: the re-point at a SAVE (`_refuse_second_lot_at_save`, B.5). Frappe locks the
# record's OWN row before any hook (`Document._save` -> `check_if_latest` -> `load_doc_before_save`, `for_update`),
# so a save that then took the series row crossed the creator or an insert (series row first, a lot record's row
# last: its look under lock reaches it) and the first Sub-lot's insert (series row, then its parent's row). The save
# now takes no series row: own row, Work Order row(s), look. Here the look under lock also locks the lot records it
# reads (those that name its Work Order, any level) and an insert locks its own new row after its naming.
#
# Run: python -m unittest amb_w_spc.tests.test_one_lock_order_446   (no site needed)

import inspect
import unittest

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_hierarchy_button_425 import Site, frappes_key, work_order
from amb_w_spc.tests.test_one_lot_at_every_insert_444 import a_lot, by_rest, by_the_agent_app, inserted
from amb_w_spc.tests.test_work_order_at_a_save_446 import by_rest_update, saved, stored

WO_A, WO_B, WO_C = "WO-TEST-001", "WO-TEST-002", "WO-TEST-003"
SERIES = ("Series", frappes_key())


def orders():
	return {**work_order(name=WO_A), **work_order(name=WO_B), **work_order(name=WO_C)}


def locks_of(events):
	return [(event[1], event[2]) for event in events if event[0] == "lock"]


def naming(locks):
	"""Frappe's own naming at the insert (`getseries`): the series row again, under lock."""
	return [*locks, SERIES]


def plain_inserts(*work_orders, path=by_rest):
	"""The locks of ONE transaction that inserts a Lot per Work Order, in that order (insert_many; the agent's
	loop): for each, the insert's own check, then Frappe's naming."""
	taken = []
	for name in work_orders:
		with Site(work_orders=orders()) as s:
			inserted(a_lot(path, work_order_ref=name))
		taken += naming(locks_of(s.events))
	return taken


def button(name):
	"""The locks of a button press for `name` (the creator; its insert's check is not made twice)."""
	with Site(work_orders=orders()) as s:
		bam.create_hierarchy_record("1", work_order=name)
	return naming(locks_of(s.events))


def deadlocks(first, second):
	"""Every interleaving of two transactions on exclusive locks held to their end: the states where neither can
	go on before both have finished (a cycle). -> the list of such states (empty: no deadlock)."""
	found, seen, stack = [], set(), [(0, 0)]
	while stack:
		state = stack.pop()
		if state in seen:
			continue
		seen.add(state)
		steps = []
		for me, (mine, theirs) in enumerate(((first, second), (second, first))):
			at = state[me]
			if at == len(mine):
				continue
			held_by_other = set(theirs[: state[1 - me]]) if state[1 - me] < len(theirs) else set()
			if mine[at] in held_by_other:
				continue
			steps.append(tuple(at + 1 if i == me else state[i] for i in range(2)))
		if not steps and state != (len(first), len(second)):
			found.append(state)
		stack.extend(steps)
	return found


class TestTheOrderIsRecordedFromTheCode(unittest.TestCase):
	def test_the_insert_series_then_the_work_order(self):
		self.assertEqual(plain_inserts(WO_A), [SERIES, ("Work Order", WO_A), SERIES])

	def test_two_lots_in_one_transaction(self):
		self.assertEqual(
			plain_inserts(WO_A, WO_B),
			[SERIES, ("Work Order", WO_A), SERIES, SERIES, ("Work Order", WO_B), SERIES],
		)

	def test_the_button_series_then_the_work_order(self):
		self.assertEqual(button(WO_B), [SERIES, ("Work Order", WO_B), SERIES])

	def test_both_attempts_of_the_creator(self):
		code = inspect.getsource(bam._attempt_lot_from_work_order).split('"""')[2]
		self.assertLess(
			code.index("_lock_the_naming_series_row(lot)"), code.index('"Work Order", wo.get("name")')
		)
		hook = inspect.getsource(bam._refuse_second_lot_at_insert).split('"""')[2]
		self.assertLess(hook.index("_lock_the_naming_series_row(doc)"), hook.index('"Work Order", name'))


class TestTheDeadlockOfTheReview(unittest.TestCase):
	"""Review of TASKS-444, finding 4: T1 inserts Lots for WO_A then WO_B in one transaction; T2 is a button press
	or a plain insert for WO_B."""

	def test_the_model_finds_the_reviews_cycle_in_the_order_of_tasks_444(self):
		# the instrument: the order of TASKS-444 (Work Order's row, then series row) written out by hand
		old_t1 = [("Work Order", WO_A), SERIES, SERIES, ("Work Order", WO_B), SERIES, SERIES]
		old_t2 = [("Work Order", WO_B), SERIES, SERIES]
		self.assertTrue(deadlocks(old_t1, old_t2))

	def test_none_with_a_button_press_for_the_second_work_order(self):
		self.assertEqual(deadlocks(plain_inserts(WO_A, WO_B), button(WO_B)), [])

	def test_none_with_a_plain_insert_for_the_second_work_order(self):
		self.assertEqual(deadlocks(plain_inserts(WO_A, WO_B), plain_inserts(WO_B)), [])

	def test_none_with_the_agent_apps_loop(self):
		self.assertEqual(deadlocks(plain_inserts(WO_A, WO_B, path=by_the_agent_app), button(WO_B)), [])

	def test_none_between_two_multi_lot_transactions_in_opposite_orders(self):
		self.assertEqual(deadlocks(plain_inserts(WO_A, WO_B), plain_inserts(WO_B, WO_A)), [])


# ---- second read, finding 1: the save ------------------------------------------------------------------------
LOT_1, LOT_2 = "LOT-TEST-SAVE-1", "LOT-TEST-SAVE-2"  # stored Lots, being saved
PARENT, SUB = "LOT-TEST-PARENT", "LOT-TEST-PARENT-SUB"  # a stored Lot, and its first Sub-lot being inserted
NEW, NEW_2 = "LOT-TEST-NEW-1", "LOT-TEST-NEW-2"  # Lots being inserted


def row(name):
	return ("Batch AMB", name)


def looked(events, world):
	"""The locks of recorded events, where the look under lock ("lot of" a Work Order) also locks every lot record
	that names that Work Order in `world` ({record: its Work Order}, any level): a locking read locks what it
	reads, the record being saved included (the look leaves it out of its ANSWER only)."""
	taken = []
	for event in events:
		if event[0] == "lock":
			taken.append((event[1], event[2]))
		elif event[0] == "lot of":
			taken += [row(name) for name, named in sorted(world.items()) if named == event[1]]
	return taken


def a_save(lot, stored_on, to, world):
	"""A save re-pointing stored Lot `lot` from `stored_on` to `to` (REST update): its own row, which Frappe locks
	before the hook, then what the hook takes, recorded from the code."""
	with Site(work_orders=orders()) as s:
		saved(by_rest_update(stored(name=lot, work_order_ref=stored_on), work_order_ref=to))
	return [row(lot), *looked(s.events, world)]


def with_the_old_series_row(save):
	"""The instrument: the same save with the series row the rule took until this fix, right after its own row."""
	return [save[0], SERIES, *save[1:]]


def an_insert(*work_orders, world, new=(NEW, NEW_2), path=by_rest):
	"""One transaction inserting a Lot per Work Order: the insert's own check, Frappe's naming, the new row."""
	taken = []
	for name, made in zip(work_orders, new[: len(work_orders)], strict=True):
		with Site(work_orders=orders()) as s:
			inserted(a_lot(path, work_order_ref=name))
		taken += [*looked(s.events, world), SERIES, row(made)]
	return taken


def a_press(name, world):
	"""A button press for Work Order `name`: the creator, Frappe's naming, the new row."""
	with Site(work_orders=orders()) as s:
		bam.create_hierarchy_record("1", work_order=name)
	return [*looked(s.events, world), SERIES, row(NEW)]


def a_first_sub_lot(parent):
	"""The insert of the first Sub-lot of `parent` (by reading: no Lot check at level 2): Frappe's naming, the new
	row, then `batch_amb_after_insert` writes the parent's row (`is_group` 1)."""
	return [SERIES, row(SUB), row(parent)]


class TestTheSaveTakesNoSeriesRow(unittest.TestCase):
	def test_recorded_from_the_code(self):
		self.assertEqual(a_save(LOT_1, WO_A, WO_B, world={}), [row(LOT_1), ("Work Order", WO_B)])
		self.assertEqual(
			a_save(LOT_1, WO_A, WO_B, world={LOT_1: WO_A, LOT_2: WO_B}),
			[row(LOT_1), ("Work Order", WO_B), row(LOT_2)],
		)


class TestTheCyclesOfTheSecondRead(unittest.TestCase):
	"""(a) a save re-pointing LOT_1 away from WO_A against the creator or an insert for WO_A, whose look reaches
	LOT_1; (b) a save of PARENT against the insert of its first Sub-lot."""

	def test_the_model_finds_the_reviewers_cycles_with_the_series_row(self):
		# the reviewer's sequences, by hand
		self.assertTrue(
			deadlocks(
				[row(LOT_1), SERIES, ("Work Order", "WO-X")],
				[SERIES, ("Work Order", "WO-Y"), row(LOT_1), SERIES],
			)
		)
		world = {LOT_1: WO_A}
		old = with_the_old_series_row(a_save(LOT_1, WO_A, WO_B, world))
		self.assertTrue(deadlocks(old, a_press(WO_A, world)))
		self.assertTrue(deadlocks(old, an_insert(WO_A, world=world)))
		world = {PARENT: WO_A, SUB: WO_A}
		self.assertTrue(
			deadlocks(with_the_old_series_row(a_save(PARENT, WO_A, WO_B, world)), a_first_sub_lot(PARENT))
		)

	def test_a_none_against_the_work_order_it_leaves(self):
		world = {LOT_1: WO_A}
		save = a_save(LOT_1, WO_A, WO_B, world)
		self.assertIn(row(LOT_1), a_press(WO_A, world))  # the creator's look does reach the record
		for path in (by_rest, by_the_agent_app):
			with self.subTest(path=path.__name__):
				self.assertEqual(deadlocks(save, an_insert(WO_A, world=world, path=path)), [])
		self.assertEqual(deadlocks(save, a_press(WO_A, world)), [])

	def test_b_none_against_the_first_sub_lot(self):
		world = {PARENT: WO_A, SUB: WO_A}
		self.assertEqual(deadlocks(a_save(PARENT, WO_A, WO_B, world), a_first_sub_lot(PARENT)), [])


class TestNoNewCycle(unittest.TestCase):
	def test_none_against_the_work_order_it_points_to(self):
		# the save and the insert or creator for the same Work Order meet at its row
		world = {LOT_1: WO_A, NEW: WO_B}
		save = a_save(LOT_1, WO_A, WO_B, world)
		self.assertEqual(deadlocks(save, an_insert(WO_B, world=world)), [])
		self.assertEqual(deadlocks(save, a_press(WO_B, world)), [])

	def test_none_against_an_unrelated_work_order(self):
		world = {LOT_1: WO_A, NEW: WO_C}
		save = a_save(LOT_1, WO_A, WO_B, world)
		self.assertEqual(deadlocks(save, an_insert(WO_C, world=world)), [])
		self.assertEqual(deadlocks(save, a_press(WO_C, world)), [])

	def test_none_between_two_saves(self):
		cases = (
			("to one Work Order", (LOT_1, WO_A, WO_C), (LOT_2, WO_B, WO_C)),
			("one to where the other was", (LOT_1, WO_A, WO_C), (LOT_2, WO_B, WO_A)),
			("to two others", (LOT_1, WO_A, WO_B), (LOT_2, WO_C, WO_B)),
		)
		for label, first, second in cases:
			with self.subTest(label):
				world = {first[0]: first[1], second[0]: second[1]}
				self.assertEqual(deadlocks(a_save(*first, world), a_save(*second, world)), [])

	def test_none_against_a_sub_lot_of_another_lot(self):
		world = {LOT_1: WO_A, PARENT: WO_C, SUB: WO_C}
		self.assertEqual(deadlocks(a_save(LOT_1, WO_A, WO_B, world), a_first_sub_lot(PARENT)), [])

	def test_left_over_and_there_with_the_series_row_too(self):
		# not made by this fix, and no order of the rule avoids it (the record's own row is always first)
		cases = []
		# one transaction inserting Lots for WO_B then WO_A, against a save re-pointing LOT_1 from WO_A to WO_B
		world = {LOT_1: WO_A, NEW: WO_B, NEW_2: WO_A}
		cases.append((a_save(LOT_1, WO_A, WO_B, world), an_insert(WO_B, WO_A, world=world)))
		# two saves each pointing its Lot to the Work Order the other one holds (both refused when alone)
		world = {LOT_1: WO_A, LOT_2: WO_B}
		cases.append((a_save(LOT_1, WO_A, WO_B, world), a_save(LOT_2, WO_B, WO_A, world)))
		for save, other in cases:
			with self.subTest(other=other):
				self.assertTrue(deadlocks(save, other))
				self.assertTrue(deadlocks(with_the_old_series_row(save), other))


if __name__ == "__main__":
	unittest.main()
