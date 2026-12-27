"""The pay page: /lipa/<payment>. For the customer, on their phone, without signing in."""

import frappe
from frappe.utils import flt, fmt_money

from modem import payments, site

no_cache = 1

# what to tap in the M-Pesa menu, up to the number
MENU = {
	"Paybill": ("Lipa na M-PESA", "Pay Bill"),
	"Buy Goods Till": ("Lipa na M-PESA", "Buy Goods and Services"),
	"Send Money": ("Send Money",),
	"Pochi La Biashara": ("Lipa na M-PESA", "Pochi la Biashara"),
}
NUMBER_LABEL = {
	"Paybill": "Business number",
	"Buy Goods Till": "Till number",
	"Send Money": "Phone number",
	"Pochi La Biashara": "Phone number",
}


def get_context(context):
	context.no_cache = 1
	context.no_breadcrumbs = 1
	name = frappe.form_dict.get("payment")
	doc = frappe.db.exists("Modem Payment", name) and frappe.get_doc("Modem Payment", name)
	context.business = site.business_name()
	context.payment = None
	if not doc:
		frappe.local.response["http_status_code"] = 404
		return
	left = payments.to_pay(max(flt(doc.amount) - flt(doc.paid_amount), 0))
	currency = payments.currency_for(doc)
	context.payment = {
		"name": doc.name,
		"status": payments.current_status(doc),
		"description": doc.description,
		"amount": fmt_money(left or doc.amount, precision=0 if not left % 1 else 2),
		"left": left,
		"plain_amount": f"{left:.0f}",
		"currency": currency,
		"part_paid": flt(doc.paid_amount) > 0 and left > 0,
		"return_url": doc.return_url,
	}
	context.ways = [
		{
			**way,
			"menu": MENU.get(way["method"], ()),
			"number_label": NUMBER_LABEL.get(way["method"], "Number"),
		}
		for way in payments.ways_to_pay(doc)
	]
