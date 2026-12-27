"""The payments API for any website, and what the public pay page calls.

A connected site sends its key in the X-Modem-Key header:

POST /api/method/modem.pay.create   {"amount": 1500, "id": "order-77", "phone": "0712345678",
                                     "description": "Order 77", "return_url": "https://shop.example.com/done"}
GET  /api/method/modem.pay.status?payment=<id>      (or ?id=order-77)
POST /api/method/modem.pay.claim    {"payment": "<id>", "code": "TJK1ABC2DE"}
POST /api/method/modem.pay.cancel   {"payment": "<id>"}

The pay page (/lipa/<payment>) needs no key: knowing the payment's address is enough to look at it
and to type a code, and it never shows who paid.
"""

from __future__ import annotations

import hashlib
from urllib.parse import urlparse

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import cstr, flt

from modem import payments
from modem.payments import PAYMENT

SITE = "Modem Connected Site"
CODES_PER_PAYMENT = 8


class Refused(Exception):
	def __init__(self, why: str, status: int = 400):
		super().__init__(why)
		self.status = status


def hash_key(key: str) -> str:
	return hashlib.sha256(key.encode()).hexdigest()


def _for_site(fn):
	"""Runs for the site whose key came with the request; says no in plain JSON."""

	# not functools.wraps: Frappe drops every argument the wrapped function does not name
	def inner(**kwargs):
		kwargs.pop("cmd", None)
		try:
			key = frappe.get_request_header("X-Modem-Key") or ""
			name = key and frappe.db.get_value(SITE, {"key_hash": hash_key(key), "enabled": 1})
			if not name:
				raise Refused("Unknown or disabled key. Send it in the X-Modem-Key header.", 401)
			return fn(frappe.get_cached_doc(SITE, name), frappe._dict(kwargs))
		except Refused as e:
			frappe.local.response["http_status_code"] = e.status
			return {"error": str(e)}

	inner.__name__, inner.__module__, inner.__doc__ = fn.__name__, fn.__module__, fn.__doc__
	return inner


def as_json(doc) -> dict:
	return {
		"payment": doc.name,
		"id": doc.external_id,
		"status": payments.current_status(doc).lower().replace(" ", "_"),
		"amount": flt(doc.amount, 2),
		"to_pay": payments.to_pay(flt(doc.amount) - flt(doc.paid_amount)),
		"paid_amount": flt(doc.paid_amount, 2),
		"currency": payments.currency_for(doc),
		"description": doc.description,
		"reference": doc.reference,
		"account_number": doc.account_number,
		"code": doc.mpesa_code,
		"paid_by": doc.paid_by,
		"paid_at": cstr(doc.paid_at) or None,
		"expires_at": cstr(doc.expires_at) or None,
		"pay_url": payments.pay_url(doc.name),
		"pay_to": payments.ways_to_pay(doc),
	}


def _same_site(url: str | None, site) -> str | None:
	"""Customers are only ever sent back to the site that asked."""
	if not url:
		return None
	there, home = urlparse(cstr(url)), urlparse(site.site_url or "")
	if there.scheme not in ("http", "https") or not home.netloc or there.netloc != home.netloc:
		raise Refused("return_url must be on the website set for this key.")
	return url


def _find(site, data):
	filters = {"site": site.name}
	if data.payment:
		filters["name"] = cstr(data.payment)
	elif data.id:
		filters["external_id"] = cstr(data.id)
	else:
		raise Refused("Send payment (Modem's) or id (yours).")
	name = frappe.db.get_value(PAYMENT, filters)
	if not name:
		raise Refused("No such payment.", 404)
	return frappe.get_doc(PAYMENT, name)


@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep
@rate_limit(limit=300, seconds=60)
@_for_site
def create(site, data):
	"""Ask for a payment. Sending the same id again gives back the same payment, not a second one."""
	amount = flt(data.amount, 2)
	if amount <= 0:
		raise Refused("amount must be more than 0.")
	external_id = cstr(data.id).strip()[:100] or None
	key = f"{site.name}:{external_id}" if external_id else None
	if key and (existing := frappe.db.get_value(PAYMENT, {"site_key": key})):
		doc = frappe.get_doc(PAYMENT, existing)
		if flt(doc.amount, 2) != amount:
			raise Refused("That id was already used for a payment of another amount.", 409)
		return as_json(doc)
	try:
		doc = payments.request_payment(
			amount,
			site=site.name,
			external_id=external_id,
			site_key=key,
			phone=cstr(data.phone)[:20] or None,
			payer_name=cstr(data.name)[:140] or None,
			description=cstr(data.description)[:140] or None,
			reference=cstr(data.reference)[:140] or None,
			account_number=cstr(data.account_number)[:20] or None,
			return_url=_same_site(data.return_url, site),
			minutes=data.minutes,
		)
	except frappe.UniqueValidationError:
		raise Refused("That id is being used by another request. Try again.", 409) from None
	except frappe.ValidationError as e:
		frappe.clear_messages()
		raise Refused(cstr(e)) from None
	return as_json(doc)


@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep
@rate_limit(limit=600, seconds=60)
@_for_site
def status(site, data):
	return as_json(_find(site, data))


@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep
@rate_limit(limit=300, seconds=60)
@_for_site
def claim(site, data):
	doc = _find(site, data)
	_count_code(doc.name)
	result = payments.claim(doc.name, cstr(data.code))
	return {**result, "payment": as_json(frappe.get_doc(PAYMENT, doc.name))}


@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep
@rate_limit(limit=300, seconds=60)
@_for_site
def cancel(site, data):
	doc = _find(site, data)
	cancel_payment(doc)
	return as_json(doc)


def cancel_payment(doc):
	if doc.status not in ("Waiting", "Expired"):
		raise Refused(f"This payment is {doc.status.lower()}, so it cannot be cancelled.", 409)
	doc.status = "Cancelled"
	doc.save(ignore_permissions=True)


# ─── The pay page ────────────────────────────────────────────────────────────
def _count_code(name: str):
	"""A few tries for each payment, however many addresses they come from."""
	key = frappe.cache.make_key(f"modem_code_tries:{name}")
	tries = frappe.cache.incr(key)
	if tries == 1:
		frappe.cache.expire(key, 3600)
	if tries > CODES_PER_PAYMENT:
		raise Refused(_("Too many tries. Wait an hour, or ask us for help."), 429)


@frappe.whitelist(allow_guest=True, methods=["GET"])  # nosemgrep
@rate_limit(limit=900, seconds=60)  # a mobile network puts many customers behind one address
def look(payment: str):
	"""What the open pay page asks every few seconds. Nothing about who paid."""
	doc = frappe.db.get_value(
		PAYMENT, cstr(payment), ["status", "expires_at", "amount", "paid_amount"], as_dict=True
	)
	if not doc:
		return {"status": "Unknown"}
	return {
		"status": payments.current_status(doc),
		"left": payments.to_pay(max(flt(doc.amount) - flt(doc.paid_amount), 0)),
	}


@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep
@rate_limit(limit=60, seconds=3600)
def enter_code(payment: str, code: str):
	if not frappe.db.exists(PAYMENT, cstr(payment)):
		return {"ok": False, "why": _("No such payment.")}
	try:
		_count_code(cstr(payment))
	except Refused as e:
		return {"ok": False, "why": str(e)}
	return payments.claim(cstr(payment), cstr(code))
