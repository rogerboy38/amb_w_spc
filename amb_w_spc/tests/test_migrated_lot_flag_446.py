# TASKS-446 item B.1 (decision 567), lot app, DB-free: a Lot that MIGRATION code marks (`MIGRATED_LOT_FLAG` in
# `doc.flags`) is exempt from "one Work Order, one Lot" at its insert (A3), and from nothing else.
#
#   * a marked migrated Lot for a Work Order that already has a Lot goes in: nothing is locked or looked for
#   * an unmarked one is refused by every path, also when it says "Migrated" in `custom_batch_origin`
#   * a request cannot send the mark: Frappe's own `Document` drops "flags" from a request's dict
#   * a two-Lot folio by the agent app's insert, replicated (both Lots on the folio's one Work Order): with the mark
#     both go in; without it the second is refused
#   * the golden number's fence and the Migrated number's check still run for a marked Lot
#
# Run: python -m unittest amb_w_spc.tests.test_migrated_lot_flag_446   (no site needed)

import inspect
import pathlib
import unittest
from unittest import mock

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_hierarchy_button_425 import Site, frappes_key, work_order
from amb_w_spc.tests.test_lot_quality import Refused
from amb_w_spc.tests.test_one_lot_at_every_insert_444 import (
	ALREADY,
	HELD,
	PATHS,
	WO,
	a_lot,
	by_a_data_import,
	by_rest,
	by_the_agent_app,
	by_the_form,
	inserted,
	projection_switch,
)

FLAG = "amb_w_spc_migrated_lot"
FOLIO_LOTS = ("9999999901", "9999999902")  # two legacy lots of one folio, both on the folio's one Work Order


def marked(doc):
	"""What migration code does on the server: `doc.flags[MIGRATED_LOT_FLAG] = True`."""
	doc.flags[bam.MIGRATED_LOT_FLAG] = True
	return doc


def agents_lot(golden):
	"""The agent app's insert (`_stage_batch_amb`), replicated: origin Migrated, the folio's Work Order, the
	legacy number verbatim, level 1."""
	return a_lot(by_the_agent_app, custom_golden_number=golden, batch_id=golden)


class TestTheFlag(unittest.TestCase):
	def test_its_key(self):
		self.assertEqual(bam.MIGRATED_LOT_FLAG, FLAG)
		self.assertNotEqual(bam.MIGRATED_LOT_FLAG, bam.LOOKED_UNDER_LOCK_FLAG)

	def test_it_is_read_only_by_the_one_work_order_rules(self):
		# the exemption covers "one Work Order, one Lot" only: the flag is read in no other function
		source = pathlib.Path(inspect.getsourcefile(bam)).read_text(encoding="utf-8")
		readers = [
			name
			for name, fn in inspect.getmembers(bam, inspect.isfunction)
			if fn.__module__ == bam.__name__
			and name != "_is_marked_migrated"
			and "_is_marked_migrated(" in inspect.getsource(fn)
		]
		self.assertEqual(sorted(readers), sorted(self.expected_readers()))
		self.assertEqual(source.count("MIGRATED_LOT_FLAG)"), 1)  # in `_is_marked_migrated` only

	@staticmethod
	def expected_readers():
		readers = ["_refuse_second_lot_at_insert"]
		if hasattr(bam, "_refuse_second_lot_at_save"):  # TASKS-446 item B.5
			readers.append("_refuse_second_lot_at_save")
		# TASKS-453 item F.1 (decision 600): the flag exempts "a Lot stays a Lot" too
		if hasattr(bam, "_refuse_a_lot_leaving_level_1"):
			readers.append("_refuse_a_lot_leaving_level_1")
		return readers


class TestAMarkedMigratedLotGoesIn(unittest.TestCase):
	def test_beside_the_lot_the_work_order_has_by_every_path(self):
		for on in (False, True):
			for path in PATHS:
				with (
					self.subTest(path=path.__name__, projection=on),
					projection_switch(on),
					Site(work_orders=work_order(), existing_lot=HELD) as s,
				):
					doc = inserted(marked(a_lot(path, custom_batch_origin="Migrated")))
					s.f.throw.assert_not_called()
					# no Work Order locked, nothing looked for; TASKS-448 item C.3: the series row only
					self.assertEqual(s.events, [("lock", "Series", frappes_key())])
					self.assertEqual(doc.work_order_ref, WO)

	def test_the_buttons_mark_is_still_taken_off(self):
		with Site(work_orders=work_order(), existing_lot=HELD):
			doc = marked(a_lot(by_the_agent_app))
			doc.flags[bam.LOOKED_UNDER_LOCK_FLAG] = "WO-TEST-000"
			inserted(doc)
		self.assertNotIn(bam.LOOKED_UNDER_LOCK_FLAG, doc.flags)


class TestAnUnmarkedOneIsRefused(unittest.TestCase):
	def test_by_every_path_also_when_it_says_migrated(self):
		for on in (False, True):
			for path in PATHS:
				for origin in (None, "Migrated"):
					with (
						self.subTest(path=path.__name__, projection=on, origin=origin),
						projection_switch(on),
						Site(work_orders=work_order(), existing_lot=HELD) as s,
					):
						with self.assertRaises(Refused):
							inserted(a_lot(path, custom_batch_origin=origin))
						self.assertEqual(s.f.throw.call_args.args, (ALREADY.format(WO, HELD),))

	def test_a_false_mark_exempts_nothing(self):
		for value in (False, 0, None, ""):
			with self.subTest(value=value), Site(work_orders=work_order(), existing_lot=HELD):
				doc = a_lot(by_the_agent_app)
				doc.flags[bam.MIGRATED_LOT_FLAG] = value
				with self.assertRaises(Refused):
					inserted(doc)


class TestARequestCannotSendTheMark(unittest.TestCase):
	def test_frappe_drops_it_from_the_request(self):
		# "flags" is in Frappe's RESERVED_KEYWORDS: get_doc(dict) and update(dict) skip it
		for path in (by_the_form, by_rest, by_a_data_import):
			for sent in ({bam.MIGRATED_LOT_FLAG: 1}, {bam.MIGRATED_LOT_FLAG: True, "ignore_permissions": 1}):
				with (
					self.subTest(path=path.__name__, sent=sent),
					Site(work_orders=work_order(), existing_lot=HELD) as s,
				):
					doc = a_lot(path, custom_batch_origin="Migrated", flags=sent)
					self.assertNotIn(bam.MIGRATED_LOT_FLAG, doc.flags)
					with self.assertRaises(Refused):
						inserted(doc)
					self.assertEqual(s.f.throw.call_args.args, (ALREADY.format(WO, HELD),))

	def test_nor_as_a_field_of_the_record(self):
		# a key of that name sent as a field is a field (no column), not a flag
		with Site(work_orders=work_order(), existing_lot=HELD):
			doc = a_lot(by_rest, **{bam.MIGRATED_LOT_FLAG: 1})
			self.assertNotIn(bam.MIGRATED_LOT_FLAG, doc.flags)
			with self.assertRaises(Refused):
				inserted(doc)


class TestATwoLotFolioByTheAgentsInsert(unittest.TestCase):
	def insert_the_folio(self, mark, existing_lot=None):
		made = []
		with Site(work_orders=work_order(), existing_lot=existing_lot) as s:
			for golden in FOLIO_LOTS:
				doc = agents_lot(golden)
				if mark:
					marked(doc)
				inserted(doc)
				doc.name = f"LOTE-{golden}"
				made.append(doc.name)
				# in the same transaction: the next look under lock sees it
				s.existing_lot = s.existing_lot or doc.name
		return made, s

	def test_with_the_mark_both_lots_go_in(self):
		made, s = self.insert_the_folio(mark=True)
		self.assertEqual(made, [f"LOTE-{g}" for g in FOLIO_LOTS])
		s.f.throw.assert_not_called()

	def test_with_the_mark_also_when_the_work_order_has_a_lot_already(self):
		made, s = self.insert_the_folio(mark=True, existing_lot=HELD)
		self.assertEqual(len(made), 2)
		s.f.throw.assert_not_called()

	def test_without_it_the_second_is_refused(self):
		with self.assertRaises(Refused):
			self.insert_the_folio(mark=False)


class TestEveryOtherRuleStillRuns(unittest.TestCase):
	def test_the_fence_and_the_migrated_check_for_a_marked_lot(self):
		doc = marked(agents_lot(FOLIO_LOTS[0]))
		doc.custom_batch_origin = "Migrated"
		with (
			Site(work_orders=work_order()),
			mock.patch.object(bam, "_validate_migrated_golden") as check,
			mock.patch.object(bam, "_fence_kept_golden", side_effect=Refused("held")) as fence,
		):
			with self.assertRaises(Refused):
				bam.BatchAMB.set_batch_naming(doc)
		check.assert_called_once()
		fence.assert_called_once_with(doc, FOLIO_LOTS[0])

	def test_the_fallback_naming_too(self):
		doc = marked(agents_lot(FOLIO_LOTS[0]))
		with (
			Site(work_orders=work_order()),
			mock.patch.object(bam, "_fence_kept_golden", side_effect=Refused("held")) as fence,
		):
			with self.assertRaises(Refused):
				bam._run_golden_number_logic(doc)
		fence.assert_called_once_with(doc, FOLIO_LOTS[0])

	def test_a_marked_sub_lot_is_judged_as_any_sub_lot(self):
		# the level 2 branch of the insert hook never reads the mark
		code = inspect.getsource(bam.batch_amb_before_insert).split('"""')[2]
		self.assertNotIn("MIGRATED", code)
		self.assertNotIn("_is_marked_migrated", code)


if __name__ == "__main__":
	unittest.main()
