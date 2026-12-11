# TASKS-433 item C.3 (decision 490), lot app, DB-free: "moved" also covers a Sub-lot's Batch.
#
#   * a Stock Entry row whose Batch (or a Batch of its bundle) links to a SUB-LOT: the submit is refused when a
#     Container directly under that Sub-lot has no barrel rows; every such Container is named, once
#   * a Batch linked to a Container: as built in TASKS-427; a Batch linked to a Lot (level 1): not judged
#   * one read for the children, by the parent column
#
# The two reads are played on an in-memory SQLite database with the two tables they name; what MariaDB does with
# them (the index on the parent column) is the run on the scratch site.
#
# Run: python -m unittest amb_w_spc.tests.test_sub_lot_move_checks_barrels_433   (no site needed)

import inspect
import re
import sqlite3
import unittest

from amb_w_spc import hooks
from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.tests.test_barrels_when_a_container_moves_427 import REFUSAL
from amb_w_spc.tests.test_lot_quality import Refused, fake_frappe, site
from amb_w_spc.tests.test_lot_quality_hierarchy import Fields

MOVED = "moved in stock"
# name, level, parent
LOTS = (
	("LOT-1", "1", None),
	("SUB-MIXED", "2", "LOT-1"),  # one Container with barrels, one without
	("CON-M-FULL", "3", "SUB-MIXED"),
	("CON-M-EMPTY", "3", "SUB-MIXED"),
	("SUB-FULL", "2", "LOT-1"),  # both Containers with barrels
	("CON-F-1", "3", "SUB-FULL"),
	("CON-F-2", "3", "SUB-FULL"),
	("SUB-BARE", "2", "LOT-1"),  # no Container
	("SUB-EMPTY", "2", "LOT-1"),  # two Containers, none with barrels
	("CON-E-1", "3", "SUB-EMPTY"),
	("CON-E-2", "3", "SUB-EMPTY"),
	("BAR-E-1", "4", "CON-E-1"),  # a record under a Container, without barrel rows of its own
	("LOT-2", "1", None),  # a Lot with a Container directly under it, and a Sub-lot with an empty Container
	("CON-L2-DIRECT", "3", "LOT-2"),
	("SUB-L2", "2", "LOT-2"),
	("CON-L2-EMPTY", "3", "SUB-L2"),
	("LOT-OLD", None, None),  # a Lot whose level is empty, with a Container directly under it
	("CON-OLD", "3", "LOT-OLD"),
)
# parent, parenttype, parentfield
BARRELS = (
	("CON-M-FULL", "Batch AMB", "container_barrels"),
	("CON-F-1", "Batch AMB", "container_barrels"),
	("CON-F-1", "Batch AMB", "container_barrels"),
	("CON-F-2", "Batch AMB", "container_barrels"),
	# rows that are not barrel rows of that lot record
	("CON-E-1", "Other DocType", "container_barrels"),
	("CON-E-2", "Batch AMB", "other_table"),
)
# Batch -> the lot record it links (`Batch.custom_batch_amb`)
BATCHES = {
	"B-LOT-1": "LOT-1",
	"B-LOT-2": "LOT-2",
	"B-LOT-OLD": "LOT-OLD",
	"B-MIXED": "SUB-MIXED",
	"B-MIXED-TWO": "SUB-MIXED",
	"B-FULL": "SUB-FULL",
	"B-BARE": "SUB-BARE",
	"B-EMPTY": "SUB-EMPTY",
	"B-CON-EMPTY": "CON-M-EMPTY",
	"B-CON-FULL": "CON-M-FULL",
	"B-CON-E-1": "CON-E-1",
	"B-NONE": None,
}


class Database:
	"""`frappe.db.sql` for statements with named values over SQLite; every statement sent is listed."""

	def __init__(self, lots=LOTS, barrels=BARRELS):
		self.db = sqlite3.connect(":memory:")
		self.db.execute(
			"CREATE TABLE `tabBatch AMB` (name TEXT PRIMARY KEY, custom_batch_level TEXT, parent_batch_amb TEXT)"
		)
		self.db.execute(
			"CREATE TABLE `tabContainer Barrels` (parent TEXT, parenttype TEXT, parentfield TEXT)"
		)
		self.db.executemany("INSERT INTO `tabBatch AMB` VALUES (?, ?, ?)", lots)
		self.db.executemany("INSERT INTO `tabContainer Barrels` VALUES (?, ?, ?)", barrels)
		self.sent = []

	def sql(self, query, values=None, **kw):
		self.sent.append((" ".join(query.split()), dict(values or {})))
		bound = []

		def place(match):
			value = values[match.group(1)]
			if isinstance(value, tuple):
				bound.extend(value)
				return "(" + ", ".join("?" * len(value)) + ")"
			bound.append(value)
			return "?"

		return [tuple(row) for row in self.db.execute(re.sub(r"%\((\w+)\)s", place, query), bound)]


class Moves(unittest.TestCase):
	def entry(self, *rows):
		return Fields(doctype="Stock Entry", name="STE-TEST-1", items=[dict(row) for row in rows])

	def submit(self, *rows, bundles=None, lots=LOTS, barrels=BARRELS):
		"""Run the hook for a Stock Entry with `rows`. -> (the refusal's text or None, the database)."""
		f = fake_frappe()
		f.get_meta.return_value.has_field.side_effect = lambda name: name == "custom_batch_amb"

		def get_all(doctype, filters=None, pluck=None, **kwargs):
			if doctype == "Serial and Batch Entry":
				return list((bundles or {}).get(filters["parent"], []))
			assert (doctype, pluck) == ("Batch", "custom_batch_amb"), (doctype, pluck)
			return [BATCHES[name] for name in filters["name"][1]]

		f.get_all.side_effect = get_all
		database = Database(lots, barrels)
		f.db.sql.side_effect = database.sql
		with site(frappe=f):
			try:
				self.assertIsNone(lq.refuse_move_without_barrels(self.entry(*rows), "before_submit"))
			except Refused:
				f.throw.assert_called_once()
				self.assertEqual(f.throw.call_args.kwargs, {"title": "Container barrels"})
				self.assertIs(f.throw.call_args.args[1], f.ValidationError)
				return f.throw.call_args.args[0], database
		f.throw.assert_not_called()
		return None, database

	def refused(self, *rows, **kw):
		return self.submit(*rows, **kw)[0]


class TestASubLotsMove(Moves):
	def test_one_container_with_barrels_and_one_without_is_refused_naming_the_one(self):
		for row in (
			{"batch_no": "B-MIXED", "s_warehouse": "ZT Source"},
			{"batch_no": "B-MIXED", "t_warehouse": "ZT Target"},
		):
			with self.subTest(row=row):
				self.assertEqual(self.refused(row), REFUSAL.format("CON-M-EMPTY", MOVED))

	def test_both_containers_with_barrels_the_submit_goes_on(self):
		self.assertIsNone(self.refused({"batch_no": "B-FULL"}))

	def test_a_sub_lot_with_no_container_the_submit_goes_on(self):
		self.assertIsNone(self.refused({"batch_no": "B-BARE"}))

	def test_every_container_without_barrels_is_named_in_order(self):
		self.assertEqual(self.refused({"batch_no": "B-EMPTY"}), REFUSAL.format("CON-E-1, CON-E-2", MOVED))
		self.assertEqual(
			self.refused({"batch_no": "B-EMPTY"}, {"batch_no": "B-MIXED"}, {"batch_no": "B-FULL"}),
			REFUSAL.format("CON-E-1, CON-E-2, CON-M-EMPTY", MOVED),
		)

	def test_several_rows_that_name_the_same_sub_lot_name_its_container_once(self):
		rows = [{"batch_no": "B-MIXED", "s_warehouse": "ZT Source"}] * 3
		self.assertEqual(self.refused(*rows), REFUSAL.format("CON-M-EMPTY", MOVED))
		# two Batches of the same Sub-lot, on two rows
		self.assertEqual(
			self.refused({"batch_no": "B-MIXED"}, {"batch_no": "B-MIXED-TWO"}),
			REFUSAL.format("CON-M-EMPTY", MOVED),
		)

	def test_a_container_named_by_a_row_of_its_own_and_through_its_sub_lot_is_named_once(self):
		self.assertEqual(
			self.refused({"batch_no": "B-CON-EMPTY"}, {"batch_no": "B-MIXED"}),
			REFUSAL.format("CON-M-EMPTY", MOVED),
		)

	def test_the_batches_of_a_rows_bundle_count_too(self):
		rows = ({"serial_and_batch_bundle": "SBB-1", "item_code": "9907"},)
		self.assertEqual(
			self.refused(*rows, bundles={"SBB-1": ["B-FULL", "B-MIXED", None]}),
			REFUSAL.format("CON-M-EMPTY", MOVED),
		)
		self.assertIsNone(self.refused(*rows, bundles={"SBB-1": ["B-FULL", "B-BARE"]}))

	def test_rows_that_are_not_barrel_rows_of_the_container_do_not_count(self):
		# CON-E-1 and CON-E-2 have rows of another DocType and of another table under their names
		self.assertEqual(self.refused({"batch_no": "B-EMPTY"}), REFUSAL.format("CON-E-1, CON-E-2", MOVED))

	def test_a_record_under_a_container_is_not_named(self):
		text = self.refused({"batch_no": "B-EMPTY"})
		self.assertNotIn("BAR-E-1", text)

	def test_the_sentence_is_the_one_of_a_containers_move(self):
		through_sub_lot = self.refused({"batch_no": "B-MIXED"})
		itself = self.refused({"batch_no": "B-CON-EMPTY"})
		self.assertEqual(through_sub_lot, itself)
		self.assertIn("A Container cannot be moved in stock without its barrels", through_sub_lot)


class TestWhatIsNotJudged(Moves):
	def test_a_batch_linked_to_a_lot_is_not_judged(self):
		# LOT-1 has Sub-lots with empty Containers; LOT-2 and LOT-OLD have an empty Container directly under them
		for batch in ("B-LOT-1", "B-LOT-2", "B-LOT-OLD"):
			with self.subTest(batch=batch):
				self.assertIsNone(self.refused({"batch_no": batch}))
		self.assertIsNone(
			self.refused({"batch_no": "B-LOT-1"}, {"batch_no": "B-LOT-2"}, {"batch_no": "B-LOT-OLD"})
		)

	def test_a_lot_on_one_row_does_not_excuse_a_sub_lot_on_another(self):
		self.assertEqual(
			self.refused({"batch_no": "B-LOT-1"}, {"batch_no": "B-MIXED"}),
			REFUSAL.format("CON-M-EMPTY", MOVED),
		)

	def test_a_batch_linked_to_a_container_is_judged_as_built(self):
		self.assertEqual(self.refused({"batch_no": "B-CON-EMPTY"}), REFUSAL.format("CON-M-EMPTY", MOVED))
		self.assertIsNone(self.refused({"batch_no": "B-CON-FULL"}))
		# a Container is not read for what stands under it
		self.assertEqual(self.refused({"batch_no": "B-CON-E-1"}), REFUSAL.format("CON-E-1", MOVED))

	def test_a_batch_that_links_no_lot_record_and_a_row_without_a_batch(self):
		text, database = self.submit({"batch_no": "B-NONE"}, {"item_code": "9907"})
		self.assertIsNone(text)
		self.assertEqual(database.sent, [])

	def test_a_draft_is_still_not_judged(self):
		# TASKS-500 items A1/A2: the barrels are judged at the submit only; the stock Batch's hook (`before_validate`,
		# switch off by default) judges no barrel
		self.assertEqual(
			hooks.doc_events["Stock Entry"]["before_submit"],
			["amb_w_spc.sfc_manufacturing.lot_quality.refuse_move_without_barrels"],
		)
		self.assertEqual(set(hooks.doc_events["Stock Entry"]), {"before_submit", "before_validate"})
		self.assertNotIn(
			"refuse_move_without_barrels", str(hooks.doc_events["Stock Entry"]["before_validate"])
		)


class TestTheReads(Moves):
	def test_two_reads_the_one_as_built_and_one_for_the_children(self):
		_text, database = self.submit(
			{"batch_no": "B-MIXED"}, {"batch_no": "B-CON-FULL"}, {"batch_no": "B-LOT-1"}
		)
		(own, own_values), (children, values) = database.sent
		names = ("CON-M-FULL", "LOT-1", "SUB-MIXED")
		self.assertIn("WHERE lot.name IN %(names)s", own)
		self.assertEqual(own_values["names"], names)
		self.assertEqual(
			values,
			{
				"names": names,
				"level": "3",
				"above": "2",
				"doctype": "Batch AMB",
				"table": "container_barrels",
			},
		)
		# by the parent column as it is (its index can serve it), for Containers, under a Sub-lot only
		self.assertIn(
			"WHERE lot.parent_batch_amb IN %(names)s AND lot.custom_batch_level = %(level)s", children
		)
		self.assertIn(
			"above.name = lot.parent_batch_amb AND above.custom_batch_level = %(above)s",
			children,
		)
		self.assertIn("NOT EXISTS ( SELECT 1 FROM `tabContainer Barrels` barrel", children)
		self.assertIsNone(re.search(r"\w+\(\s*lot\.parent_batch_amb", children), children)
		for word in ("FOR UPDATE", "UPDATE `", "INSERT", "DELETE"):
			self.assertNotIn(word, children)

	def test_the_children_read_alone(self):
		database = Database()
		f = fake_frappe()
		f.db.sql.side_effect = database.sql
		with site(frappe=f):
			under = lq.containers_without_barrels_under
			self.assertEqual(under(["SUB-MIXED"]), ["CON-M-EMPTY"])
			self.assertEqual(under(["SUB-FULL"]), [])
			self.assertEqual(under(["SUB-BARE"]), [])
			self.assertEqual(
				under(["SUB-EMPTY", "SUB-MIXED", "SUB-EMPTY"]), ["CON-E-1", "CON-E-2", "CON-M-EMPTY"]
			)
			# a Lot (also one with Containers directly under it), a Container, a name that is no record
			self.assertEqual(under(["LOT-1", "LOT-2", "LOT-OLD", "CON-E-1", "NO-SUCH-RECORD"]), [])
			self.assertEqual(len(database.sent), 5)

	def test_no_name_no_read(self):
		f = fake_frappe()
		with site(frappe=f):
			for names in (None, [], [None, ""], [7]):
				self.assertEqual(lq.containers_without_barrels_under(names), [])
		f.db.sql.assert_not_called()

	def test_the_levels_are_the_modules_own(self):
		self.assertEqual((lq.SUB_LOT_LEVEL, lq.CONTAINER_LEVEL), ("2", "3"))

	def test_the_label_and_the_release_ask_as_before(self):
		# the Sub-lot's children are asked for a MOVE only (decision 490)
		users = [
			name
			for name, fn in inspect.getmembers(lq, inspect.isfunction)
			if fn.__module__ == lq.__name__
			and name != "containers_without_barrels_under"
			and "containers_without_barrels_under(" in inspect.getsource(fn)
		]
		self.assertEqual(users, ["refuse_move_without_barrels"])
		f = fake_frappe()
		database = Database()
		f.db.sql.side_effect = database.sql
		with site(frappe=f):
			for action in (lq.BARRELS_LABELLED, lq.BARRELS_RELEASED):
				self.assertIsNone(lq.refuse_container_without_barrels("SUB-MIXED", action))
				with self.assertRaises(Refused):
					lq.refuse_container_without_barrels("CON-M-EMPTY", action)
		self.assertEqual(len(database.sent), 4)
		for statement, _values in database.sent:
			self.assertNotIn("parent_batch_amb", statement)


if __name__ == "__main__":
	unittest.main()
