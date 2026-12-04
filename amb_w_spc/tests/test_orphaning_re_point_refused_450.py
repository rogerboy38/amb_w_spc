# TASKS-450 item D.1 (decision 590 b), lot app, DB-free: a save that takes a Lot OFF the Work Order its lot number
# was minted from is refused (`_refuse_orphaning_re_point`, first in the B.5 save rule `_refuse_second_lot_at_save`).
#
# Why (TASKS-448 site run, defect 1): a stored number is never minted again (decision 450). A re-pointed Lot kept the
# number minted from the Work Order it left; a new Lot of that Work Order was minted the same number, and the golden
# number's fence refused it: the left Work Order could never get a Lot.
#
#   * "minted from this Work Order": since TASKS-461 item K.2 (decision 614), the stored field
#     `custom_minted_from_work_order` that the minter writes (test_d1_on_the_stored_field_461); until then the
#     number's consecutive was compared with `golden_number.wo_tail_consecutive(work_order)`, a reading this file
#     still tests because the backfill patch uses it (`_lot_number_minted_from`);
#   * refused by every path that saves a stored record (the form, a REST update, `frappe.client.set_value`, a Data
#     Import that updates; Frappe's real `Document` for what each request becomes), also when the save EMPTIES the
#     Work Order; before any lock of the rule (the lock model of test_one_lock_order_446: nothing new);
#   * allowed as before: a Lot marked by migration code, a "Duplicate Batch" copy whose number is not minted yet, a
#     Lot whose number came from no Work Order (or from another one);
#   * `create_work_order_from_batch` on a Lot whose number came from its Work Order: refused by the message, the
#     Lot stays; on a Lot with no Work Order: as before. The C.4 carry runs only after an allowed re-point;
#   * the left Work Order can still get a Lot after "Duplicate Batch" + delete (Batch AMB is not submittable: there is
#     no cancel; a "Cancelled" processing status keeps the Work Order and the number held).
#
# Run: python -m unittest amb_w_spc.tests.test_orphaning_re_point_refused_450   (no site needed)

import csv
import inspect
import json
import pathlib
import unittest
from typing import ClassVar
from unittest import mock

from amb_w_spc.sfc_manufacturing import golden_number as gn
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_child_copy_is_a_sibling_427 import SavingWorld, tree
from amb_w_spc.tests.test_hierarchy_button_425 import ES_CSV, Site, work_order
from amb_w_spc.tests.test_lot_quality import Refused
from amb_w_spc.tests.test_one_lock_order_446 import a_press, an_insert, deadlocks, looked, row
from amb_w_spc.tests.test_work_order_at_a_save_446 import (
	PATHS,
	by_rest_update,
	by_set_value,
	loaded,
	saved,
	stored,
)

LOT_JSON = pathlib.Path(bam.__file__).with_suffix(".json")
OWN = "LOT-TEST-OWN-1"
#: invented Work Orders; the minter takes the first three characters of the last part: "042", "051", "001"
LEFT_WO, TO_WO, OTHER_WO = "WO-TEST-04299", "WO-TEST-05199", "WO-TEST-00199"
#: invented numbers (item "9999", mint year "99", plant "9"): minted from LEFT_WO, from TO_WO, and from no Work Order
FROM_LEFT, FROM_TO, FROM_NONE = "9999042999", "9999051999", "9999001999"
TO_LOCK, LOOK = ("lock", "Work Order", TO_WO), ("lot of", TO_WO)
#: TASKS-451 item E.1 (decision 596): the remedy is the Work Order's cancel and amend; no delete remedy
SENTENCE = (
	"Lot {0} cannot leave Work Order {1}: its lot number {2} was made from {1}, and a Lot keeps its number. Nothing "
	"has been saved. To move this Lot, cancel Work Order {1} and amend it, then set the amendment on the Lot. If {1} "
	"cannot be cancelled, ask Quality."
)
SPANISH = (
	"El Lote {0} no puede dejar la Orden de Trabajo {1}: su número de lote {2} se hizo a partir de {1}, y un Lote "
	"conserva su número. No se ha guardado nada. Para mover este Lote, cancele la Orden de Trabajo {1} y corríjala; "
	"después ponga la corrección en el Lote. Si {1} no se puede cancelar, consulte a Calidad."
)
#: the sentence before TASKS-451, whose remedy ended in a delete: in neither the code nor the csv any more
OLD_SENTENCE = (
	"Lot {0} cannot leave Work Order {1}: its lot number {2} was made from {1}, and a Lot keeps its number, so {1} "
	"could never get a Lot again. Nothing has been saved. To put this material on another Work Order: use Duplicate "
	"Batch on {0}, set that Work Order on the copy and save it (the copy gets its number from that Work Order); then "
	"delete {0}, its Sub-lots and Containers first."
)
TITLE = "The lot number belongs to its Work Order"


def a_minted_lot(**fields):
	"""Stored Lot OWN on LEFT_WO, with the number the minter made from LEFT_WO."""
	return stored(
		**dict(
			{
				"work_order_ref": LEFT_WO,
				"item_to_manufacture": "9999",
				"custom_golden_number": FROM_LEFT,
				"custom_consecutive": "042",
				# TASKS-461 item K.2: the stored Work Order of the mint, which D.1 judges
				bam.MINTED_FROM_WORK_ORDER: LEFT_WO,
			},
			**fields,
		)
	)


def site(existing_lot=None, **kw):
	return Site(
		work_orders={**work_order(name=LEFT_WO), **work_order(name=TO_WO), **work_order(name=OTHER_WO)},
		existing_lot=existing_lot,
		**kw,
	)


class TestMintedFromThisWorkOrder(unittest.TestCase):
	def test_the_minters_own_function_decides(self):
		self.assertEqual(gn.wo_tail_consecutive(LEFT_WO), "042")
		self.assertTrue(bam._lot_number_minted_from(FROM_LEFT, LEFT_WO))
		self.assertFalse(bam._lot_number_minted_from(FROM_TO, LEFT_WO))
		self.assertFalse(bam._lot_number_minted_from(FROM_NONE, LEFT_WO))
		self.assertTrue(bam._lot_number_minted_from(f" {FROM_LEFT} ", LEFT_WO))  # read stripped, as the fence

	def test_nothing_is_minted_from_no_work_order_and_an_odd_number_is_not_judged(self):
		for number, wo in (
			(FROM_NONE, None),
			(FROM_NONE, ""),
			(FROM_NONE, "  "),
			("", LEFT_WO),
			(None, LEFT_WO),
		):
			with self.subTest(number=number, wo=wo):
				self.assertFalse(bam._lot_number_minted_from(number, wo))
		# a number that is not CCCC FFF YY P (the FFF not followed by three digits or more) was not minted by it
		for number in ("9999042", "999904299", "LEGACY-042-X", "9999042-99-9", "999904299X"):
			with self.subTest(number=number):
				self.assertFalse(bam._lot_number_minted_from(number, LEFT_WO))

	def test_the_limits_a_number_does_not_say_where_it_came_from(self):
		# the same counter in another year's Work Order gives the same three digits; a number from no Work Order
		# ("001") answers True for a Work Order whose counter begins with "001"; the year is not compared
		self.assertTrue(bam._lot_number_minted_from(FROM_LEFT, "WO-TEST-04298"))
		self.assertTrue(bam._lot_number_minted_from(FROM_NONE, OTHER_WO))
		self.assertTrue(bam._lot_number_minted_from("9999042989", LEFT_WO))

	def test_the_minter_writes_the_work_order_of_the_mint_since_tasks_461(self):
		# what the minter writes: the number, the generated name, its three parts and (TASKS-461 item K.2) the Work
		# Order of the mint, in ONE field of the DocType JSON
		code = inspect.getsource(bam.BatchAMB.set_batch_naming).split('"""')[2]
		written = {
			line.split("=")[0].strip()
			for line in code.splitlines()
			if line.strip().startswith("self.custom_")
		}
		self.assertEqual(
			written,
			{
				"self.custom_golden_number",
				"self.custom_generated_batch_name",
				"self.custom_minted_from_work_order",
				"self.custom_product_family",
				"self.custom_consecutive",
				"self.custom_subfamily",
			},
		)
		fields = {df["fieldname"] for df in json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"]}
		self.assertEqual({name for name in fields if "mint" in name}, {bam.MINTED_FROM_WORK_ORDER})


class TestTheMintersOwnDecomposition(unittest.TestCase):
	"""Second read, MINOR-1 (its probe P2): the minter writes CCCC unpadded (`item[:4] or "0000"`), a plant of one
	digit or more, and an FFF of any three characters (`wo_tail_consecutive`); the rule recognises every number the
	minter makes from the left Work Order, not only the four-and-six layout."""

	def minted(self, item="9999", plant="9", wo=LEFT_WO):
		doc, f = TestTheLeftWorkOrderCanStillGetALot().mint(
			(), work_order_ref=wo, item_to_manufacture=item, production_plant_name=plant
		)
		f.throw.assert_not_called()
		return doc

	def test_every_number_the_minter_makes_from_the_work_order_is_recognised(self):
		for item, plant, wo in (
			("9999", "9", LEFT_WO),
			("999", "9", LEFT_WO),  # P2: a short item code
			("99", "9", LEFT_WO),
			("9", "9", LEFT_WO),
			("99999999", "9", LEFT_WO),
			("9999", "12", LEFT_WO),  # a plant of two digits
			("999", "12", LEFT_WO),
			("9999", "9", "WO-TEST-AB"),  # a Work Order whose last part is not digits: FFF "0AB"
			("999", "9", "WO-TEST-ABCD"),  # FFF "ABC"
			("9999", "9", "WO-TEST-7"),  # FFF "007"
		):
			with self.subTest(item=item, plant=plant, wo=wo):
				doc = self.minted(item, plant, wo)
				stored_row = {"item_to_manufacture": item, "custom_consecutive": doc.custom_consecutive}
				self.assertTrue(bam._lot_number_minted_from(doc.custom_golden_number, wo, stored_row))
				# the item alone is enough (custom_consecutive emptied), and custom_consecutive alone (item changed)
				self.assertTrue(
					bam._lot_number_minted_from(doc.custom_golden_number, wo, {"item_to_manufacture": item})
				)
				self.assertTrue(
					bam._lot_number_minted_from(
						doc.custom_golden_number,
						wo,
						{"item_to_manufacture": "OTHER-ITEM", "custom_consecutive": doc.custom_consecutive},
					)
				)
				# and not from another Work Order
				self.assertFalse(bam._lot_number_minted_from(doc.custom_golden_number, TO_WO, stored_row))

	def test_the_short_item_lot_is_refused_by_every_path(self):
		minted = self.minted("999", "9", LEFT_WO).custom_golden_number
		for path in PATHS:
			with self.subTest(path=path.__name__), site() as s:
				with self.assertRaises(Refused):
					saved(
						path(
							a_minted_lot(item_to_manufacture="999", custom_golden_number=minted),
							work_order_ref=TO_WO,
						)
					)
				self.assertEqual(s.f.throw.call_args.args, (SENTENCE.format(OWN, LEFT_WO, minted),))

	def test_a_short_code_counts_only_when_this_lot_could_have_it(self):
		# "9" + "999" + "042999": with a four-character item and no FFF of "999" stored, the "999" after one character
		# is not read as the FFF of WO "...-99999"
		wo = "WO-TEST-99999"
		self.assertFalse(bam._lot_number_minted_from(FROM_LEFT, wo, {"item_to_manufacture": "9999"}))
		self.assertFalse(bam._lot_number_minted_from(FROM_LEFT, wo))
		# with the item "9" (CCCC "9") it would be that Lot's mint
		self.assertTrue(bam._lot_number_minted_from(FROM_LEFT, wo, {"item_to_manufacture": "9"}))

	def test_the_minters_product_code_is_the_minters(self):
		code = inspect.getsource(bam.BatchAMB.set_batch_naming)
		self.assertIn('product_code = (self.item_to_manufacture or "")[:4] or "0000"', code)
		for item, expected in ((None, "0000"), ("", "0000"), ("9", "9"), ("999", "999"), ("99999", "9999")):
			with self.subTest(item=item):
				self.assertEqual(bam._minters_product_code(item), expected)


class TestTheOrphaningRePointIsRefused(unittest.TestCase):
	def test_by_every_path_before_any_lock(self):
		for path in PATHS:
			for to in (TO_WO, None):  # to another Work Order, or emptied
				with self.subTest(path=path.__name__, to=to), site() as s:
					with self.assertRaises(Refused):
						saved(path(a_minted_lot(), work_order_ref=to))
					self.assertEqual(s.f.throw.call_args.args, (SENTENCE.format(OWN, LEFT_WO, FROM_LEFT),))
					self.assertEqual(s.f.throw.call_args.kwargs, {"title": TITLE})
					# nothing read or locked by the rule: Frappe's lock of the record's own row only
					self.assertEqual(s.events, [])
					s.f.db.sql.assert_not_called()

	def test_also_when_the_number_was_never_split_into_its_parts(self):
		with site(), self.assertRaises(Refused):
			saved(by_rest_update(a_minted_lot(custom_consecutive=None), work_order_ref=TO_WO))

	def test_before_one_work_order_one_lot(self):
		# TO_WO has a Lot too: the number's refusal comes first, with no lock taken
		with site(existing_lot="LOT-TEST-HELD-7") as s, self.assertRaises(Refused):
			saved(by_rest_update(a_minted_lot(), work_order_ref=TO_WO))
		self.assertEqual(s.f.throw.call_args.kwargs, {"title": TITLE})
		self.assertEqual(s.events, [])

	def test_a_record_with_no_level_counts_as_a_lot(self):
		for level in (None, ""):
			with self.subTest(level=level), site(), self.assertRaises(Refused):
				saved(by_rest_update(a_minted_lot(custom_batch_level=level), work_order_ref=TO_WO))

	def test_a_request_cannot_send_the_migration_mark(self):
		with site(), self.assertRaises(Refused):
			saved(by_rest_update(a_minted_lot(), work_order_ref=TO_WO, flags={bam.MIGRATED_LOT_FLAG: 1}))

	def test_the_names_are_escaped(self):
		with site() as s, self.assertRaises(Refused):
			saved(by_rest_update(a_minted_lot(name="LOT-<b>1</b>"), work_order_ref=TO_WO))
		self.assertIn("LOT-&lt;b&gt;1&lt;/b&gt;", s.f.throw.call_args.args[0])


class TestTheStoredNumberIsJudged(unittest.TestCase):
	"""Second read, MAJOR-1 (its probe P1): the number is read-only on the form only; Frappe does not enforce
	read-only on the server, so a request can re-point AND empty or change the number in one save. The rule judges
	the STORED number (`get_doc_before_save`), not the one the request sends."""

	def test_a_re_point_that_empties_the_number_is_refused_by_every_path(self):
		for path in PATHS:
			for number in ("", None, "  "):
				with self.subTest(path=path.__name__, number=number), site() as s:
					with self.assertRaises(Refused):
						saved(path(a_minted_lot(), work_order_ref=TO_WO, custom_golden_number=number))
					self.assertEqual(s.f.throw.call_args.args, (SENTENCE.format(OWN, LEFT_WO, FROM_LEFT),))
					self.assertEqual(s.events, [])

	def test_a_re_point_that_changes_the_number_is_refused_by_every_path(self):
		for path in PATHS:
			for number in (FROM_TO, FROM_NONE, "LEGACY-NUMBER-1"):
				with self.subTest(path=path.__name__, number=number), site() as s:
					with self.assertRaises(Refused):
						saved(path(a_minted_lot(), work_order_ref=TO_WO, custom_golden_number=number))
					# the sentence names the stored number, the one that would be orphaned
					self.assertEqual(s.f.throw.call_args.args, (SENTENCE.format(OWN, LEFT_WO, FROM_LEFT),))

	def test_a_waiting_copy_that_is_sent_a_number_with_its_work_order_is_judged_as_before(self):
		# the stored number is empty: nothing was minted from a Work Order it leaves (it names none anyway)
		with site() as s:
			saved(
				by_rest_update(
					stored(work_order_ref=None, item_to_manufacture="9999", custom_golden_number=None),
					work_order_ref=TO_WO,
					custom_golden_number=FROM_LEFT,
				)
			)
		s.f.throw.assert_not_called()
		self.assertEqual(s.events, [TO_LOCK, LOOK])

	def test_a_number_sent_that_looks_minted_from_the_left_work_order_does_not_refuse(self):
		# stored: a number from no Work Order; the request sends one that looks minted from LEFT_WO: not refused by
		# this rule (the number the Lot has is not LEFT_WO's); the fence judges a changed number at the minter
		with site() as s:
			saved(
				by_rest_update(
					a_minted_lot(custom_golden_number=FROM_NONE, **{bam.MINTED_FROM_WORK_ORDER: None}),
					work_order_ref=TO_WO,
					custom_golden_number=FROM_LEFT,
				)
			)
		s.f.throw.assert_not_called()
		self.assertEqual(s.events, [TO_LOCK, LOOK])

	def test_the_code_reads_the_stored_row(self):
		code = inspect.getsource(bam._refuse_orphaning_re_point).split('"""')[2]
		self.assertIn('before.get("custom_golden_number")', code)
		# TASKS-461 item K.2: and the stored Work Order of the mint, never the request's
		self.assertIn("before.get(MINTED_FROM_WORK_ORDER)", code)
		self.assertNotIn("doc.get(MINTED_FROM_WORK_ORDER)", code)
		self.assertNotIn('doc.get("custom_golden_number")', code)


AMENDED_WO = LEFT_WO + "-1"  # invented: ERPNext's amendment of LEFT_WO


def site_where_left_is(**state):
	"""`site()` with LEFT_WO in `state` (docstatus, status) and its amendment AMENDED_WO, submitted."""
	return Site(
		work_orders={
			**work_order(name=LEFT_WO, **state),
			**work_order(name=TO_WO),
			**work_order(name=AMENDED_WO),
		}
	)


class TestACancelledOrClosedWorkOrderIsLeftFreely(unittest.TestCase):
	"""Second read, MAJOR-2 (its probe P3): a Work Order that can never get a Lot again (cancelled: docstatus 2;
	closed: ERPNext never re-opens it) orphans nothing when its Lot leaves it; so a Lot follows its Work Order's
	amendment. Its state is read by a PLAIN read, only when the rule would otherwise refuse."""

	NEVER: ClassVar[tuple] = (
		{"docstatus": 2, "status": "Cancelled"},
		{"docstatus": 2, "status": "In Process"},  # docstatus decides, whatever the status says
		{"docstatus": 1, "status": "Cancelled"},
		{"docstatus": 1, "status": "Closed"},
	)
	STILL: ClassVar[tuple] = (
		{"docstatus": 1, "status": "Stopped"},  # "Re-open" brings it back
		{"docstatus": 1, "status": "Not Started"},
		{"docstatus": 1, "status": "In Process"},
		{"docstatus": 1, "status": "Completed"},  # the creator accepts it: its lot may be recorded late
		{"docstatus": 0, "status": "Draft"},  # it can still be submitted
	)

	def test_p3_leaving_a_cancelled_work_order_for_its_amendment_by_every_path(self):
		for path in PATHS:
			with self.subTest(path=path.__name__), site_where_left_is(docstatus=2, status="Cancelled") as s:
				doc = saved(path(a_minted_lot(), work_order_ref=AMENDED_WO))
				s.f.throw.assert_not_called()
				# judged by B.5 for the amendment, as any allowed re-point; the left Work Order's row is not locked
				self.assertEqual(s.events, [("lock", "Work Order", AMENDED_WO), ("lot of", AMENDED_WO)])
				self.assertEqual(doc.work_order_ref, AMENDED_WO)

	def test_never_again_a_lot_is_left_freely(self):
		for state in self.NEVER:
			with self.subTest(**state), site_where_left_is(**state) as s:
				saved(by_rest_update(a_minted_lot(), work_order_ref=TO_WO))
				s.f.throw.assert_not_called()
				self.assertEqual(s.events, [TO_LOCK, LOOK])

	def test_emptying_the_work_order_of_a_cancelled_one_is_allowed_too(self):
		with site_where_left_is(docstatus=2, status="Cancelled") as s:
			saved(by_rest_update(a_minted_lot(), work_order_ref=None))
		s.f.throw.assert_not_called()

	def test_a_work_order_that_can_still_get_a_lot_is_refused_as_before(self):
		for state in self.STILL:
			with self.subTest(**state), site_where_left_is(**state) as s:
				with self.assertRaises(Refused):
					saved(by_rest_update(a_minted_lot(), work_order_ref=TO_WO))
				self.assertEqual(s.f.throw.call_args.kwargs, {"title": TITLE})
				self.assertEqual(s.events, [])

	def test_a_work_order_that_is_not_there_is_refused_as_before(self):
		with Site(work_orders={**work_order(name=TO_WO)}) as s, self.assertRaises(Refused):
			saved(by_rest_update(a_minted_lot(), work_order_ref=TO_WO))
		self.assertEqual(s.f.throw.call_args.kwargs, {"title": TITLE})

	def test_the_read_is_plain_and_only_when_the_rule_would_refuse(self):
		def state_reads(s):
			wanted = ("Work Order", LEFT_WO, ["docstatus", "status"])
			return [c for c in s.f.db.get_value.call_args_list if c.args[:3] == wanted]

		with site_where_left_is(docstatus=2, status="Cancelled") as s:
			saved(by_rest_update(a_minted_lot(), work_order_ref=TO_WO))
		(read,) = state_reads(s)
		self.assertFalse(read.kwargs.get("for_update"))
		# a number not minted from the left Work Order (TASKS-461: its stored field is empty): allowed without
		# reading its state
		with site_where_left_is(docstatus=2, status="Cancelled") as s:
			saved(
				by_rest_update(
					a_minted_lot(custom_golden_number=FROM_NONE, **{bam.MINTED_FROM_WORK_ORDER: None}),
					work_order_ref=TO_WO,
				)
			)
		self.assertEqual(state_reads(s), [])

	def test_the_states_are_the_ones_the_creator_refuses_for_good(self):
		# every "never again" state is refused by the creator; Stopped is refused too but can be re-opened
		for state in self.NEVER:
			with self.subTest(**state), site() as s, self.assertRaises(Refused):
				bam._refuse_work_order_state(dict(work_order(**state))["WO-TEST-001"])
			s.f.throw.assert_called_once()
		self.assertEqual(set(bam.WORK_ORDER_STATUSES_NEVER_A_LOT), {"Closed", "Cancelled"})
		self.assertTrue(set(bam.WORK_ORDER_STATUSES_NEVER_A_LOT) <= set(bam.WORK_ORDER_STATUSES_REFUSED))
		self.assertNotIn("Stopped", bam.WORK_ORDER_STATUSES_NEVER_A_LOT)

	def test_no_new_lock_with_the_creator_or_an_insert_for_either_work_order(self):
		# the allowed save locks what B.5 locks (TO_WO's row, then its look), after its own row; nothing of LEFT_WO
		world = {OWN: LEFT_WO}
		with site_where_left_is(docstatus=2, status="Cancelled") as s:
			saved(by_rest_update(a_minted_lot(), work_order_ref=TO_WO))
		save = [row(OWN), *looked(s.events, world)]
		self.assertNotIn(("Work Order", LEFT_WO), save)
		for wo in (LEFT_WO, TO_WO):
			with self.subTest(wo=wo):
				with mock.patch("amb_w_spc.tests.test_one_lock_order_446.orders", lambda: site().work_orders):
					self.assertEqual(deadlocks(save, a_press(wo, world)), [])
					self.assertEqual(deadlocks(save, an_insert(wo, world=world)), [])


class TestAllowedAsBefore(unittest.TestCase):
	def allowed(self, row, **changes):
		with site() as s:
			doc = saved(by_rest_update(row, **changes))
		s.f.throw.assert_not_called()
		return s, doc

	def test_a_lot_marked_by_migration_code(self):
		with site() as s:
			doc = by_rest_update(a_minted_lot(), work_order_ref=TO_WO)
			doc.flags[bam.MIGRATED_LOT_FLAG] = True
			saved(doc)
		s.f.throw.assert_not_called()
		self.assertEqual(s.events, [])  # exempt from B.5 too, as before

	def test_a_waiting_copy_whose_number_is_not_minted(self):
		# the "Duplicate Batch" copy of a Lot: no number, no Work Order; the save that names one is judged by B.5
		s, doc = self.allowed(
			stored(work_order_ref=None, item_to_manufacture="9999", custom_golden_number=None),
			work_order_ref=TO_WO,
		)
		self.assertEqual(s.events, [TO_LOCK, LOOK])
		self.assertEqual(doc.work_order_ref, TO_WO)

	def test_a_stored_lot_with_a_work_order_and_no_number_yet(self):
		s, _doc = self.allowed(
			a_minted_lot(custom_golden_number=None, custom_consecutive=None), work_order_ref=TO_WO
		)
		self.assertEqual(s.events, [TO_LOCK, LOOK])

	def test_a_lot_whose_number_came_from_no_work_order_or_another(self):
		# TASKS-461 item K.2: told by the stored field (empty, or another Work Order), not by the number
		for number, minted_from in ((FROM_NONE, None), (FROM_TO, TO_WO), ("LEGACY-NUMBER-1", None)):
			with self.subTest(number=number):
				s, _doc = self.allowed(
					a_minted_lot(
						custom_golden_number=number,
						custom_consecutive=None,
						**{bam.MINTED_FROM_WORK_ORDER: minted_from},
					),
					work_order_ref=TO_WO,
				)
				self.assertEqual(s.events, [TO_LOCK, LOOK])

	def test_a_lot_that_names_a_work_order_for_the_first_time(self):
		s, _doc = self.allowed(a_minted_lot(work_order_ref=None), work_order_ref=TO_WO)
		self.assertEqual(s.events, [TO_LOCK, LOOK])

	def test_a_save_that_keeps_the_work_order(self):
		for path in PATHS:
			with self.subTest(path=path.__name__), site() as s:
				saved(path(a_minted_lot(), title="TITLE-TEST-B"))
				s.f.throw.assert_not_called()
				self.assertEqual(s.events, [])

	def test_the_older_field_alone_is_not_judged_by_this_rule(self):
		# the minter reads `work_order_ref` only
		s, _doc = self.allowed(a_minted_lot(work_order=LEFT_WO), work_order=TO_WO)
		self.assertEqual(s.events, [TO_LOCK, LOOK])

	def test_a_sub_lot_is_not_judged_here(self):
		with mock.patch.object(bam, "carry_lots_work_order"), site() as s:
			saved(
				by_rest_update(
					a_minted_lot(custom_batch_level="2", parent_batch_amb="LOT-X"), work_order_ref=TO_WO
				)
			)
		s.f.throw.assert_not_called()

	def test_a_record_that_was_a_sub_lot_carries_its_lots_number(self):
		row = a_minted_lot(custom_batch_level="2", parent_batch_amb=None)
		s, _doc = self.allowed(row, custom_batch_level="1", work_order_ref=TO_WO)
		self.assertEqual(s.events, [TO_LOCK, LOOK])

	def test_an_insert_is_not_judged_here(self):
		from amb_w_spc.tests.test_one_lot_at_every_insert_444 import Doc

		with site() as s:
			saved(
				Doc(
					{
						"doctype": "Batch AMB",
						"__islocal": 1,
						"work_order_ref": TO_WO,
						"custom_golden_number": FROM_LEFT,
					}
				)
			)
		s.f.throw.assert_not_called()


class TestNoNewLock(unittest.TestCase):
	"""The lock model of test_one_lock_order_446: the refused save holds only its own row (Frappe's)."""

	WORLD: ClassVar[dict] = {OWN: LEFT_WO}

	def refused_save(self, to):
		with site() as s, self.assertRaises(Refused):
			saved(by_rest_update(a_minted_lot(), work_order_ref=to))
		return [row(OWN), *looked(s.events, self.WORLD)]

	def test_recorded_from_the_code_its_own_row_only(self):
		self.assertEqual(self.refused_save(TO_WO), [row(OWN)])
		code = inspect.getsource(bam._refuse_second_lot_at_save).split('"""')[2]
		self.assertLess(code.index("_refuse_orphaning_re_point(doc)"), code.index("for_update=True"))
		self.assertNotIn("frappe.db", inspect.getsource(bam._refuse_orphaning_re_point).split('"""')[2])

	def test_no_cycle_with_the_creator_or_an_insert_for_either_work_order(self):
		save = self.refused_save(TO_WO)
		for wo in (LEFT_WO, TO_WO):
			with self.subTest(wo=wo):
				with mock.patch("amb_w_spc.tests.test_one_lock_order_446.orders", lambda: site().work_orders):
					self.assertEqual(deadlocks(save, a_press(wo, self.WORLD)), [])
					self.assertEqual(deadlocks(save, an_insert(wo, world=self.WORLD)), [])


class TestCreateWorkOrderFromBatch(unittest.TestCase):
	def press(self, row):
		with site() as s:
			lot = loaded(
				dict(
					row,
					planned_qty=10,
					batch_quantity=None,
					bom_template=None,
					production_start_date=None,
					company="TEST CO",
				)
			)
			lot.save = lambda: saved(lot)
			new_wo = mock.Mock()
			new_wo.name = TO_WO
			s.f.get_doc.side_effect = lambda doctype, name: lot
			s.f.new_doc.side_effect = lambda doctype: new_wo
			out = bam.create_work_order_from_batch(OWN)
		return s, out, new_wo

	def test_a_lot_whose_number_came_from_its_work_order_is_not_moved(self):
		s, out, new_wo = self.press(a_minted_lot())
		# the refusal's text is the answer's message (`str(e)` of Frappe's ValidationError; the fake's is empty)
		self.assertEqual(out["success"], False)
		self.assertEqual(s.f.throw.call_args.args, (SENTENCE.format(OWN, LEFT_WO, FROM_LEFT),))
		# as for every refusal of this function: the Work Order it made first is inserted, and an Error Log row
		new_wo.insert.assert_called_once()
		s.f.log_error.assert_called_once()

	def test_a_lot_with_no_work_order_yet_as_before(self):
		s, out, _new_wo = self.press(a_minted_lot(work_order_ref=None, custom_golden_number=FROM_NONE))
		self.assertEqual((out["success"], out["work_order"]), (True, TO_WO))
		self.assertEqual(s.events, [TO_LOCK, LOOK])


class TestTheCarryRunsOnlyAfterAnAllowedRePoint(unittest.TestCase):
	def test_hook_order_the_refusal_comes_before_the_row_is_written(self):
		from amb_w_spc import hooks

		events = hooks.doc_events["Batch AMB"]
		path = "amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb."
		self.assertIn(path + "batch_amb_lot_work_order", events["before_validate"])
		self.assertIn(path + "batch_amb_carry_work_order_down", events["on_update"])

	def test_an_allowed_re_point_is_carried_as_before(self):
		from amb_w_spc.tests.test_a_re_point_carries_its_sub_lots_448 import a_lot_saved, carried

		doc = a_lot_saved(
			{"work_order_ref": LEFT_WO, "custom_golden_number": FROM_NONE}, {"work_order_ref": TO_WO}
		)
		b = carried(doc, under={doc.name: [("SUB-TEST-9", None)]})
		self.assertEqual(b.writes, [("Batch AMB", "SUB-TEST-9", {"work_order_ref": TO_WO})])


class TestTheLeftWorkOrderCanStillGetALot(unittest.TestCase):
	""" "Use Duplicate Batch for the right Work Order, then cancel this one". Batch AMB is not submittable (DocType
	JSON `is_submittable` 0): there is no cancel. A "Cancelled" processing status (`cancel_processing`) frees
	nothing: the look of "one Work Order, one Lot" and the golden number's fence read every record, whatever its
	status. What frees the Work Order and the number is DELETING the Lot (Frappe's tree refuses to delete one with
	Sub-lots or Containers: those first). The chain, step by step. (TASKS-451 item E.1, decision 596: the refusal no
	longer offers the delete as a remedy; it names the Work Order's cancel and amend. The chain stays as the proof of
	what frees a Work Order.)"""

	def test_the_doctype_has_no_cancel(self):
		meta = json.loads(LOT_JSON.read_text(encoding="utf-8"))
		self.assertFalse(meta.get("is_submittable"))
		self.assertFalse(any(perm.get("cancel") for perm in meta["permissions"]))

	def test_a_cancelled_status_keeps_the_work_order_and_the_number_held(self):
		import re

		for fn in (bam._lot_of_work_order_under_lock, bam._enforce_l1_golden_fence):
			statements = re.findall(r'"""\s*(SELECT .*?)"""', inspect.getsource(fn), re.DOTALL)
			self.assertTrue(statements, fn.__name__)
			for statement in statements:
				self.assertNotIn("status", statement)

	def mint(self, held, **fields):
		from amb_w_spc.tests.test_duplicate_lot_refused_426 import new_lot
		from amb_w_spc.tests.test_duplicate_lot_refused_426 import site as fence_site

		doc = new_lot(
			**dict(
				{"item_to_manufacture": "9999", "production_plant_name": "9", "custom_golden_number": None},
				**fields,
			)
		)
		with fence_site(held=held) as f, mock.patch.object(gn, "mint_year_yy", lambda: "99"):
			doc.set_batch_naming()
		return doc, f

	def test_the_chain(self):
		# 1. the Lot on LEFT_WO, minted from it, cannot be moved to TO_WO
		with site(), self.assertRaises(Refused):
			saved(by_set_value(a_minted_lot(), work_order_ref=TO_WO))
		# 2. "Duplicate Batch" of it: a copy with no number and no Work Order
		lots = tree()
		lots[0].update(
			name="LOT-1", work_order_ref=LEFT_WO, custom_golden_number=FROM_LEFT, item_to_manufacture="9999"
		)
		with SavingWorld(*lots) as world:
			copy = world.lots[bam.duplicate_batch("LOT-1")]
		self.assertEqual((copy.get("custom_golden_number"), copy.get("work_order_ref")), (None, None))
		# 3. the copy saved with TO_WO: allowed (nothing to leave), judged by B.5, and minted from TO_WO
		copy_row = dict(copy, doctype="Batch AMB", name="LOT-TEST-COPY")
		with site() as s:
			saved(by_set_value(copy_row, work_order_ref=TO_WO))
		s.f.throw.assert_not_called()
		self.assertEqual(s.events, [TO_LOCK, LOOK])
		minted, f = self.mint((FROM_LEFT,), work_order_ref=TO_WO, name="LOT-TEST-COPY")
		f.throw.assert_not_called()
		self.assertEqual(minted.custom_golden_number, FROM_TO)
		# 4. while the old Lot holds LEFT_WO's number, a new Lot of LEFT_WO is refused by the fence
		with self.assertRaises(Refused):
			self.mint((FROM_LEFT, FROM_TO), work_order_ref=LEFT_WO)
		# 5. the old Lot deleted: LEFT_WO's new Lot is minted its number again, and the fence finds no holder
		again, f = self.mint((FROM_TO,), work_order_ref=LEFT_WO)
		f.throw.assert_not_called()
		self.assertEqual(again.custom_golden_number, FROM_LEFT)

	def test_and_one_work_order_one_lot_lets_it_through_once_the_lot_is_gone(self):
		from amb_w_spc.tests.test_one_lot_at_every_insert_444 import a_lot, by_rest, inserted

		with site(existing_lot="LOT-1") as s, self.assertRaises(Refused):
			inserted(a_lot(by_rest, work_order_ref=LEFT_WO))
		with site(existing_lot=None) as s:
			inserted(a_lot(by_rest, work_order_ref=LEFT_WO))
		s.f.throw.assert_not_called()


class TestTheWords(unittest.TestCase):
	def test_the_sentence_and_its_title_in_spanish(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		for text in (SENTENCE, TITLE):
			self.assertIn(text, shipped)
			self.assertNotEqual(shipped[text], text)
		for part in ("{0}", "{1}", "{2}"):
			self.assertIn(part, shipped[SENTENCE])

	def test_the_sentence_is_the_codes(self):
		code = inspect.getsource(bam._refuse_orphaning_re_point)
		self.assertIn(" ".join(SENTENCE.split()[:6]), " ".join(code.split()))

	def shipped(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			return {line[0]: line[1] for line in csv.reader(f) if line}

	def test_tasks_451_e1_the_english_and_spanish_text_pinned(self):
		self.assertEqual(self.shipped()[SENTENCE], SPANISH)
		with site() as s, self.assertRaises(Refused):
			saved(by_set_value(a_minted_lot(), work_order_ref=TO_WO))
		self.assertEqual(s.f.throw.call_args.args, (SENTENCE.format(OWN, LEFT_WO, FROM_LEFT),))
		self.assertEqual(s.f.throw.call_args.kwargs, {"title": TITLE})

	def test_tasks_451_e1_no_delete_remedy_in_either_language(self):
		self.assertNotIn("delete", SENTENCE.lower())
		for word in ("delete", "eliminar", "elimine", "borrar", "borre"):
			with self.subTest(word=word):
				self.assertNotIn(word, SPANISH.lower())
				self.assertNotIn(word, self.shipped()[SENTENCE].lower())
		# what the user gets, read from the code itself (not only from this file's copy)
		with site() as s, self.assertRaises(Refused):
			saved(by_set_value(a_minted_lot(), work_order_ref=TO_WO))
		self.assertNotIn("delete", s.f.throw.call_args.args[0].lower())

	def test_tasks_451_e1_the_old_sentence_is_gone_from_the_code_and_the_csv(self):
		self.assertNotIn(OLD_SENTENCE, self.shipped())
		with open(ES_CSV, encoding="utf8") as f:
			csv_text = f.read()
		code = " ".join(inspect.getsource(bam).split())
		# the parts only the old sentence had (its opening words are the new sentence's too)
		for part in (
			"so {1} could never get a Lot again",
			"use Duplicate Batch on {0}",
			"then delete {0}, its Sub-lots and Containers first",
		):
			with self.subTest(part=part):
				self.assertNotIn(part, code)
				self.assertNotIn(part, csv_text)
		self.assertNotIn("elimine {0}", csv_text)

	def test_tasks_451_e1_every_work_order_in_the_sentence_is_escaped(self):
		wo = "WO-TEST-042<i>9</i>"
		lot = a_minted_lot(work_order_ref=wo, **{bam.MINTED_FROM_WORK_ORDER: wo})
		with (
			mock.patch.object(bam, "_work_order_never_gets_a_lot", return_value=False),
			site() as s,
			self.assertRaises(Refused),
		):
			saved(by_set_value(lot, work_order_ref=TO_WO))
		text = s.f.throw.call_args.args[0]
		self.assertNotIn("<i>", text)
		self.assertEqual(text.count("WO-TEST-042&lt;i&gt;9&lt;/i&gt;"), 4)


if __name__ == "__main__":
	unittest.main()
