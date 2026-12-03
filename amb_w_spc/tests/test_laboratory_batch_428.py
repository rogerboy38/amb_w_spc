# TASKS-428 item F.5 (decision 533), DB-free: the Laboratory Work Order's A030x on the SAME Container.
#
#   * a Manufacture of a Laboratory Work Order (recognised by the warehouse app's `laboratory_pair`, late-bound):
#     each finished A030x row with no Batch gets a new Batch linked to the Container whose 030x it consumes (the
#     site's naming, the lot number, the controller flag; ignore_permissions), set on the row with
#     `use_serial_batch_fields` = 1; nothing is written on a lot record
#   * a finished row that names a Batch passes only when that Batch is linked to the same Container
#   * one Container per Manufacture entry: several are refused (design point 2); a consumed 030x Batch that is
#     linked to no Container (a Sub-lot, nothing) is refused, and so is a consumed 030x row that names no Batch
#   * fails closed (review finding 5): a Laboratory Work Order's Manufacture that consumes no 030x takes its
#     Container from the Work Order's SUBMITTED "Material Consumption for Manufacture" entries only when they tell
#     exactly one Container; otherwise it is refused, so no A030x Batch is ever left unlinked
#   * not judged: another purpose, no Work Order, a Work Order that is not a Laboratory Work Order (a Mix Work
#     Order consuming A030x, any other Manufacture)
#   * the warehouse app not installed, or a version of it without `laboratory_pair` (review finding 1): no pairs, so
#     no Laboratory Work Order; only an entry that consumes a Container's Batch is refused (it cannot be judged).
#     Any other failure (the module fails at import, `laboratory_pair` raises) still refuses
#   * on_submit: the same rule only when validation was skipped; nothing is made there
#
# Run: python -m unittest amb_w_spc.tests.test_laboratory_batch_428   (no site needed)

import types
import unittest

import frappe as real_frappe

from amb_w_spc import hooks
from amb_w_spc.sfc_manufacturing import powder_lots as pl
from amb_w_spc.tests.test_container_batch_428 import GOLDEN, LAB, POWDER, NotThere, PowderSite, refused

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


class LabSite(PowderSite):
	"""PowderSite with the Work Orders' earlier Stock Entries (`earlier`: dicts with name, work_order, purpose,
	docstatus and their `rows`)."""

	def __init__(self, earlier=(), **kw):
		super().__init__(**kw)
		self.earlier = [dict(e) for e in earlier]

	def get_all(self, doctype, filters=None, fields=None, pluck=None, order_by=None, **kw):
		if doctype == "Stock Entry":
			found = [e for e in self.earlier if self.matches(e, filters or {})]
			self.events.append(("entries", dict(filters)))
		elif doctype == "Stock Entry Detail":
			found = [
				dict(r, parent=e["name"])
				for e in self.earlier
				for r in e["rows"]
				if self.matches(dict(r, parent=e["name"]), filters or {})
			]
		else:
			return super().get_all(doctype, filters, fields, pluck, order_by, **kw)
		rows = [real_frappe._dict(r) for r in found]
		if pluck:
			return [r.get(pluck) for r in rows]
		return [real_frappe._dict({f: r.get(f) for f in fields}) for r in rows]


def consumption(
	name,
	*rows,
	work_order="WO-LAB",
	purpose=pl.CONSUMPTION,
	docstatus=1,
	posted=("2026-01-05", "10:00:00", "2026-01-05 10:00:00"),
):
	"""An earlier Stock Entry of the Work Order; `posted`: posting date, posting time, creation."""
	date, time, creation = posted
	return {
		"name": name,
		"work_order": work_order,
		"purpose": purpose,
		"docstatus": docstatus,
		"posting_date": date,
		"posting_time": time,
		"creation": creation,
		"rows": list(rows),
	}


def manufacture(name, posted, docstatus=1, work_order="WO-LAB"):
	"""An earlier Manufacture of the Work Order (its rows are not read)."""
	return consumption(
		name, work_order=work_order, purpose=pl.MANUFACTURE, docstatus=docstatus, posted=posted
	)


def site(**kw):
	kw.setdefault("batches", BATCHES)
	kw.setdefault("apps", APPS)
	return LabSite(**kw)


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
		self.assertIn(f"consumes no {POWDER}, and the Work Order's submitted", message)
		self.assertEqual(s.batches_made(), [])


class TestFailsClosed(unittest.TestCase):
	# review finding 5: a Laboratory Work Order's Manufacture never leaves its A030x on a Batch of no Container
	def test_powder_of_a_sub_lot_or_of_no_lot_record_alone_is_refused(self):
		for batch in ("P-SUB", "P-LOOSE"):
			with self.subTest(batch=batch):
				s = site()
				message = refused(self, s, pl.link_laboratory_output, entry(consumes(batch=batch), makes()))
				self.assertEqual(
					message,
					f"This Manufacture of Laboratory Work Order WO-LAB consumes Batch {batch} of {POWDER}, which is "
					"not linked to a Container (level 3). Only the powder of a Container goes through the laboratory.",
				)
				self.assertEqual(s.batches_made(), [])

	def test_a_consumed_powder_row_that_names_no_batch_is_refused(self):
		s = site()
		message = refused(
			self, s, pl.link_laboratory_output, entry(consumes(), consumes(batch=None), makes(idx=3))
		)
		self.assertEqual(
			message,
			f"Row 1 of this Manufacture of Laboratory Work Order WO-LAB consumes {POWDER} without naming its Batch, "
			"so its Container cannot be told: make the Manufacture consume the Container's Batch, one Container "
			"per entry.",
		)
		self.assertEqual(s.batches_made(), [])

	def test_no_powder_consumed_and_no_earlier_consumption_is_refused(self):
		s = site()
		message = refused(self, s, pl.link_laboratory_output, entry(makes(idx=1)))
		self.assertEqual(
			message,
			f"This Manufacture of Laboratory Work Order WO-LAB consumes no {POWDER}, and the Work Order's submitted "
			"Material Consumption for Manufacture entries since its last Manufacture do not tell exactly one "
			"Container (none), so its "
			f"{LAB} would be on no Container: make the Manufacture consume the Container's Batch, one Container "
			"per entry.",
		)
		self.assertEqual(s.batches_made(), [])
		self.assertIn(
			(
				"entries",
				{
					"work_order": "WO-LAB",
					"purpose": ["in", ["Manufacture", "Material Consumption for Manufacture"]],
					"docstatus": 1,
				},
			),
			s.events,
		)

	def test_the_container_of_the_earlier_consumption_when_it_is_exactly_one(self):
		earlier = (
			consumption("MCM-1", consumes(batch="P-1")),
			consumption("MCM-2", consumes(batch=None, bundle="SABB-7")),
		)
		s = site(earlier=earlier, bundles={"SABB-7": [{"batch_no": "P-1"}]})
		doc = entry(makes(idx=1), ignore_validate=False)
		with s.run():
			pl.link_laboratory_output(doc)
		(batch,) = s.batches_made()
		self.assertEqual((batch["item"], batch[pl.BATCH_LINK]), (LAB, "CON-1"))
		self.assertEqual(doc["items"][0].batch_no, batch["name"])

	def test_what_is_not_read_from_before(self):
		# a draft, another Work Order, a Material Transfer for Manufacture (it consumes nothing), a returned row
		earlier = (
			consumption("MCM-D", consumes(batch="P-2"), docstatus=0),
			consumption("MCM-X", consumes(batch="P-2"), work_order="WO-X"),
			consumption("MTM-1", consumes(batch="P-2"), purpose="Material Transfer for Manufacture"),
			consumption("MCM-1", consumes(batch="P-1"), row(2, POWDER, t=QC, batch="P-2")),
		)
		s = site(earlier=earlier)
		with s.run():
			pl.link_laboratory_output(entry(makes(idx=1)))
		self.assertEqual([b[pl.BATCH_LINK] for b in s.batches_made()], ["CON-1"])

	def test_earlier_consumption_of_two_containers_is_refused(self):
		earlier = (consumption("MCM-1", consumes(batch="P-1")), consumption("MCM-2", consumes(batch="P-2")))
		s = site(earlier=earlier)
		message = refused(self, s, pl.link_laboratory_output, entry(makes(idx=1)))
		self.assertIn("do not tell exactly one Container (CON-1, CON-2)", message)
		self.assertEqual(s.batches_made(), [])

	def test_earlier_consumption_off_a_container_or_without_a_batch_is_refused(self):
		for batch, expected in (
			(
				"P-SUB",
				f"A Material Consumption for Manufacture entry of Laboratory Work Order WO-LAB takes Batch P-SUB of "
				f"{POWDER}, which is not linked to a Container (level 3), so the Container of this Manufacture "
				"cannot be told: make the Manufacture consume the Container's Batch, one Container per entry.",
			),
			(
				None,
				f"A Material Consumption for Manufacture entry of Laboratory Work Order WO-LAB takes {POWDER} "
				"without naming its Batch, so the Container of this Manufacture cannot be told: make the "
				"Manufacture consume the Container's Batch, one Container per entry.",
			),
		):
			with self.subTest(batch=batch):
				s = site(earlier=(consumption("MCM-1", consumes(batch="P-1"), consumes(batch=batch)),))
				message = refused(self, s, pl.link_laboratory_output, entry(makes(idx=1)))
				self.assertEqual(message, expected)
				self.assertEqual(s.batches_made(), [])

	def test_the_entrys_own_powder_decides_over_the_earlier_consumption(self):
		s = site(earlier=(consumption("MCM-1", consumes(batch="P-2")),))
		with s.run():
			pl.link_laboratory_output(entry(consumes(batch="P-1"), makes()))
		self.assertEqual([b[pl.BATCH_LINK] for b in s.batches_made()], ["CON-1"])
		self.assertFalse([e for e in s.events if e[0] == "entries"])

	def test_on_submit_under_ignore_validate_judges_the_same(self):
		s = site()
		message = refused(
			self, s, pl.check_laboratory_output, entry(consumes(batch="P-SUB"), makes(), ignore_validate=True)
		)
		self.assertIn("consumes Batch P-SUB", message)


def day(hour, date="2026-01-05", created=None):
	"""-> (posting date, posting time, creation) at `hour` o'clock; created at that moment unless `created`."""
	time = f"{hour:02d}:00:00"
	return (date, time, created or f"{date} {time}")


class TestSinceTheLastManufacture(unittest.TestCase):
	# second read finding 2: only the consumption posted after the Work Order's last submitted Manufacture is read;
	# what was consumed before went into that Manufacture
	def linked(self, earlier, doc=None, check=False, **kw):
		s = site(earlier=earlier, **kw)
		doc = doc or entry(makes(idx=1))
		with s.run():
			(pl.check_laboratory_output if check else pl.link_laboratory_output)(doc)
		return [b[pl.BATCH_LINK] for b in s.batches_made()], doc

	def test_the_second_manufacture_after_a_second_container_is_linked_to_it(self):
		# the reviewer's P1: MCM-1 (Container 1) -> Manufacture 1 -> MCM-2 (Container 2) -> Manufacture 2
		earlier = (
			consumption("MCM-1", consumes(batch="P-1"), posted=day(9)),
			manufacture("MAN-1", day(10)),
			consumption("MCM-2", consumes(batch="P-2"), posted=day(11)),
		)
		made, doc = self.linked(earlier)
		self.assertEqual(made, ["CON-2"])
		self.assertTrue(doc["items"][0].batch_no)
		self.assertEqual(doc["items"][0].use_serial_batch_fields, 1)

	def test_the_order_is_posting_date_then_time_then_creation(self):
		for label, before, after in (
			# posted after the Manufacture although created before it (a back-dated Manufacture)
			("time over creation", day(9), day(11, created="2026-01-05 08:00:00")),
			# a later posting date with an earlier hour
			("date over time", day(23, date="2026-01-04"), day(8, date="2026-01-06")),
			# the same posting date and time: creation decides
			("creation last", day(9), day(10, created="2026-01-05 10:00:01")),
		):
			with self.subTest(label):
				earlier = (
					consumption("MCM-1", consumes(batch="P-1"), posted=before),
					manufacture("MAN-1", day(10)),
					consumption("MCM-2", consumes(batch="P-2"), posted=after),
				)
				self.assertEqual(self.linked(earlier)[0], ["CON-2"])

	def test_a_tie_with_the_manufacture_is_not_after_it(self):
		# the same posting date, time and creation: not after, so not read (refused, never guessed)
		earlier = (manufacture("MAN-1", day(10)), consumption("MCM-2", consumes(batch="P-2"), posted=day(10)))
		s = site(earlier=earlier)
		message = refused(self, s, pl.link_laboratory_output, entry(makes(idx=1)))
		self.assertIn("do not tell exactly one Container (none)", message)

	def test_the_last_of_several_manufactures_is_the_bound(self):
		earlier = (
			consumption("MCM-1", consumes(batch="P-1"), posted=day(8)),
			manufacture("MAN-2", day(12)),
			manufacture("MAN-1", day(9)),
			consumption("MCM-2", consumes(batch="P-1"), posted=day(10)),
			consumption("MCM-3", consumes(batch="P-2"), posted=day(13)),
		)
		self.assertEqual(self.linked(earlier)[0], ["CON-2"])

	def test_consumption_before_the_last_manufacture_alone_is_refused(self):
		earlier = (consumption("MCM-1", consumes(batch="P-1"), posted=day(9)), manufacture("MAN-1", day(10)))
		s = site(earlier=earlier)
		message = refused(self, s, pl.link_laboratory_output, entry(makes(idx=1)))
		self.assertIn("entries since its last Manufacture do not tell exactly one Container (none)", message)
		self.assertEqual(s.batches_made(), [])

	def test_a_cancelled_or_draft_manufacture_or_another_work_orders_does_not_count(self):
		for label, bound in (
			("cancelled", manufacture("MAN-1", day(10), docstatus=2)),
			("draft", manufacture("MAN-1", day(10), docstatus=0)),
			("another Work Order", manufacture("MAN-X", day(10), work_order="WO-X")),
		):
			with self.subTest(label):
				earlier = (consumption("MCM-1", consumes(batch="P-1"), posted=day(9)), bound)
				self.assertEqual(self.linked(earlier)[0], ["CON-1"])

	def test_the_entry_being_submitted_is_not_the_last_manufacture(self):
		# on_submit under ignore_validate: the entry is already submitted in the database, posted after MCM-2
		earlier = (
			manufacture("MAN-1", day(10)),
			consumption("MCM-2", consumes(batch="P-2"), posted=day(11)),
			manufacture("MAT-STE-0001", day(12)),
		)
		doc = entry(makes(idx=1, batch="A-2"), ignore_validate=True)
		self.assertEqual(self.linked(earlier, doc=doc, check=True)[0], [])  # passes: A-2 is on CON-2
		doc = entry(makes(idx=1, batch="A-1"), ignore_validate=True)
		s = site(earlier=earlier)
		message = refused(self, s, pl.check_laboratory_output, doc)
		self.assertIn("not to Container CON-2", message)

	def test_the_databases_types(self):
		# what MariaDB gives: a date, a timedelta, a datetime
		import datetime

		earlier = (
			consumption(
				"MCM-1",
				consumes(batch="P-1"),
				posted=(
					datetime.date(2026, 1, 5),
					datetime.timedelta(hours=9),
					datetime.datetime(2026, 1, 5, 9),
				),
			),
			manufacture(
				"MAN-1",
				(datetime.date(2026, 1, 5), datetime.timedelta(hours=10), datetime.datetime(2026, 1, 5, 10)),
			),
			consumption(
				"MCM-2",
				consumes(batch="P-2"),
				posted=(
					datetime.date(2026, 1, 5),
					datetime.timedelta(hours=10, seconds=1),
					datetime.datetime(2026, 1, 5, 9, 59),
				),
			),
		)
		self.assertEqual(self.linked(earlier)[0], ["CON-2"])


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

	def test_another_work_order_is_asked_about_and_left_alone(self):
		for batch in ("P-LOOSE", "P-SUB", "P-1", None):
			with self.subTest(batch=batch):
				doc = entry(consumes(batch=batch), makes(), work_order="WO-OTHER")
				self.assertEqual(self.asked(doc), ["WO-OTHER"])
				self.assertIsNone(doc["items"][1].batch_no)

	def test_without_the_warehouse_app_an_entry_on_no_container_is_not_judged(self):
		# no warehouse app: no pairs, so no Laboratory Work Order
		for batch in ("P-LOOSE", "P-SUB", None):
			with self.subTest(batch=batch):
				s = site(installed=("frappe", "erpnext", "amb_w_spc"), apps={})
				with s.run():
					pl.link_laboratory_output(entry(consumes(batch=batch), makes()))
				self.assertEqual(s.batches_made(), [])

	def test_a_work_order_that_is_not_a_laboratory_work_order(self):
		# a Mix Work Order consuming A0303 (linked to its Container by F.5) is asked about and left alone
		mix = entry(consumes(batch="A-1", item=LAB), row(2, "MIX-1", t=SFG, finished=1), work_order="WO-MIX")
		self.assertEqual(self.asked(mix), ["WO-MIX"])
		self.assertIsNone(mix["items"][1].batch_no)


class TestFailClosed(unittest.TestCase):
	def test_the_warehouse_app_or_its_function_missing_and_a_containers_powder_consumed(self):
		for label, kw in (
			("app not installed", {"installed": ("frappe", "erpnext", "amb_w_spc", "amb_w_tds")}),
			("function missing", {"apps": {}}),
		):
			with self.subTest(label):
				s = site(**kw)
				message = refused(self, s, pl.link_laboratory_output, entry(consumes(batch="P-1"), makes()))
				self.assertEqual(
					message,
					f"The Manufacture of Work Order WO-LAB cannot be judged, because the function {pl.LABORATORY_PAIR} "
					"of another app is missing. Install that app's version of the powder receipt; nothing was changed.",
				)
				self.assertEqual(s.batches_made(), [])


MODULE, _DOT, FUNCTION = pl.LABORATORY_PAIR.rpartition(".")


def reading(error):
	"""-> a `frappe.get_attr` that raises `error` for the warehouse app's `laboratory_pair`."""

	def get_attr(path):
		if path == pl.LABORATORY_PAIR:
			raise error
		raise AssertionError(path)

	return get_attr


def no_attribute(name=FUNCTION, module=MODULE):
	"""What Python raises for `getattr(module, name)` when the module has no such attribute."""
	return AttributeError(
		f"module {module!r} has no attribute {name!r}", name=name, obj=types.ModuleType(module)
	)


class TestAnOlderWarehouseApp(unittest.TestCase):
	# review finding 1: a warehouse app from before `laboratory_pair` (rnd before 2.5.0) has no powder_receipt
	# module, so no Warehouse Quality Settings and no pairs: no Laboratory Work Order, nothing is judged; only a
	# failure of an app that IS there still refuses
	ABSENT = (
		("module not there", NotThere(pl.LABORATORY_PAIR)),
		("function not there", no_attribute()),
	)

	def run_with(self, error, doc):
		s = site(apps={})
		s.f.get_attr.side_effect = reading(error)
		with s.run():
			pl.link_laboratory_output(doc)
		self.assertEqual(s.batches_made(), [])
		return s

	def test_a_mix_manufacture_on_loose_stock_is_not_refused(self):
		# the reviewer's P2: a Mix Work Order's Manufacture consuming loose stock, no Container anywhere
		for label, error in self.ABSENT:
			with self.subTest(label):
				doc = entry(
					row(1, "RAW-X", s="Stores - T"), row(2, "MIX-1", t=SFG, finished=1), work_order="WO-MIX"
				)
				self.run_with(error, doc)
				self.assertIsNone(doc["items"][1].batch_no)

	def test_an_entry_on_no_container_is_not_judged(self):
		for label, error in self.ABSENT:
			for batch in ("P-LOOSE", "P-SUB", None):
				with self.subTest(label, batch=batch):
					doc = entry(consumes(batch=batch), makes())
					self.run_with(error, doc)
					self.assertIsNone(doc["items"][1].batch_no)

	def test_a_containers_powder_is_still_refused(self):
		for label, error in self.ABSENT:
			with self.subTest(label):
				s = site(apps={})
				s.f.get_attr.side_effect = reading(error)
				message = refused(self, s, pl.link_laboratory_output, entry(consumes(batch="P-1"), makes()))
				self.assertIn(f"because the function {pl.LABORATORY_PAIR} of another app is missing", message)
				self.assertEqual(s.batches_made(), [])

	def test_an_exception_from_laboratory_pair_still_refuses(self):
		class Broken(Exception):
			pass

		def laboratory_pair(work_order):
			raise Broken(work_order)

		for doc in (
			entry(row(1, "RAW-X", s="Stores - T"), row(2, "MIX-1", t=SFG, finished=1), work_order="WO-MIX"),
			entry(consumes(batch="P-1"), makes()),
		):
			with self.subTest(work_order=doc.work_order):
				s = site(apps={pl.LABORATORY_PAIR: laboratory_pair})
				with s.run(), self.assertRaises(Broken):
					pl.link_laboratory_output(doc)
				self.assertEqual(s.batches_made(), [])

	def test_a_warehouse_app_that_is_there_but_broken_still_refuses(self):
		# the module fails at its import (a dependency of it not found, any ImportError), or an attribute error
		# that is not "this module has no laboratory_pair"
		dependency = ModuleNotFoundError("No module named 'some_dependency'", name="some_dependency")
		for label, error in (
			("a dependency not found", dependency),
			("a parent package not found", ModuleNotFoundError("x", name=MODULE.rpartition(".")[0])),
			("an import error", ImportError("cannot import name 'x'")),
			("another attribute", no_attribute(name="settings")),
			("another module's attribute", no_attribute(module="some_module")),
			("an attribute error without a name", AttributeError("x")),
		):
			with self.subTest(label):
				s = site(apps={})
				s.f.get_attr.side_effect = reading(error)
				doc = entry(
					row(1, "RAW-X", s="Stores - T"), row(2, "MIX-1", t=SFG, finished=1), work_order="WO-MIX"
				)
				with s.run(), self.assertRaises(type(error)) as raised:
					pl.link_laboratory_output(doc)
				self.assertIs(raised.exception, error)
				self.assertEqual(s.batches_made(), [])

	def test_what_python_raises_is_what_is_read_as_absent(self):
		# the classification against Python itself, not only against the stub's errors
		import importlib
		import json

		try:
			importlib.import_module("amb_w_spc.no_such_module_428")
		except ModuleNotFoundError as error:
			self.assertTrue(pl._absent("amb_w_spc.no_such_module_428.fn", error))
		else:
			self.fail("imported")
		try:
			json.no_such_function_428
		except AttributeError as error:
			self.assertTrue(pl._absent("json.no_such_function_428", error))
			self.assertFalse(pl._absent("json.another_428", error))
			self.assertFalse(pl._absent("simplejson.no_such_function_428", error))
		else:
			self.fail("found")

	def test_the_splits_reads_are_unchanged(self):
		# the split's late-bound reads (receipt states, warehouse settings) still refuse when absent: a split cannot
		# be done without them, and it judges nothing else
		for error in (NotThere(pl.WAREHOUSE_SETTINGS), no_attribute("settings")):
			with self.subTest(error=type(error).__name__):
				s = site(apps={})
				s.f.get_attr.side_effect = lambda path, error=error: (_ for _ in ()).throw(error)
				message = refused(self, s, pl._other_app, pl.WAREHOUSE_SETTINGS, "Splitting off")
				self.assertIn("cannot be judged, because the function", message)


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
