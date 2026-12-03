# TASKS-444 item N1 (decision 560), lot part, DB-free: "Duplicate Batch" (`duplicate_batch`, the one server path of
# this app that copies a lot record: `frappe.copy_doc` is called only by it and by `_copy_child_once`, which only it
# calls) asks the user's read permission on its SOURCE first, for a Lot and for a Sub-lot or Container alike.
# Refused: Frappe's permission error, nothing copied or written, nothing of the source returned (not its level,
# which decides the path; no Error Log row; no "Error duplicating batch" sentence carrying the error's text).
#
# Until this task the Lot path copied a Lot the user could not read: the copy, which the user then owns, carried
# its fields. (The Sub-lot / Container path already asked, inside each attempt; it now asks first as well.)
#
# Run: python -m unittest amb_w_spc.tests.test_copy_checks_read_on_its_source_444   (no site needed)

import inspect
import pathlib
import re
import unittest

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_child_copy_is_a_sibling_427 import SavingWorld, tree
from amb_w_spc.tests.test_child_rules_at_insert_426 import Denied

APP = pathlib.Path(__file__).resolve().parents[1]


class TestARefusedCopyGivesNothing(unittest.TestCase):
	def duplicate(self, source, unreadable):
		with SavingWorld(*tree(), unreadable=unreadable) as world:
			before = {name: dict(row) for name, row in world.lots.items()}
			with self.assertRaises(Denied):
				bam.duplicate_batch(source)
		return world, before

	def test_a_lot_the_user_may_not_read(self):
		world, before = self.duplicate("LOT-1", unreadable=("LOT-1",))
		world.f.copy_doc.assert_not_called()
		world.f.db.get_value.assert_not_called()  # not even its level was read
		self.assertEqual(world.lots, before)  # nothing written
		world.f.log_error.assert_not_called()  # no Error Log row
		world.f.throw.assert_not_called()  # no "Error duplicating batch: ..." with the error's text

	def test_a_sub_lot_the_user_may_not_read(self):
		world, before = self.duplicate("SUB-1", unreadable=("SUB-1",))
		world.f.copy_doc.assert_not_called()
		self.assertEqual(world.lots, before)
		world.f.log_error.assert_not_called()
		world.f.throw.assert_not_called()

	def test_the_check_is_on_the_source_before_anything_else(self):
		with SavingWorld(*tree(), unreadable=("LOT-1",)) as world:
			asked = []
			world.f.has_permission.side_effect = lambda *a, **k: (
				asked.append((a, k)),
				world.has_permission(*a, **k),
			)[1]
			with self.assertRaises(Denied):
				bam.duplicate_batch("LOT-1")
		self.assertEqual(asked, [(("Batch AMB", "read", "LOT-1"), {"throw": True})])
		# the one call made before it: the source loaded, for its own permission check
		(loaded,) = world.f.get_doc.call_args_list
		self.assertEqual(loaded.args, ("Batch AMB", "LOT-1"))


class TestAReadableSourceIsCopiedAsBefore(unittest.TestCase):
	def test_a_lot(self):
		# the source names its Work Order; the copy names none (`duplicate_batch` empties it), so it is not a
		# second Lot of that Work Order (TASKS-444 item A3)
		with SavingWorld(*tree()) as world:
			self.assertEqual(world.lots["LOT-1"]["work_order_ref"], "WO-TEST-001")
			name = bam.duplicate_batch("LOT-1")
			copy = world.lots[name]
		self.assertEqual(copy["custom_batch_level"], "1")
		self.assertIsNone(copy["work_order_ref"])
		self.assertIn("copied from LOT-1", copy["processing_history"][0]["comments"])

	def test_a_sub_lot(self):
		with SavingWorld(*tree()) as world:
			name = bam.duplicate_batch("SUB-1")
			copy = world.lots[name]
		self.assertEqual((copy["custom_batch_level"], copy["parent_batch_amb"]), ("2", "LOT-1"))


class TestEveryCopyPathAsks(unittest.TestCase):
	def test_the_entry_asks_check_permission_read_on_the_loaded_source_first(self):
		code = inspect.getsource(bam.duplicate_batch).split('"""')[2]
		self.assertLess(code.index('source.check_permission("read")'), code.index("duplicate_child("))
		self.assertLess(code.index('source.check_permission("read")'), code.index("copy_doc("))
		self.assertNotIn('frappe.db.get_value("Batch AMB", source_name', code)

	def test_copy_doc_is_called_only_on_the_paths_of_duplicate_batch(self):
		callers = set()
		for path in APP.rglob("*.py"):
			if "tests" in path.parts:
				continue
			text = path.read_text(encoding="utf-8")
			if re.search(r"\bcopy_doc\(", text):
				callers.add(path.relative_to(APP).as_posix())
		self.assertEqual(callers, {"sfc_manufacturing/doctype/batch_amb/batch_amb.py"})
		users = [
			name
			for name, fn in inspect.getmembers(bam, inspect.isfunction)
			if fn.__module__ == bam.__name__
			and "copy_doc(" in "".join(inspect.getsource(fn).split('"""')[2:])
		]
		self.assertEqual(sorted(users), ["_copy_child_once", "duplicate_batch"])
		# `_copy_child_once` is reached only through `duplicate_child`, which only `duplicate_batch` calls, after
		# its check; and it asks again in every attempt
		self.assertIn(
			'frappe.has_permission("Batch AMB", "read", source_name, throw=True)',
			inspect.getsource(bam._copy_child_once),
		)
		callers_of_child = [
			name
			for name, fn in inspect.getmembers(bam, inspect.isfunction)
			if fn.__module__ == bam.__name__
			and "duplicate_child(" in "".join(inspect.getsource(fn).split('"""')[2:])
		]
		self.assertEqual(callers_of_child, ["duplicate_batch"])


if __name__ == "__main__":
	unittest.main()
