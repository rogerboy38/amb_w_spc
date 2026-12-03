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
# Run: python -m unittest amb_w_spc.tests.test_one_lock_order_446   (no site needed)

import inspect
import unittest

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_hierarchy_button_425 import Site, frappes_key, work_order
from amb_w_spc.tests.test_one_lot_at_every_insert_444 import a_lot, by_rest, by_the_agent_app, inserted

WO_A, WO_B = "WO-TEST-001", "WO-TEST-002"
SERIES = ("Series", frappes_key())


def orders():
	return {**work_order(name=WO_A), **work_order(name=WO_B)}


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


if __name__ == "__main__":
	unittest.main()
