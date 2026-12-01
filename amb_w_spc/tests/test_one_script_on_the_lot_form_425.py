# TASKS-425 item B (decision 445), DB-free: one script on the lot form.
#
#   * the Client Script "Batch L2" ships DISABLED in the fixture record itself (a migrate re-imports every fixture
#     record, so a switch made on the site does not last); the record stays, its script text untouched
#   * with it disabled, the form's own script alone offers every action of "Batch L2" that is still needed
#     (the inventory is in the reply): by level, on a saved and on an unsaved record
#   * the form's own script makes no server call that names an unsaved record (the "... not found" of the form's
#     Duplicate came from "Batch L2" asking for the BOM of a record that does not exist yet)
#   * the primary action "Save" the form's script sets on a draft is the last thing done to the page's actions
#   * B.4: level 1 and the group flag are set on a BLANK new form only; an unsaved record that already carries a
#     level, a parent or a golden number keeps what it carries
#
# The form script runs under node with a stubbed `frappe` (skipped when node is not installed).
#
# Run: python -m unittest amb_w_spc.tests.test_one_script_on_the_lot_form_425   (no site needed)

import hashlib
import json
import pathlib
import shutil
import subprocess
import unittest

APP = pathlib.Path(__file__).resolve().parents[1]
LOT_JS = APP / "sfc_manufacturing" / "doctype" / "batch_amb" / "batch_amb.js"
CLIENT_SCRIPTS = APP / "fixtures" / "client_script.json"
SCRIPT_SHA256 = "c335fb3af7ced15e95f24b4d9e69c59e4c01739f4b93bad0f4b972e47d612fcc"
BOM_CHECK = "amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb.check_bom_exists"

# What "Batch L2" offered that is still needed, by level -> (label, group) in the form's own script.
STILL_NEEDED = {
	"1": [("View Batch Tree", None)],
	"2": [("View Batch Tree", None)],
	"3": [
		("Scan Multiple Barcodes", "Actions"),
		("Generate Barrel Serials", "Actions"),
		("Validate All Weights", "Actions"),
		("View Batch Tree", None),
	],
	"4": [("Scan Multiple Barcodes", "Actions")],
}


def rows():
	with open(CLIENT_SCRIPTS, encoding="utf-8") as f:
		return json.load(f)


class TestTheFixtureRecord(unittest.TestCase):
	def setUp(self):
		(self.row,) = [r for r in rows() if r["name"] == "Batch L2"]

	def test_it_is_the_form_script_of_the_lot_record(self):
		self.assertEqual(
			(self.row["doctype"], self.row["dt"], self.row["view"]), ("Client Script", "Batch AMB", "Form")
		)

	def test_it_ships_disabled(self):
		self.assertEqual(self.row["enabled"], 0)

	def test_its_script_text_is_unchanged(self):
		self.assertEqual(hashlib.sha256(self.row["script"].encode("utf-8")).hexdigest(), SCRIPT_SHA256)

	def test_no_client_script_of_the_lot_record_ships_enabled(self):
		self.assertEqual([r["name"] for r in rows() if r["dt"] == "Batch AMB" and r["enabled"]], [])


class TestBatchL1(unittest.TestCase):
	"""TASKS-426 item G.2 (decision 456): the Client Script "Batch L1" ships disabled, as "Batch L2" does: the
	record is kept and nothing else of it changes. It is attached to the standard Batch form but registers its
	handlers for the lot record, so they reached a lot form only after a Batch form had been opened in the same
	page (TASKS-425 report B.6)."""

	SHA256 = "b814491b06e253bf840c6de94267b9bb032d257cf3ecb5b8ef6bc1c79ce70e87"

	def setUp(self):
		(self.row,) = [r for r in rows() if r["name"] == "Batch L1"]

	def test_it_is_the_form_script_on_the_standard_batch(self):
		self.assertEqual(
			(self.row["doctype"], self.row["dt"], self.row["view"]), ("Client Script", "Batch", "Form")
		)

	def test_it_ships_disabled(self):
		self.assertEqual(self.row["enabled"], 0)

	def test_its_script_text_and_its_other_values_are_unchanged(self):
		self.assertEqual(hashlib.sha256(self.row["script"].encode("utf-8")).hexdigest(), self.SHA256)
		self.assertEqual(self.row["modified"], "2025-08-24 21:20:20.894218")  # not bumped, as for "Batch L2"
		self.assertEqual(self.row["docstatus"], 0)

	def test_no_enabled_client_script_registers_handlers_for_the_lot_record(self):
		for row in rows():
			if row["enabled"]:
				with self.subTest(script=row["name"]):
					self.assertNotIn("Batch AMB", row["script"])

	def test_the_client_scripts_that_ship_enabled(self):
		self.assertEqual(
			sorted((r["name"], r["dt"]) for r in rows() if r["enabled"]),
			[("Stock Entry Validation", "Stock Entry"), ("Work Order List - Show Drafts", "Work Order")],
		)


RUNNER = r"""
const fs = require("fs"), vm = require("vm");
const cfg = JSON.parse(process.argv[1]);
const out = { buttons: [], calls: [], page: [], set: [], msgs: [], routes: [], new_docs: [] };
const forms = {};
const loose = () => new Proxy(function () {}, { get: (t, k) => (k === Symbol.toPrimitive ? () => "" : loose()), apply: () => loose() });
const frappe = new Proxy({
  ui: { form: { on(dt, h) { forms[dt] = Object.assign(forms[dt] || {}, h); } }, Dialog: function () { return loose(); } },
  call(opts) {
    out.calls.push({ method: opts.method, args: opts.args || null });
    const reply = (cfg.replies || {})[opts.method];
    if (reply !== undefined && opts.callback) opts.callback(reply);
  },
  set_route(...a) { out.routes.push(a); },
  new_doc(dt, values) { out.new_docs.push([dt, values]); },
  msgprint(m) { out.msgs.push(m); },
  show_alert() {},
  route_options: null,
}, { get: (t, k) => (k in t ? t[k] : loose()) });
const ctx = { frappe, __: (s, a) => (a ? s.replace(/\{(\d)\}/g, (m, i) => a[i]) : s), console: { log() {}, warn() {}, error() {} },
              $: loose(), cur_frm: null, setTimeout() {}, setInterval() {}, window: {}, document: loose(), flt: Number, cint: Number,
              locals: {} };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), ctx, { filename: "batch_amb.js" });
const frm = new Proxy({
  doc: cfg.doc,
  flags: {},
  fields_dict: {},
  is_new: () => cfg.is_new === true,
  is_dirty: () => false,
  set_value(field, value) { out.set.push([field, value]); frm.doc[field] = value; },
  add_custom_button(label, fn, group) {
    out.buttons.push([label, group || null]);
    if (cfg.click === label) fn();
    return loose();
  },
  page: {
    clear_actions() { out.page.push("clear_actions"); },
    set_primary_action(label) { out.page.push("primary:" + label); },
  },
}, { get: (t, k) => (k in t ? t[k] : loose()) });
if (cfg.doc.__islocal === undefined && cfg.is_new === true) cfg.doc.__islocal = 1;
for (const event of cfg.run) forms["Batch AMB"][event](frm);
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class FormCase(unittest.TestCase):
	def run_js(self, **cfg):
		p = subprocess.run(
			["node", "-e", RUNNER, json.dumps(cfg), str(LOT_JS)], capture_output=True, text=True, timeout=60
		)
		self.assertEqual(p.returncode, 0, p.stderr)
		return json.loads(p.stdout.strip().splitlines()[-1])

	def refresh(self, level, is_new=False, **cfg):
		doc = {
			"name": "new-batch-amb-xyz" if is_new else "LOTE-00001",
			"docstatus": 0,
			"custom_batch_level": level,
			"item_to_manufacture": "0227",
		}
		cfg.setdefault("replies", {BOM_CHECK: {"message": {"exists": False}}})
		return self.run_js(run=["refresh"], doc=doc, is_new=is_new, **cfg)


class TestTheFormsScriptAlone(FormCase):
	def test_every_action_still_needed_is_offered_by_level_saved_and_unsaved(self):
		for level, needed in STILL_NEEDED.items():
			for is_new in (False, True):
				with self.subTest(level=level, is_new=is_new):
					buttons = [tuple(b) for b in self.refresh(level, is_new)["buttons"]]
					for button in needed:
						self.assertIn(button, buttons)
						self.assertEqual(buttons.count(button), 1, button)

	def test_the_bom_button_on_a_saved_record_that_is_not_level_4(self):
		for level in ("1", "2", "3"):
			with self.subTest(level=level):
				out = self.refresh(level)
				self.assertIn(["Create BOM", "Manufacturing"], out["buttons"])
				self.assertIn({"method": BOM_CHECK, "args": {"batch_name": "LOTE-00001"}}, out["calls"])
		out = self.refresh("2", replies={BOM_CHECK: {"message": {"exists": True, "bom_name": "BOM-X"}}})
		self.assertIn(["View BOM", "Manufacturing"], out["buttons"])
		self.assertNotIn(["Create BOM", "Manufacturing"], out["buttons"])
		self.assertNotIn(BOM_CHECK, [c["method"] for c in self.refresh("4")["calls"]])

	def test_no_server_call_names_an_unsaved_record(self):
		# the form's own Duplicate: an unsaved record that already has an item
		for level in ("1", "2", "3", "4"):
			with self.subTest(level=level):
				out = self.refresh(level, is_new=True)
				named = [c for c in out["calls"] if "new-batch-amb-xyz" in json.dumps(c["args"])]
				self.assertEqual(named, [])
				self.assertNotIn(BOM_CHECK, [c["method"] for c in out["calls"]])

	def test_validate_all_weights_is_the_check_batch_l2_had(self):
		doc = {"name": "LOTE-00003", "docstatus": 0, "custom_batch_level": "3"}
		cases = (
			([], "No barrels to validate"),
			([{"gross_weight": 10, "tara_weight": 2, "net_weight": 8}], "Validation Successful"),
			([{"gross_weight": 10, "tara_weight": 0, "net_weight": 10}], "Weight Validation Errors"),
			([{"gross_weight": 10, "tara_weight": 2, "net_weight": 7}], "Weight Validation Errors"),
		)
		for barrels, expected in cases:
			with self.subTest(expected=expected, barrels=barrels):
				out = self.run_js(
					run=["refresh"], doc=dict(doc, container_barrels=barrels), click="Validate All Weights"
				)
				(msg,) = [
					m
					for m in out["msgs"]
					if m == expected or (isinstance(m, dict) and m["title"] == expected)
				]
				self.assertTrue(msg)
		out = self.run_js(
			run=["refresh"],
			doc=dict(doc, container_barrels=[{"gross_weight": 10, "tara_weight": 2, "net_weight": 7}, {}]),
			click="Validate All Weights",
		)
		(msg,) = [m for m in out["msgs"] if isinstance(m, dict)]
		self.assertEqual(
			msg["message"], "Barrel #1: Net weight calculation error<br>Barrel #2: Missing weights"
		)
		self.assertEqual([c for c in out["calls"] if "weight" in c["method"]], [])  # a check in the browser

	def test_the_save_action_of_a_draft_is_the_last_thing_done_to_the_pages_actions(self):
		# "Batch L2" ran after this script and cleared the page's actions again, which hid "Save"
		for is_new in (False, True):
			with self.subTest(is_new=is_new):
				self.assertEqual(self.refresh("1", is_new)["page"], ["clear_actions", "primary:Save"])
		out = self.run_js(
			run=["refresh"], doc={"name": "LOTE-00001", "docstatus": 1, "custom_batch_level": "1"}
		)
		self.assertEqual(out["page"], ["clear_actions"])  # a submitted record: as before this task

	def test_force_save_is_gone(self):
		# TASKS-426 item G.1 (decision 456): it was kept by TASKS-425 as redundant; "Save" is the page's action
		for level in ("1", "2", "3", "4"):
			for is_new in (False, True):
				with self.subTest(level=level, is_new=is_new):
					out = self.refresh(level, is_new)
					self.assertEqual([b for b in out["buttons"] if "Save" in b[0] or "Guardar" in b[0]], [])
					self.assertEqual(out["page"], ["clear_actions", "primary:Save"])
		text = LOT_JS.read_text(encoding="utf-8")
		for gone in ("Force Save", "Forzar Guardar", "Nothing to save."):
			self.assertNotIn(gone, text)


class TestTheLevelOfAnUnsavedRecord(FormCase):
	def onload(self, **doc):
		return self.run_js(run=["onload"], doc=doc, is_new=True)["set"]

	def level_and_group(self, **doc):
		return [s for s in self.onload(**doc) if s[0] in ("custom_batch_level", "is_group")]

	def test_a_blank_new_form_starts_at_level_1_and_group(self):
		self.assertEqual(self.level_and_group(), [["custom_batch_level", "1"], ["is_group", 1]])
		# the field's default is 1: nothing to set but the group flag
		self.assertEqual(self.level_and_group(custom_batch_level="1", is_group=0), [["is_group", 1]])
		# a blank form opened from a Work Order is blank
		self.assertEqual(
			self.level_and_group(custom_batch_level="1", work_order_ref="WO-TEST-001"), [["is_group", 1]]
		)

	def test_an_unsaved_record_that_already_carries_a_level_keeps_it(self):
		for level in ("2", "3", "4"):
			with self.subTest(level=level):
				self.assertEqual(
					self.level_and_group(custom_batch_level=level, parent_batch_amb="LOTE-00001", is_group=0),
					[],
				)
				self.assertEqual(
					self.level_and_group(custom_batch_level=level), []
				)  # even with no parent yet

	def test_the_forms_duplicate_of_a_lot_keeps_what_it_carries(self):
		# level 1 with a golden number: a copy, not a blank form
		copy = {"custom_batch_level": "1", "custom_golden_number": "0227001261", "is_group": 0}
		self.assertEqual(self.level_and_group(**copy), [])
		# a level 1 record that names a parent is not blank either: nothing is forced on it
		self.assertEqual(self.level_and_group(custom_batch_level="1", parent_batch_amb="LOTE-00001"), [])

	def test_a_saved_record_is_never_touched(self):
		out = self.run_js(run=["onload"], doc={"name": "LOTE-00001", "custom_batch_level": "2"}, is_new=False)
		self.assertEqual([s for s in out["set"] if s[0] in ("custom_batch_level", "is_group")], [])

	def test_the_rule_is_in_one_place(self):
		text = LOT_JS.read_text(encoding="utf-8")
		self.assertEqual(text.count("frm.set_value('is_group', 1)"), 1)
		self.assertEqual(text.count("set_blank_record_level(frm);"), 1)


if __name__ == "__main__":
	unittest.main()
