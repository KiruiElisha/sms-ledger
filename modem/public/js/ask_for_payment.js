// Sales Invoice and Sales Order: ask the customer to pay it with M-Pesa.
(() => {
	const form = {
		refresh(frm) {
			const invoice = frm.doctype === "Sales Invoice";
			const due = invoice ? frm.doc.outstanding_amount : frm.doc.grand_total - (frm.doc.advance_paid || 0);
			if (frm.doc.docstatus !== 1 || due <= 0 || frm.doc.currency !== "KES" || !frappe.model.can_create("Modem Payment")) return;
			frm.add_custom_button(__("M-Pesa Payment"), () => {
				const d = new frappe.ui.Dialog({
					title: __("Ask for an M-Pesa payment"),
					fields: [
						{ fieldname: "amount", fieldtype: "Currency", label: __("Amount"), reqd: 1, default: due },
						{ fieldname: "phone", fieldtype: "Data", label: __("Phone they will pay from"), default: frm.doc.contact_mobile },
					],
					primary_action_label: __("Ask for a payment"),
					primary_action: (v) =>
						frappe.call("modem.desk.ask", {
							...v,
							payer_name: frm.doc.customer_name,
							description: frm.doc.name,
							reference_doctype: frm.doctype,
							reference_name: frm.doc.name,
						}).then((r) => {
							d.hide();
							frappe.utils.copy_to_clipboard(r.message.pay_url, __("Payment link copied. Send it to the customer."));
						}),
				});
				d.show();
			}, __("Create"));
		},
	};
	["Sales Invoice", "Sales Order"].forEach((dt) => frappe.ui.form.on(dt, form));
})();
