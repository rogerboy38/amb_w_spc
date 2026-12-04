# TASKS-450 item D.3 (decision 593, point 6), lot app, DB-free: "Duplicate Batch" of a Sub-lot or a Container takes
# its PARENT's legacy lot link (`lote_amb_reference`, a Link to Lote AMB), as the form's own Duplicate does.
#
# The TASKS-448 final site run, fact 1: the form's Duplicate of a child arrives without the link ("no copy" since
# TASKS-448, second read, finding 4) and its insert fills it from the parent (`_take_from_parent`); "Duplicate Batch"
# (`duplicate_child`) kept the SOURCE's, because Frappe's server `copy_doc` copies "no copy" fields too and
# `_take_from_parent` keeps what a record carries. Now `duplicate_child` empties it before the fill.
#
# Run: python -m unittest amb_w_spc.tests.test_duplicate_child_legacy_link_450   (no site needed)

import inspect
import unittest

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_child_copy_is_a_sibling_427 import SavingWorld, tree
from amb_w_spc.tests.test_child_rules_at_insert_426 import lot

LOT_LINK, SUB_LINK, CON_LINK = "LEGACY-TEST-L", "LEGACY-TEST-S1", "LEGACY-TEST-K1"


def lots(lot_link=LOT_LINK, sub_link=SUB_LINK):
	"""LOT-1 > SUB-1 > CON-1, each with a legacy lot link of its own (the parent's differs from the source's)."""
	rows = tree(lote_amb_reference=sub_link)
	rows[0]["lote_amb_reference"] = lot_link
	rows.append(lot("CON-1", "3", "SUB-1", title="CON-TITLE-1", lote_amb_reference=CON_LINK))
	return rows


class TestDuplicateBatchOfAChildTakesItsParentsLink(unittest.TestCase):
	def both_copies(self, source, rows):
		with SavingWorld(*rows) as world:
			by_the_button = world.lots[bam.duplicate_batch(source)]
		with SavingWorld(*rows) as world:
			by_the_form = world.forms_duplicate(source)
		return by_the_button, by_the_form

	def test_a_sub_lot_takes_its_lots(self):
		button, form = self.both_copies("SUB-1", lots())
		self.assertEqual(button["lote_amb_reference"], LOT_LINK)
		self.assertEqual(form["lote_amb_reference"], LOT_LINK)  # the desk's Duplicate: the same

	def test_a_container_takes_its_sub_lots(self):
		button, form = self.both_copies("CON-1", lots())
		self.assertEqual((button["parent_batch_amb"], button["custom_batch_level"]), ("SUB-1", "3"))
		self.assertEqual(button["lote_amb_reference"], SUB_LINK)
		self.assertEqual(form["lote_amb_reference"], SUB_LINK)

	def test_a_parent_with_no_link_gives_none_not_the_sources(self):
		for source, rows in (("SUB-1", lots(lot_link=None)), ("CON-1", lots(sub_link=None))):
			with self.subTest(source=source):
				button, form = self.both_copies(source, rows)
				self.assertIsNone(button.get("lote_amb_reference"))
				self.assertIsNone(form.get("lote_amb_reference"))

	def test_the_source_keeps_its_own(self):
		with SavingWorld(*lots()) as world:
			bam.duplicate_batch("SUB-1")
			self.assertEqual(world.lots["SUB-1"]["lote_amb_reference"], SUB_LINK)

	def test_the_stock_entry_link_stays_empty_as_before(self):
		# not in this item: "Duplicate Batch" of a child leaves it empty (TASKS-427), the form's copy takes the parent's
		with SavingWorld(*lots()) as world:
			made = world.lots[bam.duplicate_batch("SUB-1")]
		self.assertIsNone(made.get("stock_entry_reference"))

	def test_emptied_before_the_fill_from_the_parent(self):
		code = inspect.getsource(bam._copy_child_once).split('"""')[2]
		self.assertLess(
			code.index('copy.set("lote_amb_reference", None)'), code.index("_take_from_parent(copy, parent)")
		)
		self.assertIn("lote_amb_reference", bam.CHILD_FIELDS_FROM_PARENT)


if __name__ == "__main__":
	unittest.main()
