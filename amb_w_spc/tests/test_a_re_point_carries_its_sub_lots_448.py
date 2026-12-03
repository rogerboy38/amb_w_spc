# TASKS-448 item C.4 (decision 583), lot app, DB-free: a save that re-points a Lot to a Work Order carries that Work
# Order to its Sub-lots and Containers, in the same transaction.
#
#   * `batch_amb_carry_work_order_down` (doc_events `on_update`, after the Lot's row is written): every record under
#     the Lot (`_records_under`, locking reads level by level) gets `work_order_ref` = the Lot's new Work Order, and
#     the older `work_order` too where it named the Lot's old one. Emptying the Lot's Work Order writes nothing: the
#     records under it keep theirs;
#   * the insert of a Sub-lot or a Container reads its Lot's Work Order UNDER LOCK (`carry_lots_work_order(...,
#     lock_the_lot=True)`), after the naming series' row: it waits for a re-point of that Lot and then reads the new
#     Work Order;
#   * the lock model of test_one_lock_order_446 (exclusive locks held to the end, every interleaving of two
#     requests): no NEW cycle with the creator, a Lot insert, a child insert or another re-point. The cycle of the
#     TASKS-446 delta site run (d) (a re-point against the creator or an insert for the Work Order the Lot leaves,
#     at the index entries) is there with and without the carry: not made by it.
#
# Run: python -m unittest amb_w_spc.tests.test_a_re_point_carries_its_sub_lots_448   (no site needed)

import inspect
import pathlib
import unittest
from unittest import mock

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_fence_and_index_427 import CONFLICT, DEADLOCK, TIMEOUT, as_frappe_raises
from amb_w_spc.tests.test_lot_quality import Refused, fake_frappe
from amb_w_spc.tests.test_lot_quality import site as module_site
from amb_w_spc.tests.test_one_lock_order_446 import (
	SERIES,
	WO_A,
	WO_B,
	WO_C,
	a_press,
	an_insert,
	deadlocks,
	row,
)
from amb_w_spc.tests.test_one_lot_at_every_insert_444 import Doc

SAVE_AGAIN = "Another lot record was being saved or created at the same moment; save again."
PRESS_AGAIN = "Another lot record was being created at the same moment; press again."
LOT, SUB_1, SUB_2, CON_1, CON_2 = "LOT-TEST-L", "SUB-TEST-1", "SUB-TEST-2", "CON-TEST-1", "CON-TEST-2"
OLD, NEW, ELSE = "WO-TEST-OLD", "WO-TEST-NEW", "WO-TEST-ELSE"
#: parent -> [(child, its older `work_order`)]
UNDER = {
	LOT: [
		(SUB_1, OLD),
		(SUB_2, None),
		(CON_2, ELSE),
	],  # a Container straight under the Lot, an older field of its own
	SUB_1: [(CON_1, OLD)],
}


class Below:
	"""A fake frappe answering the locking reads of `_records_under` from `UNDER`; it lists them and the writes."""

	def __init__(self, under=None, refuse_at=None, error=None):
		self.under = UNDER if under is None else under
		self.refuse_at, self.error = refuse_at, error
		self.reads, self.writes = [], []
		f = self.f = fake_frappe()
		f.QueryDeadlockError, f.QueryTimeoutError = CONFLICT, TIMEOUT
		f.db.sql.side_effect = self.sql
		f.db.set_value.side_effect = lambda doctype, name, values: self.writes.append((doctype, name, values))

	def sql(self, query, values=None, **kw):
		assert "WHERE parent_batch_amb = %s" in query and query.rstrip().endswith("FOR UPDATE"), query
		self.reads.append(values[0])
		if self.refuse_at == values[0]:
			self.f.local.message_log.append({"message": "left by the refused read"})
			raise self.error
		return list(self.under.get(values[0], []))

	def __enter__(self):
		self.cm = module_site(frappe=self.f)
		self.cm.__enter__()
		self.patches = [mock.patch.object(bam, "frappe", self.f), mock.patch.object(bam, "_", lambda s: s)]
		for p in self.patches:
			p.__enter__()
		return self

	def __exit__(self, *exc):
		for p in reversed(self.patches):
			p.__exit__(*exc)
		self.cm.__exit__(*exc)


def a_lot_saved(before, after, level="1", name=LOT):
	"""The Lot `name` at its `on_update`: stored as `before` ({field: value}), saved as `after`."""
	stored = dict({"doctype": "Batch AMB", "name": name, "custom_batch_level": level}, **before)
	doc = Doc(dict(stored, **after))
	doc._doc_before_save = Doc(dict(stored))
	return doc


def carried(doc, **kw):
	with Below(**kw) as b:
		bam.batch_amb_carry_work_order_down(doc, "on_update")
	return b


class TestTheRecordsUnderTheLotFollowIt(unittest.TestCase):
	def test_every_record_under_it_gets_the_new_work_order_and_the_older_field_where_it_named_the_old_one(
		self,
	):
		for fieldname in ("work_order_ref", "work_order"):
			with self.subTest(changed=fieldname):
				before = {"work_order_ref": OLD, "work_order": OLD}
				after = (
					{"work_order_ref": NEW, "work_order": NEW}
					if fieldname == "work_order"
					else {"work_order_ref": NEW}
				)
				b = carried(a_lot_saved(before, after))
				self.assertEqual(
					b.writes,
					[
						("Batch AMB", SUB_1, {"work_order_ref": NEW, "work_order": NEW}),
						("Batch AMB", SUB_2, {"work_order_ref": NEW}),
						("Batch AMB", CON_2, {"work_order_ref": NEW}),  # its own older field is left
						("Batch AMB", CON_1, {"work_order_ref": NEW, "work_order": NEW}),
					],
				)

	def test_read_under_lock_level_by_level(self):
		b = carried(a_lot_saved({"work_order_ref": OLD}, {"work_order_ref": NEW}))
		self.assertEqual(b.reads, [LOT, SUB_1, SUB_2, CON_2, CON_1])

	def test_a_lot_that_names_only_the_older_field(self):
		b = carried(a_lot_saved({"work_order": OLD}, {"work_order": NEW}))
		self.assertEqual(b.writes[0], ("Batch AMB", SUB_1, {"work_order_ref": NEW, "work_order": NEW}))

	def test_a_lot_that_had_none_carries_its_first(self):
		b = carried(a_lot_saved({"work_order_ref": None}, {"work_order_ref": NEW}))
		self.assertEqual([name for _d, name, _v in b.writes], [SUB_1, SUB_2, CON_2, CON_1])

	def test_a_chain_that_turns_back_is_read_once(self):
		b = carried(
			a_lot_saved({"work_order_ref": OLD}, {"work_order_ref": NEW}),
			under={LOT: [(SUB_1, None)], SUB_1: [(LOT, None), (SUB_1, None)]},
		)
		self.assertEqual(b.writes, [("Batch AMB", SUB_1, {"work_order_ref": NEW})])


class TestWhenNothingIsCarried(unittest.TestCase):
	def test_emptying_the_lots_work_order_the_records_under_it_keep_theirs(self):
		for after in ({"work_order_ref": None}, {"work_order_ref": None, "work_order": None}):
			with self.subTest(after=after):
				b = carried(a_lot_saved({"work_order_ref": OLD, "work_order": OLD}, after))
				self.assertEqual((b.reads, b.writes), ([], []))

	def test_a_save_that_leaves_the_work_order_as_it_was(self):
		b = carried(a_lot_saved({"work_order_ref": OLD}, {"title": "TITLE-TEST-NEW"}))
		self.assertEqual((b.reads, b.writes), ([], []))

	def test_a_sub_lot_or_container_saved_and_a_new_record(self):
		for level in ("2", "3"):
			b = carried(a_lot_saved({"work_order_ref": OLD}, {"work_order_ref": NEW}, level=level))
			self.assertEqual((b.reads, b.writes), ([], []))
		new = Doc({"doctype": "Batch AMB", "__islocal": 1, "custom_batch_level": "1", "work_order_ref": NEW})
		self.assertEqual((carried(new).reads, carried(new).writes), ([], []))


class TestARefusalOfTheDatabase(unittest.TestCase):
	def test_the_saves_sentence_marked_from_the_databases_error_no_retry(self):
		for at in (LOT, SUB_1):
			with self.subTest(at=at):
				error = as_frappe_raises(DEADLOCK)
				doc = a_lot_saved({"work_order_ref": OLD}, {"work_order_ref": NEW})
				with Below(refuse_at=at, error=error) as b, self.assertRaises(Refused) as caught:
					bam.batch_amb_carry_work_order_down(doc, "on_update")
				b.f.throw.assert_called_once_with(SAVE_AGAIN, title="Not saved")
				self.assertIs(caught.exception.__cause__, error)
				self.assertTrue(bam._refused_by_the_database(caught.exception))
				self.assertEqual(b.f.local.message_log, [])
				b.f.db.rollback.assert_not_called()

	def test_a_lock_wait_that_ran_out_is_handed_on(self):
		error = as_frappe_raises((1205, "Lock wait timeout exceeded"), kind=TIMEOUT)
		doc = a_lot_saved({"work_order_ref": OLD}, {"work_order_ref": NEW})
		with Below(refuse_at=LOT, error=error) as b, self.assertRaises(TIMEOUT):
			bam.batch_amb_carry_work_order_down(doc, "on_update")
		b.f.throw.assert_not_called()


class TestItRunsAtTheLotsSave(unittest.TestCase):
	def test_registered_on_update_after_the_guard_and_before_the_projection(self):
		hooks = (pathlib.Path(bam.__file__).resolve().parents[3] / "hooks.py").read_text(encoding="utf-8")
		block = hooks.split('"on_update": [', 1)[1].split("]", 1)[0]
		order = [line.strip().strip('",') for line in block.splitlines() if '"amb_w_spc.' in line]
		here = "amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb.batch_amb_carry_work_order_down"
		self.assertEqual(order.index(here), 1)
		self.assertTrue(order[0].endswith("batch_amb_quality_status_guard"))
		self.assertTrue(order[2].endswith("project_batch_amb_outputs"))


class TestTheInsertReadsTheLotUnderLock(unittest.TestCase):
	"""A Sub-lot or a Container inserted under a Lot takes the Lot's Work Order from the Lot's row read under lock,
	after the naming series' row."""

	def insert(self, plain_wo, locked_wo, parent=LOT):
		lots = {
			LOT: {"name": LOT, "custom_batch_level": "1", "work_order_ref": plain_wo},
			SUB_1: {
				"name": SUB_1,
				"custom_batch_level": "2",
				"parent_batch_amb": LOT,
				"work_order_ref": plain_wo,
			},
		}
		f = fake_frappe()
		f.QueryDeadlockError, f.QueryTimeoutError = CONFLICT, TIMEOUT
		events = []

		def get_value(doctype, name, fields, as_dict=False, for_update=False):
			row = dict(lots[name])
			if for_update:
				events.append(("lock", name))
				if isinstance(locked_wo, BaseException):
					raise locked_wo
				row["work_order_ref"] = locked_wo  # committed by a re-point the insert waited for
			return bam.frappe._dict({k: row.get(k) for k in fields}) if as_dict else row.get(fields)

		f.db.get_value.side_effect = get_value
		f._dict = dict
		child = Doc(
			{"doctype": "Batch AMB", "__islocal": 1, "custom_batch_level": "2" if parent == LOT else "3"}
		)
		child.parent_batch_amb = parent
		with (
			module_site(frappe=f),
			mock.patch.object(bam, "frappe", f),
			mock.patch.object(bam, "_", lambda s: s),
		):
			try:
				bam.carry_lots_work_order(child, lock_the_lot=True)
			except Refused as refused:
				return child, events, refused, f
		return child, events, None, f

	def test_the_work_order_read_under_lock_is_the_one_taken(self):
		for parent in (LOT, SUB_1):
			with self.subTest(parent=parent):
				child, events, refused, _f = self.insert(OLD, NEW, parent=parent)
				self.assertIsNone(refused)
				self.assertEqual(child.work_order_ref, NEW)
				self.assertEqual(events, [("lock", LOT)])  # the Lot's row, not the parent's

	def test_without_the_lock_the_snapshot_would_give_the_old_one(self):
		# the instrument: the same insert asked without the lock
		child = Doc({"doctype": "Batch AMB", "__islocal": 1, "custom_batch_level": "2"})
		child.parent_batch_amb = LOT
		f = fake_frappe()
		f.db.get_value.side_effect = lambda doctype, name, fields, as_dict=False, for_update=False: dict(
			{"name": LOT, "custom_batch_level": "1", "work_order_ref": OLD}
		)
		with module_site(frappe=f), mock.patch.object(bam, "frappe", f):
			bam.carry_lots_work_order(child)
		self.assertEqual(child.work_order_ref, OLD)

	def test_a_refusal_of_the_database_at_that_lock_is_the_inserts_sentence(self):
		error = as_frappe_raises(DEADLOCK)
		_child, _events, refused, f = self.insert(OLD, error)
		self.assertIsInstance(refused, Refused)
		f.throw.assert_called_once_with(PRESS_AGAIN, title="No record was created")
		self.assertIs(refused.__cause__, error)

	def test_in_before_insert_after_the_series_row_and_not_at_a_childs_save(self):
		hook = inspect.getsource(bam.batch_amb_before_insert).split('"""')[2]
		self.assertLess(
			hook.index("_lock_the_series_row_at_the_insert(doc)"),
			hook.index("carry_lots_work_order(doc, lock_the_lot=True)"),
		)
		save = inspect.getsource(bam.batch_amb_lot_work_order).split('"""')[2]
		self.assertNotIn("lock_the_lot", save)


# ---- the lock model -------------------------------------------------------------------------------------------
#: names as the naming series gives them: a record made later sorts after the records made before it, so the records
#: under a Lot sort after the Lot (a look under lock reads the index of a Work Order in the order of the names)
L, S1, S2, K1 = "LOT-TEST-M-01", "LOT-TEST-M-02", "LOT-TEST-M-03", "LOT-TEST-M-04"
NEW_SUB, NEW_CON = "LOT-TEST-M-05", "LOT-TEST-M-06"
FAMILY = {L: [(S1, None), (S2, None)], S1: [(K1, None)]}


def looked_rows(work_order, world):
	"""The rows a look under lock for `work_order` locks: every lot record that names it (any level)."""
	return [row(name) for name, named in sorted(world.items()) if named == work_order]


def a_re_point(lot, stored_on, to, world, family=FAMILY, carry=True):
	"""A save re-pointing `lot` from `stored_on` to `to`: its own row (Frappe's), the Work Order's row and the look
	(B.5), its own row written, then (C.4) the records under it, as `batch_amb_carry_work_order_down` reads them
	(recorded from the code)."""
	taken = [row(lot), ("Work Order", to), *looked_rows(to, world), row(lot)]
	if carry:
		doc = a_lot_saved({"work_order_ref": stored_on}, {"work_order_ref": to}, name=lot)
		b = carried(doc, under=family)
		# a locking read locks the rows it reads: each parent's children
		taken += [row(child) for parent in b.reads for child, _older in family.get(parent, [])]
	return taken


def the_insert_under(parent, new, lot=L, family=FAMILY):
	"""The insert of a Sub-lot or Container under `parent` (code order: the series row, the Lot's row under lock in
	`batch_amb_before_insert`; Frappe's naming; the sibling titles' locking read at `before_save`; its row)."""
	siblings = [row(child) for child, _older in family.get(parent, [])]
	return [SERIES, row(lot), SERIES, *siblings, row(new)]


def the_old_insert_under(parent, new, family=FAMILY):
	"""The instrument: the Lot's row taken BEFORE the series row."""
	taken = the_insert_under(parent, new, family=family)
	return [taken[1], taken[0], *taken[2:]]


class TestNoNewCycle(unittest.TestCase):
	def world(self, on=WO_A):
		return {L: on, S1: on, S2: on, K1: on}

	def test_the_inserts_order_is_recorded_from_the_code(self):
		code = inspect.getsource(bam.batch_amb_before_insert).split('"""')[2]
		self.assertLess(code.index("_lock_the_series_row_at_the_insert"), code.index("lock_the_lot=True"))

	def test_none_with_the_insert_of_a_sub_lot_or_container_under_that_lot(self):
		world = self.world()
		save = a_re_point(L, WO_A, WO_B, world)
		self.assertEqual(save[-3:], [row(S1), row(S2), row(K1)])  # the carry reached every record under it
		for parent, new in ((L, NEW_SUB), (S1, NEW_CON)):
			with self.subTest(parent=parent):
				self.assertEqual(deadlocks(save, the_insert_under(parent, new)), [])

	def test_none_with_the_creator_or_a_lot_insert_for_the_work_order_it_points_to(self):
		world = dict(self.world(), **{"LOT-TEST-NEW-1": WO_B})
		save = a_re_point(L, WO_A, WO_B, world)
		self.assertEqual(deadlocks(save, a_press(WO_B, world)), [])
		self.assertEqual(deadlocks(save, an_insert(WO_B, world=world)), [])

	def test_none_with_an_unrelated_work_order(self):
		world = dict(self.world(), **{"LOT-TEST-NEW-1": WO_C})
		save = a_re_point(L, WO_A, WO_B, world)
		self.assertEqual(deadlocks(save, a_press(WO_C, world)), [])
		self.assertEqual(deadlocks(save, an_insert(WO_C, world=world)), [])

	def test_none_with_another_re_point_of_another_lot_and_its_records(self):
		other = {"LOT-TEST-O": [("SUB-TEST-O1", None)]}
		world = dict(self.world(), **{"LOT-TEST-O": WO_C, "SUB-TEST-O1": WO_C})
		for to in (WO_B, "WO-TEST-009"):
			with self.subTest(to=to):
				first = a_re_point(L, WO_A, WO_B, world)
				second = a_re_point("LOT-TEST-O", WO_C, to, world, family=other)
				self.assertEqual(deadlocks(first, second), [])

	def test_the_child_insert_and_the_creator_or_a_lot_insert_for_the_lots_work_order(self):
		world = self.world()
		for parent, new in ((L, NEW_SUB), (S1, NEW_CON)):
			with self.subTest(parent=parent):
				insert = the_insert_under(parent, new)
				self.assertEqual(deadlocks(insert, a_press(WO_A, world)), [])
				self.assertEqual(deadlocks(insert, an_insert(WO_A, world=world)), [])
				# the instrument: the Lot's row before the series row closes a cycle with the creator, whose look
				# under lock on the Lot's Work Order reaches the Lot's row while it holds the series row
				self.assertTrue(deadlocks(the_old_insert_under(parent, new), a_press(WO_A, world)))

	def test_two_child_inserts_under_one_lot(self):
		self.assertEqual(deadlocks(the_insert_under(L, NEW_SUB), the_insert_under(S1, NEW_CON)), [])

	def test_a_childs_save_takes_no_lot_row_the_instrument_shows_why(self):
		# a save of SUB-1 that changes its Work Order: its own row (Frappe's) first. Were it to lock the Lot's row
		# as the insert does, it would cross the re-point, which holds the Lot's row and then carries to SUB-1
		save = a_re_point(L, WO_A, WO_B, self.world())
		self.assertEqual(deadlocks(save, [row(S1)]), [])
		self.assertTrue(deadlocks(save, [row(S1), row(L)]))

	def test_none_with_the_creator_or_an_insert_for_the_work_order_it_leaves(self):
		# the creator's look on the Work Order the Lot leaves reads the Lot's row FIRST (the records under it sort
		# after it) and waits there, holding the series row, its Work Order's row and nothing the carry needs.
		# (On the site the TASKS-446 delta run measured a cycle of this pair at the INDEX entries, case d, without
		# any carry; this model has rows only: C.1 now answers that one with "press again".)
		world = self.world()
		save = a_re_point(L, WO_A, WO_B, world)
		self.assertEqual(deadlocks(save, a_press(WO_A, world)), [])
		self.assertEqual(deadlocks(save, an_insert(WO_A, world=world)), [])
		self.assertEqual(deadlocks(a_re_point(L, WO_A, WO_B, world, carry=False), a_press(WO_A, world)), [])

	def test_left_over_a_record_that_sorts_before_its_lot(self):
		# NOT made by the naming series (a record is named after its Lot), but possible for records given a name
		# by hand or migrated: the creator's look then locks that record before it reaches the Lot's row, and the
		# carry needs it. With no carry there is no such cycle in this model
		early = "LOT-TEST-M-00"
		family = {L: [(early, None)]}
		world = {L: WO_A, early: WO_A}
		press = a_press(WO_A, world)
		self.assertTrue(deadlocks(a_re_point(L, WO_A, WO_B, world, family=family), press))
		self.assertEqual(deadlocks(a_re_point(L, WO_A, WO_B, world, family=family, carry=False), press), [])


if __name__ == "__main__":
	unittest.main()
