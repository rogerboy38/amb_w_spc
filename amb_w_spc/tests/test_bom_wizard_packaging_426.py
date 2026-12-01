# TASKS-426 item G.4 (decision 456), DB-free: the lot form's own BOM wizard sends the two packaging options that
# only the Client Script "Batch L2" sent (`include_packaging`, `packages_count`).
#
#   * the wizard offers "Include Packaging Materials" (on) and "Number of Packages", proposed from the sales order
#     (the server call `get_packaging_from_sales_order`), 1 when that gives none
#   * what it sends is what the server reads (`create_bom_with_wizard`): the tick as 1 or 0, the number as a whole
#     number of 1 or more
#   * what changes in a new BOM against the wizard as it was (which sent neither, so the server took: packaging
#     on, 1 package): the quantity of the packaging row is the number of packages, and there is no packaging row
#     when the tick is off. Nothing else of the BOM changes
#
# The form script runs under node with a stubbed `frappe` (skipped when node is not installed); the server
# function runs for real with a fake frappe and a BOM document that records its rows.
#
# Run: python -m unittest amb_w_spc.tests.test_bom_wizard_packaging_426   (no site needed)

import csv
import json
import pathlib
import shutil
import subprocess
import unittest
from unittest import mock

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_lot_quality import fake_frappe
from amb_w_spc.tests.test_lot_quality_hierarchy import Fields

APP = pathlib.Path(__file__).resolve().parents[1]
LOT_JS = APP / "sfc_manufacturing" / "doctype" / "batch_amb" / "batch_amb.js"
ES_CSV = APP / "translations" / "es.csv"
PACKAGING = "amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb.get_packaging_from_sales_order"
CREATE = "amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb.create_bom_with_wizard"

RUNNER = r"""
const fs = require("fs"), vm = require("vm");
const cfg = JSON.parse(process.argv[1]);
const out = { calls: [], msgs: [], dialog: null, hidden: false };
const loose = () => new Proxy(function () {}, { get: (t, k) => (k === Symbol.toPrimitive ? () => "" : loose()), apply: () => loose() });
let dialog = null;
function Dialog(opts) { dialog = this; this.opts = opts; this.show = () => {}; this.hide = () => { out.hidden = true; }; }
const frappe = new Proxy({
  ui: { form: { on() {} }, Dialog },
  call(opts) {
    out.calls.push({ method: opts.method, args: opts.args || null });
    const reply = (cfg.replies || {})[opts.method];
    if (reply !== undefined && opts.callback) opts.callback(reply);
  },
  msgprint(m) { out.msgs.push(typeof m === "string" ? m : m.title); },
  show_alert() {},
}, { get: (t, k) => (k in t ? t[k] : loose()) });
const cint = (v) => { const n = parseInt(v, 10); return isNaN(n) ? 0 : n; };
const ctx = { frappe, __: (s) => s, console: { log() {}, warn() {}, error() {} }, $: loose(), cur_frm: null,
              setTimeout() {}, setInterval() {}, window: {}, document: loose(), flt: Number, cint, locals: {} };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), ctx, { filename: "batch_amb.js" });
const frm = new Proxy({ doc: cfg.doc, reload_doc() {} }, { get: (t, k) => (k in t ? t[k] : loose()) });
ctx.open_bom_creation_wizard(frm);
const fields = dialog.opts.fields.filter((df) => df.fieldname && df.fieldtype !== "HTML");
out.dialog = { title: dialog.opts.title, fields: fields.map((df) => ({
  fieldname: df.fieldname, fieldtype: df.fieldtype, label: df.label, default: df.default, depends_on: df.depends_on || null })) };
if (cfg.create) {
  // what Frappe's dialog hands to the primary action: every field's value, a Check as 1 or 0
  const values = {};
  for (const df of fields) values[df.fieldname] = df.default;
  Object.assign(values, cfg.values || {});
  dialog.opts.primary_action(values);
}
console.log(JSON.stringify(out));
"""

LOT = {"name": "LOTE-00001", "docstatus": 0, "custom_batch_level": "1", "item_to_manufacture": "9907"}
# what the server works out from a sales order: invented numbers (1000 kg in packages of 200 kg)
FROM_SALES_ORDER = {
	"message": {
		"success": True,
		"primary": "ZPK-1",
		"net_weight": 200,
		"packages_count": 5,
		"sales_order": "SO-T",
	}
}
NO_SALES_ORDER = {"message": {"success": False, "primary": None, "net_weight": 0, "packages_count": 1}}
FAILED = {"message": {"success": False, "error": "x", "message": "Failed to fetch packaging: x"}}


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestTheWizard(unittest.TestCase):
	def wizard(self, packaging=FROM_SALES_ORDER, create=False, **values):
		cfg = {
			"doc": dict(LOT),
			"replies": {PACKAGING: packaging, CREATE: {"message": {"bom_name": "BOM-T"}}},
			"create": create,
			"values": values,
		}
		p = subprocess.run(
			["node", "-e", RUNNER, json.dumps(cfg), str(LOT_JS)], capture_output=True, text=True, timeout=60
		)
		self.assertEqual(p.returncode, 0, p.stderr)
		return json.loads(p.stdout.strip().splitlines()[-1])

	def sent(self, **kw):
		out = self.wizard(create=True, **kw)
		created = [c for c in out["calls"] if c["method"] == CREATE]
		return (created[0]["args"]["options"] if created else None), out

	def test_it_offers_the_two_options_beside_what_it_had(self):
		out = self.wizard()
		self.assertEqual(out["calls"], [{"method": PACKAGING, "args": {"batch_name": "LOTE-00001"}}])
		self.assertEqual(
			[(f["fieldname"], f["fieldtype"], f["label"]) for f in out["dialog"]["fields"]],
			[
				("include_packaging", "Check", "Include Packaging Materials"),
				("primary_packaging", "Link", "Primary Packaging"),
				("net_weight", "Float", "Net Weight per Package (Kg)"),
				("packages_count", "Int", "Number of Packages"),
			],
		)
		by_name = {f["fieldname"]: f for f in out["dialog"]["fields"]}
		self.assertEqual(by_name["include_packaging"]["default"], 1)
		self.assertEqual(by_name["packages_count"]["depends_on"], "eval:doc.include_packaging")

	def test_the_number_proposed_is_the_sales_orders_and_1_without_one(self):
		cases = (
			(FROM_SALES_ORDER, 5),
			(NO_SALES_ORDER, 1),
			(FAILED, 1),  # the server call reported an error: no number in its answer
			({"message": {"success": True, "packages_count": 0}}, 1),  # less than one package of weight
			({"message": {"success": True, "packages_count": -3}}, 1),
			({"message": None}, 1),
		)
		for packaging, expected in cases:
			with self.subTest(packaging=packaging):
				by_name = {f["fieldname"]: f for f in self.wizard(packaging)["dialog"]["fields"]}
				self.assertEqual(by_name["packages_count"]["default"], expected)

	def test_accepted_as_proposed_it_sends_both_options(self):
		options, out = self.sent()
		self.assertEqual(
			options,
			{"include_packaging": 1, "primary_packaging": "ZPK-1", "net_weight": 200, "packages_count": 5},
		)
		self.assertEqual(out["calls"][-1]["args"]["batch_name"], "LOTE-00001")
		self.assertTrue(out["hidden"])

	def test_without_a_sales_order_it_sends_one_package_as_the_server_took_before(self):
		options, _out = self.sent(packaging=NO_SALES_ORDER)
		self.assertEqual(
			options,
			{"include_packaging": 1, "primary_packaging": "E001", "net_weight": 220, "packages_count": 1},
		)

	def test_the_number_typed_is_the_number_sent(self):
		for typed, expected in ((12, 12), ("7", 7), (3.0, 3)):
			with self.subTest(typed=typed):
				options, _out = self.sent(packages_count=typed)
				self.assertEqual(options["packages_count"], expected)

	def test_the_tick_off_sends_0_and_no_number(self):
		for off in (0, "0", None, False):
			with self.subTest(off=off):
				options, _out = self.sent(include_packaging=off)
				self.assertEqual(options["include_packaging"], 0)
				self.assertNotIn("packages_count", options)

	def test_packaging_with_no_package_is_not_sent(self):
		for typed in (0, None, "", -2, "x"):
			with self.subTest(typed=typed):
				options, out = self.sent(packages_count=typed)
				self.assertIsNone(options)
				self.assertEqual(out["msgs"], ["The number of packages must be 1 or more."])
				self.assertFalse(out["hidden"])


# what the wizard sent until now
BEFORE = {"primary_packaging": "ZPK-1", "net_weight": 200}


def other_rows(bom):
	return [row for row in bom.items if row["item_code"] != "ZPK-1"]


class BomDocument:
	def __init__(self):
		self.name, self.items, self.header = "BOM-T", [], {}

	def update(self, values):
		self.header.update(values)

	def append(self, table, row):
		assert table == "items"
		self.items.append(row)

	def insert(self):
		self.inserted = True


class TestWhatTheServerMakesOfIt(unittest.TestCase):
	"""`create_bom_with_wizard`, unchanged by this task, with the options the wizard sends and with those it sent
	before. Invented numbers: a lot of 1000 kg planned, an invented packaging item."""

	def bom(self, options):
		f = fake_frappe()
		bom = BomDocument()
		lot = Fields(name="LOTE-00001", item_to_manufacture="9907", planned_qty=1000.0)
		f.get_doc.side_effect = (
			lambda doctype, name: lot if doctype == "Batch AMB" else Fields(stock_uom="Kg")
		)
		f.db.get_value.return_value = None  # the item has no active BOM
		f.db.exists.return_value = True
		f.new_doc.return_value = bom
		with mock.patch.object(bam, "frappe", f), mock.patch("builtins.print"):
			out = bam.create_bom_with_wizard("LOTE-00001", json.dumps(options))
		self.assertTrue(out["success"], out)
		return bom

	def packaging_rows(self, options):
		return [
			(row["item_code"], row["qty"], row["uom"])
			for row in self.bom(options).items
			if row["item_code"] == "ZPK-1"
		]

	def test_before_this_task_one_package_whatever_the_weight(self):
		self.assertEqual(self.packaging_rows(BEFORE), [("ZPK-1", 1, "Nos")])

	def test_now_the_number_of_packages_is_the_quantity_of_the_packaging_row(self):
		options = dict(BEFORE, include_packaging=1, packages_count=5)
		self.assertEqual(self.packaging_rows(options), [("ZPK-1", 5, "Nos")])

	def test_now_the_tick_off_gives_no_packaging_row(self):
		self.assertEqual(self.packaging_rows(dict(BEFORE, include_packaging=0)), [])

	def test_one_package_sent_is_the_bom_of_before(self):
		before, now = (
			self.bom(BEFORE),
			self.bom(dict(BEFORE, include_packaging=1, packages_count=1)),
		)
		self.assertEqual((now.header, now.items), (before.header, before.items))

	def test_nothing_else_of_the_bom_changes(self):
		before = self.bom(BEFORE)
		now = self.bom(dict(BEFORE, include_packaging=1, packages_count=5))
		self.assertEqual(now.header, before.header)
		self.assertEqual(now.header["quantity"], 1000.0)
		self.assertEqual(other_rows(now), other_rows(before))
		self.assertEqual(len(other_rows(now)), 1)  # the one raw material row, 5 % of the BOM quantity
		self.assertEqual(other_rows(now)[0]["qty"], 50.0)


class TestTheSpanishTexts(unittest.TestCase):
	def test_every_new_text_of_the_wizard_has_its_translation(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		script = LOT_JS.read_text(encoding="utf-8")
		for text in (
			"Include Packaging Materials",
			"Off: the BOM is created without a packaging row.",
			"Number of Packages",
			"The quantity of the packaging row of the BOM. Proposed from the sales order where it gives one; 1 otherwise.",
			"The number of packages must be 1 or more.",
		):
			with self.subTest(text=text):
				self.assertIn(f"__('{text}')", script)
				self.assertTrue(shipped.get(text))
				self.assertNotEqual(shipped[text], text)


if __name__ == "__main__":
	unittest.main()
