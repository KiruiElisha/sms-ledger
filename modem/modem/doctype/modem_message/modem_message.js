// Copyright (c) 2026, Sol and contributors
// For license information, please see license.txt

frappe.ui.form.on("Modem Message", {
	refresh(frm) {
		frm.disable_save();
		if (frm.doc.use_manual_values) frm.enable_save();

		const done = ["Posted", "Linked", "Matched"].includes(frm.doc.status);
		if (["Unmatched", "Parsed", "Failed"].includes(frm.doc.status) && frm.doc.amount) {
			frm.add_custom_button(__("Match an Entry"), () => modem_match(frm), __("Actions"));
			frm.add_custom_button(__("Set Aside"), () =>
				frappe.call("modem.desk.ignore", { name: frm.doc.name }).then(() => frm.reload_doc()), __("Actions"));
		}
		const label = done ? __("Re-process") : frm.doc.status === "Unmatched" ? __("Create Entry") : __("Process");
		frm.add_custom_button(label, () => {
			const run = () =>
				frappe.call({
					method: "modem.api.reprocess",
					args: { name: frm.doc.name },
					freeze: true,
					freeze_message: __("Processing..."),
				}).then((r) => {
					const res = r.message || {};
					frappe.show_alert({
						message: __("Status: {0}", [res.status]),
						indicator: res.status === "Failed" ? "red" : "green",
					});
					frm.reload_doc();
				});
			if (done) {
				frappe.confirm(
					__("Entries already made for this message will be cancelled and posted again. Continue?"),
					run
				);
			} else {
				run();
			}
		});

		["journal_entry", "payment_entry", "charges_entry"].forEach((f) => {
			if (frm.doc[f]) {
				const doctype = f === "payment_entry" ? "Payment Entry" : "Journal Entry";
				frm.add_custom_button(frm.fields_dict[f].df.label, () =>
					frappe.set_route("Form", doctype, frm.doc[f]), __("View"));
			}
		});
		if (frm.doc.bank_transaction) {
			frm.add_custom_button(__("Bank Transaction"), () =>
				frappe.set_route("Form", "Bank Transaction", frm.doc.bank_transaction), __("View"));
		}
		if (frm.doc.matched_voucher) {
			frm.add_custom_button(__("Matched Entry"), () =>
				frappe.set_route("Form", frm.doc.matched_voucher_type, frm.doc.matched_voucher), __("View"));
		}
		if (frm.doc.party) {
			frm.add_custom_button(__("Party"), () =>
				frappe.set_route("Form", frm.doc.party_type, frm.doc.party), __("View"));
		}
	},

	use_manual_values(frm) {
		if (frm.doc.use_manual_values) frm.enable_save();
	},
});

function modem_match(frm) {
	frappe.call("modem.desk.match_candidates", { name: frm.doc.name }).then((r) => {
		const found = r.message || [];
		if (!found.length) {
			frappe.msgprint(__("No uncleared Payment Entry or Journal Entry for this amount on this account near this date."));
			return;
		}
		const d = new frappe.ui.Dialog({
			title: __("Match an Entry"),
			fields: [
				{
					fieldname: "pick",
					fieldtype: "Select",
					label: __("Entry"),
					reqd: 1,
					options: found.map((c) => ({
						value: `${c.doctype}::${c.name}`,
						label: `${c.name} (${frappe.datetime.str_to_user(c.date)}${c.reference ? ", " + c.reference : ""}${c.party_name ? ", " + c.party_name : ""})`,
					})),
					default: `${found[0].doctype}::${found[0].name}`,
				},
			],
			primary_action_label: __("Match"),
			primary_action(values) {
				const [voucher_type, voucher] = values.pick.split("::");
				frappe.call("modem.desk.match", { name: frm.doc.name, voucher_type, voucher }).then(() => {
					d.hide();
					frm.reload_doc();
				});
			},
		});
		d.show();
	});
}
