// TASKS-414: the register of hand holds. A hold in force is red, a lifted one green, a draft grey.
frappe.listview_settings["Quality Hold"] = {
	add_fields: ["state", "docstatus"],
	get_indicator(doc) {
		if (doc.docstatus === 1 && doc.state === "In force") {
			return [__("In force"), "red", "state,=,In force"];
		}
		if (doc.docstatus === 1 && doc.state === "Lifted") {
			return [__("Lifted"), "green", "state,=,Lifted"];
		}
		if (doc.docstatus === 2) {
			return [__("Discarded"), "gray", "docstatus,=,2"];
		}
		return [__("Draft"), "gray", "docstatus,=,0"];
	},
};
