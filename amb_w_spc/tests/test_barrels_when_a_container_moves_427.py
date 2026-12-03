# TASKS-427 item A.5 (decision 462), DB-free: a Container's barrels are required only when it moves, is printed on
# a label or is released by a certificate; not at an ordinary or Draft save.
#
#   * the lot form says nothing about barrels at a save, at any level, saved or unsaved; no server code refuses a
#     Container with no barrel rows at a save
#   * `containers_without_barrels` / `refuse_container(s)_without_barrels`: the one read and the one refusal
#   * moved: the Stock Entry `before_submit` hook, by the lots its rows name (source and target alike)
#   * labelled: the lot app's step of the label print asks first
#   * released: an approval that would write such a Container as Passed is refused before anything is written
#
# The form script runs under node with a stubbed `frappe` (skipped when node is not installed).
#
# Run: python -m unittest amb_w_spc.tests.test_barrels_when_a_container_moves_427   (no site needed)

import csv
import json
import pathlib
import re
import shutil
import subprocess
import unittest
from unittest import mock

from amb_w_spc import hooks
from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.sfc_manufacturing.api import label_cells
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_lot_quality import INTERNAL, Refused, fake_frappe, rec, site
from amb_w_spc.tests.test_lot_quality_hierarchy import Fields, tree

APP = pathlib.Path(lq.__file__).resolve().parents[1]
LOT_JS = APP / "sfc_manufacturing" / "doctype" / "batch_amb" / "batch_amb.js"
ES_CSV = APP / "translations" / "es.csv"
SERVER_SCRIPTS = APP / "fixtures" / "server_script.json"
SENTENCE = "Container barrels are required for Level 3 batches"
REFUSAL = (
	"Container barrels are required for Level 3 batches. No barrel rows: {0}. A Container cannot be {1} without "
	"its barrels: add them on each record named, then repeat the action. Nothing was changed."
)
ACTIONS = {
	lq.BARRELS_MOVED: "moved in stock",
	lq.BARRELS_LABELLED: "printed on a label",
	lq.BARRELS_RELEASED: "released by a certificate",
}
HOOK = "amb_w_spc.sfc_manufacturing.lot_quality.refuse_move_without_barrels"
# Batch -> the lot record it links (`Batch.custom_batch_amb`)
BATCH_LOTS = {"BATCH-A": "CON-1", "BATCH-B": "SUB-1", "BATCH-C": None, "BATCH-D": "CON-2"}

# Frappe runs EVERY handler registered for an event, in the order registered: the form script registers
# `before_save` twice.
RUNNER = r"""
const fs = require("fs"), vm = require("vm");
const cfg = JSON.parse(process.argv[1]);
const out = { msgs: [], thrown: [], returned: [] };
const handlers = {};
const loose = () => new Proxy(function () {}, { get: (t, k) => (k === Symbol.toPrimitive ? () => "" : loose()), apply: () => loose() });
const frappe = new Proxy({
  ui: { form: { on(dt, h) { for (const k in h) { ((handlers[dt] = handlers[dt] || {})[k] = handlers[dt][k] || []).push(h[k]); } } },
        Dialog: function () { return loose(); } },
  call() {},
  msgprint(m) { out.msgs.push(m); },
  throw(m) { out.thrown.push(m); throw new Error("refused: " + m); },
  show_alert() {},
  route_options: null,
}, { get: (t, k) => (k in t ? t[k] : loose()) });
const ctx = { frappe, __: (s) => s, console: { log() {}, warn() {}, error() {} }, $: loose(), cur_frm: null,
              setTimeout() {}, setInterval() {}, window: {}, document: loose(), flt: Number, cint: Number, locals: {} };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), ctx, { filename: "batch_amb.js" });
const frm = new Proxy({ doc: cfg.doc, flags: {}, fields_dict: {}, is_new: () => cfg.is_new === true,
                        set_value(field, value) { frm.doc[field] = value; } },
                      { get: (t, k) => (k in t ? t[k] : loose()) });
for (const handler of handlers["Batch AMB"][cfg.event]) {
  try { out.returned.push(handler(frm)); } catch (e) { out.returned.push("threw"); }
}
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestTheFormSaysNothingAtASave(unittest.TestCase):
	def before_save(self, doc, is_new=False):
		cfg = {"doc": doc, "is_new": is_new, "event": "before_save"}
		p = subprocess.run(
			["node", "-e", RUNNER, json.dumps(cfg), str(LOT_JS)], capture_output=True, text=True, timeout=60
		)
		self.assertEqual(p.returncode, 0, p.stderr)
		return json.loads(p.stdout.strip().splitlines()[-1])

	def container(self, **more):
		return dict(
			{
				"name": "LOTE-00003",
				"custom_batch_level": "3",
				"parent_batch_amb": "LOTE-00002",
				"docstatus": 0,
			},
			**more,
		)

	def test_a_container_with_no_barrel_rows_is_saved_with_no_message(self):
		for barrels in ({}, {"container_barrels": []}):
			for is_new in (False, True):
				with self.subTest(barrels=barrels, is_new=is_new):
					out = self.before_save(self.container(**barrels), is_new=is_new)
					self.assertEqual((out["msgs"], out["thrown"]), ([], []))
					self.assertNotIn("threw", out["returned"])
					self.assertEqual(len(out["returned"]), 2)  # both handlers ran

	def test_no_other_level_gets_a_message_either(self):
		for level, parent in (("1", None), ("2", "LOTE-00001"), ("4", "LOTE-00003")):
			with self.subTest(level=level):
				doc = {"name": "LOTE-00009", "custom_batch_level": level, "parent_batch_amb": parent}
				out = self.before_save(doc)
				self.assertEqual((out["msgs"], out["thrown"]), ([], []))

	def test_the_other_check_of_a_container_at_a_save_stays(self):
		# two barrels with one serial number are still refused in the browser
		rows = [{"barrel_serial_number": "ZT-BARREL-1"}, {"barrel_serial_number": "ZT-BARREL-1"}]
		out = self.before_save(self.container(container_barrels=rows))
		self.assertEqual(out["thrown"], ["Duplicate barrel serial numbers found: ZT-BARREL-1"])
		out = self.before_save(self.container(container_barrels=[rows[0], {"barrel_serial_number": "ZT-2"}]))
		self.assertEqual((out["msgs"], out["thrown"]), ([], []))


class TestNothingRefusesAContainerAtASave(unittest.TestCase):
	def test_the_sentence_is_not_in_the_form_script(self):
		self.assertNotIn(SENTENCE, LOT_JS.read_text(encoding="utf-8"))

	def test_the_sentence_is_the_servers_refusal_only(self):
		holders = sorted(
			str(path.relative_to(APP))
			for path in APP.rglob("*.py")
			if "tests" not in path.parts and SENTENCE in path.read_text(encoding="utf-8")
		)
		self.assertEqual(holders, ["sfc_manufacturing/lot_quality.py"])

	def test_the_controllers_checks_of_a_container_pass_without_barrel_rows(self):
		for barrels in (None, []):
			doc = Fields(name="LOTE-00003", custom_batch_level="3", container_barrels=barrels)
			with mock.patch.object(bam, "frappe", fake_frappe()) as f:
				bam.BatchAMB.validate_containers(doc)
				bam.BatchAMB.validate_barrel_weights(doc)
				f.throw.assert_not_called()

	def test_no_enabled_server_script_of_the_lot_record_asks_for_barrel_rows(self):
		enabled = [
			row
			for row in json.loads(SERVER_SCRIPTS.read_text(encoding="utf-8"))
			if row.get("reference_doctype") == "Batch AMB" and not row.get("disabled")
		]
		self.assertEqual([row["name"] for row in enabled], ["validate_var_code39_ok"])
		script = enabled[0]["script"]
		self.assertNotIn("required for Level 3", script)
		# its barrel checks run over the rows that are there: `... == '3' and rows`
		self.assertIn("if str(doc.custom_batch_level) == '3' and rows:", script)


class TestTheOneRead(unittest.TestCase):
	def test_no_name_no_read(self):
		for names in (None, [], [None, ""], [7]):
			with site() as f:
				self.assertEqual(lq.containers_without_barrels(names), [])
				f.db.sql.assert_not_called()

	def test_it_asks_for_level_3_records_with_no_row_of_the_barrels_table(self):
		with site() as f:
			f.db.sql.return_value = [("CON-2",), ("CON-9",)]
			self.assertEqual(
				lq.containers_without_barrels(["CON-9", "CON-2", "CON-2", None]), ["CON-2", "CON-9"]
			)
			((query, values), _kwargs) = f.db.sql.call_args
		self.assertEqual(
			values,
			{
				"names": ("CON-2", "CON-9"),
				"level": "3",
				"doctype": "Batch AMB",
				"table": "container_barrels",
			},
		)
		flat = " ".join(query.split())
		for part in (
			"FROM `tabBatch AMB` lot",
			"lot.name IN %(names)s",
			"lot.custom_batch_level = %(level)s",
			"NOT EXISTS ( SELECT 1 FROM `tabContainer Barrels` barrel",
			"barrel.parent = lot.name",
			"barrel.parenttype = %(doctype)s",
			"barrel.parentfield = %(table)s",
		):
			self.assertIn(part, flat)
		self.assertNotIn("UPDATE", flat.upper())

	def test_the_table_and_its_child_doctype_are_the_lot_records(self):
		fields = {
			f["fieldname"]: f
			for f in json.loads(
				(APP / "sfc_manufacturing" / "doctype" / "batch_amb" / "batch_amb.json").read_text(
					encoding="utf-8"
				)
			)["fields"]
		}
		self.assertEqual(fields[lq.BARRELS_TABLE]["options"], lq.BARRELS_DOCTYPE)
		self.assertEqual(lq.CONTAINER_LEVEL, "3")


class TestTheOneRefusal(unittest.TestCase):
	def test_it_names_every_container_and_the_action(self):
		for action, words in ACTIONS.items():
			with self.subTest(action=action), site() as f:
				with mock.patch.object(lq, "containers_without_barrels", return_value=["CON-1", "CON-2"]):
					with self.assertRaises(Refused):
						lq.refuse_containers_without_barrels(["CON-1", "CON-2", "SUB-1"], action)
				((message, error), kwargs) = f.throw.call_args
				self.assertEqual(message, REFUSAL.format("CON-1, CON-2", words))
				self.assertTrue(message.startswith(SENTENCE))
				self.assertIs(error, f.ValidationError)
				self.assertEqual(kwargs, {"title": "Container barrels"})

	def test_nothing_is_refused_when_every_container_has_barrels(self):
		with site() as f, mock.patch.object(lq, "containers_without_barrels", return_value=[]) as read:
			self.assertIsNone(lq.refuse_containers_without_barrels(["CON-1"], lq.BARRELS_MOVED))
			read.assert_called_once_with(["CON-1"])
			f.throw.assert_not_called()

	def test_an_action_that_is_not_one_of_the_three_is_a_defect_of_the_caller(self):
		with site() as f:
			with self.assertRaises(KeyError):
				lq.refuse_containers_without_barrels(["CON-1"], "saved")
			f.db.sql.assert_not_called()

	def test_the_call_for_one_record(self):
		with site(), mock.patch.object(lq, "refuse_containers_without_barrels") as many:
			lq.refuse_container_without_barrels("CON-1", lq.BARRELS_LABELLED)
			many.assert_called_once_with(["CON-1"], lq.BARRELS_LABELLED)

	def test_the_texts_have_spanish_rows_with_the_same_placeholders(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		for text in (REFUSAL, *ACTIONS.values(), "Container barrels"):
			with self.subTest(text=text):
				self.assertTrue(shipped.get(text))
				self.assertEqual(
					sorted(re.findall(r"\{\d+\}", text)), sorted(re.findall(r"\{\d+\}", shipped[text]))
				)


class TestMoved(unittest.TestCase):
	"""A Stock Entry's submit: the lots its rows name."""

	def entry(self, *rows):
		return Fields(doctype="Stock Entry", name="STE-TEST-1", items=[dict(row) for row in rows])

	def site(self, bundles=None, has_field=True):
		f = fake_frappe()
		f.get_meta.return_value.has_field.side_effect = lambda name: has_field and name == "custom_batch_amb"

		def get_all(doctype, filters=None, pluck=None, **kwargs):
			if doctype == "Serial and Batch Entry":
				self.assertEqual(filters["parenttype"], "Serial and Batch Bundle")
				return list((bundles or {}).get(filters["parent"], []))
			self.assertEqual((doctype, pluck), ("Batch", "custom_batch_amb"))
			return [BATCH_LOTS[name] for name in filters["name"][1]]

		f.get_all.side_effect = get_all
		return site(frappe=f)

	def test_it_is_hooked_on_the_submit_of_a_stock_entry_and_not_on_its_save(self):
		events = hooks.doc_events["Stock Entry"]
		# TASKS-428 item F.5 added the laboratory Batch's hooks beside it (test_laboratory_batch_428): the barrels
		# check is still the first at the submit, and nothing of this app runs at a save
		self.assertEqual(events["before_submit"][0], HOOK)
		self.assertEqual(sorted(events), ["before_submit", "on_submit"])
		self.assertNotIn(HOOK, events["on_submit"])
		self.assertIs(lq.refuse_move_without_barrels, getattr(lq, HOOK.rsplit(".", 1)[1]))

	def test_the_lots_of_the_rows_source_and_target_alike(self):
		rows = (
			{"batch_no": "BATCH-A", "s_warehouse": "ZT Source"},
			{"batch_no": "BATCH-B", "t_warehouse": "ZT Target"},
			{"batch_no": "BATCH-C", "s_warehouse": "ZT Source", "t_warehouse": "ZT Target"},
			{"item_code": "9907"},
		)
		with self.site():
			self.assertEqual(lq._lots_on_stock_rows(self.entry(*rows)), ["CON-1", "SUB-1"])

	def test_the_batches_of_a_rows_bundle_count_too(self):
		rows = ({"serial_and_batch_bundle": "SBB-1", "batch_no": "BATCH-B"},)
		with self.site(bundles={"SBB-1": ["BATCH-D", "BATCH-B", None]}):
			self.assertEqual(lq._lots_on_stock_rows(self.entry(*rows)), ["CON-2", "SUB-1"])

	def test_rows_that_name_no_lot_read_nothing(self):
		with self.site() as f:
			self.assertEqual(lq._lots_on_stock_rows(self.entry({"item_code": "9907"})), [])
			self.assertEqual(lq._lots_on_stock_rows(self.entry()), [])
			f.get_all.assert_not_called()
			lq.refuse_move_without_barrels(self.entry({"item_code": "9907"}), "before_submit")
			f.db.sql.assert_not_called()

	def test_a_site_whose_batch_has_no_link_to_a_lot_record_judges_nothing(self):
		with self.site(has_field=False) as f:
			self.assertEqual(lq._lots_on_stock_rows(self.entry({"batch_no": "BATCH-A"})), [])
			lq.refuse_move_without_barrels(self.entry({"batch_no": "BATCH-A"}), "before_submit")
			f.db.sql.assert_not_called()

	def test_a_container_with_no_barrel_rows_on_a_row_stops_the_submit(self):
		for row in (
			{"batch_no": "BATCH-A", "s_warehouse": "ZT Source"},
			{"batch_no": "BATCH-A", "t_warehouse": "ZT"},
		):
			with self.subTest(row=row), self.site() as f:
				f.db.sql.return_value = [("CON-1",)]
				with self.assertRaises(Refused):
					lq.refuse_move_without_barrels(self.entry(row, {"batch_no": "BATCH-B"}), "before_submit")
				self.assertEqual(f.db.sql.call_args.args[1]["names"], ("CON-1", "SUB-1"))
				self.assertEqual(f.throw.call_args.args[0], REFUSAL.format("CON-1", "moved in stock"))

	def test_with_barrels_or_with_no_container_the_submit_goes_on(self):
		with self.site() as f:
			f.db.sql.return_value = []
			self.assertIsNone(
				lq.refuse_move_without_barrels(self.entry({"batch_no": "BATCH-A"}), "before_submit")
			)
			f.throw.assert_not_called()


class TestLabelled(unittest.TestCase):
	def run_it(self, missing):
		f = fake_frappe()
		f.db.sql.return_value = [{"barrel_serial_number": "BRL-ZT-1"}]
		order = []
		f.db.sql.side_effect = lambda *a, **k: order.append("serials") or [
			{"barrel_serial_number": "BRL-ZT-1"}
		]

		def refuse(lot, action):
			order.append(("asked", lot, action))
			if missing:
				raise Refused(lot)

		with (
			mock.patch.object(label_cells, "frappe", f),
			mock.patch.object(label_cells, "_", lambda s: s),
			mock.patch.object(label_cells.lot_quality, "refuse_container_without_barrels", refuse),
		):
			try:
				return label_cells.get_print_format_for_batch("CON-1"), order
			except Refused:
				return None, order

	def test_the_print_step_asks_for_the_barrels_before_anything_else(self):
		answer, order = self.run_it(missing=False)
		self.assertEqual(order, [("asked", "CON-1", "labelled"), "serials"])
		self.assertEqual(answer["format_name"], "Label 4 (Container)")

	def test_a_container_with_no_barrel_rows_gets_the_refusal_and_no_format(self):
		answer, order = self.run_it(missing=True)
		self.assertIsNone(answer)
		self.assertEqual(order, [("asked", "CON-1", "labelled")])

	def test_the_real_refusal_through_the_print_step(self):
		with site() as f:
			f.db.sql.return_value = [("CON-1",)]
			with (
				mock.patch.object(label_cells, "frappe", f),
				mock.patch.object(label_cells, "_", lambda s: s),
			):
				with self.assertRaises(Refused):
					label_cells.get_print_format_for_batch("CON-1")
			self.assertEqual(f.throw.call_args.args[0], REFUSAL.format("CON-1", "printed on a label"))
			self.assertEqual(f.db.sql.call_count, 1)  # the serials were not read


class TestReleased(unittest.TestCase):
	"""An approval: L > S1..S3 > Cij, `tree()`; "CERT-1" approved for the Lot."""

	def approve(self, table, result="Pass", lot="L", without=("C11",)):
		asked = []

		def read(names):
			asked.append(sorted(names))
			return sorted(set(names) & set(without))

		with site(table) as f, mock.patch.object(lq, "containers_without_barrels", read):
			try:
				written = lq.certificate_approved(INTERNAL, "CERT-1", lot, result)
			except Refused:
				written = None
			return written, asked, f

	def test_a_pass_that_would_release_a_container_with_no_barrels_is_refused_with_nothing_written(self):
		table = tree()
		before = {name: dict(row) for name, row in table.rows.items()}
		written, asked, f = self.approve(table)
		self.assertIsNone(written)
		self.assertEqual(asked, [["C11", "C12", "C21", "C22", "C31", "C32"]])
		self.assertEqual(f.throw.call_args.args[0], REFUSAL.format("C11", "released by a certificate"))
		self.assertEqual(table.rows, before)
		self.assertEqual((table.history, table.column_writes), ([], []))
		f.sendmail.assert_not_called()

	def test_with_barrels_on_every_container_the_approval_writes_as_before(self):
		table = tree()
		written, asked, _f = self.approve(table, without=())
		self.assertEqual(written, 10)
		self.assertEqual(len(asked), 1)
		self.assertEqual(table.state("C11")[0], "Passed")

	def test_a_sub_lots_approval_asks_only_for_its_own_containers(self):
		table = tree()
		written, asked, _f = self.approve(table, lot="S2", without=("C11",))
		self.assertEqual(written, 3)
		self.assertEqual(asked, [["C21", "C22"]])

	def test_an_approval_that_fails_or_holds_releases_nothing_and_asks_nothing(self):
		for result, status in (("Fail", "Failed"), ("Partial", "Hold")):
			with self.subTest(result=result):
				table = tree()
				written, asked, _f = self.approve(table, result=result)
				self.assertEqual((written, asked), (10, []))
				self.assertEqual(table.state("C11")[0], status)

	def test_a_container_this_certificate_already_released_is_not_asked_again(self):
		passed = rec("C11", "3", "S1", "Passed", "Inherited", cert="CERT-1")
		table = tree(passed)
		_written, asked, _f = self.approve(table, without=())
		self.assertEqual(asked, [["C12", "C21", "C22", "C31", "C32"]])

	def test_a_container_on_a_hand_hold_stays_hold_and_is_not_asked(self):
		held = rec("C11", "3", "S1", "Hold", "Hold action")
		table = tree(held)
		written, asked, _f = self.approve(table, without=("C11",))
		self.assertEqual(asked, [["C12", "C21", "C22", "C31", "C32"]])
		self.assertEqual(written, 10)
		self.assertEqual(table.state("C11")[:2], ("Hold", "Hold action"))

	def test_a_lot_with_no_container_asks_nothing(self):
		table = tree(containers=0)
		written, asked, _f = self.approve(table)
		self.assertEqual((written, asked), (4, []))

	def test_a_withdrawal_asks_nothing(self):
		table = tree()
		self.approve(table, without=())
		with site(table), mock.patch.object(lq, "containers_without_barrels") as read:
			self.assertEqual(lq.certificate_withdrawn(INTERNAL, "CERT-1", "L", reason="ZT reason"), 10)
			read.assert_not_called()

	def test_not_ruled_a_withdrawal_that_leaves_a_passing_certificate_standing_asks_nothing_either(self):
		"""NOT RULED, pinned as it is: a failing certificate is withdrawn while a passing one still stands, so
		the Containers go from Failed to Passed by a WITHDRAWAL. The letter names the approval only."""
		table = tree()
		self.approve(table, result="Fail", without=())
		standing = [{"doctype": INTERNAL, "name": "CERT-2", "result": "Pass"}]
		with site(table), mock.patch.object(lq, "containers_without_barrels") as read:
			lq.certificate_withdrawn(INTERNAL, "CERT-1", "L", standing=standing, reason="ZT reason")
			read.assert_not_called()
		self.assertEqual(table.state("C11")[0], "Passed")

	def test_the_preview_of_the_approval_is_refused_the_same_way(self):
		table = tree()
		with site(table) as f, mock.patch.object(lq, "containers_without_barrels", return_value=["C11"]):
			with self.assertRaises(Refused):
				lq.preview_approval(INTERNAL, "CERT-1", "L", "Pass")
			self.assertEqual(f.throw.call_args.args[0], REFUSAL.format("C11", "released by a certificate"))
		self.assertEqual(table.history, [])

	def test_a_new_container_under_a_certified_sub_lot_still_inherits_at_its_birth(self):
		# a birth is not a release by an approval: the barrels are added after the record exists
		child = Fields(custom_batch_level="3", current_plant2="1 (Mix)", current_item_code="9907")
		child.append = lambda table, row: child.set(table, [*(child.get(table) or []), row])
		parent = rec("S1", "2", "L", "Passed", "Own certificate", cert="CERT-1")
		with site() as f:
			self.assertTrue(lq.born(child, parent))
			f.db.sql.assert_not_called()
		self.assertEqual(child.quality_status, "Passed")


if __name__ == "__main__":
	unittest.main()
