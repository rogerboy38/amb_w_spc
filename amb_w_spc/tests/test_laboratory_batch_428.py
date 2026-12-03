# TASKS-428 item F.5 (decision 533), DB-free: the Laboratory Work Order's A030x on the SAME Container.
#
#   * a Manufacture of a Laboratory Work Order (recognised by the warehouse app's `laboratory_pair`, late-bound):
#     each finished A030x row with no Batch gets a new Batch linked to the Container whose 030x it consumes (the
#     site's naming, the lot number, the controller flag; ignore_permissions), set on the row with
#     `use_serial_batch_fields` = 1; nothing is written on a lot record
#   * a finished row that names a Batch passes only when that Batch is linked to the same Container
#   * one Container per Manufacture entry: several are refused (design point 2); a consumed 030x Batch that is
#     linked to no Container is refused
#   * not judged: another purpose, no Work Order, an entry that consumes no Container's Batch, a Work Order that
#     is not a Laboratory Work Order (a Mix Work Order consuming A030x)
#   * fail closed: the warehouse app or its function missing, when the entry consumes a Container's Batch
#   * on_submit: the same rule only when validation was skipped; nothing is made there
#
# Run: python -m unittest amb_w_spc.tests.test_laboratory_batch_428   (no site needed)

import unittest

import frappe as real_frappe

from amb_w_spc import hooks
from amb_w_spc.sfc_manufacturing import powder_lots as pl
from amb_w_spc.tests.test_container_batch_428 import GOLDEN, LAB, POWDER, PowderSite, refused

PAIR = {"powder_item": POWDER, "laboratory_item": LAB}
QC, SFG = "QC-006 - T", "SFG Powder - T"


def laboratory(work_order):
	return dict(PAIR) if work_order == "WO-LAB" else None


APPS = {pl.LABORATORY_PAIR: laboratory}
BATCHES = {
	"P-1": {"item": POWDER, pl.BATCH_LINK: "CON-1"},
	"P-2": {"item": POWDER, pl.BATCH_LINK: "CON-2"},
	"P-SUB": {"item": POWDER, pl.BATCH_LINK: "SUB-1"},
	"P-LOOSE": {"item": POWDER},
	"A-1": {"item": LAB, pl.BATCH_LINK: "CON-1"},
	"A-2": {"item": LAB, pl.BATCH_LINK: "CON-2"},
	"A-LOOSE": {"item": LAB},
}


def row(idx, item, qty=40, s=None, t=None, batch=None, bundle=None, finished=0):
	return real_frappe._dict(
		idx=idx,
		item_code=item,
		qty=qty,
		s_warehouse=s,
		t_warehouse=t,
		batch_no=batch,
		serial_and_batch_bundle=bundle,
		is_finished_item=finished,
		use_serial_batch_fields=0,
	)


def entry(*rows, purpose="Manufacture", work_order="WO-LAB", ignore_validate=False):
	return real_frappe._dict(
		name="MAT-STE-0001",
		purpose=purpose,
		work_order=work_order,
		items=list(rows),
		flags=real_frappe._dict(ignore_validate=ignore_validate),
	)


def consumes(batch="P-1", item=POWDER, **kw):
	return row(1, item, s=QC, batch=batch, **kw)


def makes(batch=None, idx=2, **kw):
	return row(idx, LAB, t=SFG, batch=batch, finished=1, **kw)


def site(**kw):
	kw.setdefault("batches", BATCHES)
	kw.setdefault("apps", APPS)
	return PowderSite(**kw)


class TestTheFinishedBatch(unittest.TestCase):
	def test_a_finished_row_without_a_batch_gets_a_new_one_on_the_same_container(self):
		s = site()
		doc = entry(consumes(), makes())
		with s.run():
			pl.link_laboratory_output(doc, "before_submit")
		(batch,) = s.batches_made()
		finished = doc["items"][1]
		self.assertEqual(finished.batch_no, batch["name"])
		self.assertEqual(finished.use_serial_batch_fields, 1)
		self.assertEqual(
			(batch["item"], batch[pl.BATCH_LINK], batch["reference_doctype"], batch["reference_name"]),
			(LAB, "CON-1", "Stock Entry", "MAT-STE-0001"),
		)
		self.assertEqual(batch["custom_golden_number"], GOLDEN)  # the lot's number carries over
		self.assertIsNone(
			doc["items"][0].get("use_serial_batch_fields") or None
		)  # the consumed row untouched

	def test_the_consumed_batch_may_come_from_the_rows_bundle(self):
		s = site(bundles={"SABB-1": [{"batch_no": "P-1", "qty": -40}]})
		doc = entry(consumes(batch=None, bundle="SABB-1"), makes())
		with s.run():
			pl.link_laboratory_output(doc)
		self.assertEqual(s.batches_made()[0][pl.BATCH_LINK], "CON-1")

	def test_several_rows_of_one_container_and_two_finished_rows(self):
		s = site(batches=dict(BATCHES, **{"P-1B": {"item": POWDER, pl.BATCH_LINK: "CON-1"}}))
		doc = entry(consumes(), consumes(batch="P-1B"), makes(idx=3), makes(idx=4))
		with s.run():
			pl.link_laboratory_output(doc)
		self.assertEqual([b[pl.BATCH_LINK] for b in s.batches_made()], ["CON-1", "CON-1"])

	def test_nothing_is_written_on_a_lot_record(self):
		s = site()
		with s.run() as f:
			pl.link_laboratory_output(entry(consumes(), makes()))
		f.db.set_value.assert_not_called()
		f.get_doc.assert_not_called()
		self.assertEqual([d["doctype"] for d in s.made], ["Batch"])

	def test_a_finished_row_naming_a_batch_of_the_same_container_passes(self):
		for kw in ({"batch": "A-1"}, {"bundle": "SABB-2"}):
			with self.subTest(**kw):
				s = site(bundles={"SABB-2": [{"batch_no": "A-1", "qty": 40}]})
				doc = entry(consumes(), makes(**kw))
				with s.run():
					pl.link_laboratory_output(doc)
				self.assertEqual(s.batches_made(), [])

	def test_a_finished_row_naming_a_batch_of_another_record_is_refused(self):
		for batch, where in (("A-2", "CON-2"), ("A-LOOSE", "no lot record")):
			with self.subTest(batch=batch):
				s = site()
				message = refused(self, s, pl.link_laboratory_output, entry(consumes(), makes(batch=batch)))
				self.assertEqual(
					message,
					f"Row 2 of this Manufacture names Batch {batch} of {LAB}, which is linked to {where}, not to "
					"Container CON-1 whose powder it consumes. Leave the row's Batch empty: the Batch is made on "
					"the Container at the submit.",
				)
				self.assertEqual(s.batches_made(), [])


class TestOneContainerPerEntry(unittest.TestCase):
	def test_two_containers_are_refused_and_nothing_is_made(self):
		s = site()
		message = refused(
			self, s, pl.link_laboratory_output, entry(consumes(), consumes(batch="P-2"), makes(idx=3))
		)
		self.assertEqual(
			message,
			"This Manufacture of Laboratory Work Order WO-LAB consumes the powder of more than one Container "
			f"(CON-1, CON-2). Make one Manufacture entry per Container, so that each {LAB} Batch is linked to its "
			"own Container.",
		)
		self.assertEqual(s.batches_made(), [])

	def test_two_containers_in_one_rows_bundle_are_refused(self):
		s = site(bundles={"SABB-3": [{"batch_no": "P-1"}, {"batch_no": "P-2"}]})
		message = refused(
			self, s, pl.link_laboratory_output, entry(consumes(batch=None, bundle="SABB-3"), makes())
		)
		self.assertIn("more than one Container (CON-1, CON-2)", message)

	def test_a_consumed_powder_batch_on_no_container_is_refused(self):
		for batch in ("P-LOOSE", "P-SUB"):
			with self.subTest(batch=batch):
				s = site()
				message = refused(
					self, s, pl.link_laboratory_output, entry(consumes(), consumes(batch=batch), makes(idx=3))
				)
				self.assertEqual(
					message,
					f"This Manufacture of Laboratory Work Order WO-LAB consumes Batch {batch} of {POWDER}, which is "
					"not linked to a Container (level 3). Only the powder of a Container goes through the laboratory.",
				)

	def test_a_container_consumed_only_through_another_item_is_refused(self):
		s = site(batches=dict(BATCHES, **{"X-1": {"item": "OTHER", pl.BATCH_LINK: "CON-1"}}))
		message = refused(
			self, s, pl.link_laboratory_output, entry(consumes(batch="X-1", item="OTHER"), makes())
		)
		self.assertIn(f"consumes no Batch of {POWDER} linked to a Container", message)


class TestNotJudged(unittest.TestCase):
	def asked(self, doc, **kw):
		calls = []
		s = site(apps={pl.LABORATORY_PAIR: lambda wo: calls.append(wo) or laboratory(wo)}, **kw)
		with s.run():
			pl.link_laboratory_output(doc)
		self.assertEqual(s.batches_made(), [])
		return calls

	def test_another_purpose_or_no_work_order(self):
		for doc in (
			entry(consumes(), makes(), purpose="Material Transfer for Manufacture"),
			entry(consumes(), makes(), purpose="Repack"),
			entry(consumes(), makes(), work_order=None),
		):
			with self.subTest(purpose=doc.purpose, work_order=doc.work_order):
				self.assertEqual(self.asked(doc), [])

	def test_an_entry_that_consumes_no_containers_batch_is_not_asked_about(self):
		for batch in ("P-LOOSE", "P-SUB", None):
			with self.subTest(batch=batch):
				self.assertEqual(self.asked(entry(consumes(batch=batch), makes())), [])
		# and it does not depend on the warehouse app
		s = site(installed=("frappe", "erpnext", "amb_w_spc"), apps={})
		with s.run():
			pl.link_laboratory_output(entry(consumes(batch="P-LOOSE"), makes()))

	def test_a_work_order_that_is_not_a_laboratory_work_order(self):
		# a Mix Work Order consuming A0303 (linked to its Container by F.5) is asked about and left alone
		mix = entry(consumes(batch="A-1", item=LAB), row(2, "MIX-1", t=SFG, finished=1), work_order="WO-MIX")
		self.assertEqual(self.asked(mix), ["WO-MIX"])
		self.assertIsNone(mix["items"][1].batch_no)


class TestFailClosed(unittest.TestCase):
	def test_the_warehouse_app_or_its_function_missing(self):
		for label, kw in (
			("app not installed", {"installed": ("frappe", "erpnext", "amb_w_spc", "amb_w_tds")}),
			("function missing", {"apps": {}}),
		):
			with self.subTest(label):
				s = site(**kw)
				message = refused(self, s, pl.link_laboratory_output, entry(consumes(), makes()))
				self.assertEqual(
					message,
					f"The Manufacture of Work Order WO-LAB cannot be judged, because the function {pl.LABORATORY_PAIR} "
					"of another app is missing. Install that app's version of the powder receipt; nothing was changed.",
				)
				self.assertEqual(s.batches_made(), [])


class TestWhenValidationWasSkipped(unittest.TestCase):
	def test_on_submit_does_nothing_unless_validation_was_skipped(self):
		s = site()
		with s.run() as f:
			pl.check_laboratory_output(entry(consumes(), makes(batch="A-2")), "on_submit")
		f.get_all.assert_not_called()

	def test_on_submit_refuses_a_batch_of_another_record_and_makes_none(self):
		s = site(bundles={"SABB-4": [{"batch_no": "A-LOOSE", "qty": 40}]})
		doc = entry(consumes(), makes(bundle="SABB-4"), ignore_validate=True)
		message = refused(self, s, pl.check_laboratory_output, doc, "on_submit")
		self.assertIn("names Batch A-LOOSE", message)
		s = site()
		message = refused(
			self, s, pl.check_laboratory_output, entry(consumes(), makes(), ignore_validate=True)
		)
		self.assertEqual(
			message, f"Row 2 of this Manufacture has no Batch of {LAB} linked to Container CON-1."
		)
		self.assertEqual(s.batches_made(), [])

	def test_on_submit_passes_the_batch_made_at_before_submit(self):
		s = site(bundles={"SABB-5": [{"batch_no": "A-1", "qty": 40}]})
		with s.run():
			pl.check_laboratory_output(entry(consumes(), makes(bundle="SABB-5"), ignore_validate=True))
		self.assertEqual(s.batches_made(), [])


class TestTheHooks(unittest.TestCase):
	def test_before_submit_after_the_barrels_check_and_on_submit(self):
		events = hooks.doc_events["Stock Entry"]
		self.assertEqual(
			events["before_submit"],
			[
				"amb_w_spc.sfc_manufacturing.lot_quality.refuse_move_without_barrels",
				"amb_w_spc.sfc_manufacturing.powder_lots.link_laboratory_output",
			],
		)
		self.assertEqual(
			events["on_submit"], ["amb_w_spc.sfc_manufacturing.powder_lots.check_laboratory_output"]
		)

	def test_the_hooks_are_not_callable_from_a_browser(self):
		for fn in (pl.link_laboratory_output, pl.check_laboratory_output, pl._laboratory_output):
			self.assertNotIn(fn, real_frappe.whitelisted)


if __name__ == "__main__":
	unittest.main()
