// TASKS-414 (decisions 396-403): the Quality Hold form. Submit places the hold (the server's on_submit); a
// submitted hold in force shows "Lift", which asks for the reason and calls the whitelisted `lift`. Cancel is
// refused on the server ("lifted, not cancelled"). Nothing is written here: the server decides and refuses.
const QUALITY_HOLD_LIFT = "amb_w_spc.sfc_manufacturing.doctype.quality_hold.quality_hold.lift";

frappe.ui.form.on("Quality Hold", {
	refresh(frm) {
		add_quality_hold_lift_button(frm);
	},
});

function add_quality_hold_lift_button(frm) {
	if (frm.doc.docstatus !== 1 || frm.doc.state !== "In force") {
		return;
	}
	frm.add_custom_button(__("Lift"), () => {
		frappe.prompt(
			[{ fieldname: "reason", fieldtype: "Small Text", label: __("Lift Reason"), reqd: 1 }],
			(values) => {
				frappe.call({
					method: QUALITY_HOLD_LIFT,
					args: { name: frm.doc.name, reason: values.reason },
					freeze: true,
					freeze_message: __("Lifting the hold..."),
					callback(r) {
						if (!r.exc) {
							frm.reload_doc();
						}
					},
				});
			},
			__("Lift the hold"),
			__("Lift")
		);
	});
}
