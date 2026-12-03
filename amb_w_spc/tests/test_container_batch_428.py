# TASKS-428 (design point 1, decision 530), DB-free: a Container's ONE stock Batch.
#
#   * `make_container_batch` makes it when the Container has none: the Container's item, the site's naming (no
#     batch_id: ERPNext's own autoname), `custom_batch_amb` = the Container, the lot number and its parts, under
#     the batch projection's controller flag, inserted with ignore_permissions; the Container's row is locked
#     first; nothing is written on the lot record
#   * refused: no such record, no write on it, not level 3, no item, an item not managed by Batch or whose Batches
#     the site does not name, a Container that already has its Batch
#   * `container_batch` reads it: the Batch of the Container's item linked to it; more than one is refused
#   * the Container form shows "Make stock Batch" (group Create) only on a Container that has none
#   * every sentence of `powder_lots` and of the form's new texts has a Spanish row
#
# The module runs for real against an in-memory site (`PowderSite`, shared with the other TASKS-428 tests); the
# form script runs under node with a stubbed `frappe` (skipped when node is not installed).
#
# Run: python -m unittest amb_w_spc.tests.test_container_batch_428   (no site needed)

import ast
import contextlib
import csv
import json
import pathlib
import re
import shutil
import subprocess
import unittest
from unittest import mock

import frappe as real_frappe

from amb_w_spc.sfc_manufacturing import batch_projection as bp
from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.sfc_manufacturing import powder_lots as pl
from amb_w_spc.tests.test_lot_quality import USER, Refused, fake_frappe

APP = pathlib.Path(pl.__file__).resolve().parents[1]
LOT_JS = APP / "sfc_manufacturing" / "doctype" / "batch_amb" / "batch_amb.js"
ES_CSV = APP / "translations" / "es.csv"
POWDER_LOTS = pathlib.Path(pl.__file__)

POWDER, LAB = "0303", "A0303"
INSTALLED = ("frappe", "erpnext", "amb_w_spc", "rnd_warehouse_management", "amb_w_tds")
GOLDEN = "0303001262"


class Denied(Exception):
	pass


class Missing(Exception):
	pass


class NotThere(ModuleNotFoundError):
	"""What `frappe.get_attr` raises for a module that is not there: Python names the missing module."""

	def __init__(self, path):
		module = path.rpartition(".")[0]
		super().__init__(f"No module named '{module}'", name=module)


def lot(name, level, parent=None, item=POWDER, **more):
	return dict(
		{
			"name": name,
			"custom_batch_level": level,
			"parent_batch_amb": parent,
			"current_item_code": item,
			"item_to_manufacture": item,
			"custom_golden_number": GOLDEN,
			"expiry_date": "2028-12-01",
			"current_plant2": "3 (Dry)",
			"quality_status": "Pending",
		},
		**more,
	)


LOTS = [
	lot("LOT-1", "1"),
	lot("SUB-1", "2", "LOT-1"),
	lot("CON-1", "3", "SUB-1"),
	lot("CON-2", "3", "SUB-1"),
]
ITEMS = {
	POWDER: {"has_batch_no": 1, "create_new_batch": 1, "stock_uom": "Kg"},
	LAB: {"has_batch_no": 1, "create_new_batch": 1, "stock_uom": "Kg"},
	"NOBATCH": {"has_batch_no": 0, "create_new_batch": 0, "stock_uom": "Kg"},
	"NOSERIES": {"has_batch_no": 1, "create_new_batch": 0, "stock_uom": "Kg"},
	"PCS": {"has_batch_no": 1, "create_new_batch": 1, "stock_uom": "Nos"},
}


class NewDoc(dict):
	"""A document made by `frappe.new_doc`: fields as attributes and keys, `flags`, `append`, `insert`."""

	def __init__(self, site, doctype):
		super().__init__(flags=real_frappe._dict(), doctype=doctype)
		object.__setattr__(self, "_site", site)

	def __getattr__(self, key):
		if key.startswith("__"):
			raise AttributeError(key)
		return self.get(key)

	def __setattr__(self, key, value):
		self[key] = value

	def set(self, key, value):
		self[key] = value

	def append(self, table, row):
		self.setdefault(table, []).append(real_frappe._dict(row))

	def insert(self, ignore_permissions=False):
		self._site.inserted(self, ignore_permissions)
		return self


class PowderSite:
	"""`powder_lots` with a fake frappe over in-memory lot records, Batches, Items, bundles and the other apps'
	functions (`apps`: dotted path -> callable; a path not listed is absent; `installed`: the apps installed on
	the site, default the three)."""

	def __init__(
		self,
		lots=LOTS,
		batches=None,
		items=ITEMS,
		allowed=("read", "write"),
		apps=None,
		bundles=None,
		installed=INSTALLED,
	):
		self.lots = {r["name"]: dict(r) for r in lots}
		self.batches = {name: dict(row, name=name) for name, row in (batches or {}).items()}
		self.items = items
		self.allowed = set(allowed)
		self.apps = dict(apps or {})
		self.bundles = bundles or {}
		self.events = []  # ("lock", name), ("insert", doctype, name), ...
		self.made = []  # the documents inserted, in order
		self.sequence = 0
		f = self.f = fake_frappe()
		f.PermissionError = Denied
		f.DoesNotExistError = Missing
		f._dict = real_frappe._dict
		f.db.get_value.side_effect = self.get_value
		f.get_all.side_effect = self.get_all
		f.has_permission.side_effect = lambda doctype, ptype, doc=None, **kw: ptype in self.allowed
		f.new_doc.side_effect = lambda doctype: NewDoc(self, doctype)
		f.get_attr.side_effect = self.get_attr
		f.get_installed_apps.side_effect = lambda: list(installed)

	# the other apps
	def get_attr(self, path):
		if path not in self.apps:
			raise NotThere(path)
		return self.apps[path]

	# reads
	def get_value(self, doctype, name, fields=None, as_dict=False, for_update=False, **kw):
		if for_update:
			self.events.append(("lock", doctype, name))
		table = {"Batch AMB": self.lots, "Item": self.items, "Batch": self.batches}.get(doctype)
		if table is None:
			return self.other_value(doctype, name, fields)
		row = table.get(name)
		if row is None:
			return None
		if isinstance(fields, str):
			return row.get(fields)
		return real_frappe._dict({f: row.get(f) for f in fields})

	def other_value(self, doctype, name, fields):
		return None

	def get_all(self, doctype, filters=None, fields=None, pluck=None, order_by=None, **kw):
		if doctype == "Serial and Batch Entry":
			rows = [real_frappe._dict(r) for r in self.bundles.get(filters["parent"], [])]
		else:
			table = {"Batch AMB": self.lots, "Batch": self.batches}[doctype]
			rows = [real_frappe._dict(r) for _n, r in sorted(table.items()) if self.matches(r, filters or {})]
		if pluck:
			return [r.get(pluck) for r in rows]
		return rows

	@staticmethod
	def matches(row, filters):
		for key, value in filters.items():
			if isinstance(value, list) and value and value[0] == "in":
				if row.get(key) not in value[1]:
					return False
			elif row.get(key) != value:
				return False
		return True

	# writes
	def inserted(self, doc, ignore_permissions):
		if doc["doctype"] == "Batch":
			assert ignore_permissions, "a Batch is inserted with ignore_permissions"
			assert (
				doc["flags"].get(bp.CONTROLLER_FLAG) is True
			), "a Batch is inserted under the controller flag"
			assert not doc.get("batch_id"), "the site names the Batch"
			self.sequence += 1
			doc["name"] = f"{doc['item']}-B{self.sequence:03d}"  # what an Item series would give
			self.batches[doc["name"]] = {k: v for k, v in doc.items() if k != "flags"}
		self.events.append(("insert", doc["doctype"], doc.get("name")))
		self.made.append(doc)

	def batches_made(self):
		return [d for d in self.made if d.get("doctype") == "Batch"]

	@contextlib.contextmanager
	def run(self):
		with (
			mock.patch.object(pl, "frappe", self.f),
			mock.patch.object(pl, "_", lambda s: s),
		):
			yield self.f


def refused(test, site, fn, *args, **kw):
	"""Run `fn` on `site`, expecting a refusal; -> its message."""
	with site.run(), test.assertRaises((Refused, Denied, Missing)) as raised:
		fn(*args, **kw)
	call = site.f.throw.call_args
	return call.args[0] if call else str(raised.exception)


# ----------------------------------------------------------------------------------------------------------------
class TestMakeTheContainersBatch(unittest.TestCase):
	def test_a_container_with_none_gets_one_batch_of_its_item_linked_to_it(self):
		site = PowderSite()
		with site.run():
			out = pl.make_container_batch("CON-1")
		(batch,) = site.batches_made()
		self.assertEqual(out, {"batch": batch["name"]})
		self.assertEqual(
			(batch["item"], batch[pl.BATCH_LINK], batch["reference_doctype"], batch["reference_name"]),
			(POWDER, "CON-1", "Batch AMB", "CON-1"),
		)
		self.assertEqual(batch["expiry_date"], "2028-12-01")
		# the lot number and its parts, as the projection writes them
		self.assertEqual(
			{k: batch[k] for k in ("custom_golden_number", "custom_product_family", "custom_consecutive")},
			{"custom_golden_number": GOLDEN, "custom_product_family": "03", "custom_consecutive": "001"},
		)

	def test_the_containers_row_is_locked_before_anything_is_read_or_made(self):
		site = PowderSite()
		with site.run():
			pl.make_container_batch("CON-1")
		self.assertEqual(site.events[0], ("lock", "Batch AMB", "CON-1"))
		self.assertEqual(site.events[-1][0:2], ("insert", "Batch"))

	def test_nothing_is_written_on_the_lot_record(self):
		site = PowderSite()
		with site.run() as f:
			pl.make_container_batch("CON-1")
		f.db.set_value.assert_not_called()
		f.get_doc.assert_not_called()
		self.assertEqual(site.lots["CON-1"], lot("CON-1", "3", "SUB-1"))

	def test_the_item_falls_back_on_the_item_to_manufacture(self):
		site = PowderSite(lots=[lot("CON-9", "3", "SUB-1", current_item_code=None)])
		with site.run():
			pl.make_container_batch("CON-9")
		self.assertEqual(site.batches_made()[0]["item"], POWDER)

	def test_refused_when_it_already_has_its_batch_naming_it(self):
		site = PowderSite(batches={"B-OLD": {"item": POWDER, pl.BATCH_LINK: "CON-1"}})
		message = refused(self, site, pl.make_container_batch, "CON-1")
		self.assertEqual(message, "Container CON-1 already has its stock Batch B-OLD.")
		self.assertEqual(site.batches_made(), [])

	def test_a_laboratory_batch_on_the_same_container_is_not_its_stock_batch(self):
		# F.5 links the A030x Batch to the same Container; the Container's one Batch is the one of its own item
		site = PowderSite(batches={"A-1": {"item": LAB, pl.BATCH_LINK: "CON-1"}})
		with site.run():
			self.assertIsNone(pl.container_batch("CON-1"))
			pl.make_container_batch("CON-1")
		self.assertEqual(len(site.batches_made()), 1)

	def test_refusals(self):
		cases = {
			"no such record": (PowderSite(), "NOPE", "Lot record NOPE does not exist."),
			"a lot": (PowderSite(), "LOT-1", "only a Container"),
			"a sub-lot": (PowderSite(), "SUB-1", "only a Container"),
			"no write": (
				PowderSite(allowed=("read",)),
				"CON-1",
				"You may not change Container CON-1, so you cannot do this.",
			),
			"no item": (
				PowderSite(lots=[lot("CON-9", "3", item=None)]),
				"CON-9",
				"names no item",
			),
			"not by batch": (
				PowderSite(lots=[lot("CON-9", "3", item="NOBATCH")]),
				"CON-9",
				"is not managed by Batch",
			),
			"no naming": (
				PowderSite(lots=[lot("CON-9", "3", item="NOSERIES")]),
				"CON-9",
				"does not name its Batches automatically",
			),
		}
		for label, (site, name, expected) in cases.items():
			with self.subTest(label):
				message = refused(self, site, pl.make_container_batch, name)
				self.assertIn(expected, message)
				self.assertEqual(site.batches_made(), [])

	def test_the_permission_refusal_is_a_permission_error(self):
		site = PowderSite(allowed=("read",))
		with site.run(), self.assertRaises(Refused):
			pl.make_container_batch("CON-1")
		self.assertIs(site.f.throw.call_args.args[1], Denied)


class TestTheContainersBatch(unittest.TestCase):
	def test_none_one_and_more_than_one(self):
		site = PowderSite(
			batches={
				"B-1": {"item": POWDER, pl.BATCH_LINK: "CON-1"},
				"B-2": {"item": POWDER, pl.BATCH_LINK: "CON-2"},
				"B-3": {"item": POWDER, pl.BATCH_LINK: "CON-2"},
				"B-4": {"item": POWDER, pl.BATCH_LINK: "SUB-1"},
			}
		)
		with site.run():
			self.assertEqual(pl.container_batch("CON-1"), "B-1")
			self.assertIsNone(pl.container_batch("NOPE"))
		message = refused(self, site, pl.container_batch, "CON-2")
		self.assertIn("has more than one stock Batch", message)

	def test_the_panel_says_the_batch_of_a_container_and_nothing_of_another_record(self):
		site = PowderSite(batches={"B-1": {"item": POWDER, pl.BATCH_LINK: "CON-1"}})
		with site.run():
			self.assertEqual(pl.container_panel("CON-1"), {"batch": "B-1"})
			self.assertEqual(pl.container_panel("CON-2"), {"batch": None})
			self.assertEqual(pl.container_panel("SUB-1"), {})
		message = refused(self, PowderSite(allowed=()), pl.container_panel, "CON-1")
		self.assertIn("You may not read", message)

	def test_who_may_call(self):
		allowed = real_frappe.allowed_http_methods_for_whitelisted_func
		self.assertEqual(allowed[pl.make_container_batch], ["POST"])
		self.assertIn(pl.container_panel, real_frappe.whitelisted)
		self.assertNotIn(pl.container_batch, real_frappe.whitelisted)
		self.assertNotIn(pl.new_container_batch, real_frappe.whitelisted)
		for fn in (pl.make_container_batch, pl.container_panel):
			self.assertNotIn(fn, real_frappe.guest_methods)


# ----------------------------------------------------------------------------------------------------------------
# Spanish
# ----------------------------------------------------------------------------------------------------------------
def shipped():
	with open(ES_CSV, encoding="utf8", newline="") as f:
		return {line[0]: line[1] for line in csv.reader(f) if line}


def module_sentences(path=POWDER_LOTS):
	"""-> the text of every `_("...")` call in the module at `path`."""
	tree = ast.parse(path.read_text(encoding="utf-8"))
	return {
		node.args[0].value
		for node in ast.walk(tree)
		if isinstance(node, ast.Call)
		and isinstance(node.func, ast.Name)
		and node.func.id == "_"
		and node.args
		and isinstance(node.args[0], ast.Constant)
	}


def placeholders(text):
	return sorted(re.findall(r"\{\d+\}", text))


#: the form's texts of this item
FORM_TEXTS = {"Make stock Batch", "Making the stock Batch...", "Stock Batch {0} made for Container {1}"}


class TestSpanish(unittest.TestCase):
	def check(self, texts):
		rows = shipped()
		for english in sorted(texts):
			with self.subTest(english=english):
				self.assertIn(english, rows)
				self.assertTrue(rows[english].strip())
				self.assertEqual(placeholders(rows[english]), placeholders(english))

	def test_every_sentence_of_the_module_has_a_spanish_row(self):
		texts = module_sentences()
		self.assertGreaterEqual(len(texts), 9)
		self.check(texts)

	def test_the_forms_texts_have_spanish_rows(self):
		text = LOT_JS.read_text(encoding="utf-8")
		for english in FORM_TEXTS:
			self.assertIn(f'__("{english}"', text)
		self.check(FORM_TEXTS)


# ----------------------------------------------------------------------------------------------------------------
# the form
# ----------------------------------------------------------------------------------------------------------------
RUNNER = r"""
const fs = require("fs"), vm = require("vm");
const cfg = JSON.parse(process.argv[1]);
const out = { buttons: [], calls: [], alerts: [], reloads: 0, comments: [], dialogs: [], msgs: [] };
const forms = {};
const loose = () => new Proxy(function () {}, { get: (t, k) => (k === Symbol.toPrimitive ? () => "" : loose()), apply: () => loose() });
let dialog = null;
function Dialog(opts) {
  dialog = this;
  this.opts = opts;
  this.values = {};
  for (const df of opts.fields) { if (df.default !== undefined) this.values[df.fieldname] = df.default; }
  this.get_value = (f) => this.values[f];
  this.get_values = () => Object.assign({}, this.values);
  this.set_value = (f, v) => { this.values[f] = v; };
  this.fields_dict = new Proxy({}, { get: () => loose() });
  this.show = () => { out.dialogs.push({ title: opts.title, primary: opts.primary_action_label,
      fields: opts.fields.map((df) => [df.fieldname, df.fieldtype, df.reqd ? 1 : 0, df.options || null, df.default === undefined ? null : df.default]) }); };
  this.hide = () => { out.hidden = (out.hidden || 0) + 1; };
}
const frappe = new Proxy({
  ui: { form: { on(dt, h) { forms[dt] = Object.assign(forms[dt] || {}, h); } }, Dialog },
  utils: { escape_html: (s) => s },
  call(opts) {
    out.calls.push({ method: opts.method, args: opts.args || null });
    const reply = (cfg.replies || {})[opts.method];
    if (reply !== undefined && opts.callback) opts.callback(reply);
  },
  show_alert(m) { out.alerts.push(m.message || m); },
  msgprint(m) { out.msgs.push(m); },
}, { get: (t, k) => (k in t ? t[k] : loose()) });
const ctx = { frappe, __: (s, a) => (a ? s.replace(/\{(\d)\}/g, (m, i) => a[i]) : s), console: { log() {}, warn() {}, error() {} },
              $: loose(), cur_frm: null, setTimeout() {}, setInterval() {}, window: {}, document: loose(), flt: Number, cint: Number,
              locals: {} };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), ctx, { filename: "batch_amb.js" });
const pressed = {};
const frm = new Proxy({
  doc: cfg.doc, flags: {}, fields_dict: {},
  is_new: () => cfg.is_new === true,
  is_dirty: () => false,
  reload_doc() { out.reloads += 1; },
  add_custom_button(label, fn, group) { out.buttons.push([label, group || null]); pressed[label] = fn; return loose(); },
  dashboard: new Proxy({ add_comment(text, color, permanent) { out.comments.push([text, color, permanent === true]); } },
                       { get: (t, k) => (k in t ? t[k] : loose()) }),
  page: { clear_actions() {}, set_primary_action() {} },
}, { get: (t, k) => (k in t ? t[k] : loose()) });
forms["Batch AMB"].refresh(frm);
if (cfg.button) {
  out.calls = [];
  if (!pressed[cfg.button]) throw new Error("no button " + cfg.button);
  pressed[cfg.button]();
  if (cfg.dialog_values && dialog) dialog.opts.primary_action(Object.assign({}, dialog.values, cfg.dialog_values));
}
console.log(JSON.stringify(out));
"""

PANEL = "amb_w_spc.sfc_manufacturing.powder_lots.container_panel"
MAKE = "amb_w_spc.sfc_manufacturing.powder_lots.make_container_batch"


def run_form(**cfg):
	p = subprocess.run(
		["node", "-e", RUNNER, json.dumps(cfg), str(LOT_JS)], capture_output=True, text=True, timeout=60
	)
	if p.returncode:
		raise AssertionError(p.stderr)
	return json.loads(p.stdout.strip().splitlines()[-1])


def container_doc(level="3", **more):
	return dict({"name": "CON-1", "docstatus": 0, "custom_batch_level": level}, **more)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestTheForm(unittest.TestCase):
	def test_make_stock_batch_on_a_container_that_has_none(self):
		out = run_form(doc=container_doc(), replies={PANEL: {"message": {"batch": None}}})
		self.assertIn(["Make stock Batch", "Create"], out["buttons"])
		self.assertIn({"method": PANEL, "args": {"container": "CON-1"}}, out["calls"])

	def test_no_button_when_it_has_its_batch(self):
		out = run_form(doc=container_doc(), replies={PANEL: {"message": {"batch": "0303-B001"}}})
		self.assertNotIn(["Make stock Batch", "Create"], out["buttons"])

	def test_no_call_and_no_button_on_another_level_or_an_unsaved_record(self):
		for level in ("1", "2", "4", None):
			with self.subTest(level=level):
				out = run_form(doc=container_doc(level), replies={PANEL: {"message": {"batch": None}}})
				self.assertNotIn(PANEL, [c["method"] for c in out["calls"]])
				self.assertNotIn(["Make stock Batch", "Create"], out["buttons"])
		out = run_form(doc=container_doc(), is_new=True, replies={PANEL: {"message": {"batch": None}}})
		self.assertNotIn(PANEL, [c["method"] for c in out["calls"]])

	def test_the_button_asks_the_server_and_reloads(self):
		out = run_form(
			doc=container_doc(),
			button="Make stock Batch",
			replies={PANEL: {"message": {"batch": None}}, MAKE: {"message": {"batch": "0303-B001"}}},
		)
		self.assertEqual(out["calls"], [{"method": MAKE, "args": {"container": "CON-1"}}])
		self.assertEqual(out["alerts"], ["Stock Batch 0303-B001 made for Container CON-1"])
		self.assertEqual(out["reloads"], 1)

	def test_a_refusal_reloads_nothing(self):
		out = run_form(
			doc=container_doc(),
			button="Make stock Batch",
			replies={PANEL: {"message": {"batch": None}}, MAKE: {"exc": "refused"}},
		)
		self.assertEqual((out["alerts"], out["reloads"]), ([], 0))


if __name__ == "__main__":
	unittest.main()
