"""Payments a customer is asked to make, and the SMS that proves they made them.

Daraja tells a site "this order was paid". Without it, the proof is the message M-Pesa sends the
business: the phone or GSM modem uploads it, and this module finds the payment it settles.

A message settles a payment when, in this order:

1. the customer typed its M-Pesa code on the pay page, and the amount is right;
2. it was paid with the payment's own account number (paybill);
3. it came from the customer's phone, for exactly the amount asked.

Anything less certain is left for a person, on the Modem page. One message settles one payment, once.

Other apps on the same site:

    from modem.payments import request_payment
    payment = request_payment(1500, phone="0712345678", reference_doctype="Order", reference_name="ORD-1")
    payment.pay_url      # send the customer here

    # hooks.py: called with the Modem Payment when it is paid, part paid or reversed
    modem_payment_changed = ["my_app.orders.on_payment"]
"""

from __future__ import annotations

import math
import re
import secrets
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import add_days, add_to_date, cint, cstr, flt, get_datetime, get_url, now_datetime

from modem import site
from modem.parsers import IN, OUT, normalize_phone
from modem.parsers.base import BANK_CREDIT, CUSTOM, RECEIVED, REVERSAL, is_masked

PAYMENT, MESSAGE = "Modem Payment", "Modem Message"
MONEY_RECEIVED = (RECEIVED, BANK_CREDIT, CUSTOM)
OPEN = ("Waiting", "Part Paid", "Expired")  # an expired one still takes money that comes late
LATE_DAYS = 7
CLOCK_SLACK = timedelta(minutes=10)  # an SMS is stamped to the minute, by another clock
# no 0/O, 1/I/L, 5/S or 8/B: the customer copies this by hand
ACCOUNT_LETTERS = "ACDEFGHJKMNPQRTUVWXYZ234679"
CODE = re.compile(r"^(?=.*[A-Z])(?=.*\d)[A-Z0-9]{10}$")


# ─── Asking ──────────────────────────────────────────────────────────────────
def request_payment(amount, **details):
	"""Ask for a payment. Details: phone, payer_name, description, reference, account_number, source,
	reference_doctype, reference_name, minutes, site, external_id, return_url."""
	details = frappe._dict(details)
	minutes = cint(details.pop("minutes", 0))
	doc = frappe.get_doc({"doctype": PAYMENT, **details, "amount": amount, "status": "Waiting"})
	if minutes:
		doc.expires_at = add_to_date(now_datetime(), minutes=min(minutes, 60 * 24 * 30))
	doc.flags.ignore_permissions = True
	doc.insert()
	return doc


def new_account_number() -> str:
	for _try in range(20):
		number = "".join(secrets.choice(ACCOUNT_LETTERS) for _i in range(6))
		if not frappe.db.exists(PAYMENT, {"account_number": number}):
			return number
	frappe.throw(_("Could not make an account number. Try again."))


def to_pay(amount) -> float:
	"""M-Pesa moves whole shillings, so an amount with cents is asked for rounded up."""
	return float(math.ceil(flt(amount, 2)))


def ways_to_pay(payment) -> list[dict]:
	"""Each number the customer can pay, as the pay page and the API show it."""
	filters = {"enabled": 1, "takes_payments": 1}
	if payment.source:
		filters["name"] = payment.source
	return [
		{
			"method": s.pay_method,
			"number": s.pay_number,
			"account": (s.pay_account or payment.account_number) if s.pay_method == "Paybill" else None,
			"name": s.pay_name,
		}
		for s in frappe.get_all(
			"Modem Source",
			filters=filters,
			fields=["pay_method", "pay_number", "pay_account", "pay_name"],
			order_by="name asc",
		)
	]


def pay_url(name: str) -> str:
	return get_url(f"/lipa/{name}")


def current_status(payment) -> str:
	"""Expired as soon as its time is up, without waiting for the scheduler to say so."""
	if (
		payment.status == "Waiting"
		and payment.expires_at
		and get_datetime(payment.expires_at) < now_datetime()
	):
		return "Expired"
	return payment.status


def expire_payments():
	for name in frappe.get_all(
		PAYMENT, filters={"status": "Waiting", "expires_at": ["<", now_datetime()]}, pluck="name", limit=500
	):
		frappe.db.set_value(PAYMENT, name, "status", "Expired")


# ─── Matching a message ──────────────────────────────────────────────────────
def settle(msg) -> str | None:
	"""Find what this message pays and mark it. Safe to run again on the same message."""
	if msg.transaction_type == REVERSAL:
		return _reversed(msg)
	if not _is_payment(msg) or msg.payment or _seen_elsewhere(msg):
		return None
	found, how = find_payment(msg)
	return attach(msg, found, how) if found else None


def _is_payment(msg) -> bool:
	return msg.direction == IN and msg.transaction_type in MONEY_RECEIVED and flt(msg.amount) > 0


def _seen_elsewhere(msg) -> bool:
	"""The same money already settled a payment through another source (the till's SMS and the bank's)."""
	return bool(msg.reference) and bool(
		frappe.db.exists(
			MESSAGE, {"reference": msg.reference, "payment": ["is", "set"], "name": ["!=", msg.name]}
		)
	)


def _open_payments(msg, **filters) -> list:
	"""Payments still open that were asked for before this message came."""
	came = get_datetime(msg.received_at or msg.transaction_date)
	rows = frappe.get_all(
		PAYMENT,
		filters={"status": ["in", OPEN], "creation": [">", add_days(came, -60)], **filters},
		fields=[
			"name",
			"amount",
			"paid_amount",
			"phone",
			"account_number",
			"creation",
			"expires_at",
			"source",
		],
		order_by="creation desc",
		limit=500,
	)
	return [
		p
		for p in rows
		if get_datetime(p.creation) - CLOCK_SLACK <= came
		and (not p.expires_at or came <= get_datetime(add_days(p.expires_at, LATE_DAYS)))
		and (not p.source or p.source == msg.source)
	]


def _exact(msg, payment) -> bool:
	left = flt(payment.amount) - flt(payment.paid_amount)
	return flt(msg.amount, 2) in (flt(left, 2), to_pay(left))


def find_payment(msg) -> tuple[str | None, str | None]:
	if msg.reference:
		claimed = [p for p in _open_payments(msg, claimed_code=msg.reference) if _exact(msg, p)]
		if len(claimed) == 1:
			return claimed[0].name, "Code"

	if account := _plain(msg.counterparty_account):
		same = [p for p in _open_payments(msg) if _plain(p.account_number) == account]
		if len(same) > 1:
			same = [p for p in same if _exact(msg, p)]
		if len(same) == 1:
			return same[0].name, "Account number"

	if msg.counterparty_phone:
		same = [
			p
			for p in _open_payments(msg, phone=["is", "set"])
			if _exact(msg, p) and same_phone(p.phone, msg.counterparty_phone)
		]
		# Someone who asked twice and paid once meant the last one. A masked number could be anyone's.
		if len(same) == 1 or (same and not is_masked(msg.counterparty_phone)):
			return same[0].name, "Phone and amount"
	return None, None


def _plain(value: str | None) -> str:
	return re.sub(r"[^A-Z0-9]", "", cstr(value).upper())


def same_phone(ours: str | None, theirs: str | None) -> bool:
	"""0712345678 and 254712345678 are one phone, and 2547******78 may be it."""
	ours, theirs = normalize_phone(ours) or "", normalize_phone(theirs) or ""
	if not ours or is_masked(ours):
		return False
	if not is_masked(theirs):
		return ours == theirs
	start, end = (
		re.match(r"^(\d*)[*xX]+(\d*)$", theirs).groups() if re.match(r"^\d*[*xX]+\d*$", theirs) else ("", "")
	)
	if start.startswith("0"):
		start = "254" + start[1:]
	return len(end) >= 2 and len(start) >= 3 and ours.startswith(start) and ours.endswith(end)


def attach(msg, payment: str, how: str) -> str:
	"""Give this message's money to a payment. The rows are locked, so two at once cannot both have it."""
	doc = frappe.get_doc(PAYMENT, payment, for_update=True)
	taken = frappe.db.get_value(MESSAGE, msg.name, "payment", for_update=True)
	if taken:
		msg.payment = taken
		return taken
	frappe.db.set_value(MESSAGE, msg.name, "payment", doc.name, update_modified=False)
	msg.payment = doc.name
	doc.update(
		{
			"matched_by": how,
			"mpesa_code": msg.reference,
			"paid_by": msg.counterparty,
			"paid_at": msg.transaction_date or msg.received_at,
		}
	)
	_recount(doc)
	return doc.name


def _reversed(msg) -> str | None:
	if msg.direction != OUT or not msg.related_reference:
		return None
	payment = frappe.db.get_value(
		MESSAGE, {"reference": msg.related_reference, "payment": ["is", "set"]}, "payment"
	)
	if payment:
		_recount(frappe.get_doc(PAYMENT, payment, for_update=True))
	return payment


def _recount(doc):
	"""What the messages say was paid, less what M-Pesa took back."""
	messages = frappe.get_all(MESSAGE, filters={"payment": doc.name}, fields=["reference", "amount"])
	taken_back = set()
	if codes := [m.reference for m in messages if m.reference]:
		taken_back = set(
			frappe.get_all(
				MESSAGE,
				filters={
					"transaction_type": REVERSAL,
					"direction": OUT,
					"related_reference": ["in", codes],
				},
				pluck="related_reference",
			)
		)
	before = (doc.status, flt(doc.paid_amount))
	doc.paid_amount = sum(flt(m.amount) for m in messages if m.reference not in taken_back)
	if doc.paid_amount >= flt(doc.amount) - 0.005:
		doc.status = "Paid"
	elif doc.paid_amount > 0:
		doc.status = "Part Paid"
	elif messages:
		doc.status = "Reversed"
	doc.flags.ignore_permissions = True
	doc.save()
	if (doc.status, flt(doc.paid_amount)) != before:
		_tell(doc, len(messages) + len(taken_back))


def _tell(doc, turn: int):
	"""Apps on this site hear at once, in this transaction; a connected site gets a signed message."""
	from modem import deliveries

	for method in frappe.get_hooks("modem_payment_changed"):
		frappe.db.savepoint("modem_hook")
		try:
			frappe.get_attr(method)(doc)
		except Exception:  # noqa: BLE001 - another app's error must not undo a payment that did arrive
			frappe.db.rollback(save_point="modem_hook")
			frappe.log_error(
				title=f"Modem: {method} failed", reference_doctype=PAYMENT, reference_name=doc.name
			)
	deliveries.payment_changed(doc, turn)
	frappe.publish_realtime("modem_payment", {"name": doc.name, "status": doc.status}, after_commit=True)


# ─── The customer types the code ─────────────────────────────────────────────
def claim(name: str, code: str) -> dict:
	"""The M-Pesa code from the customer's own SMS. Good only for a payment of this amount, unused."""
	code = _plain(code)
	if not CODE.match(code):
		return {"ok": False, "why": _("An M-Pesa code has 10 letters and numbers, like TJK1ABC2DE.")}
	payment = frappe.get_doc(PAYMENT, name)
	if payment.status in ("Paid", "Cancelled", "Reversed"):
		return {
			"ok": payment.status == "Paid",
			"why": _("This payment is {0}.").format(_(payment.status).lower()),
		}

	msg = frappe.db.get_value(
		MESSAGE,
		{
			"reference": code,
			"direction": IN,
			"transaction_type": ["in", MONEY_RECEIVED],
			"status": ["not in", ["Ignored", "Unparsed"]],
		},
	)
	if not msg:
		payment.db_set("claimed_code", code)
		return {"ok": True, "waiting": True, "why": _("Got it. Waiting for M-Pesa's message to reach us.")}

	msg = frappe.get_doc(MESSAGE, msg)
	if msg.payment:
		if msg.payment == name:
			return {"ok": True, "why": _("Payment received.")}
		return {"ok": False, "why": _("That code was already used for another payment.")}
	came = get_datetime(msg.received_at or msg.transaction_date)
	if not _exact(msg, payment) or came < get_datetime(add_days(payment.creation, -1)):
		return {"ok": False, "why": _("That code does not match this payment. Check it, or ask us for help.")}
	got = attach(msg, name, "Code")
	return {
		"ok": got == name,
		"why": _("Payment received.") if got == name else _("That code was already used."),
	}


def books_target(txn) -> frappe._dict | None:
	"""The submitted Sales Invoice or Sales Order this message pays, so its Payment Entry closes it."""
	if not txn.get("payment"):
		return None
	doctype, name = frappe.db.get_value(PAYMENT, txn.payment, ["reference_doctype", "reference_name"])
	if doctype not in ("Sales Invoice", "Sales Order") or not name:
		return None
	fields = ["name", "customer", "company", "docstatus", "currency"]
	fields += (
		["outstanding_amount", "debit_to"] if doctype == "Sales Invoice" else ["grand_total", "advance_paid"]
	)
	doc = frappe.db.get_value(doctype, name, fields, as_dict=True)
	if not doc or doc.docstatus != 1:
		return None
	doc.doctype = doctype
	doc.outstanding = flt(
		doc.outstanding_amount if doctype == "Sales Invoice" else doc.grand_total - flt(doc.advance_paid)
	)
	return doc


def currency_for(payment) -> str:
	return payment.currency or site.currency()
