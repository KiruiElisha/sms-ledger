// Copyright (c) 2026, Sol and contributors
// For license information, please see license.txt

frappe.ui.form.on("Modem Settings", {
	refresh(frm) {
		// without ERPNext there are no accounts to record in
		frm.toggle_display("post_to_accounts", !!frappe.boot.versions?.erpnext);
		frm.toggle_display("books_section", !!frappe.boot.versions?.erpnext);
		frm.add_custom_button(__("Open Modem"), () => frappe.set_route("modem-money"));
		if (frm.doc.post_to_accounts && frm.doc.record_bank_transactions) {
			frm.add_custom_button(__("Record Past Messages"), () => {
				frappe.prompt(
					{
						fieldname: "from_date",
						fieldtype: "Date",
						label: __("Messages posted from"),
						reqd: 1,
						default: frappe.datetime.month_start(),
						description: __("Makes a Bank Transaction for each message posted before recording was on, reconciled to its entry. Up to 2,000 at a time."),
					},
					(v) =>
						frappe.call({
							method: "modem.desk.backfill",
							args: { from_date: v.from_date },
							freeze: true,
							freeze_message: __("Recording..."),
						}).then((r) => {
							const res = r.message || {};
							frappe.msgprint(__("Recorded {0}, failed {1}, still to do {2}.", [res.recorded, res.failed, res.remaining]));
						}),
					__("Record Past Messages")
				);
			});
		}
	},
});
