# Review of TASKS-426, finding 4, DB-free: the title of a lot record is composed also when Frappe loads the record
# WITHOUT the controller class, so that only the doc_events hooks run on it.
#
# Item E empties a title in two places (a copy's, and one a sibling holds), and the only composer was the class
# method `auto_set_title`: with hooks only, a Sub-lot or a Container ended with no title, and so did a Lot that
# keeps the number it carries.
#
#   * ONE module function holds the composition (`compose_title`); the class method and the `before_save` hook
#     both call it
#   * with hooks only, every path of a new child gives the title the class gives; no title ends empty
#   * with the class, the hook composes nothing a second time (no second locking read)
#
# The inserts run as in test_review_426_form_title (Frappe's order, the registered hooks for real).
#
# Run: python -m unittest amb_w_spc.tests.test_review_426_title_without_class   (no site needed)

import unittest
from unittest import mock

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_child_rules_at_insert_426 import (
	by_a_direct_call,
	by_a_hand_filled_form,
	by_an_import_with_values_of_its_own,
	by_the_button,
	by_the_forms_duplicate,
)
from amb_w_spc.tests.test_lot_quality_hierarchy import Fields
from amb_w_spc.tests.test_review_426_form_title import MINTED, blank_lot_form, world
from amb_w_spc.tests.test_stored_number_kept_426 import Lot, Plain, site

PATHS = (
	by_the_button,
	by_a_direct_call,
	by_a_hand_filled_form,
	by_the_forms_duplicate,
	by_an_import_with_values_of_its_own,
)
# (level, parent, the title of the first record made there: SUB-1 holds "9907001261-1", SUB-1 has no container)
PLACES = (("2", "LOT-1", "9907001261-2"), ("3", "SUB-1", "9907001261-1-C001"))


def title_reads(w):
	return [c for c in w.f.db.sql.call_args_list if "SELECT title" in c.args[0]]


class TestWithHooksOnly(unittest.TestCase):
	def test_every_path_of_a_new_child_ends_with_a_composed_title(self):
		for path in PATHS:
			for level, parent, expected in PLACES:
				with self.subTest(path=path.__name__, level=level), world(controller=False) as w:
					name = path(w, level, parent)
					if path is by_the_forms_duplicate:
						# the source came first, by the button: the duplicate is the second one made there
						first, second = (w.lots[doc.name]["title"] for doc in w.made)
						self.assertEqual(first, expected)
						self.assertNotEqual(second, first)
						self.assertRegex(second, r"-(2|3|C00[12])$")
					else:
						self.assertEqual(w.lots[name]["title"], expected)
					for doc in w.made:
						self.assertNotIsInstance(doc, bam.BatchAMB)

	def test_every_path_gives_the_title_the_controller_class_gives(self):
		for path in PATHS:
			for level, parent, _expected in PLACES:
				titles = {}
				for controller in (True, False):
					with world(controller=controller) as w:
						path(w, level, parent)
						titles[controller] = [w.lots[doc.name]["title"] for doc in w.made]
				with self.subTest(path=path.__name__, level=level):
					self.assertEqual(titles[False], titles[True])
					self.assertTrue(all(titles[True]), titles)

	def test_a_lot_that_keeps_the_number_it_carries_gets_it_as_its_title(self):
		# an import with a number of its own: the fallback minter returns at once, and wrote no title
		with world(controller=False) as w:
			doc = w.new(**blank_lot_form(custom_golden_number="9907555261")).insert()
			self.assertEqual(w.lots[doc.name]["title"], "9907555261")

	def test_a_lot_with_no_number_and_no_item_gets_its_name(self):
		with world(controller=False) as w:
			doc = w.new(custom_batch_level="1").insert()
			self.assertEqual(w.lots[doc.name]["title"], doc.name)
			self.assertTrue(doc.name)

	def test_a_new_lot_gets_its_minted_number(self):
		with world(controller=False) as w:
			doc = w.new(**blank_lot_form()).insert()
			self.assertEqual(w.lots[doc.name]["title"], MINTED)

	def test_a_stored_title_is_kept_and_nothing_is_read(self):
		for fields in (
			{"custom_golden_number": "9907001261", "title": "its own title"},
			{"custom_batch_level": "2", "parent_batch_amb": "LOT-1", "title": "9907001261-7"},
		):
			doc = Plain(**fields)
			with self.subTest(fields=fields), site() as f:
				bam.batch_amb_before_save(doc)
				self.assertEqual(doc.title, fields["title"])
				f.db.sql.assert_not_called()
				f.get_doc.assert_not_called()

	def test_a_stored_child_with_an_empty_title_is_given_one(self):
		doc = Plain(custom_batch_level="2", parent_batch_amb="LOT-1")
		with site(siblings=("9907001261-1", "9907001261-4")) as f:
			f.get_doc.return_value = Fields(name="LOT-1", custom_golden_number="9907001261")
			bam.batch_amb_before_save(doc)
		self.assertEqual(doc.title, "9907001261-5")


class TestOneComposition(unittest.TestCase):
	def test_the_class_method_calls_the_module_function(self):
		doc = Lot(custom_golden_number="9907001261")
		with mock.patch.object(bam, "compose_title") as compose:
			doc.auto_set_title()
		compose.assert_called_once_with(doc)

	def test_the_hook_composes_for_a_record_without_the_class_only(self):
		with site(), mock.patch.object(bam, "compose_title") as compose:
			plain = Plain(custom_golden_number="9907001261")
			bam.batch_amb_before_save(plain)
			compose.assert_called_once_with(plain)
			compose.reset_mock()
			bam.batch_amb_before_save(Lot(custom_golden_number="9907001261"))
			compose.assert_not_called()

	def test_with_the_class_the_siblings_are_read_once_in_an_insert(self):
		for controller in (True, False):
			with self.subTest(controller=controller), world(controller=controller) as w:
				by_a_hand_filled_form(w, "2", "LOT-1")
				self.assertEqual(len(title_reads(w)), 1)

	def test_no_title_ends_empty(self):
		# every level, with and without a parent, a number, a name
		parent = Fields(name="P-1", title=None, custom_golden_number=None)
		for level in (None, "", "1", "2", "3", "4", "5", "x"):
			for parent_name in (None, "P-1"):
				for number in (None, "9907001261"):
					doc = Plain(
						name="LOTE-00042",
						custom_batch_level=level,
						parent_batch_amb=parent_name,
						custom_golden_number=number,
					)
					with self.subTest(level=level, parent=parent_name, number=number), site() as f:
						f.get_doc.return_value = parent
						bam.compose_title(doc)
						self.assertTrue(doc.title)
						self.assertIsInstance(doc.title, str)

	def test_a_level_outside_one_to_four_takes_the_records_name(self):
		doc = Plain(name="LOTE-00042", custom_batch_level="5", parent_batch_amb="P-1")
		with site() as f:
			bam.compose_title(doc)
			f.db.sql.assert_not_called()
		self.assertEqual(doc.title, "LOTE-00042")


class TestALongParentTitle(unittest.TestCase):
	"""Finding 12: the prefix is trimmed, not the result, so the number that tells siblings apart is never cut."""

	LONG = "A lot title that somebody typed by hand and that runs to seventy characters."[:70]

	def test_the_number_is_whole_at_every_length_of_the_parents_part(self):
		# twelve siblings made one after the other: all different, none too long, each ending in its own number
		for level, ending in (("2", "-{0}"), ("3", "-C{0:03d}"), ("4", "-{0:03d}")):
			for length in (10, 54, 55, 56, 57, 58, 59, 60, 61, 70, 140):
				taken = []
				for n in range(1, 13):
					title = bam._next_sibling_title("x" * length, level, set(taken))
					with self.subTest(level=level, length=length, n=n):
						self.assertNotIn(title, taken)
						self.assertLessEqual(len(title), bam.TITLE_MAX_LENGTH)
						self.assertTrue(title.endswith(ending.format(n)), title)
						self.assertTrue(title.startswith("x" * min(length, 54)), title)
					taken.append(title)

	def test_a_short_parents_part_is_not_touched(self):
		self.assertEqual(bam._next_sibling_title("9907001261", "2", {"9907001261-3"}), "9907001261-4")
		self.assertEqual(bam._next_sibling_title("9907001261-4", "3", set()), "9907001261-4-C001")
		self.assertEqual(bam._next_sibling_title("9907001261-4-C001", "4", set()), "9907001261-4-C001-001")

	def test_two_containers_under_a_sub_lot_with_a_long_title_differ(self):
		self.assertEqual(len(self.LONG), 70)
		for controller in (True, False):
			with self.subTest(controller=controller), world(controller=controller) as w:
				w.lots["SUB-1"]["title"] = self.LONG
				names = [by_a_hand_filled_form(w, "3", "SUB-1") for _ in range(3)]
				titles = [w.lots[name]["title"] for name in names]
				self.assertEqual(len(set(titles)), 3, titles)
				self.assertEqual(titles, [self.LONG[:55] + ending for ending in ("-C001", "-C002", "-C003")])
				self.assertTrue(all(len(title) == 60 for title in titles))

	def test_two_sub_lots_under_a_lot_with_no_number_and_a_long_title_differ(self):
		with world() as w:
			w.lots["LOT-1"].update(custom_golden_number=None, title=self.LONG)
			w.lots["SUB-1"]["title"] = self.LONG[:58] + "-1"
			names = [by_a_hand_filled_form(w, "2", "LOT-1") for _ in range(2)]
			self.assertEqual(
				[w.lots[name]["title"] for name in names], [self.LONG[:58] + "-2", self.LONG[:58] + "-3"]
			)

	def test_the_title_of_a_record_with_no_sibling_number_is_still_trimmed(self):
		doc = Plain(name="N" * 80, custom_batch_level="1")
		with site():
			bam.compose_title(doc)
		self.assertEqual(doc.title, "N" * 60)


if __name__ == "__main__":
	unittest.main()
