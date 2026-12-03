# TASKS-428 item F.7 (decisions 530 and 532 revised), DB-free: "Split off cuñetes".
#
#   * the chosen barrel rows of a Container move to a NEW sibling Container under the same parent, made as the
#     hierarchy button makes one (the parent's fields, the Lot's Work Order) and born by `insert_child` with
#     `split_from`: always Pending, never inheriting (461), with its own history row
#     "split off from {source}: {n} cuñetes ({serials}); reason: ..."
#   * the rows are removed from the source, which gets one history row ("Batch Updated") naming what moved, where,
#     by which Repack, why and who
#   * the new Container's stock Batch, and ONE Repack in Powder Receiving (old Batch out, new Batch in, both rows
#     `use_serial_batch_fields` = 1), inserted with ignore_permissions and submitted through the active Stock Entry
#     workflow's submitting action ("Approve"), else `submit()`
#   * the weight per cuñete: the row's net weight, else the settings' kg per cuñete, else refused
#   * refused, before anything is written: no reason, not a Container, no rows, rows of another record, all the
#     rows, an approved Receipt certificate (OK or Not OK), an unreadable receipt state, Powder Receiving not set,
#     a stock unit that is not kg, no stock Batch, not enough of it in Powder Receiving, no write on the Container;
#     the certificates app or the warehouse app missing (fail closed)
#   * no commit inside: a refusal at any step leaves the rollback to the request
#   * the form: "Split off cuñetes" (group Quality) on a Container with its Batch and more than one row; a dialog
#     with the rows and the reason
#
# Run: python -m unittest amb_w_spc.tests.test_split_off_cunetes_428   (no site needed)

import contextlib
import json
import shutil
import types
import unittest
from unittest import mock

import frappe as real_frappe
from frappe.model import workflow as real_workflow

from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.sfc_manufacturing import powder_lots as pl
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_container_batch_428 import (
	ES_CSV,
	GOLDEN,
	ITEMS,
	LOT_JS,
	POWDER,
	USER,
	NewDoc,
	PowderSite,
	lot,
	run_form,
	shipped,
)
from amb_w_spc.tests.test_lot_quality import site as lot_site
from amb_w_spc.tests.test_lot_quality_hierarchy import Fields

RECEIVING = "Powder Receiving - T"
COMPANY = "Test Company"
CERT = "COA-AMB2-0001"


def barrel(n, weight=25.0):
	return real_frappe._dict(
		name=f"ROW-{n}",
		idx=n,
		parent="CON-2",
		parenttype="Batch AMB",
		parentfield="container_barrels",
		doctype="Container Barrels",
		barrel_serial_number=f"CUN-00{n}",
		packaging_type="PAIL-20",
		gross_weight=weight + 1.5 if weight else 0,
		tara_weight=1.5 if weight else 0,
		net_weight=weight,
	)


class LotDoc(Fields):
	"""A Batch AMB document: fields, tables, and an insert that runs the guard's two lines for real."""

	def __init__(self, site, **fields):
		super().__init__(**fields)
		self.__dict__["_site"] = site

	def append(self, table, row):
		self.__dict__[table] = [*(self.__dict__.get(table) or []), real_frappe._dict(row)]

	def get_doc_before_save(self):
		return None

	def insert(self):
		self.name = "CON-NEW"
		lq.refuse_hand_change(self, "before_validate")
		lq.refuse_hand_change(self, "on_update")
		self._site.events.append(("insert", "Batch AMB", self.name))
		self._site.made.append(self)
		self._site.lots[self.name] = {
			"name": self.name,
			"custom_batch_level": self.custom_batch_level,
			"custom_golden_number": self.custom_golden_number,
		}
		return self

	def save(self):
		self._site.events.append(("save", "Batch AMB", self.name))


class EntryDoc(NewDoc):
	def submit(self):
		self._site.events.append(("submit", self["doctype"], self.get("name")))
		self._site.flags_seen.append(("submit", dict(self["flags"])))
		if self._site.workflow:
			self["workflow_state"] = "Approved"  # Frappe's set_workflow_state_on_action
		self["docstatus"] = 1

	def db_set(self, key, value, update_modified=True):
		self[key] = value

	def add_comment(self, kind, text):
		self.setdefault("comments", []).append((kind, text))


WORKFLOW = real_frappe._dict(
	name="Stock Entry Dual Signature Approval",
	workflow_state_field="workflow_state",
	states=[
		real_frappe._dict(state="Draft", doc_status="0"),
		real_frappe._dict(state="Approved", doc_status="1"),
	],
	transitions=[
		real_frappe._dict(
			state="Draft",
			action="Approve",
			next_state="Approved",
			allowed="All",
			allow_self_approval=1,
			condition=None,
		)
	],
)


def receipt(state="pending", certificate=None):
	return lambda names: {name: {"state": state, "certificate": certificate} for name in names}


def settings(**more):
	return lambda: real_frappe._dict(
		dict(
			{
				"powder_receiving_warehouse": RECEIVING,
				"powder_rejected_warehouse": "Powder Rejected - T",
				"qc_hold_warehouse": "QC-006 - T",
				"sfg_powder_warehouse": "SFG Powder - T",
				"kg_per_cunete": 0,
			},
			**more,
		)
	)


DEFAULT = object()  # a default not given: the pending state, the settings with Powder Receiving


class SplitSite(PowderSite):
	"""PowderSite with the documents the split opens and makes."""

	def __init__(
		self,
		rows=None,
		state=DEFAULT,
		warehouse=DEFAULT,
		held=200.0,
		workflow=WORKFLOW,
		roles=("Quality Inspector", "All", "Guest"),
		parent_certificate=True,
		**kw,
	):
		rows = rows if rows is not None else tuple(barrel(n) for n in (1, 2, 3, 4))
		state = receipt() if state is DEFAULT else state
		warehouse = settings() if warehouse is DEFAULT else warehouse
		lots = [
			lot("LOT-1", "1", work_order_ref="WO-DRY"),
			lot("SUB-1", "2", "LOT-1", work_order_ref="WO-OLD"),
			lot("CON-2", "3", "SUB-1"),
		]
		kw.setdefault("lots", lots)
		kw.setdefault("batches", {"0303-B007": {"item": POWDER, pl.BATCH_LINK: "CON-2"}})
		apps = {pl.RECEIPT_STATES: state, pl.WAREHOUSE_SETTINGS: warehouse}
		kw.setdefault("apps", {k: v for k, v in apps.items() if v is not None})
		super().__init__(**kw)
		self.flags_seen = []  # (step, the Stock Entry's flags at that step)
		self.held = held
		self.workflow = workflow
		certified = (
			{
				"quality_status": "Passed",
				"status_source": "Own certificate",
				"released_by_doctype": "COA AMB2",
				"released_by": CERT,
				"certificate_status": "Passed",
			}
			if parent_certificate
			else {}
		)
		self.docs = {
			"SUB-1": LotDoc(
				self,
				name="SUB-1",
				custom_batch_level="2",
				parent_batch_amb="LOT-1",
				custom_golden_number=GOLDEN,
				item_to_manufacture=POWDER,
				current_item_code=POWDER,
				current_plant2="3 (Dry)",
				expiry_date="2028-12-01",
				work_order_ref="WO-OLD",
				**certified,
			),
			"CON-2": LotDoc(
				self,
				name="CON-2",
				custom_batch_level="3",
				parent_batch_amb="SUB-1",
				custom_golden_number=GOLDEN,
				current_item_code=POWDER,
				item_to_manufacture=POWDER,
				current_plant2="3 (Dry)",
				quality_status="Pending",
				container_barrels=list(rows),
				processing_history=[],
			),
		}
		f = self.f
		f.get_doc.side_effect = self.get_doc
		f.get_roles.side_effect = lambda: list(roles)
		f.parse_json = real_frappe.parse_json
		f.new_doc.side_effect = self.new_doc

	def new_doc(self, doctype):
		if doctype == "Batch AMB":
			return LotDoc(self, doctype="Batch AMB", container_barrels=[], processing_history=[])
		if doctype == "Stock Entry":
			return EntryDoc(self, doctype)
		return NewDoc(self, doctype)

	def get_doc(self, doctype, name):
		if doctype == "Workflow":
			assert name == self.workflow.name
			return self.workflow
		return self.docs[name]

	def other_value(self, doctype, name, fields):
		if doctype == "Warehouse":
			assert fields == "company"
			return COMPANY
		return None

	def inserted(self, doc, ignore_permissions):
		if doc["doctype"] == "Stock Entry":
			assert ignore_permissions, "the Repack is inserted with ignore_permissions"
			self.flags_seen.append(("insert", dict(doc["flags"])))
			doc["name"] = "MAT-STE-R001"
			doc.setdefault("workflow_state", "Draft" if self.workflow else None)
			doc["owner"] = USER
		super().inserted(doc, ignore_permissions)

	@contextlib.contextmanager
	def run(self):
		flow = types.SimpleNamespace(
			get_workflow_name=lambda doctype: self.workflow.name if self.workflow else None,
			is_transition_condition_satisfied=real_workflow.is_transition_condition_satisfied,
			has_approval_access=real_workflow.has_approval_access,
		)
		with (
			super().run() as f,
			lot_site(frappe=f),
			mock.patch.object(bam, "frappe", f),
			mock.patch.object(pl, "frappe_workflow", flow),
			mock.patch.object(pl, "_batch_qty", lambda batch, warehouse: self.asked_qty(batch, warehouse)),
		):
			yield f

	def asked_qty(self, batch, warehouse):
		self.events.append(("qty", batch, warehouse))
		return self.held if warehouse == RECEIVING else 0

	# what a test reads
	def writes(self):
		return [e for e in self.events if e[0] in ("insert", "save", "submit")]

	def made_of(self, doctype):
		return [d for d in self.made if d.get("doctype") == doctype]


def split(site, rows=("ROW-2",), reason="dented cuñete", container="CON-2"):
	with site.run():
		return pl.split_off_cunetes(container, json.dumps(list(rows)), reason)


def refusal(test, site, *args, **kw):
	with site.run() as f, test.assertRaises(Exception) as raised:
		pl.split_off_cunetes(*args, **kw)
	f.db.commit.assert_not_called()
	call = f.throw.call_args
	return call.args[0] if call else str(raised.exception)


# ----------------------------------------------------------------------------------------------------------------
class TestTheSplit(unittest.TestCase):
	def test_the_result_names_what_was_made(self):
		s = SplitSite()
		out = split(s)
		self.assertEqual(
			out,
			{"container": "CON-NEW", "batch": f"{POWDER}-B001", "stock_entry": "MAT-STE-R001", "qty": 25.0},
		)

	def test_the_order_of_work_and_no_commit(self):
		s = SplitSite()
		with s.run() as f:
			pl.split_off_cunetes("CON-2", ["ROW-2"], "dented")
		f.db.commit.assert_not_called()
		self.assertEqual(s.events[0], ("lock", "Batch AMB", "CON-2"))
		self.assertEqual(
			s.writes(),
			[
				("insert", "Batch AMB", "CON-NEW"),
				("insert", "Batch", f"{POWDER}-B001"),
				("insert", "Stock Entry", "MAT-STE-R001"),
				("submit", "Stock Entry", "MAT-STE-R001"),
				("save", "Batch AMB", "CON-2"),
			],
		)
		self.assertIn(("qty", "0303-B007", RECEIVING), s.events)

	def test_the_new_container_is_a_sibling_born_pending_with_its_own_row(self):
		s = SplitSite()
		split(s, rows=("ROW-2", "ROW-4"), reason="dented")
		(new,) = s.made_of("Batch AMB")
		self.assertEqual((new.custom_batch_level, new.parent_batch_amb), ("3", "SUB-1"))
		self.assertEqual(
			(new.custom_golden_number, new.work_order_ref), (GOLDEN, "WO-DRY")
		)  # the Lot's Work Order
		# never inherits, although the Sub-lot is released (461)
		self.assertEqual(
			{f: new.get(f) for f in lq.GUARDED_FIELDS},
			{
				"quality_status": "Pending",
				"status_source": "",
				"released_by_doctype": None,
				"released_by": None,
				"certificate_status": "",
			},
		)
		(row,) = new.processing_history
		self.assertEqual(row["batch_reference"], "CON-NEW")
		self.assertEqual((row["processing_action"], row["changed_by"]), ("Quality Status Changed", USER))
		self.assertIn("split off from CON-2: 2 cuñetes (CUN-002, CUN-004); reason: dented", row["comments"])
		self.assertIn(
			"created under SUB-1, whose status comes from COA AMB2 "
			+ CERT
			+ ": a split-off Container is born "
			"Pending and does not inherit",
			row["comments"],
		)

	def test_the_chosen_rows_move_with_their_data(self):
		s = SplitSite()
		split(s, rows=("ROW-4", "ROW-2"))
		(new,) = s.made_of("Batch AMB")
		self.assertEqual([r.barrel_serial_number for r in new.container_barrels], ["CUN-002", "CUN-004"])
		for r in new.container_barrels:
			self.assertEqual((r.net_weight, r.tara_weight, r.packaging_type), (25.0, 1.5, "PAIL-20"))
			for gone in ("name", "parent", "idx", "parentfield", "doctype"):
				self.assertNotIn(gone, r)
		source = s.docs["CON-2"]
		self.assertEqual([r.barrel_serial_number for r in source.container_barrels], ["CUN-001", "CUN-003"])

	def test_the_source_gets_one_row_naming_what_moved_where_how_why_and_who(self):
		s = SplitSite()
		split(s, reason="dented cuñete")
		(row,) = s.docs["CON-2"].processing_history
		self.assertEqual(
			(
				row["processing_action"],
				row["batch_reference"],
				row["plant"],
				row["item_code"],
				row["changed_by"],
			),
			("Batch Updated", "CON-2", "3 (Dry)", POWDER, USER),
		)
		self.assertTrue(
			row["comments"].startswith(
				"split off 1 cuñetes (CUN-002) into Container CON-NEW, 25.0 kg by Repack MAT-STE-R001; "
				f"reason: dented cuñete | by {USER} at "
			),
			row["comments"],
		)

	def test_the_new_containers_batch(self):
		s = SplitSite()
		split(s)
		(batch,) = s.batches_made()
		self.assertEqual(
			(batch["item"], batch[pl.BATCH_LINK], batch["reference_doctype"], batch["reference_name"]),
			(POWDER, "CON-NEW", "Batch AMB", "CON-NEW"),
		)
		self.assertEqual(batch["custom_golden_number"], GOLDEN)

	def test_one_repack_in_powder_receiving_submitted_through_the_workflow(self):
		s = SplitSite()
		split(s, rows=("ROW-1", "ROW-3"))
		(entry,) = s.made_of("Stock Entry")
		self.assertEqual(
			(entry["stock_entry_type"], entry["purpose"], entry["company"]), ("Repack", "Repack", COMPANY)
		)
		out, into = entry["items"]
		common = {
			"item_code": POWDER,
			"qty": 50.0,
			"stock_uom": "Kg",
			"uom": "Kg",
			"use_serial_batch_fields": 1,
		}
		self.assertEqual({k: out[k] for k in common}, common)
		self.assertEqual({k: into[k] for k in common}, common)
		self.assertEqual((out.s_warehouse, out.t_warehouse, out.batch_no), (RECEIVING, None, "0303-B007"))
		self.assertEqual(
			(into.s_warehouse, into.t_warehouse, into.batch_no, into.is_finished_item),
			(None, RECEIVING, f"{POWDER}-B001", 1),
		)
		self.assertEqual((entry["docstatus"], entry["workflow_state"]), (1, "Approved"))
		self.assertEqual(entry["comments"], [("Workflow", "Approved")])
		self.assertIn("reason: dented cuñete | by " + USER, entry["remarks"])

	def test_with_no_workflow_it_is_submitted(self):
		s = SplitSite(workflow=None)
		split(s)
		(entry,) = s.made_of("Stock Entry")
		self.assertEqual(entry["docstatus"], 1)
		self.assertNotIn("comments", entry)


class TestTheSplitsFlag(unittest.TestCase):
	# TASKS-428 INTERFACES "Added after review": the warehouse app exempts a Repack from its QC hold gate and from
	# G1 only when `flags.powder_split` is set AND both rows (one source, one finished) stay in Powder Receiving
	def test_the_repack_is_flagged_with_the_source_container_before_its_insert_and_submit(self):
		s = SplitSite()
		split(s, rows=("ROW-2", "ROW-4"))
		self.assertEqual(pl.SPLIT_FLAG, "powder_split")
		self.assertEqual(
			[(step, flags.get("powder_split")) for step, flags in s.flags_seen],
			[("insert", "CON-2"), ("submit", "CON-2")],
		)

	def test_exactly_one_source_row_and_one_finished_row_both_in_powder_receiving(self):
		s = SplitSite()
		split(s, rows=("ROW-1", "ROW-2", "ROW-3"))
		(entry,) = s.made_of("Stock Entry")
		self.assertEqual(
			[(r.s_warehouse, r.t_warehouse, r.get("is_finished_item") or 0) for r in entry["items"]],
			[(RECEIVING, None, 0), (None, RECEIVING, 1)],
		)

	def test_nothing_a_client_sends_sets_it(self):
		# every whitelisted path (savedocs, frappe.client.insert / save / submit, run_doc_method) builds the document
		# with `frappe.get_doc(dict)`: Document.__init__ makes fresh flags, then BaseDocument.update / set, which drop
		# the reserved key "flags"; this is Frappe's own code, run for real
		from frappe.model import base_document

		self.assertIn("flags", base_document.RESERVED_KEYWORDS)
		sent = {"doctype": "Stock Entry", "purpose": "Repack", "flags": {"powder_split": "CON-2"}}
		doc = base_document.BaseDocument.__new__(base_document.BaseDocument)
		doc.__dict__.update(flags=real_frappe._dict(), _table_fieldnames={})
		doc.update(sent)
		doc.set("flags", {"powder_split": "CON-2"})
		self.assertEqual((doc.purpose, doc.flags), ("Repack", {}))


class TestTheWeight(unittest.TestCase):
	def test_the_rows_net_weight_else_the_settings_kg_per_cunete(self):
		s = SplitSite(
			rows=(barrel(1), barrel(2, weight=0), barrel(3, weight=30.5)),
			warehouse=settings(kg_per_cunete=20),
		)
		out = split(s, rows=("ROW-2", "ROW-3"))
		self.assertEqual(out["qty"], 50.5)

	def test_no_weight_anywhere_is_refused(self):
		s = SplitSite(rows=(barrel(1), barrel(2, weight=0)))
		message = refusal(self, s, "CON-2", ["ROW-2"], "dented")
		self.assertEqual(
			message,
			"Cuñete CUN-002 has no net weight, and the Warehouse Quality Settings give no kg per cuñete; nothing was "
			"split off.",
		)
		self.assertEqual(s.writes(), [])


class TestRefusedBeforeAnythingIsWritten(unittest.TestCase):
	def check(self, site, expected, rows=("ROW-2",), reason="dented", container="CON-2"):
		message = refusal(self, site, container, list(rows), reason)
		self.assertEqual(message, expected)
		self.assertEqual(site.writes(), [])
		self.assertEqual(site.docs["CON-2"].processing_history, [])

	def test_a_reason_is_mandatory(self):
		for reason in ("", "   ", None):
			with self.subTest(reason=reason):
				self.check(
					SplitSite(),
					"A reason is required to split off cuñetes; nothing was split off.",
					reason=reason,
				)

	def test_the_rows(self):
		self.check(SplitSite(), "Choose at least one cuñete of Container CON-2 to split off.", rows=())
		self.check(
			SplitSite(),
			"ROW-9 are not barrel serial rows of Container CON-2; nothing was split off.",
			rows=("ROW-2", "ROW-9"),
		)
		self.check(
			SplitSite(),
			"All the cuñetes of Container CON-2 were chosen, and at least one must stay on it; nothing was split off.",
			rows=("ROW-1", "ROW-2", "ROW-3", "ROW-4", "ROW-2"),
		)

	def test_not_a_container(self):
		self.check(
			SplitSite(),
			"Lot record SUB-1 is not a Container (level 3): only the cuñetes of a Container are split off.",
			container="SUB-1",
		)

	def test_an_approved_receipt_certificate_ok_or_not_ok(self):
		for state in ("receivable", "rejected"):
			with self.subTest(state=state):
				self.check(
					SplitSite(state=receipt(state, "COA-AMB2-0099")),
					"Container CON-2 already has an approved Receipt certificate (COA-AMB2-0099), so its cuñetes "
					"can no longer be split off.",
				)

	def test_an_unreadable_receipt_state(self):
		for state in (lambda names: {}, receipt("unknown")):
			self.check(
				SplitSite(state=state),
				"The receipt state of Container CON-2 could not be read, so nothing was split off.",
			)

	def test_powder_receiving_not_set(self):
		self.check(
			SplitSite(warehouse=settings(powder_receiving_warehouse=None)),
			"Powder Receiving is not set in the Warehouse Quality Settings, so nothing was split off.",
		)

	def test_the_stock_unit_is_not_kg(self):
		items = dict(ITEMS, **{POWDER: dict(ITEMS["PCS"])})
		self.check(
			SplitSite(items=items),
			f"The stock unit of item {POWDER} is Nos, not kg, so the weight of the cuñetes cannot be moved; nothing "
			"was split off.",
		)

	def test_no_stock_batch(self):
		self.check(
			SplitSite(batches={}),
			"Container CON-2 has no stock Batch, so its cuñetes have no stock to move. Make its stock Batch first; "
			"nothing was split off.",
		)

	def test_the_stock_is_not_in_powder_receiving(self):
		for held in (0, 24.99):
			with self.subTest(held=held):
				self.check(
					SplitSite(held=held),
					f"The stock of Container CON-2 is not in Powder Receiving ({RECEIVING}): its Batch 0303-B007 holds "
					f"{float(held)} kg there, and the cuñetes chosen weigh 25.0 kg. Nothing was split off.",
				)

	def test_no_write_on_the_container(self):
		self.check(SplitSite(allowed=("read",)), "You may not change Container CON-2, so you cannot do this.")

	def test_the_other_apps_missing_fail_closed(self):
		for path, kw in (
			(pl.RECEIPT_STATES, {"state": None}),
			(pl.WAREHOUSE_SETTINGS, {"warehouse": None}),
		):
			with self.subTest(path=path):
				self.check(
					SplitSite(**kw),
					f"Splitting off cuñetes of Container CON-2 cannot be judged, because the function {path} of "
					"another app is missing. Install that app's version of the powder receipt; nothing was changed.",
				)
		s = SplitSite(installed=("frappe", "erpnext", "amb_w_spc", "rnd_warehouse_management"))
		message = refusal(self, s, "CON-2", ["ROW-2"], "dented")
		self.assertIn(f"the function {pl.RECEIPT_STATES} of another app is missing", message)
		self.assertEqual(s.writes(), [])


class TestTheWorkflowsRules(unittest.TestCase):
	def flow(self, **transition):
		return real_frappe._dict(
			WORKFLOW,
			transitions=[real_frappe._dict(WORKFLOW.transitions[0], **transition)],
		)

	def test_an_action_the_user_may_not_take_is_refused_without_a_commit(self):
		s = SplitSite(workflow=self.flow(allowed="Stock Manager"))
		message = refusal(self, s, "CON-2", ["ROW-2"], "dented")
		self.assertEqual(
			message,
			"The Stock Entry workflow Stock Entry Dual Signature Approval gives you no action that submits a Stock "
			"Entry from Draft, so the Repack cannot be submitted; nothing was split off.",
		)
		self.assertNotIn(
			("save", "Batch AMB", "CON-2"), s.events
		)  # the request's rollback takes the rest back

	def test_self_approval_refused_when_the_workflow_says_so(self):
		s = SplitSite(workflow=self.flow(allow_self_approval=0))
		message = refusal(self, s, "CON-2", ["ROW-2"], "dented")
		self.assertIn("does not let you approve a Stock Entry you made", message)
		self.assertNotIn(("submit", "Stock Entry", "MAT-STE-R001"), s.events)

	def test_approve_is_preferred(self):
		other = real_frappe._dict(WORKFLOW.transitions[0], action="Post", next_state="Approved")
		s = SplitSite(workflow=real_frappe._dict(WORKFLOW, transitions=[other, WORKFLOW.transitions[0]]))
		with s.run():
			entry = s.f.new_doc("Stock Entry")
			entry.insert(ignore_permissions=True)
			self.assertEqual(pl._submit(entry), "Approve")


class TestTheBirthOfASplit(unittest.TestCase):
	def test_the_text(self):
		self.assertEqual(
			lq.SplitOff("CON-2", ["CUN-002", "CUN-004"], "dented").text(),
			"split off from CON-2: 2 cuñetes (CUN-002, CUN-004); reason: dented",
		)

	def test_under_a_parent_with_no_certificate_one_row_and_pending(self):
		child = Fields(custom_batch_level="3", current_plant2="3 (Dry)", current_item_code=POWDER)
		child.append = lambda table, row: child.__dict__.setdefault(table, []).append(row)
		with lot_site():
			wrote = lq.born(
				child, {"name": "SUB-9", "custom_batch_level": "2"}, split_from=lq.SplitOff("C", ["S1"], "r")
			)
		self.assertTrue(wrote)
		(row,) = child.processing_history
		self.assertEqual(row["quality_status"], "Pending")
		self.assertEqual(
			row["comments"],
			"Quality status: from Pending to Pending | source: from none to none | certificate: from none to none | "
			f"reason: split off from C: 1 cuñetes (S1); reason: r | by {USER} at 2026-11-26 10:00:00.000000",
		)

	def test_insert_child_passes_it_on(self):
		with mock.patch.object(lq, "born") as born:
			child = mock.Mock()
			lq.insert_child(child, {"name": "P"}, split_from="SPLIT")
		born.assert_called_once_with(child, {"name": "P"}, None, "SPLIT")


class TestWhoMayCall(unittest.TestCase):
	def test_post_only_and_not_for_guests(self):
		allowed = real_frappe.allowed_http_methods_for_whitelisted_func
		self.assertEqual(allowed[pl.split_off_cunetes], ["POST"])
		self.assertNotIn(pl.split_off_cunetes, real_frappe.guest_methods)
		for fn in (pl._sibling, pl._repack, pl._submit):
			self.assertNotIn(fn, real_frappe.whitelisted)


# ----------------------------------------------------------------------------------------------------------------
# the form
# ----------------------------------------------------------------------------------------------------------------
PANEL = "amb_w_spc.sfc_manufacturing.powder_lots.container_panel"
SPLIT = "amb_w_spc.sfc_manufacturing.powder_lots.split_off_cunetes"
FORM_TEXTS = {
	"Split off cuñetes",
	"Cuñetes to split off",
	"Reason",
	"Split off",
	"Splitting off cuñetes...",
	"Cuñetes split off into Container {0} (Repack {1})",
}
ROWS = [
	{"name": "ROW-1", "barrel_serial_number": "CUN-001", "net_weight": 25},
	{"name": "ROW-2", "barrel_serial_number": "CUN-002", "net_weight": 0},
]


def doc(rows=ROWS, level="3"):
	return {"name": "CON-2", "docstatus": 0, "custom_batch_level": level, "container_barrels": rows}


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestTheForm(unittest.TestCase):
	def test_the_button_on_a_container_with_its_batch_and_more_than_one_row(self):
		cases = (
			(doc(), "0303-B007", True),
			(doc(rows=ROWS[:1]), "0303-B007", False),
			(doc(), None, False),
			(doc(level="2"), "0303-B007", False),
		)
		for d, batch, shown in cases:
			with self.subTest(rows=len(d["container_barrels"]), batch=batch, level=d["custom_batch_level"]):
				out = run_form(doc=d, replies={PANEL: {"message": {"batch": batch}}})
				self.assertEqual(["Split off cuñetes", "Quality"] in out["buttons"], shown)

	def test_the_dialog_lists_the_rows_and_asks_the_reason(self):
		out = run_form(doc=doc(), replies={PANEL: {"message": {"batch": "B"}}}, button="Split off cuñetes")
		(dialog,) = out["dialogs"]
		self.assertEqual((dialog["title"], dialog["primary"]), ("Split off cuñetes", "Split off"))
		(cunetes, reason) = dialog["fields"]
		self.assertEqual(cunetes[:3], ["cunetes", "MultiCheck", 1])
		self.assertEqual(
			cunetes[3],
			[
				{"label": "CUN-001 (25 kg)", "value": "ROW-1", "checked": 0},
				{"label": "CUN-002", "value": "ROW-2", "checked": 0},
			],
		)
		self.assertEqual(reason[:3], ["reason", "Small Text", 1])
		self.assertEqual(out["calls"], [])

	def test_the_server_is_asked_once_with_the_rows_and_the_reason(self):
		made = {"message": {"container": "CON-NEW", "stock_entry": "MAT-STE-R001", "batch": "B2", "qty": 25}}
		out = run_form(
			doc=doc(),
			replies={PANEL: {"message": {"batch": "B"}}, SPLIT: made},
			button="Split off cuñetes",
			dialog_values={"cunetes": ["ROW-2"], "reason": "dented"},
		)
		self.assertEqual(
			out["calls"],
			[{"method": SPLIT, "args": {"container": "CON-2", "rows": ["ROW-2"], "reason": "dented"}}],
		)
		self.assertEqual(out["alerts"], ["Cuñetes split off into Container CON-NEW (Repack MAT-STE-R001)"])
		self.assertEqual((out["hidden"], out["reloads"]), (1, 1))

	def test_a_refusal_keeps_the_dialog(self):
		out = run_form(
			doc=doc(),
			replies={PANEL: {"message": {"batch": "B"}}, SPLIT: {"exc": "refused"}},
			button="Split off cuñetes",
			dialog_values={"cunetes": ["ROW-2"], "reason": "dented"},
		)
		self.assertEqual((out.get("hidden"), out["reloads"], out["alerts"]), (None, 0, []))


class TestTheFormsSpanish(unittest.TestCase):
	def test_the_forms_texts_have_spanish_rows(self):
		rows = shipped()
		text = LOT_JS.read_text(encoding="utf-8")
		for english in FORM_TEXTS:
			with self.subTest(english=english):
				self.assertIn(f'__("{english}"', text)
				self.assertTrue(rows.get(english), ES_CSV)


if __name__ == "__main__":
	unittest.main()
