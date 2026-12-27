// Copyright (c) 2026, Sol and contributors
// For license information, please see license.txt

frappe.ui.form.on("Modem Connected Site", {
	refresh(frm) {
		if (frm.is_new()) return;
		frm.add_custom_button(__("Make a New Key"), () =>
			frappe.confirm(__("The key {0} uses now stops working at once. Continue?", [frm.doc.name]), () =>
				frappe.call("modem.desk.new_site_key", { name: frm.doc.name }).then((r) => {
					frm.reload_doc();
					frappe.msgprint({
						title: __("New key"),
						message: `<p>${__("Copy it now. It is not shown again.")}</p><code>${frappe.utils.escape_html(r.message.key)}</code>`,
					});
				})
			)
		);
		frm.add_custom_button(__("Deliveries"), () =>
			frappe.set_route("List", "Modem Delivery", { site: frm.doc.name }));
	},
});
