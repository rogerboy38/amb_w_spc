# TASKS-427 item A.6 (decision 464), DB-free: a Sub-lot or a Container always carries its Lot's Work Order.
#
#   * at its insert by any path (the hierarchy button, a direct call, a hand-filled form, the form's Duplicate,
#     an import or API insert): an empty Work Order is the LOT's; another one is refused, before a name is taken
#   * at a save of a stored record that changes its Work Order, its parent or its level: the same rule; a save
#     that leaves them alone does not ask again (a stored difference from before this task stops nothing)
#   * the Lot is the level 1 record at the top of the chain: a Container is judged against its Lot, not against
#     the Sub-lot above it
#   * a Lot with no Work Order, a record with no Lot above it, a Lot itself: nothing is judged
#
# How it runs: the document double and the in-memory lot records of test_child_rules_at_insert_426.
#
# Run: python -m unittest amb_w_spc.tests.test_child_on_its_lots_work_order_427   (no site needed)

import copy as copy_module
import csv
import pathlib
import re
import unittest
from unittest import mock

from amb_w_spc import hooks
from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_child_rules_at_insert_426 import (
	NO_COPY,
	World,
	by_a_direct_call,
	by_a_hand_filled_form,
	by_the_button,
	lot,
)
from amb_w_spc.tests.test_lot_quality import Refused
from amb_w_spc.tests.test_lot_quality_hierarchy import Fields

ES_CSV = pathlib.Path(lq.__file__).resolve().parents[1] / "translations" / "es.csv"
LOTS_WO, OTHER_WO = "WO-TEST-001", "WO-TEST-777"
REFUSAL = (
	"{0} cannot be on Work Order {1}: its Lot, {2}, is made on Work Order {3}, and a Sub-lot or a Container "
	"always carries its Lot's Work Order. Set the Work Order to {3}, or leave it empty and it is filled. Nothing "
	"has been written."
)
HOOK = "amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb.batch_amb_lot_work_order"


def lots(**sub_lot):
	"""A Lot on WO-TEST-001 with a Sub-lot and a Container."""
	return [
		lot("LOT-1", is_group=1),
		lot("SUB-1", "2", "LOT-1", **dict({"title": "9907001261-1", "is_group": 1}, **sub_lot)),
		lot("CON-1", "3", "SUB-1", title="9907001261-1-C001"),
	]


class Stored(Fields):
	"""A stored lot record being saved: `before` is its row, `changes` what the save brings."""

	def __init__(self, before, **changes):
		super().__init__(**dict(before, **changes))
		self.__dict__["_before"] = Fields(**before)

	def get_doc_before_save(self):
		return self._before

	def is_new(self):
		return False


class TestAtTheInsert(unittest.TestCase):
	def test_by_every_path_a_child_with_no_work_order_of_its_own_carries_its_lots(self):
		def by_a_form_with_no_work_order(world, level, parent):
			return world.new(custom_batch_level=level, parent_batch_amb=parent).insert().name

		def by_the_forms_duplicate(world, level, parent):
			source = world.lots[by_the_button(world, level, parent)]
			fields = {k: v for k, v in source.items() if k not in NO_COPY and k != "name"}
			return world.new(**fields).insert().name

		paths = (
			by_the_button,
			by_a_direct_call,
			by_a_hand_filled_form,
			by_a_form_with_no_work_order,
			by_the_forms_duplicate,
		)
		for level, parent in (("2", "LOT-1"), ("3", "SUB-1")):
			for path in paths:
				with self.subTest(level=level, path=path.__name__), World(*lots()) as world:
					self.assertEqual(world.lots[path(world, level, parent)]["work_order_ref"], LOTS_WO)

	def refused(self, level, parent, tree=None, **fields):
		with World(*(tree or lots())) as world:
			before = copy_module.deepcopy(world.lots)
			doc = world.new(custom_batch_level=level, parent_batch_amb=parent, **fields)
			with self.assertRaises(Refused):
				doc.insert()
			self.assertEqual(world.lots, before)
			self.assertEqual((world.names_taken, world.column_writes), (0, []))
			return world.f.throw.call_args

	def test_another_work_order_is_refused_before_a_name_is_taken(self):
		for level, parent in (("2", "LOT-1"), ("3", "SUB-1")):
			with self.subTest(level=level):
				((message,), kwargs) = self.refused(level, parent, work_order_ref=OTHER_WO)
				self.assertEqual(message, REFUSAL.format("This new record", OTHER_WO, "LOT-1", LOTS_WO))
				self.assertEqual(kwargs, {"title": "Not its Lot's Work Order"})

	def test_the_older_work_order_field_is_judged_too(self):
		((message,), _kwargs) = self.refused("2", "LOT-1", work_order_ref=LOTS_WO, work_order=OTHER_WO)
		self.assertIn(f"cannot be on Work Order {OTHER_WO}", message)
		((message,), _kwargs) = self.refused("2", "LOT-1", work_order=OTHER_WO)
		self.assertIn(f"cannot be on Work Order {OTHER_WO}", message)

	def test_the_older_field_with_the_lots_work_order_is_kept_and_not_filled_when_empty(self):
		with World(*lots()) as world:
			doc = world.new(custom_batch_level="2", parent_batch_amb="LOT-1", work_order=LOTS_WO).insert()
			self.assertEqual(
				(world.lots[doc.name]["work_order_ref"], world.lots[doc.name]["work_order"]),
				(LOTS_WO, LOTS_WO),
			)
			doc = world.new(custom_batch_level="2", parent_batch_amb="LOT-1").insert()
			self.assertIsNone(world.lots[doc.name].get("work_order"))

	def test_a_duplicate_that_was_given_another_work_order_is_refused(self):
		with World(*lots()) as world:
			fields = {k: v for k, v in world.lots["SUB-1"].items() if k not in NO_COPY and k != "name"}
			with self.assertRaises(Refused):
				world.new(**dict(fields, work_order_ref=OTHER_WO)).insert()
			self.assertEqual(world.names_taken, 0)

	def test_the_record_is_named_when_it_arrives_with_a_name(self):
		with World(*lots()) as world:
			doc = world.new(
				name="LOTE-SENT", custom_batch_level="2", parent_batch_amb="LOT-1", work_order_ref=OTHER_WO
			)
			with self.assertRaises(Refused):
				doc.insert()
			self.assertTrue(world.f.throw.call_args.args[0].startswith("LOTE-SENT cannot be on Work Order"))


class TestTheLotIsTheLevel1Record(unittest.TestCase):
	"""A Sub-lot stored on another Work Order than its Lot's (a record from before this task)."""

	def test_a_container_with_no_work_order_takes_the_lots_not_the_sub_lots(self):
		with World(*lots(work_order_ref=OTHER_WO)) as world:
			doc = world.new(custom_batch_level="3", parent_batch_amb="SUB-1").insert()
			self.assertEqual(world.lots[doc.name]["work_order_ref"], LOTS_WO)

	def test_a_container_that_names_the_sub_lots_work_order_is_refused(self):
		with World(*lots(work_order_ref=OTHER_WO)) as world:
			doc = world.new(custom_batch_level="3", parent_batch_amb="SUB-1", work_order_ref=OTHER_WO)
			with self.assertRaises(Refused):
				doc.insert()
			self.assertIn(
				"its Lot, LOT-1, is made on Work Order WO-TEST-001", world.f.throw.call_args.args[0]
			)

	def test_the_buttons_container_under_it_is_made_on_the_lots_work_order(self):
		for path in (by_the_button, by_a_direct_call):
			with self.subTest(path=path.__name__), World(*lots(work_order_ref=OTHER_WO)) as world:
				self.assertEqual(world.lots[path(world, "3", "SUB-1")]["work_order_ref"], LOTS_WO)

	def test_duplicate_batch_of_a_container_under_it_too(self):
		with World(*lots(work_order_ref=OTHER_WO)) as world:
			world.f.copy_doc.side_effect = lambda source: world.new(
				**{
					k: copy_module.deepcopy(v)
					for k, v in source.__dict__.items()
					if k not in ("flags", "name")
				}
			)
			self.assertEqual(world.lots[bam.duplicate_batch("CON-1")]["work_order_ref"], LOTS_WO)
		# ... also when the Lot names its Work Order in the older field only
		tree = lots(work_order_ref=OTHER_WO)
		tree[0].update(work_order_ref=None, work_order="WO-TEST-OLD")
		with World(*tree) as world:
			world.f.copy_doc.side_effect = lambda source: world.new(
				**{
					k: copy_module.deepcopy(v)
					for k, v in source.__dict__.items()
					if k not in ("flags", "name")
				}
			)
			world.lots["CON-1"]["work_order_ref"] = "WO-TEST-OLD"
			self.assertEqual(world.lots[bam.duplicate_batch("CON-1")]["work_order_ref"], "WO-TEST-OLD")

	def test_a_lot_that_names_its_work_order_in_the_older_field_only(self):
		tree = lots()
		tree[0].update(work_order_ref=None, work_order="WO-TEST-OLD")
		tree[1].update(work_order_ref="WO-TEST-OLD")
		with World(*tree) as world:
			doc = world.new(custom_batch_level="2", parent_batch_amb="LOT-1").insert()
			self.assertEqual(world.lots[doc.name]["work_order_ref"], "WO-TEST-OLD")
			with self.assertRaises(Refused):
				world.new(custom_batch_level="2", parent_batch_amb="LOT-1", work_order_ref=LOTS_WO).insert()
			self.assertEqual(
				world.lots[bam.create_child_batch("SUB-1", "3")["name"]]["work_order_ref"], "WO-TEST-OLD"
			)


class TestWhereNothingIsJudged(unittest.TestCase):
	def test_a_lot_with_no_work_order_leaves_its_children_as_they_arrive(self):
		tree = [lot("LOT-1", work_order_ref=None), lot("SUB-1", "2", "LOT-1", work_order_ref=None)]
		with World(*tree) as world:
			doc = world.new(
				custom_batch_level="2", parent_batch_amb="LOT-1", work_order_ref=OTHER_WO
			).insert()
			self.assertEqual(world.lots[doc.name]["work_order_ref"], OTHER_WO)
			doc = world.new(custom_batch_level="2", parent_batch_amb="LOT-1").insert()
			self.assertIsNone(world.lots[doc.name].get("work_order_ref"))
			world.f.throw.assert_not_called()

	def test_a_lot_is_the_record_that_names_the_work_order(self):
		with World(*lots()) as world:
			doc = world.new(custom_batch_level="1", work_order_ref=OTHER_WO)
			self.assertIsNone(bam.carry_lots_work_order(doc))
			doc.insert()
			self.assertEqual(world.lots[doc.name]["work_order_ref"], OTHER_WO)
			# also a level 1 record that names a parent: its own rule refuses that, not this one
			doc = world.new(custom_batch_level="1", parent_batch_amb="LOT-1", work_order_ref=OTHER_WO)
			self.assertIsNone(bam.carry_lots_work_order(doc))

	def test_a_record_with_no_lot_above_it_is_not_this_rules_to_refuse(self):
		tree = [lot("SUB-LOST", "2", "LOT-GONE"), lot("S-A", "2", "S-B"), lot("S-B", "2", "S-A")]
		with World(*tree) as world:
			for parent in (None, "NOT-THERE", "SUB-LOST", "S-A"):
				doc = world.new(custom_batch_level="3", parent_batch_amb=parent, work_order_ref=OTHER_WO)
				self.assertIsNone(bam.carry_lots_work_order(doc), parent)
				self.assertEqual(doc.work_order_ref, OTHER_WO)
			world.f.throw.assert_not_called()


class TestAtASaveOfAStoredRecord(unittest.TestCase):
	def save(self, tree, name, **changes):
		with World(*tree) as world:
			doc = Stored(world.lots[name], **changes)
			try:
				bam.batch_amb_lot_work_order(doc, "before_validate")
			except Refused:
				return None, world
			return doc, world

	def test_it_is_hooked_before_the_validation_after_the_guard(self):
		events = hooks.doc_events["Batch AMB"]["before_validate"]
		self.assertEqual(events[1:], [HOOK])
		self.assertTrue(events[0].endswith(".batch_amb_quality_status_guard"))
		self.assertNotIn(
			HOOK,
			[
				path
				for event, paths in hooks.doc_events["Batch AMB"].items()
				if event != "before_validate"
				for path in paths
			],
		)

	def test_a_work_order_changed_to_another_is_refused(self):
		for name in ("SUB-1", "CON-1"):
			with self.subTest(name=name):
				doc, world = self.save(lots(), name, work_order_ref=OTHER_WO)
				self.assertIsNone(doc)
				self.assertEqual(
					world.f.throw.call_args.args[0], REFUSAL.format(name, OTHER_WO, "LOT-1", LOTS_WO)
				)

	def test_the_older_field_changed_to_another_is_refused(self):
		doc, _world = self.save(lots(), "SUB-1", work_order=OTHER_WO)
		self.assertIsNone(doc)

	def test_a_save_that_changes_nothing_of_it_passes(self):
		doc, world = self.save(lots(), "SUB-1", planned_qty=12.0)
		self.assertEqual(doc.work_order_ref, LOTS_WO)
		world.f.throw.assert_not_called()

	def test_a_record_moved_under_a_lot_on_another_work_order_is_refused(self):
		tree = [*lots(), lot("LOT-2", work_order_ref=OTHER_WO)]
		doc, world = self.save(tree, "SUB-1", parent_batch_amb="LOT-2")
		self.assertIsNone(doc)
		self.assertEqual(world.f.throw.call_args.args[0], REFUSAL.format("SUB-1", LOTS_WO, "LOT-2", OTHER_WO))
		# moved with its Work Order emptied: it takes the new Lot's
		doc, _world = self.save(tree, "SUB-1", parent_batch_amb="LOT-2", work_order_ref=None)
		self.assertEqual(doc.work_order_ref, OTHER_WO)

	def test_a_lot_made_a_sub_lot_of_a_lot_on_another_work_order_is_refused(self):
		tree = [*lots(), lot("LOT-2", work_order_ref=OTHER_WO)]
		doc, _world = self.save(tree, "LOT-2", custom_batch_level="2", parent_batch_amb="LOT-1")
		self.assertIsNone(doc)

	def test_a_stored_difference_from_before_this_task_stops_no_other_save(self):
		tree = lots(work_order_ref=OTHER_WO)
		doc, world = self.save(tree, "SUB-1", planned_qty=12.0)
		self.assertEqual(doc.work_order_ref, OTHER_WO)
		world.f.throw.assert_not_called()
		world.f.db.get_value.assert_not_called()  # the Lot is not even read
		# ... and it is corrected by setting the Lot's Work Order
		doc, world = self.save(tree, "SUB-1", work_order_ref=LOTS_WO)
		self.assertEqual(doc.work_order_ref, LOTS_WO)
		# ... while any other change of it is still refused
		doc, _world = self.save(tree, "SUB-1", work_order_ref="WO-TEST-888")
		self.assertIsNone(doc)

	def test_an_empty_work_order_is_filled_at_any_save(self):
		tree = lots(work_order_ref=None)
		doc, _world = self.save(tree, "SUB-1", planned_qty=12.0)
		self.assertEqual(doc.work_order_ref, LOTS_WO)
		doc, _world = self.save(lots(), "SUB-1", work_order_ref=None)  # emptied by hand in this save
		self.assertEqual(doc.work_order_ref, LOTS_WO)

	def test_an_unchanged_save_only_fills_and_is_never_refused(self):
		"""Review of TASKS-427, finding 6: a stored Sub-lot or Container with an EMPTY `work_order_ref` and an
		older `work_order` that differs from its Lot's was refused at every save, an approval's own included.
		Saved with none of the three changed it is not refused: `work_order_ref` takes the Lot's, the older
		field stays as stored."""
		for name in ("SUB-1", "CON-1"):
			with self.subTest(name=name):
				tree = lots()
				next(r for r in tree if r["name"] == name).update(work_order_ref=None, work_order=OTHER_WO)
				for changes in ({}, {"planned_qty": 12.0}, {"quality_status": "Passed"}):
					doc, world = self.save(tree, name, **changes)
					world.f.throw.assert_not_called()
					self.assertEqual((doc.work_order_ref, doc.work_order), (LOTS_WO, OTHER_WO))

	def test_the_same_record_with_its_work_order_changed_is_still_refused(self):
		tree = lots(work_order_ref=None, work_order=OTHER_WO)
		third = "WO-TEST-888"
		for changes, named in (
			({"work_order_ref": third}, third),
			({"work_order": third}, third),
			# ... and at a change of its parent or level the stored older field is judged, as before
			({"custom_batch_level": "3"}, OTHER_WO),
		):
			with self.subTest(changes=changes):
				doc, world = self.save(tree, "SUB-1", **changes)
				self.assertIsNone(doc)
				self.assertEqual(
					world.f.throw.call_args.args[0], REFUSAL.format("SUB-1", named, "LOT-1", LOTS_WO)
				)

	def test_fill_only_judges_nothing(self):
		with World(*lots()) as world:
			doc = Stored(world.lots["SUB-1"], work_order_ref=OTHER_WO, work_order=OTHER_WO)
			self.assertEqual(bam.carry_lots_work_order(doc, fill_only=True), LOTS_WO)
			self.assertEqual(
				(doc.work_order_ref, doc.work_order), (OTHER_WO, OTHER_WO)
			)  # nothing overwritten
			world.f.throw.assert_not_called()

	def test_a_lot_is_not_judged_by_this_rule(self):
		# TASKS-446 item B.5 (decision 570): a Lot re-pointed at a save is judged by "one Work Order, one Lot"
		# (`_refuse_second_lot_at_save`; test_work_order_at_a_save_446), never by its Lot's Work Order
		with (
			mock.patch.object(bam, "_refuse_second_lot_at_save") as one_lot,
			mock.patch.object(bam, "carry_lots_work_order") as rule,
		):
			doc, world = self.save(lots(), "LOT-1", work_order_ref=OTHER_WO)
		self.assertEqual(doc.work_order_ref, OTHER_WO)
		rule.assert_not_called()
		one_lot.assert_called_once_with(doc)
		world.f.db.get_value.assert_not_called()

	def test_an_insert_is_not_judged_a_second_time_here(self):
		with World(*lots()), mock.patch.object(bam, "carry_lots_work_order") as rule:
			doc = Fields(custom_batch_level="2", parent_batch_amb="LOT-1", work_order_ref=OTHER_WO)
			doc.is_new = lambda: True
			bam.batch_amb_lot_work_order(doc, "before_validate")
			rule.assert_not_called()

	def test_a_document_that_cannot_show_its_stored_row_is_judged(self):
		# as the guard: a save with nothing to compare against is judged like an insert
		with World(*lots()) as world:
			doc = Fields(**dict(world.lots["SUB-1"], work_order_ref=OTHER_WO))
			doc.get_doc_before_save = lambda: None
			with self.assertRaises(Refused):
				bam.batch_amb_lot_work_order(doc, "before_validate")


class TestTheTexts(unittest.TestCase):
	def test_they_have_spanish_rows_with_the_same_placeholders(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		for text in (REFUSAL, "This new record", "Not its Lot's Work Order"):
			with self.subTest(text=text):
				self.assertTrue(shipped.get(text))
				self.assertEqual(
					sorted(set(re.findall(r"\{\d+\}", text))),
					sorted(set(re.findall(r"\{\d+\}", shipped[text]))),
				)

	def test_the_work_order_of_a_record(self):
		self.assertEqual(bam.work_order_of({"work_order_ref": "A", "work_order": "B"}), "A")
		self.assertEqual(bam.work_order_of({"work_order_ref": "", "work_order": "B"}), "B")
		for nothing in (None, {}, {"work_order_ref": None, "work_order": ""}):
			self.assertIsNone(bam.work_order_of(nothing))


if __name__ == "__main__":
	unittest.main()
