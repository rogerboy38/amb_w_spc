# Review of TASKS-426, finding 1, DB-free: a blank new lot form sends NO title, and the title of a new record is
# the server's.
#
# Until this review the form script wrote a provisional code ("BATCH-" and six random characters at level 1, the
# parent's code with "-SUB" / "-CONT" below it) into the title of a blank new form. Before decision 450 the first
# save overwrote it; since "the title only when it is empty" it would have been kept for good.
#
#   * the form script writes that code to `custom_generated_batch_name` only (node, with a stubbed `frappe`;
#     skipped when node is not installed)
#   * ONE insert with the controller's naming and title steps AND the hooks that hooks.py registers, in Frappe's
#     order: a new Lot ends with title = its number, a hand-filled Sub-lot with the next free sibling title
#   * a browser tab that still runs the older script sends the code as a title: the server takes a title that is
#     character for character the provisional code sent with it, in a shape `generate_batch_code` makes, as no
#     title (`_drop_provisional_title`); any other title is kept as it arrived
#
# How the insert runs: `Inserted.insert` does what Frappe 16.17.5 `Document.insert` does around the events, in its
# order (defaults, `before_insert`, the name, `before_validate`, `validate`, `before_save`, the row is written,
# `after_insert`, `on_update`); at `validate` and `before_save` the controller's own step runs first, then the
# hooks, as `Document.run_method` does. Of the controller's `validate` and `before_save` only the naming and the
# title run (`set_batch_naming`, `auto_set_title`): the rest reads a site. The batch projection is not run.
#
# Run: python -m unittest amb_w_spc.tests.test_review_426_form_title   (no site needed)

import contextlib
import unittest
from unittest import mock

from amb_w_spc.sfc_manufacturing import golden_number as gn
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests import test_child_rules_at_insert_426 as rules
from amb_w_spc.tests.test_child_rules_at_insert_426 import DEFAULTS, lot, run_hooks
from amb_w_spc.tests.test_lot_quality_hierarchy import Fields
from amb_w_spc.tests.test_one_script_on_the_lot_form_425 import FormCase
from amb_w_spc.tests.test_stored_number_kept_426 import SWITCH

CODE_METHOD = "amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb.generate_batch_code"
BOM_CHECK = "amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb.check_bom_exists"
# what the controller itself does at an event, before the hooks of that event
CONTROLLER_STEPS = {
	"validate": lambda doc: doc.set_batch_naming(),
	"before_save": lambda doc: (doc.set_batch_naming(), doc.auto_set_title()),
}


class Inserted(Fields):
	"""A lot document, fields in memory, whose insert runs the registered hooks in Frappe's order and writes a
	row of `world`. As it is, it is a record that Frappe loaded WITHOUT the controller class: only hooks run."""

	def __init__(self, world, **fields):
		super().__init__(**fields)
		self.__dict__["_world"] = world

	def is_new(self):
		return self.__dict__.get("name") not in self._world.lots

	def get_doc_before_save(self):
		return self._world.lots.get(self.__dict__.get("name"))

	def append(self, table, row):
		self.__dict__[table] = [*(self.__dict__.get(table) or []), row]

	def stored(self):
		return {k: v for k, v in self.__dict__.items() if k not in ("flags", "_world")}

	def insert(self):
		world = self._world
		for fieldname, default in DEFAULTS.items():  # Document._set_defaults
			if self.get(fieldname) is None:
				self.set(fieldname, default)
		self._step("before_insert")
		self.name = world.take_name()  # set_new_name
		for event in ("before_validate", "validate", "before_save"):
			self._step(event)
		row = self.stored()  # db_insert
		self._step_after(row)
		return self

	def _step_after(self, row):
		world = self._world
		world.lots[self.name] = row
		try:
			self._step("after_insert")
			self._step("on_update")
		except Exception:
			del world.lots[self.name]  # the request fails: the write is rolled back
			raise
		world.lots[self.name] = self.stored()

	def _step(self, event):
		if isinstance(self, bam.BatchAMB) and event in CONTROLLER_STEPS:
			CONTROLLER_STEPS[event](self)
		run_hooks(self, event)


class Controlled(Inserted, bam.BatchAMB):
	"""The same document as the controller class: its naming and its title step run too."""

	def get_plant_code_for_batch(self):
		return "1"


class World(rules.World):
	"""The in-memory lot records of the child-rules tests, with the reads the minter, the fence and the title
	make answered from the same records; `controller` says which document a new record is."""

	def __init__(self, *lots, controller=True):
		super().__init__(*lots)
		self.controller = controller
		self.f.db.sql.side_effect = self.sql
		self.f.db.exists.side_effect = lambda doctype, name: name if name in self.lots else None

	def new(self, **fields):
		doc = (Controlled if self.controller else Inserted)(self, **fields)
		self.made.append(doc)
		return doc

	def sql(self, query, values=None, **kw):
		rows = self.lots.values()
		if "SELECT title" in query:  # the sibling titles
			parent, level, own = values
			return [
				[r.get("title")]
				for r in rows
				if r.get("parent_batch_amb") == parent
				and str(r.get("custom_batch_level")) == level
				and r["name"] != (own or "")
			]
		if "IFNULL(custom_golden_number, '') = %s" in query:  # the fence
			number, own = values
			return [
				[r["name"]]
				for r in rows
				if (r.get("custom_golden_number") or "") == number
				and str(r.get("custom_batch_level") or "1") == "1"
				and r["name"] != (own or "")
			][:1]
		return []

	def __enter__(self):
		super().__enter__()
		more = [
			mock.patch.object(gn, "frappe", self.f),
			mock.patch.object(gn, "mint_year_yy", lambda: "26"),
			mock.patch(SWITCH, return_value=False),
		]
		for cm in more:
			cm.__enter__()
		self.stack.extend(more)
		return self


# the Work Order's last segment starts with 014: the number minted for item 9907 at plant 1 in year 26
MINTED = "9907014261"


def blank_lot_form(**more):
	"""What a blank new form sends for a Lot once the user chose the Work Order (which brings the item)."""
	return dict(
		{"custom_batch_level": "1", "work_order_ref": "MFG-WO-01426", "item_to_manufacture": "9907"}, **more
	)


def hand_filled_sub_lot(**more):
	return dict(
		{"custom_batch_level": "2", "parent_batch_amb": "LOT-1", "work_order_ref": "WO-TEST-001"}, **more
	)


def tree():
	return [lot("LOT-1", is_group=1), lot("SUB-1", "2", "LOT-1", title="9907001261-1")]


@contextlib.contextmanager
def world(controller=True):
	with World(*tree(), controller=controller) as w:
		yield w


class TestOneInsertWithTheControllerAndTheHooks(unittest.TestCase):
	def test_a_new_lot_ends_with_its_number_as_its_title(self):
		# the form script still sends its provisional code in the code field; no title
		with world() as w:
			doc = w.new(**blank_lot_form(custom_generated_batch_name="BATCH-AB12CD")).insert()
			stored = w.lots[doc.name]
		self.assertEqual(stored["custom_golden_number"], MINTED)
		self.assertEqual(stored["title"], MINTED)
		self.assertEqual(stored["custom_generated_batch_name"], MINTED)  # the code was provisional

	def test_a_hand_filled_sub_lot_ends_with_the_next_sibling_title(self):
		with world() as w:
			doc = w.new(**hand_filled_sub_lot(custom_generated_batch_name="9907001261-SUB")).insert()
			stored = w.lots[doc.name]
		self.assertEqual(stored["title"], "9907001261-2")  # SUB-1 holds "-1"
		self.assertEqual(stored["custom_golden_number"], "9907001261")  # its Lot's
		self.assertEqual(stored["custom_generated_batch_name"], "9907001261")

	def test_a_hand_filled_container_too(self):
		with world() as w:
			doc = w.new(
				custom_batch_level="3",
				parent_batch_amb="SUB-1",
				custom_generated_batch_name="9907001261-CONT",
			).insert()
			self.assertEqual(w.lots[doc.name]["title"], "9907001261-1-C001")

	def test_two_sub_lots_made_one_after_the_other_differ(self):
		with world() as w:
			first = w.new(**hand_filled_sub_lot()).insert()
			second = w.new(**hand_filled_sub_lot()).insert()
			self.assertEqual(
				(w.lots[first.name]["title"], w.lots[second.name]["title"]), ("9907001261-2", "9907001261-3")
			)


class TestAnOlderFormScriptStillOpenInABrowser(unittest.TestCase):
	"""It sends its provisional code in BOTH fields. The server takes that title as no title."""

	def test_a_lot_gets_its_number_not_the_random_code(self):
		for code in ("BATCH-AB12CD", "BATCH-AB12CD34", "BATCH-ERROR-no such pa"):
			with self.subTest(code=code), world() as w:
				doc = w.new(**blank_lot_form(custom_generated_batch_name=code, title=code)).insert()
				self.assertEqual(w.lots[doc.name]["title"], MINTED)

	def test_a_sub_lot_and_a_container_get_their_sibling_title(self):
		for fields, title in (
			(hand_filled_sub_lot(), "9907001261-2"),
			({"custom_batch_level": "3", "parent_batch_amb": "SUB-1"}, "9907001261-1-C001"),
		):
			suffix = "SUB" if fields["custom_batch_level"] == "2" else "CONT"
			for code in (f"9907001261-{suffix}", f"PARENT-{suffix}"):
				with self.subTest(code=code), world() as w:
					doc = w.new(**dict(fields, custom_generated_batch_name=code, title=code)).insert()
					self.assertEqual(w.lots[doc.name]["title"], title)

	def test_the_same_without_the_controller_class(self):
		with world(controller=False) as w:
			code = "BATCH-AB12CD"
			doc = w.new(**blank_lot_form(custom_generated_batch_name=code, title=code)).insert()
			self.assertEqual(w.lots[doc.name]["title"], MINTED)

	def test_a_title_a_person_typed_is_kept(self):
		for more in (
			{"title": "Trial run of the new dryer"},  # no code beside it
			{"title": "Trial run", "custom_generated_batch_name": "BATCH-AB12CD"},  # not the code
			{
				"title": "BATCH-TYPED1",
				"custom_generated_batch_name": "BATCH-AB12CD",
			},  # its shape, not the code
			{"title": "9907-LEG-26", "custom_generated_batch_name": "9907-LEG-26"},  # the code, not its shape
		):
			with self.subTest(more=more), world() as w:
				doc = w.new(**blank_lot_form(**more)).insert()
				self.assertEqual(w.lots[doc.name]["title"], more["title"])

	def test_the_rule_reads_exactly_these(self):
		for title, code, emptied in (
			("BATCH-AB12CD", "BATCH-AB12CD", True),
			("9907001261-SUB", "9907001261-SUB", True),
			("9907001261-CONT", "9907001261-CONT", True),
			("9907001261-1", "9907001261", False),  # the form's Duplicate of a Sub-lot
			("9907001261", "9907001261", False),  # a Lot's own number in both
			("BATCH-AB12CD", "batch-ab12cd", False),
			("BATCH-AB12CD", None, False),
			(None, "BATCH-AB12CD", False),
			("-SUB", "-SUB", False),
		):
			with self.subTest(title=title, code=code):
				doc = Fields(title=title, custom_generated_batch_name=code)
				self.assertIs(bam._drop_provisional_title(doc), emptied)
				self.assertEqual(doc.title, None if emptied else title)
				self.assertEqual(doc.custom_generated_batch_name, code)  # never touched


class TestTheFormScriptSendsNoTitle(FormCase):
	def new_form(self, events, code, **doc):
		doc = dict({"name": "new-batch-amb-xyz", "docstatus": 0}, **doc)
		replies = {CODE_METHOD: {"message": {"code": code}}, BOM_CHECK: {"message": {"exists": False}}}
		return self.run_js(run=events, doc=doc, is_new=True, replies=replies)

	def written(self, out, fieldname):
		return [value for field, value in out["set"] if field == fieldname]

	def test_a_blank_new_lot_form_gets_the_code_and_no_title(self):
		out = self.new_form(["onload", "refresh"], "BATCH-AB12CD", custom_batch_level="1")
		self.assertEqual(self.written(out, "custom_generated_batch_name"), ["BATCH-AB12CD"])
		self.assertEqual(self.written(out, "title"), [])

	def test_a_new_sub_lot_or_container_form_gets_the_code_and_no_title(self):
		for level, code in (("2", "9907001261-SUB"), ("3", "9907001261-CONT")):
			for events in (["refresh"], ["custom_batch_level"], ["parent_batch_amb"]):
				with self.subTest(level=level, events=events):
					out = self.new_form(events, code, custom_batch_level=level, parent_batch_amb="LOT-1")
					self.assertEqual(self.written(out, "custom_generated_batch_name"), [code])
					self.assertEqual(self.written(out, "title"), [])

	def test_no_event_of_the_form_writes_the_title(self):
		for level in ("1", "2", "3"):
			with self.subTest(level=level):
				out = self.new_form(
					["onload", "refresh", "custom_batch_level", "parent_batch_amb", "refresh"],
					"CODE-X",
					custom_batch_level=level,
					parent_batch_amb=None if level == "1" else "LOT-1",
				)
				self.assertEqual(self.written(out, "title"), [])

	def test_the_code_of_a_lot_is_asked_once(self):
		# the title used to stop a second request; now the code's own field does
		out = self.new_form(
			["refresh", "refresh", "custom_batch_level"], "BATCH-AB12CD", custom_batch_level="1"
		)
		self.assertEqual([c["method"] for c in out["calls"]].count(CODE_METHOD), 1)

	def test_a_lot_form_that_has_a_title_asks_for_no_code(self):
		out = self.new_form(["refresh"], "BATCH-AB12CD", custom_batch_level="1", title="Typed by hand")
		self.assertNotIn(CODE_METHOD, [c["method"] for c in out["calls"]])
		self.assertEqual(self.written(out, "title"), [])
		self.assertEqual(self.written(out, "custom_generated_batch_name"), [])


if __name__ == "__main__":
	unittest.main()
