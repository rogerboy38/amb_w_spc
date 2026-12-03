# TASKS-427 item A.4 (decision 461), DB-free: a copy of a Sub-lot or a Container is a SIBLING of its source.
#
#   * "Duplicate Batch" (`duplicate_batch` -> `duplicate_child` -> `lot_quality.insert_copy` -> `born`): the same
#     parent, the Lot's golden number and Work Order, the NEXT sibling title, ALWAYS Pending (review of TASKS-427,
#     finding 1: a copied Container does not inherit, whatever its parent carries), no barrels, outputs, test
#     results, certificate or certificate link, ONE history row "copied from <source>", a `batch_id` of its own,
#     no Sample Request link
#   * the form's own Duplicate (a client copy, then a plain insert): what it gives after this task, pinned
#   * a copy of a Lot (level 1) is not in this item: it still goes the older way
#
# How it runs: the document double and the in-memory lot records of test_child_rules_at_insert_426 (the hooks
# that hooks.py registers, in Frappe's order), plus the `before_save` hook, which composes the title on a
# document that is not of the controller class, exactly the double here.
#
# Run: python -m unittest amb_w_spc.tests.test_child_copy_is_a_sibling_427   (no site needed)

import copy as copy_module
import unittest
from unittest import mock

from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_child_rules_at_insert_426 import (
	EMPTY,
	GUARDED,
	LINKS,
	NO_COPY,
	Denied,
	World,
	certified,
	lot,
)
from amb_w_spc.tests.test_lot_quality import Refused

LOT_NUMBER = "9907001261"
SOURCE_ROW = {
	"date": "2026-11-01",
	"plant": "1 (Mix)",
	"item_code": "9907",
	"batch_reference": "SUB-1",
	"quality_status": "Passed",
	"processing_action": "Quality Status Changed",
	"comments": "source row: approved",
}


class SavingWorld(World):
	"""The world of the insert tests, with what a copy and a title need: `frappe.copy_doc`, the sibling titles'
	locking read, and the `before_save` hook run inside every insert made here."""

	def __init__(self, *lots, **more):
		super().__init__(*lots, **more)
		self.f.copy_doc.side_effect = self.copy_doc
		self.f.db.sql.side_effect = self.sql
		self.f.db.exists.side_effect = lambda doctype, name: name in self.lots

	def new(self, **fields):
		doc = super().new(**fields)
		# Frappe: before_validate, validate, before_save, then the row is written
		doc._between["before_validate"] = bam.batch_amb_before_save
		return doc

	def copy_doc(self, source):
		# frappe.copy_doc: every field, "no copy" or not, the name cleared
		fields = {
			k: copy_module.deepcopy(v) for k, v in source.__dict__.items() if k not in ("flags", "name")
		}
		return self.new(**fields)

	def sql(self, query, values=None, **kwargs):
		if "title" not in query:
			return super().sql(query, values, **kwargs)  # TASKS-444 item A3: the look for a Work Order's Lot
		assert "FOR UPDATE" in query and "title" in query, query  # `_sibling_titles`
		parent, level, own = values
		return [
			(row.get("title"),)
			for name, row in self.lots.items()
			if row.get("parent_batch_amb") == parent
			and str(row.get("custom_batch_level")) == level
			and name != (own or "")
		]

	def forms_duplicate(self, source):
		"""The form's own Duplicate: `frappe.model.copy_doc` in the browser (every field but the "no copy"
		ones), then an ordinary insert."""
		fields = {k: copy_module.deepcopy(v) for k, v in self.lots[source].items() if k not in NO_COPY}
		fields.pop("name")
		return self.lots[self.new(**fields).insert().name]


def sub_lot(name, number, **more):
	title = f"{LOT_NUMBER}-{number}"
	return lot(name, "2", "LOT-1", **dict({"title": title, "batch_id": title}, **more))


def tree(**source):
	"""A Lot with two Sub-lots; SUB-1 carries everything a copy must not take."""
	carried = dict(
		sample_request_ref="SR-TEST-1",
		stock_entry_reference="STE-TEST-1",
		lote_amb_reference="LEGACY-1",
		container_barrels=[{"barrel_serial_number": "ZT-BARREL-1"}],
		output_products=[{"item_code": "9907"}],
		batch_output_products=[{"item_code": "9907"}],
		quality_test_results=[{"test": "ZT"}],
		processing_history=[dict(SOURCE_ROW)],
		planned_qty=40.0,
		batch_status="Completed",
	)
	return [
		lot("LOT-1", is_group=1, lote_amb_reference="LEGACY-1"),
		certified(sub_lot("SUB-1", 1, **dict(carried, **source))),
		sub_lot("SUB-2", 2),
	]


class TestDuplicateBatchOfASubLot(unittest.TestCase):
	def copy_of(self, source="SUB-1", lots=None):
		with SavingWorld(*(lots or tree())) as world:
			name = bam.duplicate_batch(source)
			return world.lots[name], world

	def test_the_copy_is_a_sibling_under_the_same_parent(self):
		made, world = self.copy_of()
		self.assertEqual((made["parent_batch_amb"], made["custom_batch_level"]), ("LOT-1", "2"))
		self.assertEqual(world.lots["LOT-1"]["is_group"], 1)

	def test_it_carries_its_lots_number_and_work_order(self):
		made, _world = self.copy_of()
		for fieldname in bam.CHILD_IDENTITY_FROM_PARENT:
			self.assertEqual(made[fieldname], lot("LOT-1")[fieldname], fieldname)
		self.assertEqual(made["work_order_ref"], "WO-TEST-001")
		self.assertIsNone(made.get("work_order"))  # the older field stays empty (TASKS-397 review, finding 5)

	def test_a_source_with_another_number_or_work_order_does_not_pass_them_on(self):
		lots = tree(
			custom_golden_number="1111111111",
			custom_generated_batch_name="1111111111",
			custom_consecutive="111",
			work_order_ref="WO-TEST-OTHER",
			work_order="WO-TEST-OTHER",
		)
		made, _world = self.copy_of(lots=lots)
		self.assertEqual(
			(made["custom_golden_number"], made["custom_generated_batch_name"], made["custom_consecutive"]),
			(LOT_NUMBER, LOT_NUMBER, "001"),
		)
		self.assertEqual((made["work_order_ref"], made.get("work_order")), ("WO-TEST-001", None))

	def test_a_source_with_no_number_and_no_work_order_gives_a_copy_with_both(self):
		lots = tree(custom_golden_number=None, custom_generated_batch_name=None, work_order_ref=None)
		made, _world = self.copy_of(lots=lots)
		self.assertEqual((made["custom_golden_number"], made["work_order_ref"]), (LOT_NUMBER, "WO-TEST-001"))

	def test_its_title_is_the_next_sibling_title_never_a_siblings(self):
		made, world = self.copy_of()
		self.assertEqual(made["title"], f"{LOT_NUMBER}-3")
		titles = [row["title"] for row in world.lots.values() if row.get("parent_batch_amb") == "LOT-1"]
		self.assertEqual(len(titles), len(set(titles)))

	def test_a_second_copy_takes_the_title_after_the_first(self):
		with SavingWorld(*tree()) as world:
			first, second = bam.duplicate_batch("SUB-1"), bam.duplicate_batch("SUB-1")
			self.assertEqual(
				(world.lots[first]["title"], world.lots[second]["title"]),
				(f"{LOT_NUMBER}-3", f"{LOT_NUMBER}-4"),
			)

	def test_it_is_pending_with_no_certificate_and_no_certificate_link(self):
		made, _world = self.copy_of()
		self.assertEqual(made["quality_status"], "Pending")
		self.assertEqual([made.get(f) for f in (*GUARDED[1:], *LINKS)], [*EMPTY, None, None, None])
		self.assertEqual(made["batch_status"], "Draft")

	def test_it_has_no_barrels_outputs_or_test_results(self):
		made, _world = self.copy_of()
		for table in (
			"container_barrels",
			"output_products",
			"batch_output_products",
			"quality_test_results",
		):
			self.assertEqual(made.get(table), [], table)

	def test_it_has_exactly_one_history_row_copied_from_its_source(self):
		made, _world = self.copy_of()
		(row,) = made["processing_history"]
		self.assertIn("copied from SUB-1", row["comments"])
		self.assertNotIn("source row", row["comments"])
		self.assertEqual(row["batch_reference"], made["name"])

	def test_its_batch_id_is_its_own(self):
		made, _world = self.copy_of()
		self.assertEqual(made["batch_id"], f"{LOT_NUMBER}-3")
		self.assertEqual(made["batch_id"], made["title"])

	def test_a_batch_id_that_is_not_the_sources_title_is_emptied_and_none_stays_none(self):
		made, _world = self.copy_of(lots=tree(batch_id="ZT-HAND-1"))
		self.assertIsNone(made.get("batch_id"))
		made, _world = self.copy_of(lots=tree(batch_id=None))
		self.assertIsNone(made.get("batch_id"))

	def test_it_names_no_sample_request_and_no_stock_entry(self):
		made, _world = self.copy_of()
		self.assertIsNone(made.get("sample_request_ref"))
		self.assertIsNone(made.get("stock_entry_reference"))

	def test_no_sample_request_also_when_the_parent_names_one(self):
		lots = tree()
		lots[0]["sample_request_ref"] = "SR-TEST-LOT"
		made, _world = self.copy_of(lots=lots)
		self.assertIsNone(made.get("sample_request_ref"))

	def test_the_legacy_link_is_the_parents_as_for_any_child(self):
		made, _world = self.copy_of()
		self.assertEqual(made["lote_amb_reference"], "LEGACY-1")

	def test_what_else_the_source_carries_is_copied(self):
		made, _world = self.copy_of()
		self.assertEqual(made["planned_qty"], 40.0)

	def test_what_the_source_lacks_is_the_parents_as_for_any_child(self):
		made, _world = self.copy_of(lots=tree(company=None, target_plant=None))
		self.assertEqual((made["company"], made["target_plant"]), ("TEST CO", "1 (Mix)"))

	def test_the_rules_of_a_new_record_run_once(self):
		with SavingWorld(*tree()) as world, mock.patch.object(lq, "born", wraps=lq.born) as rules:
			bam.duplicate_batch("SUB-1")
			self.assertEqual(rules.call_count, 1)
			self.assertEqual(world.made[-1].flags, {})  # no pass and no marker left on the document

	def test_the_source_is_left_as_it_was(self):
		lots = tree()
		before = copy_module.deepcopy(lots[1])
		_made, world = self.copy_of(lots=lots)
		self.assertEqual(world.lots["SUB-1"], before)


class TestDuplicateBatchOfAContainer(unittest.TestCase):
	def lots(self, **sub_lot_fields):
		return [
			certified(lot("LOT-1", is_group=1)),
			certified(
				sub_lot("SUB-1", 1, is_group=1, **sub_lot_fields),
				source="Inherited",
			),
			certified(
				lot(
					"CON-1",
					"3",
					"SUB-1",
					title=f"{LOT_NUMBER}-1-C001",
					batch_id=f"{LOT_NUMBER}-1-C001",
					container_barrels=[{"barrel_serial_number": "ZT-BARREL-1"}],
					sample_request_ref="SR-TEST-1",
				),
				source="Inherited",
			),
		]

	def test_a_copied_container_is_the_next_container_of_its_sub_lot(self):
		with SavingWorld(*self.lots()) as world:
			made = world.lots[bam.duplicate_batch("CON-1")]
		self.assertEqual((made["parent_batch_amb"], made["custom_batch_level"]), ("SUB-1", "3"))
		self.assertEqual((made["title"], made["batch_id"]), (f"{LOT_NUMBER}-1-C002",) * 2)
		self.assertEqual(made["container_barrels"], [])
		self.assertIsNone(made.get("sample_request_ref"))

	def test_under_a_released_sub_lot_it_is_pending_and_its_one_row_says_why(self):
		"""Decision 461 (review of TASKS-427, finding 1): the copy is Pending. It does not take the verdict of
		the released Sub-lot above it, as a NEW Container there does (decision 344)."""
		with SavingWorld(*self.lots()) as world:
			made = world.lots[bam.duplicate_batch("CON-1")]
		self.assertEqual(made["quality_status"], "Pending")
		self.assertEqual([made.get(f) for f in GUARDED[1:]], EMPTY)
		self.assertEqual([made.get(f) for f in LINKS], [None, None, None])
		(row,) = made["processing_history"]
		for needle in (
			"from Pending to Pending",
			"reason: created after approval of COA AMB2 CERT-1: a copy is born Pending and does not inherit; "
			"it takes a status at the next approval on a record above it",
			"created under SUB-1, whose status comes from COA AMB2 CERT-1 | copied from CON-1",
		):
			self.assertIn(needle, row["comments"])
		self.assertNotIn("inherits from", row["comments"])
		self.assertNotIn("until certified", row["comments"])  # no certificate is made for a Container

	def test_under_a_sub_lot_on_a_hand_hold_or_held_by_a_certificate_it_is_pending_too(self):
		"""The review's table, cases (c): never Passed under a held parent, never Hold by inheritance."""
		for held in (
			{"quality_status": "Hold", "status_source": "Hold action", "certificate_status": "Passed"},
			{"quality_status": "Hold", "status_source": "Own certificate", "certificate_status": "Hold"},
			{"quality_status": "Failed", "status_source": "Own certificate", "certificate_status": "Failed"},
		):
			with self.subTest(held=held):
				with SavingWorld(*self.lots(**held)) as world:
					made = world.lots[bam.duplicate_batch("CON-1")]
				self.assertEqual(made["quality_status"], "Pending")
				self.assertEqual([made.get(f) for f in GUARDED[1:]], EMPTY)
				(row,) = made["processing_history"]
				self.assertIn("a copy is born Pending and does not inherit", row["comments"])
				self.assertIn("copied from CON-1", row["comments"])

	def test_the_forms_own_duplicate_of_a_container_still_follows_the_rule_of_a_new_child(self):
		"""REPORTED FOR A RULING, not changed by the review's finding 1: the form's own Duplicate arrives as an
		ordinary insert (no `copied_from`), so under a released Sub-lot it is born as any new Container there
		(decision 344: "Inherited", the Sub-lot's verdict), unlike the copy "Duplicate Batch" makes."""
		with SavingWorld(*self.lots()) as world:
			made = world.forms_duplicate("CON-1")
		self.assertEqual(
			(made["quality_status"], made["status_source"], made["released_by"]),
			("Passed", "Inherited", "CERT-1"),
		)
		(row,) = made["processing_history"]
		self.assertIn("inherits from SUB-1", row["comments"])
		self.assertNotIn("copied from", row["comments"])

	def test_under_a_sub_lot_with_no_certificate_it_is_pending(self):
		lots = [
			lot("LOT-1"),
			sub_lot("SUB-1", 1),
			lot("CON-1", "3", "SUB-1", title=f"{LOT_NUMBER}-1-C001"),
		]
		with SavingWorld(*lots) as world:
			made = world.lots[bam.duplicate_batch("CON-1")]
		self.assertEqual(made["quality_status"], "Pending")
		(row,) = made["processing_history"]
		self.assertIn("reason: copied from CON-1", row["comments"])

	def test_the_number_and_the_work_order_are_the_lots_not_the_sub_lots(self):
		lots = self.lots(custom_golden_number="2222222222", work_order_ref="WO-TEST-SUB")
		with SavingWorld(*lots) as world:
			made = world.lots[bam.duplicate_batch("CON-1")]
		self.assertEqual((made["custom_golden_number"], made["work_order_ref"]), (LOT_NUMBER, "WO-TEST-001"))

	def test_where_the_lot_has_neither_the_parents_are_taken(self):
		lots = self.lots()
		lots[0].update(custom_golden_number=None, work_order_ref=None)
		with SavingWorld(*lots) as world:
			made = world.lots[bam.duplicate_batch("CON-1")]
		self.assertEqual((made["custom_golden_number"], made["work_order_ref"]), (LOT_NUMBER, "WO-TEST-001"))


class TestARefusedCopyWritesNothing(unittest.TestCase):
	def refused(self, lots, error, source="SUB-1", **world_args):
		with SavingWorld(*lots, **world_args) as world:
			before = copy_module.deepcopy(world.lots)
			with self.assertRaises(error):
				bam.duplicate_batch(source)
			self.assertEqual(world.lots, before)
			self.assertEqual(world.names_taken, 0)
			self.assertEqual(world.column_writes, [])
			world.f.log_error.assert_not_called()  # a refusal, not a defect
			return world

	def test_a_source_the_user_may_not_read(self):
		# TASKS-446 item B.4: the N5 refusal of `duplicate_batch` (one sentence, Frappe's permission error), the same
		# as for a name that does not exist
		world = self.refused(tree(), Refused, unreadable=("SUB-1",))
		world.f.copy_doc.assert_not_called()
		world.f.throw.assert_called_once_with(
			"You may not read lot record SUB-1, or it does not exist.", world.f.PermissionError
		)

	def test_a_parent_the_user_may_not_read(self):
		# refused before the copy is made: nothing of a record the user may not read is put on one
		world = self.refused(tree(), Denied, unreadable=("LOT-1",))
		world.f.copy_doc.assert_not_called()

	def test_a_parent_of_the_wrong_level(self):
		lots = [*tree(), lot("SUB-X", "2", "SUB-2", title="ZT-X")]
		world = self.refused(lots, Refused, source="SUB-X")
		world.f.copy_doc.assert_not_called()

	def test_a_source_with_no_parent(self):
		self.refused([lot("SUB-ALONE", "2", None)], Refused, source="SUB-ALONE")


class TestALotIsCopiedAsBefore(unittest.TestCase):
	def test_a_lot_does_not_go_the_way_of_a_child(self):
		with SavingWorld(*tree()) as world, mock.patch.object(bam, "duplicate_child") as child_way:
			world.f.throw.side_effect = Refused
			try:
				bam.duplicate_batch("LOT-1")
			except Exception:
				pass  # what the older path does with a Lot is not this item's
			child_way.assert_not_called()

	def test_a_child_does(self):
		with SavingWorld(*tree()), mock.patch.object(bam, "duplicate_child", return_value="N") as child_way:
			self.assertEqual(bam.duplicate_batch("SUB-1"), "N")
			child_way.assert_called_once_with("SUB-1")
		with SavingWorld(lot("L"), lot("S", "2", "L"), lot("C", "3", "S")):
			with mock.patch.object(bam, "duplicate_child", return_value="N") as child_way:
				bam.duplicate_batch("C")
				child_way.assert_called_once_with("C")


class TestTheFormsOwnDuplicate(unittest.TestCase):
	"""What the form's menu item Duplicate gives for a Sub-lot after this task. It is a client copy and an
	ordinary insert: the server cannot tell it from a hand-filled form, so it has no "copied from" row."""

	def test_it_is_a_sibling_with_its_own_title_and_batch_id_and_its_lots_number(self):
		with SavingWorld(*tree()) as world:
			made = world.forms_duplicate("SUB-1")
		self.assertEqual((made["parent_batch_amb"], made["custom_golden_number"]), ("LOT-1", LOT_NUMBER))
		# TASKS-448 item C.2 (decision 580): `batch_id` is "no copy" (it carries the number): the form's copy
		# arrives with none and keeps none; its title is its own, composed at the insert
		self.assertEqual((made["title"], made.get("batch_id")), (f"{LOT_NUMBER}-3", None))
		self.assertEqual(made["quality_status"], "Pending")
		self.assertEqual([made.get(f) for f in LINKS], [None, None, None])
		self.assertEqual(made["work_order_ref"], "WO-TEST-001")

	def test_not_ruled_what_it_still_differs_in_from_duplicate_batch(self):
		"""NOT RULED, pinned as it is so that a change is seen: the form's Duplicate keeps the source's Sample
		Request link (it is not "no copy", and a hand-filled form may name it), and its one history says nothing
		of a copy: no row under a parent with no certificate, and under a certified parent the one row of any new
		record there, without "copied from". (TASKS-448 second read, finding 4: the Stock Entry link is "no copy"
		now, so the copy takes its parent's, here none, and not its source's.)"""
		with SavingWorld(*tree()) as world:
			made = world.forms_duplicate("SUB-1")
		self.assertEqual(made["sample_request_ref"], "SR-TEST-1")
		self.assertIsNone(made.get("stock_entry_reference"))
		self.assertEqual(made["processing_history"], [])
		lots = tree()
		lots[0] = certified(lots[0])
		with SavingWorld(*lots) as world:
			made = world.forms_duplicate("SUB-1")
		(row,) = made["processing_history"]
		self.assertIn("Pending until certified", row["comments"])
		self.assertNotIn("copied from", row["comments"])


class TestABatchIdOfItsOwn(unittest.TestCase):
	def test_a_batch_id_no_sibling_holds_is_kept(self):
		with SavingWorld(*tree()) as world:
			doc = world.new(custom_batch_level="2", parent_batch_amb="LOT-1", batch_id="ZT-MINE")
			self.assertFalse(bam._drop_siblings_batch_id(doc))
			self.assertEqual((doc.batch_id, doc.flags), ("ZT-MINE", {}))

	def test_a_record_under_another_parent_may_hold_the_same(self):
		lots = [*tree(), lot("LOT-2"), lot("SUB-9", "2", "LOT-2", batch_id="ZT-SAME")]
		with SavingWorld(*lots) as world:
			doc = world.new(custom_batch_level="2", parent_batch_amb="LOT-1", batch_id="ZT-SAME")
			self.assertFalse(bam._drop_siblings_batch_id(doc))

	def test_a_siblings_is_emptied_and_follows_the_title_only_where_the_siblings_did(self):
		with SavingWorld(*tree()) as world:
			doc = world.new(custom_batch_level="2", parent_batch_amb="LOT-1", batch_id=f"{LOT_NUMBER}-2")
			self.assertTrue(bam._drop_siblings_batch_id(doc))
			self.assertEqual((doc.batch_id, doc.flags), (None, {bam.BATCH_ID_FLAG: True}))
		with SavingWorld(*tree(batch_id="ZT-HAND-1")) as world:
			doc = world.new(custom_batch_level="2", parent_batch_amb="LOT-1", batch_id="ZT-HAND-1")
			self.assertTrue(bam._drop_siblings_batch_id(doc))
			self.assertEqual((doc.batch_id, doc.flags), (None, {}))

	def shared(self):
		"""Two Sub-lots that share one `batch_id`, as a copy of the rehearsal and its source do: the OLDER has it
		as its own title, the newer (the copy) kept the older's."""
		first = f"{LOT_NUMBER}-1"
		return [
			lot("LOT-1", is_group=1),
			sub_lot("SUB-1", 1),
			sub_lot("SUB-2", 2, batch_id=first),
		], first

	def test_any_sibling_that_has_it_as_its_title_decides_whatever_the_order_read(self):
		"""Review of TASKS-427, finding 8: with one holder read, the answer was the newest-modified sibling's."""
		lots, first = self.shared()
		for newest_first in (False, True):
			for order in (lots, [lots[0], lots[2], lots[1]]):
				with self.subTest(newest_first=newest_first, order=[r["name"] for r in order]):
					with SavingWorld(*order) as world:
						world.newest_first = newest_first
						doc = world.new(custom_batch_level="2", parent_batch_amb="LOT-1", batch_id=first)
						self.assertTrue(bam._drop_siblings_batch_id(doc))
						self.assertEqual((doc.batch_id, doc.flags), (None, {bam.BATCH_ID_FLAG: True}))
						world.f.db.get_value.assert_not_called()  # no single-row read

	def test_where_no_holder_has_it_as_its_title_it_is_emptied_whatever_the_order_read(self):
		lots = [
			lot("LOT-1", is_group=1),
			sub_lot("SUB-1", 1, batch_id="ZT-HAND-1"),
			sub_lot("SUB-2", 2, batch_id="ZT-HAND-1"),
		]
		for newest_first in (False, True):
			with self.subTest(newest_first=newest_first), SavingWorld(*lots) as world:
				world.newest_first = newest_first
				doc = world.new(custom_batch_level="2", parent_batch_amb="LOT-1", batch_id="ZT-HAND-1")
				self.assertTrue(bam._drop_siblings_batch_id(doc))
				self.assertEqual((doc.batch_id, doc.flags), (None, {}))

	def test_the_forms_duplicate_of_either_of_two_that_share_one_follows_its_own_title(self):
		lots, _first = self.shared()
		for source in ("SUB-1", "SUB-2"):
			for newest_first in (False, True):
				with self.subTest(source=source, newest_first=newest_first), SavingWorld(*lots) as world:
					world.newest_first = newest_first
					made = world.forms_duplicate(source)
					# TASKS-448 item C.2: "no copy" on `batch_id` and the title: the copy arrives with neither
					self.assertEqual((made["title"], made.get("batch_id")), (f"{LOT_NUMBER}-3", None))

	def test_duplicate_batch_decides_from_its_source_not_from_a_sibling(self):
		"""Review of TASKS-427, finding 8: the source is known. Its `batch_id` is its own title: the copy's is
		the copy's own title. It is not (the newer of the two, which kept the older's): the copy's is empty."""
		lots, _first = self.shared()
		for source, expected in (("SUB-1", f"{LOT_NUMBER}-3"), ("SUB-2", None)):
			for newest_first in (False, True):
				with self.subTest(source=source, newest_first=newest_first), SavingWorld(*lots) as world:
					world.newest_first = newest_first
					made = world.lots[bam.duplicate_batch(source)]
					self.assertEqual((made["title"], made["batch_id"]), (f"{LOT_NUMBER}-3", expected))
					world.f.get_all.assert_not_called()  # no sibling is asked
					self.assertEqual(world.made[-1].flags, {})  # the marker is used up

	def test_duplicate_batch_of_a_source_with_no_batch_id_or_a_hand_typed_one_gives_none(self):
		for batch_id in (None, "", "ZT-HAND-1"):
			with self.subTest(batch_id=batch_id), SavingWorld(*tree(batch_id=batch_id)) as world:
				made = world.lots[bam.duplicate_batch("SUB-1")]
				self.assertEqual(made["title"], f"{LOT_NUMBER}-3")
				self.assertIsNone(made["batch_id"])
				self.assertEqual(world.lots["SUB-1"]["batch_id"], batch_id)  # the source keeps its own

	def test_a_lot_is_not_touched(self):
		with SavingWorld(*tree()) as world:
			doc = world.new(custom_batch_level="1", batch_id=f"{LOT_NUMBER}-2", work_order_ref="WO-TEST-002")
			doc.insert()
			self.assertEqual(world.lots[doc.name]["batch_id"], f"{LOT_NUMBER}-2")

	def test_the_title_is_taken_once_and_only_with_the_marker(self):
		with SavingWorld(*tree()) as world:
			doc = world.new(title="ZT-TITLE", batch_id="ZT-KEEP")
			self.assertFalse(bam._own_batch_id(doc))
			self.assertEqual(doc.batch_id, "ZT-KEEP")
			doc.flags[bam.BATCH_ID_FLAG] = True
			self.assertTrue(bam._own_batch_id(doc))
			self.assertEqual((doc.batch_id, doc.flags), ("ZT-TITLE", {}))
			doc.set("title", "ZT-LATER")
			self.assertFalse(bam._own_batch_id(doc))
			self.assertEqual(doc.batch_id, "ZT-TITLE")

	def test_no_title_no_batch_id(self):
		with SavingWorld(*tree()) as world:
			doc = world.new(title=None)
			doc.flags[bam.BATCH_ID_FLAG] = True
			self.assertFalse(bam._own_batch_id(doc))
			self.assertIsNone(doc.batch_id)


class TestTheLotAbove(unittest.TestCase):
	LOTS = (lot("L"), lot("S", "2", "L"), lot("C", "3", "S"), lot("B", "4", "C"))

	def test_it_is_the_level_1_record_at_the_top_of_the_chain(self):
		with SavingWorld(*self.LOTS):
			for start in ("L", "S", "C", "B"):
				self.assertEqual(bam.lot_above(start)["name"], "L", start)

	def test_an_empty_level_is_a_lot(self):
		with SavingWorld(lot("L", level=None), lot("S", "2", "L")):
			self.assertEqual(bam.lot_above("S")["name"], "L")

	def test_no_record_no_lot(self):
		with SavingWorld(*self.LOTS, lot("S-LOST", "2", "L-GONE")):
			for start in (None, "", "NOT-THERE", "S-LOST", 7):
				self.assertIsNone(bam.lot_above(start), start)

	def test_a_circle_ends(self):
		with SavingWorld(lot("S-A", "2", "S-B"), lot("S-B", "2", "S-A")):
			self.assertIsNone(bam.lot_above("S-A"))


if __name__ == "__main__":
	unittest.main()
