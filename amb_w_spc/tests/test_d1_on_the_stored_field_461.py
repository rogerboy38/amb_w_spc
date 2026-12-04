# TASKS-461 item K.2 (decision 614), lot app, DB-free: D.1 (`_refuse_orphaning_re_point`, first in the B.5 save rule)
# judges the STORED Work Order of the mint (`custom_minted_from_work_order`), not a reading of the number.
#
#   * TEST's case (REPLY context of TASKS-461): a Lot made from WO-B whose number's consecutive is NOT WO-B's (the
#     counter of the projection switch) was let through by the number reading; with the field it is refused, by the
#     form, a REST update, `frappe.client.set_value` and a Data Import that updates, to another Work Order or to none;
#   * allowed when the field is empty (whatever the number's digits say) or names another Work Order;
#   * what the request sends in the field does not count (the stored row is judged);
#   * the Cancelled / Closed exemption and the migration mark (567) stay;
#   * K.3: a re-point D.1 lets through on the desk form path is carried to the Sub-lots at `on_update`.
#
# Run: python -m unittest amb_w_spc.tests.test_d1_on_the_stored_field_461   (no site needed)

import inspect
import unittest

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_lot_quality import Refused
from amb_w_spc.tests.test_orphaning_re_point_refused_450 import (
	AMENDED_WO,
	FROM_LEFT,
	LEFT_WO,
	LOOK,
	OWN,
	SENTENCE,
	TITLE,
	TO_LOCK,
	TO_WO,
	TestACancelledOrClosedWorkOrderIsLeftFreely,
	site,
	site_where_left_is,
)
from amb_w_spc.tests.test_stored_number_kept_426 import Lot, one_save
from amb_w_spc.tests.test_stored_number_kept_426 import site as mint_site
from amb_w_spc.tests.test_work_order_at_a_save_446 import PATHS, by_rest_update, by_the_form, saved, stored

FIELD = bam.MINTED_FROM_WORK_ORDER
#: invented: the number the counter (projection switch on) gave a Lot of LEFT_WO; its FFF "008" is not LEFT_WO's "042"
COUNTER = "9999008999"


def a_lot(number=COUNTER, minted_from=LEFT_WO, **fields):
	"""Stored Lot OWN on LEFT_WO with `number`, whose stored Work Order of the mint is `minted_from`."""
	return stored(
		**dict(
			{
				"work_order_ref": LEFT_WO,
				"item_to_manufacture": "9999",
				"custom_golden_number": number,
				"custom_consecutive": number[4:7] if number else None,
				FIELD: minted_from,
			},
			**fields,
		)
	)


class TestTestsCase(unittest.TestCase):
	def test_the_number_reading_let_it_through(self):
		# the instrument: TASKS-450's reading says "not minted from LEFT_WO" for the counter's number
		self.assertFalse(bam._lot_number_minted_from(COUNTER, LEFT_WO, a_lot()))

	def test_refused_by_every_path_to_another_work_order_or_none(self):
		for path in PATHS:
			for to in (TO_WO, None):
				with self.subTest(path=path.__name__, to=to), site() as s:
					with self.assertRaises(Refused):
						saved(path(a_lot(), work_order_ref=to))
					self.assertEqual(s.f.throw.call_args.args, (SENTENCE.format(OWN, LEFT_WO, COUNTER),))
					self.assertEqual(s.f.throw.call_args.kwargs, {"title": TITLE})
					self.assertEqual(s.events, [])  # before any lock of B.5
					s.f.db.sql.assert_not_called()

	def test_from_the_minters_own_mint_with_the_switch_on(self):
		# the creator's Lot of LEFT_WO minted with the switch on: the counter's number (every register answers 7),
		# and the field
		lot = Lot(new=True, item_to_manufacture="9999", work_order_ref=LEFT_WO, custom_golden_number=None)
		with mint_site(switch=True, highest=7) as f:
			bam._minted_from_work_order_as_stored(lot)
			one_save(lot)
		f.throw.assert_not_called()
		self.assertEqual((lot.custom_golden_number[4:7], getattr(lot, FIELD)), ("008", LEFT_WO))
		row = a_lot(number=lot.custom_golden_number, minted_from=getattr(lot, FIELD))
		for path in PATHS:
			with self.subTest(path=path.__name__), site() as s, self.assertRaises(Refused):
				saved(path(row, work_order_ref=TO_WO))
			self.assertEqual(s.f.throw.call_args.kwargs, {"title": TITLE})


class TestAllowedWhenTheFieldDoesNotNameIt(unittest.TestCase):
	def test_empty_field_even_when_the_number_reads_as_minted_from_it(self):
		# TASKS-450 refused this one (a false positive: typed, kept, fallback "001" ... with the same FFF)
		self.assertTrue(bam._lot_number_minted_from(FROM_LEFT, LEFT_WO))
		for path in PATHS:
			for empty in (None, ""):
				with self.subTest(path=path.__name__, empty=empty), site() as s:
					doc = saved(path(a_lot(number=FROM_LEFT, minted_from=empty), work_order_ref=TO_WO))
					s.f.throw.assert_not_called()
					self.assertEqual(s.events, [TO_LOCK, LOOK])  # judged by B.5 as any re-point
					self.assertEqual(doc.get("work_order_ref"), TO_WO)

	def test_a_field_naming_another_work_order(self):
		for path in PATHS:
			with self.subTest(path=path.__name__), site() as s:
				saved(path(a_lot(minted_from=AMENDED_WO), work_order_ref=TO_WO))
				s.f.throw.assert_not_called()

	def test_a_stored_number_emptied_past_the_document_layer(self):
		with site() as s:
			saved(by_rest_update(a_lot(number="", minted_from=LEFT_WO), work_order_ref=TO_WO))
		s.f.throw.assert_not_called()

	def test_a_save_that_keeps_the_work_order(self):
		for path in PATHS:
			with self.subTest(path=path.__name__), site() as s:
				saved(path(a_lot(), title="TITLE-TEST-B"))
				s.f.throw.assert_not_called()


class TestTheRequestsValueDoesNotCount(unittest.TestCase):
	def test_sending_another_or_no_work_order_in_the_field_does_not_free_it(self):
		for path in PATHS:
			for sent in (None, "", TO_WO):
				with self.subTest(path=path.__name__, sent=sent), site() as s, self.assertRaises(Refused):
					saved(path(a_lot(), work_order_ref=TO_WO, **{FIELD: sent}))
				self.assertEqual(s.f.throw.call_args.kwargs, {"title": TITLE})

	def test_sending_the_left_work_order_in_the_field_does_not_refuse(self):
		for path in PATHS:
			with self.subTest(path=path.__name__), site() as s:
				saved(path(a_lot(minted_from=None), work_order_ref=TO_WO, **{FIELD: LEFT_WO}))
				s.f.throw.assert_not_called()

	def test_re_pointing_and_emptying_or_changing_the_number_in_one_request(self):
		for path in PATHS:
			for number in ("", None, FROM_LEFT):
				with self.subTest(path=path.__name__, number=number), site(), self.assertRaises(Refused):
					saved(path(a_lot(), work_order_ref=TO_WO, custom_golden_number=number))


class TestTheExemptionsStay(unittest.TestCase):
	def test_cancelled_or_closed_is_left_freely_by_every_path(self):
		for state in TestACancelledOrClosedWorkOrderIsLeftFreely.NEVER:
			for path in PATHS:
				with self.subTest(path=path.__name__, **state), site_where_left_is(**state) as s:
					doc = saved(path(a_lot(), work_order_ref=AMENDED_WO))
					s.f.throw.assert_not_called()
					self.assertEqual(doc.get("work_order_ref"), AMENDED_WO)

	def test_a_work_order_that_can_still_get_a_lot_is_refused(self):
		for state in TestACancelledOrClosedWorkOrderIsLeftFreely.STILL:
			with self.subTest(**state), site_where_left_is(**state) as s, self.assertRaises(Refused):
				saved(by_rest_update(a_lot(), work_order_ref=TO_WO))
			self.assertEqual(s.f.throw.call_args.kwargs, {"title": TITLE})

	def test_the_migration_mark(self):
		with site() as s:
			doc = by_rest_update(a_lot(), work_order_ref=TO_WO)
			doc.flags[bam.MIGRATED_LOT_FLAG] = True
			saved(doc)
		s.f.throw.assert_not_called()
		self.assertEqual(s.events, [])

	def test_a_request_cannot_send_the_mark(self):
		with site(), self.assertRaises(Refused):
			saved(by_rest_update(a_lot(), work_order_ref=TO_WO, flags={bam.MIGRATED_LOT_FLAG: 1}))


class TestTheCode(unittest.TestCase):
	def test_no_reading_of_the_number_any_more(self):
		body = inspect.getsource(bam._refuse_orphaning_re_point).split('"""')[2]
		self.assertNotIn("_lot_number_minted_from(", body)
		self.assertIn("before.get(MINTED_FROM_WORK_ORDER)", body)
		self.assertNotIn("frappe.db", body)
		# the state read comes only after the field says the left Work Order was the mint's
		self.assertLess(
			body.index("MINTED_FROM_WORK_ORDER"), body.index("_work_order_never_gets_a_lot(left)")
		)


class TestK3TheDeskSaveCarriesTheSubLots(unittest.TestCase):
	"""K.3 from the code: the desk form's save (`savedocs` -> `doc.save()`) runs `before_validate` (D.1), writes the
	Lot's row, then `on_update`, where `batch_amb_carry_work_order_down` carries the new Work Order down."""

	def test_an_allowed_re_point_by_the_form_is_carried(self):
		from amb_w_spc.tests.test_a_re_point_carries_its_sub_lots_448 import carried

		with site():
			doc = saved(by_the_form(a_lot(minted_from=None), work_order_ref=TO_WO))
		b = carried(doc, under={OWN: [("SUB-TEST-9", LEFT_WO)], "SUB-TEST-9": [("CON-TEST-9", None)]})
		self.assertEqual(
			b.writes,
			[
				("Batch AMB", "SUB-TEST-9", {"work_order_ref": TO_WO, "work_order": TO_WO}),
				("Batch AMB", "CON-TEST-9", {"work_order_ref": TO_WO}),
			],
		)

	def test_the_carry_is_an_on_update_hook_after_the_rule(self):
		from amb_w_spc import hooks

		path = "amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb."
		events = hooks.doc_events["Batch AMB"]
		self.assertIn(path + "batch_amb_lot_work_order", events["before_validate"])
		self.assertIn(path + "batch_amb_carry_work_order_down", events["on_update"])


if __name__ == "__main__":
	unittest.main()
