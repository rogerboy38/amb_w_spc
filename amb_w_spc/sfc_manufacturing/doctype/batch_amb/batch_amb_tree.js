// Batch AMB: the tree view's settings (TASKS-433 item C.5, decision 501).
//
// The lot tree offers no way to create a record. A Lot, a Sub-lot and a Container are created by the hierarchy
// button of the lot form, which asks for the parent and applies the rules of the new record's level. Frappe's
// own tree view (frappe/public/js/frappe/views/treeview.js, 16.17.5) offered two ways around that button, both
// ending in the same dialog (`new_node`: "Is Group" and the mandatory fields, then `frappe.desk.treeview.add_node`):
//
//   * "Add Child" on a node (the root included): `get_toolbar`. With `toolbar` and `extend_toolbar` the view
//     drops each of its own buttons whose label is the label of a button given here, and appends the ones given.
//     The one given here is never drawn: the tree skips a button whose `condition` is false
//     (frappe/public/js/frappe/ui/tree.js, `get_toolbar`). So "Add Child" is gone, and the view's other
//     buttons (Edit or Details, Rename, Delete) are the framework's own, as they were.
//   * "New" in the page head: `set_primary_action` does not set it when `disable_add_node` is true.
//
// The default tree has no "Add Group". The server's rules of an insert are not changed by this file: a record
// sent to `add_node` by hand is still judged at its insert (the lot controller's `before_insert`).
//
// Frappe loads this file for the DocType by its name: <module>/doctype/batch_amb/batch_amb_tree.js
// (frappe/desk/form/meta.py, `self.name + "_tree.js"`).

frappe.provide("frappe.treeview_settings");

frappe.treeview_settings["Batch AMB"] = {
    disable_add_node: true,
    extend_toolbar: true,
    toolbar: [
        {
            label: __("Add Child"),
            condition: function () {
                return false;
            },
            click: function () {},
        },
    ],
};
