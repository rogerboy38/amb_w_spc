# TASKS-444 item A4 (decision 559), lot app, DB-free: the creator of a Lot judges the Work Order's state from the
# row it reads UNDER the lock, in both attempts. Until this task the first attempt locked the row without reading
# it again and kept the state of the plain read made before the lock: a Work Order stopped, closed or cancelled by
# another user between that read and the lock still got a Lot.
#
# The fake site (test_hierarchy_button_425.Site) answers the plain read with the Work Order as it is, and runs
# `on_lock` when the row is locked: what another user committed while this request waited for the lock.
#
# Run: python -m unittest amb_w_spc.tests.test_work_order_judged_under_lock_444   (no site needed)

import unittest

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_hierarchy_button_425 import Site, frappes_key, work_order
from amb_w_spc.tests.test_lot_quality import Refused

WO = "WO-TEST-001"
WO_LOCK = ("lock", "Work Order", WO)
NEW = ("new", "Batch AMB")
SERIES_LOCK = ("lock", "Series", frappes_key())

#: what another user does to the Work Order between this request's plain read and its lock
CHANGES = {
	"stopped": ({"status": "Stopped"}, f"Work Order {WO} is Stopped: no Lot is created from it."),
	"closed": ({"status": "Closed"}, f"Work Order {WO} is Closed: no Lot is created from it."),
	"cancelled": (
		{"docstatus": 2, "status": "Cancelled"},
		f"Work Order {WO} is cancelled: no Lot is created from it.",
	),
}


def changed_while_waiting(changes):
	def on_lock(site):
		site.work_orders[WO].update(changes)

	return on_lock


class TestTheStateIsJudgedUnderTheLock(unittest.TestCase):
	def test_a_work_order_changed_between_the_plain_read_and_the_lock_gets_no_lot(self):
		for case, (changes, sentence) in CHANGES.items():
			with self.subTest(case=case), Site(work_orders=work_order()) as s:
				s.on_lock = changed_while_waiting(changes)
				with self.assertRaises(Refused):
					bam.create_hierarchy_record("1", work_order=WO)
				self.assertEqual(s.f.throw.call_args.args, (sentence,))
				self.assertIsNone(s.child.inserted)  # no Lot
				# refused right after the lock: no look, nothing inserted (TASKS-446 item B.2: the document was built
				# and its series row locked first)
				self.assertEqual(s.events, [NEW, SERIES_LOCK, WO_LOCK])

	def test_the_plain_read_saw_a_work_order_in_process(self):
		# the premise of the test above: before the lock the Work Order passes, so the refusal is the lock's
		for case, (changes, _sentence) in CHANGES.items():
			with self.subTest(case=case), Site(work_orders=work_order()) as s:
				s.on_lock = changed_while_waiting(changes)
				with self.assertRaises(Refused):
					bam.create_hierarchy_record("1", work_order=WO)
				plain = [c for c in s.f.db.get_value.call_args_list if not c.kwargs.get("for_update")]
				self.assertEqual(len(plain), 1)

	def test_a_work_order_deleted_while_waiting_gets_no_lot(self):
		with Site(work_orders=work_order()) as s:
			as_it_is = s.f.db.get_value.side_effect

			def get_value(doctype, name, fields, as_dict=False, for_update=False):
				answer = as_it_is(doctype, name, fields, as_dict=as_dict, for_update=for_update)
				return None if for_update and doctype == "Work Order" else answer  # gone when locked

			s.f.db.get_value.side_effect = get_value
			with self.assertRaises(Refused):
				bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(s.f.throw.call_args.args, (f"Work Order {WO} does not exist.",))
		self.assertIsNone(s.child.inserted)
		self.assertEqual(s.events, [NEW, SERIES_LOCK, WO_LOCK])

	def test_the_lot_takes_its_item_and_company_from_the_read_under_the_lock(self):
		with Site(work_orders=work_order()) as s:
			s.on_lock = changed_while_waiting({"production_item": "9908", "company": "OTHER TEST CO"})
			out = bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(out, {"name": "LOTE-NEW", "level": "1"})
		self.assertEqual((s.child.item_to_manufacture, s.child.company), ("9908", "OTHER TEST CO"))

	def test_a_work_order_unchanged_still_gets_its_first_lot(self):
		with Site(work_orders=work_order()) as s:
			out = bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(out, {"name": "LOTE-NEW", "level": "1"})
		self.assertIsNotNone(s.child.inserted)
		(locked,) = [c for c in s.f.db.get_value.call_args_list if c.kwargs.get("for_update")]
		# the locking read reads the fields the state is judged on, not the name alone
		self.assertEqual(locked.args[:3], ("Work Order", WO, bam.WORK_ORDER_FIELDS_FOR_A_LOT))


if __name__ == "__main__":
	unittest.main()
