"""Telling a connected site that money arrived, as Daraja's confirmation call would.

Each message is stored first and sent after, so nothing is lost when the site is down: it is tried
again for about two days. In the "Modem" format the body is signed:

    X-Modem-Signature: t=<unix time>,v1=<hex HMAC-SHA256 of "<t>.<body>" with the signing secret>
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time

import frappe
import requests
from frappe.utils import add_to_date, cint, flt, get_datetime, now_datetime

DELIVERY, SITE = "Modem Delivery", "Modem Connected Site"
EVENTS = {"Paid": "payment.paid", "Part Paid": "payment.part_paid", "Reversed": "payment.reversed"}
WAIT_MINUTES = (1, 5, 15, 60, 360, 1440, 1440)
TIMEOUT = 10


# ─── What to say ─────────────────────────────────────────────────────────────
def payment_changed(payment, turn: int):
	event = EVENTS.get(payment.status)
	if not payment.site or not event:
		return
	site = frappe.get_cached_doc(SITE, payment.site)
	if site.callback_format == "Daraja C2B":
		return  # it hears from message_received, in Safaricom's own words
	from modem.pay import as_json

	_queue(
		site,
		event,
		f"{event}:{payment.name}:{turn}",
		{"event": event, "payment": as_json(payment)},
		payment=payment.name,
	)


def message_received(msg):
	"""A payment came in: tell the sites that want every one, and Daraja-style sites their own."""
	from modem.payments import _is_payment

	if not _is_payment(msg):
		return
	asked_by = frappe.db.get_value("Modem Payment", msg.payment, "site") if msg.payment else None
	for name in frappe.get_all(SITE, filters={"enabled": 1, "callback_url": ["is", "set"]}, pluck="name"):
		site = frappe.get_cached_doc(SITE, name)
		daraja = site.callback_format == "Daraja C2B"
		if site.send == "Every payment received":
			if site.source and site.source != msg.source:
				continue
		elif not (daraja and asked_by == name):
			continue
		# the first sync of a phone brings weeks of old messages: they are not news to this site
		if get_datetime(msg.received_at) < get_datetime(site.creation):
			continue
		body = daraja_c2b(msg) if daraja else {"event": "money.received", "money": _money(msg)}
		_queue(site, "money.received", f"money:{msg.name}", body, message=msg.name, payment=msg.payment)


def _money(msg) -> dict:
	return {
		"code": msg.reference,
		"amount": flt(msg.amount, 2),
		"paid_at": str(msg.transaction_date),
		"name": msg.counterparty,
		"phone": msg.counterparty_phone,
		"account_number": msg.counterparty_account,
		"source": msg.source,
		"payment": msg.payment,
	}


def daraja_c2b(msg) -> dict:
	"""Safaricom's C2B confirmation, field for field. The balance is left out: it is nobody else's business."""
	source = frappe.get_cached_doc("Modem Source", msg.source)
	account = msg.counterparty_account
	if msg.payment:
		account = frappe.db.get_value("Modem Payment", msg.payment, "account_number") or account
	first, middle, last = _names(msg.counterparty)
	return {
		"TransactionType": "Pay Bill" if source.pay_method == "Paybill" else "Buy Goods",
		"TransID": msg.reference,
		"TransTime": get_datetime(msg.transaction_date).strftime("%Y%m%d%H%M%S"),
		"TransAmount": f"{flt(msg.amount):.2f}",
		"BusinessShortCode": source.pay_number or "",
		"BillRefNumber": account or "",
		"InvoiceNumber": "",
		"OrgAccountBalance": "",
		"ThirdPartyTransID": "",
		"MSISDN": msg.counterparty_phone or "",
		"FirstName": first,
		"MiddleName": middle,
		"LastName": last,
	}


def _names(full: str | None) -> tuple[str, str, str]:
	parts = (full or "").split()
	if len(parts) < 2:
		return (parts[0] if parts else ""), "", ""
	return parts[0], " ".join(parts[1:-1]), parts[-1]


# ─── Sending it ──────────────────────────────────────────────────────────────
def _queue(site, event: str, key: str, body: dict, **links):
	if not site.enabled or not site.callback_url:
		return
	key = f"{site.name}:{key}"[:140]
	if frappe.db.exists(DELIVERY, {"event_key": key}):
		return
	doc = frappe.get_doc(
		{
			"doctype": DELIVERY,
			"site": site.name,
			"event": event,
			"event_key": key,
			"payload": json.dumps(body, separators=(",", ":"), default=str),
			"next_try": now_datetime(),
			**links,
		}
	)
	doc.insert(ignore_permissions=True)
	frappe.enqueue(
		"modem.deliveries.send", queue="short", name=doc.name, enqueue_after_commit=True, timeout=60
	)


def signature(secret: str, body: str, at: int) -> str:
	return hmac.new(secret.encode(), f"{at}.{body}".encode(), hashlib.sha256).hexdigest()


def send(name: str) -> str:
	doc = frappe.get_doc(DELIVERY, name, for_update=True)
	if doc.status != "Waiting":
		return doc.status
	site = frappe.get_doc(SITE, doc.site)
	at = int(time.time())
	headers = {"Content-Type": "application/json", "User-Agent": "Modem", "X-Modem-Event": doc.event}
	if secret := site.get_password("callback_secret", raise_exception=False):
		headers["X-Modem-Signature"] = f"t={at},v1={signature(secret, doc.payload, at)}"
	try:
		answer = requests.post(
			site.callback_url,
			data=doc.payload.encode(),
			headers=headers,
			timeout=TIMEOUT,
			allow_redirects=False,
		)
		delivered = 200 <= answer.status_code < 300
		doc.answer = f"{answer.status_code} {answer.text[:300]}"
	except requests.RequestException as e:
		delivered = False
		doc.answer = f"{type(e).__name__}: could not reach {site.callback_url}"[:400]
	doc.attempts = cint(doc.attempts) + 1
	if delivered:
		doc.status, doc.next_try = "Delivered", None
	elif doc.attempts > len(WAIT_MINUTES):
		doc.status, doc.next_try = "Failed", None
	else:
		doc.next_try = add_to_date(now_datetime(), minutes=WAIT_MINUTES[doc.attempts - 1])
	doc.save(ignore_permissions=True)
	return doc.status


def send_waiting():
	"""Every minute: what was not delivered and is due again."""
	for name in frappe.get_all(
		DELIVERY,
		filters={"status": "Waiting", "next_try": ["<=", now_datetime()]},
		pluck="name",
		order_by="next_try asc",
		limit=50,
	):
		send(name)
		frappe.db.commit()
