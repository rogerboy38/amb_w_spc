# TASKS-426 item H.2, DB-free: the parent list of the hierarchy dialog shows the record's NAME beside its title, so
# that two entries can always be told apart.
#
# The case that asked for it (TASKS-425 site run, finding 1): two Sub-lots of one Lot ended with the same title,
# and a Container asked from that Lot offers both. The name is unique; the title is not.
#
#   * the server composes what is shown (`hierarchy_parents`: "label" = the name, with the title beside it)
#   * the form shows that label in the choice list and in the one-parent line; for an answer without a label it
#     composes the same text itself
#
# The server function runs for real over an in-memory set of lot records; the form script runs under node with a
# stubbed `frappe` (skipped when node is not installed).
#
# Run: python -m unittest amb_w_spc.tests.test_hierarchy_parent_names_426   (no site needed)

import shutil
import unittest

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests import test_hierarchy_button_425 as button
from amb_w_spc.tests.test_hierarchy_button_425 import Site, lot

SAME_TITLE = [
	lot("LOT-Z", "1", title="9907001261"),
	lot("SUB-Z1", "2", "LOT-Z", title="9907001261-2"),
	lot("SUB-Z2", "2", "LOT-Z", title="9907001261-2"),  # the same title as its sibling
	lot("SUB-Z3", "2", "LOT-Z", title=None),  # no title
	lot("SUB-Z4", "2", "LOT-Z", title="SUB-Z4"),  # its title is its name
]


class TestTheServerNamesBoth(unittest.TestCase):
	def entries(self, asked_from="LOT-Z", level="3"):
		with Site(lots=SAME_TITLE):
			return bam.hierarchy_parents(asked_from, level)

	def test_two_sub_lots_with_the_same_title_are_told_apart_by_name(self):
		first, second = self.entries()[:2]
		self.assertEqual(first["title"], second["title"])
		self.assertEqual(
			(first["label"], second["label"]), ("SUB-Z1 (9907001261-2)", "SUB-Z2 (9907001261-2)")
		)

	def test_every_label_starts_with_the_name_and_no_two_are_the_same(self):
		entries = self.entries()
		self.assertEqual(len(entries), 4)
		for entry in entries:
			self.assertTrue(entry["label"].startswith(entry["name"]), entry)
		self.assertEqual(len({entry["label"] for entry in entries}), len(entries))

	def test_a_record_with_no_title_of_its_own_is_shown_by_its_name_alone(self):
		labels = {entry["name"]: entry["label"] for entry in self.entries()}
		self.assertEqual((labels["SUB-Z3"], labels["SUB-Z4"]), ("SUB-Z3", "SUB-Z4"))

	def test_the_one_parent_of_a_sub_lot_carries_both_too(self):
		self.assertEqual(
			self.entries("SUB-Z1", "2"),
			[{"name": "LOT-Z", "title": "9907001261", "label": "LOT-Z (9907001261)"}],
		)

	def test_the_name_and_the_title_are_still_there_as_they_were(self):
		for entry in self.entries():
			self.assertEqual(set(entry), {"name", "title", "label"})


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestTheFormShowsBoth(unittest.TestCase):
	# the dialog harness of the hierarchy button's own tests (its tests run where they live)
	run_js = button.TestTheForm.run_js
	press = button.TestTheForm.press

	def choice(self, parents):
		_out, dialog = self.press(
			"1",
			steps=[{"set": {"level": "3"}}],
			parents={"by_level": {"2": {"message": []}, "3": {"message": parents}}},
		)
		return dialog

	def test_the_choice_list_shows_the_servers_label(self):
		with Site(lots=SAME_TITLE):
			parents = bam.hierarchy_parents("LOT-Z", "3")
		dialog = self.choice(parents)
		self.assertEqual(
			dialog["parent"]["options"],
			[
				{"value": "SUB-Z1", "label": "SUB-Z1 (9907001261-2)"},
				{"value": "SUB-Z2", "label": "SUB-Z2 (9907001261-2)"},
				{"value": "SUB-Z3", "label": "SUB-Z3"},
				{"value": "SUB-Z4", "label": "SUB-Z4"},
			],
		)
		labels = [option["label"] for option in dialog["parent"]["options"]]
		self.assertEqual(len(set(labels)), len(labels))

	def test_the_label_is_the_servers_not_recomposed(self):
		dialog = self.choice(
			[
				{"name": "SUB-Z1", "title": "T", "label": "SUB-Z1 [as the server says]"},
				{"name": "SUB-Z2", "title": "T", "label": "SUB-Z2 [as the server says]"},
			]
		)
		self.assertEqual(
			[option["label"] for option in dialog["parent"]["options"]],
			["SUB-Z1 [as the server says]", "SUB-Z2 [as the server says]"],
		)

	def test_an_answer_without_a_label_still_shows_the_name_beside_the_title(self):
		dialog = self.choice([{"name": "SUB-Z1", "title": "T"}, {"name": "SUB-Z2", "title": "T"}])
		self.assertEqual(
			[option["label"] for option in dialog["parent"]["options"]], ["SUB-Z1 (T)", "SUB-Z2 (T)"]
		)

	def test_the_one_parent_line_shows_both(self):
		_out, dialog = self.press(
			"1",
			parents={"message": [{"name": "LOT-Z", "title": "9907001261", "label": "LOT-Z (9907001261)"}]},
		)
		self.assertEqual(dialog["line"], '<p class="text-muted">Under LOT-Z (9907001261)</p>')

	def test_what_is_sent_is_the_name(self):
		out, _dialog = self.press(
			"2",
			steps=[{"create": True}],
			parents={"message": [{"name": "SUB-Z1", "title": "T", "label": "SUB-Z1 (T)"}]},
		)
		self.assertEqual(out["calls"][-1]["args"], {"level": "3", "parent": "SUB-Z1"})


if __name__ == "__main__":
	unittest.main()
