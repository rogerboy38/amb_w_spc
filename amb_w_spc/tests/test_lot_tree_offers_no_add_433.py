# TASKS-433 item C.5 (decision 501), lot app, DB-free: the lot tree view offers no "Add Child" and no "New".
#
#   * the settings file is where Frappe 16.17.5 looks for a DocType's tree settings
#   * Frappe's OWN tree view code (`frappe/public/js/frappe/views/treeview.js`), run under node with a stubbed
#     `frappe` and the shipped settings: the buttons of a node are Edit (or Details), Rename and Delete, on the
#     root none; the page head gets no primary action; nothing the view still offers opens the "new" dialog
#   * the same code WITHOUT the settings offers "Add Child" and "New": the test sees what it says is gone
#   * the server's rules of an insert are not touched
#
# What a browser draws is the run on the scratch site. Skipped when node is not installed.
#
# Run: python -m unittest amb_w_spc.tests.test_lot_tree_offers_no_add_433   (no site needed)

import json
import pathlib
import shutil
import subprocess
import unittest

import frappe as real_frappe

from amb_w_spc import hooks
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam

DOCTYPE = "Batch AMB"
LOT_JSON = pathlib.Path(bam.__file__).with_suffix(".json")
APP = pathlib.Path(bam.__file__).resolve().parents[3]
FRAPPE = pathlib.Path(real_frappe.__file__).resolve().parent
TREEVIEW_JS = FRAPPE / "public" / "js" / "frappe" / "views" / "treeview.js"
TREE_JS = FRAPPE / "public" / "js" / "frappe" / "ui" / "tree.js"
META_PY = FRAPPE / "desk" / "form" / "meta.py"


def settings_path():
	"""Where `frappe.desk.form.meta.FormMeta.add_code` reads the tree settings of a DocType of this app:
	<module folder>/doctype/<scrubbed name>/<scrubbed name + "_tree.js">."""
	meta = json.loads(LOT_JSON.read_text(encoding="utf-8"))
	scrub = real_frappe.scrub
	return APP / scrub(meta["module"]) / "doctype" / scrub(meta["name"]) / scrub(meta["name"] + "_tree.js")


# argv: 1 = cfg (JSON), 2 = Frappe's treeview.js, 3 = the settings file
RUNNER = r"""
const fs = require("fs"), vm = require("vm");
const cfg = JSON.parse(process.argv[1]);
const words = cfg.words || {};
const __ = (s, args) => (words[s] || s).replace(/\{(\d+)\}/g, (m, i) => (args || [])[i]);
const called = [];
const frappe = {
  provide(path) { let at = ctx; for (const part of path.split(".")) { at = at[part] = at[part] || {}; } return at; },
  views: { Factory: class {} },
  boot: { user: { can_create: [], in_create: [] } },
  get_meta: () => ({ allow_rename: cfg.allow_rename === false ? 0 : 1 }),
  set_route(...route) { called.push(["set_route", ...route]); },
  model: {
    rename_doc(doctype, name) { called.push(["rename_doc", doctype, name]); },
    delete_doc(doctype, name) { called.push(["delete_doc", doctype, name]); },
  },
  msgprint(m) { called.push(["msgprint", m]); },
  call(opts) { called.push(["call", opts.method]); },
};
const ctx = { frappe, __, window: {}, console: { log() {}, warn() {}, error() {} },
              $: { extend: Object.assign }, locals: {}, cur_tree: null };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), ctx, { filename: "treeview.js" });
if (!cfg.without_settings) {
  vm.runInContext(fs.readFileSync(process.argv[3], "utf8"), ctx, { filename: "batch_amb_tree.js" });
}
const TreeView = frappe.views.TreeView;
// TreeFactory.make: `$.extend(options, frappe.treeview_settings[route[1]] || {})`; TreeView: `$.extend(this.opts, opts)`
const opts = Object.assign({ get_tree_root: true, show_expand_all: true },
                           { doctype: cfg.doctype }, frappe.treeview_settings[cfg.doctype] || {});
const view = { opts, doctype: cfg.doctype, can_read: cfg.can_read !== false, can_create: cfg.can_create !== false,
               can_write: cfg.can_write !== false, can_delete: cfg.can_delete !== false,
               new_node() { called.push(["new_node"]); },
               tree: { refresh() {} } };
const toolbar = TreeView.prototype.get_toolbar.call(view);
const nodes = {
  root: { is_root: true, expandable: true, label: cfg.doctype },
  group: { expandable: 1, label: "LOTE-GROUP", parent: { remove() {} } },
  leaf: { expandable: 0, label: "LOTE-LEAF", parent: { remove() {} } },
  group_hide_add: { expandable: 1, hide_add: true, label: "LOTE-HIDE", parent: { remove() {} } },
};
const out = { offered: {}, labels: toolbar.map((b) => b.label), primary: [], clicks: {} };
for (const [kind, node] of Object.entries(nodes)) {
  // frappe/public/js/frappe/ui/tree.js, get_toolbar: no label, or a condition that is false: no button
  const drawn = toolbar.filter((b) => b.label && !(b.condition && !b.condition(node)));
  out.offered[kind] = drawn.map((b) => b.label);
  for (const button of drawn) {
    called.length = 0;
    button.click(node);
    out.clicks[kind + ": " + button.label] = called.map((c) => c[0]);
  }
}
called.length = 0;
TreeView.prototype.set_primary_action.call({
  opts, can_create: view.can_create, new_node: view.new_node,
  page: { set_primary_action(label, action) { out.primary.push(label); action(); } },
});
out.primary_calls = called.map((c) => c[0]);
out.settings = Object.keys(frappe.treeview_settings[cfg.doctype] || {}).sort();
console.log(JSON.stringify(out));
"""


def tree(**cfg):
	cfg.setdefault("doctype", DOCTYPE)
	p = subprocess.run(
		["node", "-e", RUNNER, json.dumps(cfg), str(TREEVIEW_JS), str(settings_path())],
		capture_output=True,
		text=True,
		timeout=60,
	)
	assert p.returncode == 0, p.stderr
	return json.loads(p.stdout.strip().splitlines()[-1])


class TestTheFileIsWhereFrappeLooksForIt(unittest.TestCase):
	def test_the_file_is_there(self):
		path = settings_path()
		self.assertTrue(path.is_file(), path)
		self.assertEqual(path.name, "batch_amb_tree.js")
		self.assertEqual(path.parent, pathlib.Path(bam.__file__).parent)  # beside the controller and the form

	def test_frappe_reads_the_tree_settings_of_a_doctype_from_that_name(self):
		source = META_PY.read_text(encoding="utf-8")
		self.assertIn('self._add_code(_get_path(self.name + "_tree.js"), "__tree_js")', source)
		self.assertIn(
			'path = os.path.join(get_module_path(self.module), "doctype", scrub(self.name))', source
		)
		self.assertIn("return os.path.join(path, scrub(fname))", source)

	def test_the_doctype_is_a_tree_of_this_app_and_not_a_custom_one(self):
		meta = json.loads(LOT_JSON.read_text(encoding="utf-8"))
		self.assertEqual((meta["name"], meta["is_tree"], meta["custom"]), (DOCTYPE, 1, 0))
		self.assertEqual(meta["nsm_parent_field"], "parent_batch_amb")

	def test_no_hook_adds_other_tree_settings_for_it(self):
		self.assertNotIn(DOCTYPE, getattr(hooks, "doctype_tree_js", {}) or {})

	def test_it_sets_the_settings_of_this_doctype_only(self):
		text = settings_path().read_text(encoding="utf-8")
		self.assertEqual(text.count("frappe.treeview_settings["), 1)
		self.assertIn('frappe.treeview_settings["Batch AMB"] = {', text)
		for word in ("get_tree_nodes", "add_tree_node", "frappe.call", "onload", "fields:"):
			self.assertNotIn(word, text)  # nothing but the three settings


class TestWhatTheFrameworkSupports(unittest.TestCase):
	"""The three settings as Frappe 16.17.5 reads them."""

	def test_the_view_reads_the_three_settings(self):
		source = TREEVIEW_JS.read_text(encoding="utf-8")
		self.assertIn("if (!this.opts.disable_add_node && this.can_create) {", source)
		self.assertIn("if (this.opts.toolbar && this.opts.extend_toolbar) {", source)
		self.assertIn('return !me.opts.toolbar.find((d) => d["label"] == btn["label"]);', source)
		self.assertIn('label: __("Add Child"),', source)
		self.assertIn("$.extend(options, frappe.treeview_settings[route[1]] || {});", source)

	def test_new_node_is_reached_from_add_child_and_from_the_primary_action_only(self):
		source = TREEVIEW_JS.read_text(encoding="utf-8")
		self.assertEqual(source.count("me.new_node();"), 2)
		self.assertEqual(source.count("new_node()"), 3)  # the two calls and the method itself
		self.assertNotIn("Add Group", source)  # the default tree has no such button

	def test_the_tree_draws_no_button_whose_condition_is_false(self):
		self.assertIn(
			"if (obj.condition && !obj.condition(node)) return;", TREE_JS.read_text(encoding="utf-8")
		)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestTheTreeUnderNode(unittest.TestCase):
	def test_without_the_settings_the_view_offers_add_child_and_new(self):
		out = tree(without_settings=True)
		self.assertEqual(out["settings"], [])
		self.assertEqual(out["offered"]["root"], ["Add Child"])
		self.assertEqual(out["offered"]["group"], ["Edit", "Add Child", "Rename", "Delete"])
		self.assertEqual(out["offered"]["leaf"], ["Edit", "Rename", "Delete"])
		self.assertEqual(out["primary"], ["New"])
		self.assertEqual(out["primary_calls"], ["new_node"])
		self.assertEqual(out["clicks"]["group: Add Child"], ["new_node"])
		self.assertEqual(out["clicks"]["root: Add Child"], ["new_node"])

	def test_with_the_settings_no_node_offers_add_child(self):
		out = tree()
		self.assertEqual(out["settings"], ["disable_add_node", "extend_toolbar", "toolbar"])
		self.assertEqual(out["offered"]["root"], [])
		for kind in ("group", "leaf", "group_hide_add"):
			with self.subTest(kind=kind):
				self.assertEqual(out["offered"][kind], ["Edit", "Rename", "Delete"])
		for offered in out["offered"].values():
			for label in ("Add Child", "Add Group", "New"):
				self.assertNotIn(label, offered)

	def test_with_the_settings_the_page_head_has_no_new(self):
		out = tree()
		self.assertEqual((out["primary"], out["primary_calls"]), ([], []))

	def test_nothing_the_view_still_offers_opens_the_new_dialog(self):
		out = tree()
		self.assertEqual(
			out["clicks"],
			{
				"group: Edit": ["set_route"],
				"group: Rename": ["rename_doc"],
				"group: Delete": ["delete_doc"],
				"leaf: Edit": ["set_route"],
				"leaf: Rename": ["rename_doc"],
				"leaf: Delete": ["delete_doc"],
				"group_hide_add: Edit": ["set_route"],
				"group_hide_add: Rename": ["rename_doc"],
				"group_hide_add: Delete": ["delete_doc"],
			},
		)

	def test_the_other_buttons_are_the_frameworks_own_with_their_conditions(self):
		# they follow the user's rights as before: nothing of them is defined in the settings file
		out = tree(can_write=False, can_delete=False)
		self.assertEqual(out["offered"]["group"], ["Details"])
		out = tree(can_read=False, can_write=False, can_delete=False)
		self.assertEqual(out["offered"]["group"], [])
		out = tree(allow_rename=False)
		self.assertEqual(out["offered"]["group"], ["Edit", "Delete"])
		text = settings_path().read_text(encoding="utf-8")
		code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//"))
		for label in ("Edit", "Details", "Rename", "Delete"):
			self.assertNotIn(label, code)

	def test_a_user_who_may_not_create_sees_the_same(self):
		out = tree(can_create=False)
		self.assertEqual(out["offered"]["group"], ["Edit", "Rename", "Delete"])
		self.assertEqual(out["primary"], [])

	def test_in_another_language_the_button_is_gone_too(self):
		# the view's button and the one of the settings carry the same translated label
		words = {"Add Child": "Agregar hijo", "Edit": "Editar", "Rename": "Renombrar", "Delete": "Eliminar"}
		out = tree(words=words)
		self.assertEqual(out["offered"]["root"], [])
		self.assertEqual(out["offered"]["group"], ["Editar", "Renombrar", "Eliminar"])
		control = tree(words=words, without_settings=True)
		self.assertEqual(control["offered"]["group"], ["Editar", "Agregar hijo", "Renombrar", "Eliminar"])

	def test_the_settings_of_this_doctype_change_no_other_tree(self):
		out = tree(doctype="Other Tree DocType")
		self.assertEqual(out["settings"], [])
		self.assertEqual(out["offered"]["group"], ["Edit", "Add Child", "Rename", "Delete"])
		self.assertEqual(out["primary"], ["New"])


class TestTheServersRefusalStays(unittest.TestCase):
	def test_the_insert_hook_of_the_lot_record_is_registered_as_before(self):
		self.assertEqual(
			hooks.doc_events[DOCTYPE]["before_insert"],
			["amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb.batch_amb_before_insert"],
		)

	def test_frappes_add_node_is_an_ordinary_insert(self):
		source = (FRAPPE / "desk" / "treeview.py").read_text(encoding="utf-8")
		start = source.index("def add_node():")
		body = source[start : source.index("\n\n\n", start)]
		self.assertIn("doc = frappe.get_doc(args)", body)
		self.assertIn("doc.save()", body)
		self.assertNotIn("ignore_", body)  # no check is switched off for it


if __name__ == "__main__":
	unittest.main()
