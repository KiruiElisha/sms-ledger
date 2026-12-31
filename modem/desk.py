"""The Modem page in the desk: the money, the payments asked for, and connecting phones and websites.

GET  modem.desk.overview          {days}
GET  modem.desk.feed              {tab, source, start}
GET  modem.desk.match_candidates  {name}
POST modem.desk.match             {name, voucher_type, voucher}
POST modem.desk.create_entry      {name}
POST modem.desk.ignore            {name}
POST modem.desk.backfill          {from_date}

GET  modem.desk.payment_feed      {tab, start, search}
POST modem.desk.ask               {amount, phone, payer_name, description}
POST modem.desk.cancel_payment    {name}
GET  modem.desk.open_payments     {message}
POST modem.desk.give              {message, payment}
GET  modem.desk.connections
POST modem.desk.save_source       {name, enabled, takes_payments, pay_method, ...}
POST modem.desk.connect_phone     {label}
POST modem.desk.connect_site      {site_name, site_url, callback_url, send, callback_format}
POST modem.desk.new_site_key      {name}
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import add_days, cint, cstr, flt, getdate, nowdate

from modem import bank, payments, site
from modem.api import checkins
from modem.install import DEVICE_ROLE
from modem.pay import Refused
from modem.pay import cancel_payment as _cancel_payment
from modem.posting import DONE, KEPT, _save, process_transaction

PAY_FIELDS = ["takes_payments", "pay_method", "pay_number", "pay_name", "pay_account"]
ATTENTION = ("Unmatched", "Failed", "Unparsed")
TABS = {
	"attention": {"status": ["in", ATTENTION]},
	"matched": {"status": "Matched"},
	"received": {"direction": "In", "status": ["not in", ["Ignored", "Unparsed"]]},
	"posted": {"status": ["in", ["Posted", "Linked", KEPT]]},
	"ignored": {"status": "Ignored"},
	"all": {},
}
FEED_FIELDS = [
	"name",
	"source",
	"status",
	"direction",
	"transaction_type",
	"amount",
	"charges",
	"counterparty",
	"reference",
	"transaction_date",
	"party_type",
	"party",
	"offset_account",
	"is_transfer",
	"error",
	"message",
	"bank_transaction",
	"matched_voucher_type",
	"matched_voucher",
	"journal_entry",
	"payment_entry",
	"device_id",
	"line_number",
	"payment",
	"balance",
	"sender",
]


def _can_read():
	frappe.has_permission("Modem Message", "read", throw=True)


def _can_write(name: str | None = None):
	frappe.has_permission("Modem Message", "write", doc=name, throw=True)


@frappe.whitelist(methods=["GET"])
def overview(days: int = 30) -> dict:
	"""Totals for today and the last `days` days, per-source balances, and what needs a person."""
	_can_read()
	days = min(max(cint(days) or 30, 1), 366)
	today = getdate(nowdate())
	since = add_days(today, -(days - 1))
	rows = frappe.get_all(
		"Modem Message",
		filters={
			"status": ["in", ["Posted", "Matched", "Linked", KEPT]],
			"transaction_date": [">=", since],
		},
		fields=["direction", "amount", "charges", "is_transfer", "status", "transaction_date", "source"],
	)

	def totals(subset):
		counted = [r for r in subset if r.status != "Linked" and not r.is_transfer]
		money_in = sum(flt(r.amount) for r in counted if r.direction == "In")
		money_out = sum(flt(r.amount) for r in counted if r.direction == "Out")
		return {
			"in": money_in,
			"out": money_out,
			"charges": sum(flt(r.charges) for r in subset),
			"count": len(counted),
		}

	daily = {str(add_days(since, i)): {"in": 0.0, "out": 0.0} for i in range(days)}
	for r in rows:
		day = str(getdate(r.transaction_date))
		if day in daily and r.status != "Linked" and not r.is_transfer:
			daily[day]["in" if r.direction == "In" else "out"] += flt(r.amount)

	statuses = dict(
		frappe.db.sql(
			"select status, count(*) from `tabModem Message` where transaction_date >= %s group by status",
			since,
		)
	)
	settings = frappe.get_cached_doc("Modem Settings")
	return {
		"currency": site.currency(settings),
		"erpnext": site.has_erpnext(),
		"accounts": site.posts_to_accounts(settings),
		"payments": _payment_totals(today),
		"company": settings.company,
		"enabled": cint(settings.enabled),
		"recording": cint(settings.get("record_bank_transactions")),
		"auto_reconcile": cint(settings.get("auto_reconcile")),
		"auto_post": cint(settings.auto_post),
		"days": days,
		"today": totals([r for r in rows if getdate(r.transaction_date) == today]),
		"period": totals(rows),
		"daily": [{"date": d, **v} for d, v in daily.items()],
		"statuses": statuses,
		"attention": frappe.db.count("Modem Message", {"status": ["in", ATTENTION]}),
		"sources": _sources(since),
		"devices": _devices(),
	}


def _payment_totals(today) -> dict:
	paid = frappe.get_all(
		"Modem Payment", filters={"status": "Paid", "paid_at": [">=", today]}, fields=["paid_amount"]
	)
	return {
		"waiting": frappe.db.count("Modem Payment", {"status": ["in", ["Waiting", "Part Paid"]]}),
		"paid_today": len(paid),
		"paid_today_amount": sum(flt(p.paid_amount) for p in paid),
	}


def _sources(since) -> list[dict]:
	out = []
	books = site.posts_to_accounts() and frappe.has_permission("GL Entry", "read")
	if books:
		from erpnext.accounts.utils import get_balance_on
	for src in frappe.get_all(
		"Modem Source",
		fields=["name", "enabled", "account", "bank_account", "parser", *PAY_FIELDS],
		order_by="enabled desc, name asc",
	):
		latest = frappe.get_all(
			"Modem Message",
			filters={"source": src.name},
			# an empty wallet says so; a message without a balance only looks like zero
			or_filters=[["balance", ">", 0], ["message", "like", "%balance is Ksh0.0%"]],
			fields=["balance", "transaction_date"],
			order_by="transaction_date desc",
			limit=1,
		)
		last_seen = frappe.db.sql(
			"select max(received_at) from `tabModem Message` where source = %s", src.name
		)[0][0]
		if books and src.account:
			src["book_balance"] = flt(get_balance_on(src.account))
		out.append(
			{
				**src,
				"balance": flt(latest[0].balance) if latest else None,
				"balance_at": str(latest[0].transaction_date) if latest else None,
				"last_seen": str(last_seen) if last_seen else None,
				"attention": frappe.db.count(
					"Modem Message", {"source": src.name, "status": ["in", ATTENTION]}
				),
				"recent": frappe.db.count(
					"Modem Message", {"source": src.name, "transaction_date": [">=", since]}
				),
			}
		)
	return out


def _devices() -> list[dict]:
	"""Phones and modems that have sent messages, newest first."""
	rows = frappe.db.sql(
		"""select device_id, max(received_at) as last_seen, count(*) as messages
		from `tabModem Message` where ifnull(device_id, '') != ''
		group by device_id order by last_seen desc limit 20""",
		as_dict=True,
	)
	return [{**r, "last_seen": str(r.last_seen) if r.last_seen else None} for r in rows]


# ─── Payments ────────────────────────────────────────────────────────────────
PAYMENT_TABS = {
	"waiting": {"status": ["in", ["Waiting", "Part Paid"]]},
	"paid": {"status": "Paid"},
	"other": {"status": ["in", ["Expired", "Cancelled", "Reversed"]]},
	"all": {},
}


def _payment_row(p) -> dict:
	return {
		**{k: p.get(k) for k in PAYMENT_FIELDS},
		"status": payments.current_status(p),
		"pay_url": payments.pay_url(p.name),
	}


PAYMENT_FIELDS = [
	"name",
	"status",
	"amount",
	"paid_amount",
	"currency",
	"description",
	"reference",
	"phone",
	"payer_name",
	"account_number",
	"expires_at",
	"paid_at",
	"mpesa_code",
	"paid_by",
	"matched_by",
	"claimed_code",
	"site",
	"reference_doctype",
	"reference_name",
	"creation",
]


@frappe.whitelist(methods=["GET"])
def payment_feed(tab: str = "waiting", start: int = 0, search: str | None = None) -> list[dict]:
	frappe.has_permission("Modem Payment", "read", throw=True)
	or_filters = None
	if search:
		like = f"%{search.strip()}%"
		names = ("description", "reference", "phone", "payer_name", "account_number", "mpesa_code", "paid_by")
		or_filters = {field: ["like", like] for field in names}
	rows = frappe.get_list(
		"Modem Payment",
		filters=PAYMENT_TABS.get(tab) or {},
		or_filters=or_filters,
		fields=PAYMENT_FIELDS,
		order_by="creation desc",
		start=cint(start),
		page_length=50,
	)
	return [_payment_row(p) for p in rows]


@frappe.whitelist(methods=["POST"])
def ask(
	amount: float,
	phone: str | None = None,
	payer_name: str | None = None,
	description: str | None = None,
	reference_doctype: str | None = None,
	reference_name: str | None = None,
) -> dict:
	frappe.has_permission("Modem Payment", "create", throw=True)
	if reference_doctype:
		frappe.has_permission(reference_doctype, "read", doc=reference_name, throw=True)
	doc = payments.request_payment(
		flt(amount),
		phone=phone,
		payer_name=payer_name,
		description=description,
		reference_doctype=reference_doctype,
		reference_name=reference_name,
	)
	return _payment_row(doc)


@frappe.whitelist(methods=["POST"])
def cancel_payment(name: str) -> dict:
	# whoever may ask for a payment may take the request back; money already in cannot be cancelled
	frappe.has_permission("Modem Payment", "create", throw=True)
	doc = frappe.get_doc("Modem Payment", name)
	try:
		_cancel_payment(doc)
	except Refused as e:
		frappe.throw(str(e))
	return _payment_row(doc)


@frappe.whitelist(methods=["GET"])
def open_payments(message: str) -> list[dict]:
	"""Payments still waiting that a person could give this money to, the same amount first."""
	_can_read()
	msg = frappe.get_doc("Modem Message", message)
	rows = frappe.get_all(
		"Modem Payment",
		filters={"status": ["in", payments.OPEN]},
		fields=PAYMENT_FIELDS,
		order_by="creation desc",
		limit=100,
	)
	rows.sort(key=lambda p: abs(flt(p.amount) - flt(p.paid_amount) - flt(msg.amount)))
	return [_payment_row(p) for p in rows[:20]]


@frappe.whitelist(methods=["POST"])
def give(message: str, payment: str) -> dict:
	"""A person says which payment this money is for."""
	_can_write(message)
	msg = frappe.get_doc("Modem Message", message)
	if not payments._is_payment(msg) or msg.status in ("Ignored", "Unparsed"):
		frappe.throw(_("This message is not money received."))
	if msg.payment:
		frappe.throw(_("This money already settled another payment."))
	if frappe.db.get_value("Modem Payment", payment, "status") not in payments.OPEN:
		frappe.throw(_("That payment is no longer waiting."))
	payments.attach(msg, payment, f"By {frappe.session.user}"[:140])
	return _payment_row(frappe.get_doc("Modem Payment", payment))


# ─── Connecting ──────────────────────────────────────────────────────────────
@frappe.whitelist(methods=["GET"])
def connections() -> dict:
	_can_read()
	manager = "System Manager" in frappe.get_roles()
	return {
		"manager": manager,
		"site_url": frappe.utils.get_url(),
		"business_name": site.business_name(),
		"sources": frappe.get_all(
			"Modem Source",
			fields=["name", "enabled", "parser", "line_number", *PAY_FIELDS],
			order_by="enabled desc, name asc",
		),
		"phones": _phones(),
		"sites": frappe.get_all(
			"Modem Connected Site",
			fields=["name", "enabled", "site_url", "callback_url", "send", "callback_format", "key_hint"],
			order_by="creation asc",
		)
		if manager
		else [],
	}


def _phones() -> list[dict]:
	"""Each device's user, and when it last asked for its settings (every 15 minutes when it is well)."""
	users = frappe.get_all("Has Role", filters={"role": DEVICE_ROLE, "parenttype": "User"}, pluck="parent")
	seen = checkins()
	rows = frappe.get_all(
		"User",
		filters={"name": ["in", users or [""]], "enabled": 1},
		fields=["name", "full_name", "last_active"],
	)
	return [
		{"user": u.name, "label": u.full_name, "last_seen": seen.get(u.name) or cstr(u.last_active) or None}
		for u in rows
	]


@frappe.whitelist(methods=["POST"])
def save_source(
	name: str,
	enabled: int = 1,
	takes_payments: int = 0,
	pay_method: str | None = None,
	pay_number: str | None = None,
	pay_name: str | None = None,
	pay_account: str | None = None,
	line_number: str | None = None,
) -> dict:
	doc = frappe.get_doc("Modem Source", name)
	doc.check_permission("write")
	doc.update(
		{
			"enabled": cint(enabled),
			"takes_payments": cint(takes_payments),
			"pay_method": pay_method,
			"pay_number": pay_number,
			"pay_name": pay_name,
			"pay_account": pay_account,
		}
	)
	if line_number is not None:  # an older page does not send it
		doc.line_number = line_number
	doc.save()
	return {"name": doc.name}


@frappe.whitelist(methods=["POST"])
def connect_phone(label: str) -> dict:
	"""A user that can only send messages, and the key and secret to type into the phone. Shown once."""
	frappe.only_for("System Manager")
	label = (label or "").strip()[:60] or _("Phone")
	secret = frappe.generate_hash(length=32)
	user = frappe.get_doc(
		{
			"doctype": "User",
			"email": f"modem-{frappe.generate_hash(length=8)}@phones.example.com",
			"first_name": label,
			"send_welcome_email": 0,
			"api_key": frappe.generate_hash(length=20),
			"api_secret": secret,
			"roles": [{"role": DEVICE_ROLE}],
		}
	)
	user.flags.no_welcome_mail = True
	user.insert(ignore_permissions=True)
	return {"label": label, "address": frappe.utils.get_url(), "key": user.api_key, "secret": secret}


@frappe.whitelist(methods=["POST"])
def connect_site(
	site_name: str,
	site_url: str | None = None,
	callback_url: str | None = None,
	send: str | None = None,
	callback_format: str | None = None,
) -> dict:
	"""A website that may ask for payments, with its key and signing secret. Shown once."""
	frappe.only_for("System Manager")
	doc = frappe.get_doc(
		{
			"doctype": "Modem Connected Site",
			"site_name": site_name,
			"site_url": site_url,
			"callback_url": callback_url,
			"send": send or "Payments it asked for",
			"callback_format": callback_format or "Modem",
		}
	)
	key = doc.new_key()
	doc.insert()
	secret = doc.get_password("callback_secret", raise_exception=False) if doc.callback_url else None
	return {"name": doc.name, "key": key, "secret": secret, "address": frappe.utils.get_url()}


@frappe.whitelist(methods=["POST"])
def new_site_key(name: str) -> dict:
	frappe.only_for("System Manager")
	doc = frappe.get_doc("Modem Connected Site", name)
	key = doc.new_key()
	doc.save()
	return {"name": doc.name, "key": key, "secret": None, "address": frappe.utils.get_url()}


@frappe.whitelist(methods=["GET"])
def feed(tab: str = "attention", source: str | None = None, start: int = 0, search: str | None = None):
	_can_read()
	filters = dict(TABS.get(tab) or {})
	if source:
		filters["source"] = source
	or_filters = None
	if search:
		like = f"%{search.strip()}%"
		or_filters = {"counterparty": ["like", like], "reference": ["like", like], "message": ["like", like]}
	return frappe.get_all(
		"Modem Message",
		filters=filters,
		or_filters=or_filters,
		fields=FEED_FIELDS,
		order_by="transaction_date desc, creation desc",
		start=cint(start),
		page_length=50,
	)


def _context(name: str):
	msg = frappe.get_doc("Modem Message", name)
	source = frappe.get_cached_doc("Modem Source", msg.source)
	settings = frappe.get_cached_doc("Modem Settings")
	return msg, source, settings


@frappe.whitelist(methods=["GET"])
def match_candidates(name: str) -> list[dict]:
	"""Entries in the books that could be this message's money, best first."""
	_can_read()
	msg, source, settings = _context(name)
	if not site.posts_to_accounts(settings):
		return []
	found = bank.candidates(msg, source, settings)
	return [{**c, "date": str(c["date"])} for c in found[:20]]


@frappe.whitelist(methods=["POST"])
def match(name: str, voucher_type: str, voucher: str) -> dict:
	"""Reconcile the message to an entry a person picked."""
	_can_write(name)
	if voucher_type not in ("Payment Entry", "Journal Entry"):
		frappe.throw(_("Pick a Payment Entry or a Journal Entry."))
	frappe.has_permission(voucher_type, "read", doc=voucher, throw=True)
	msg, source, settings = _context(name)
	if msg.status in DONE:
		frappe.throw(_("{0} is already {1}. Re-process it first.").format(name, msg.status))
	if not any(
		c["doctype"] == voucher_type and c["name"] == voucher for c in bank.candidates(msg, source, settings)
	):
		frappe.throw(
			_("{0} {1} is not an uncleared entry for this amount on {2}.").format(
				voucher_type, voucher, source.account
			)
		)
	bank.match(msg, source, settings, {"doctype": voucher_type, "name": voucher})
	_save(msg)
	return {"status": msg.status, "bank_transaction": msg.bank_transaction}


@frappe.whitelist(methods=["POST"])
def create_entry(name: str) -> dict:
	"""Post the message's own Payment Entry or Journal Entry and reconcile it."""
	_can_write(name)
	msg = process_transaction(name, force=True)
	return {"status": msg.status if msg else None, "error": msg.error if msg else None}


@frappe.whitelist(methods=["POST"])
def ignore(name: str) -> dict:
	"""Not money to record (a duplicate alert, a personal transfer): set it aside."""
	_can_write(name)
	msg = frappe.get_doc("Modem Message", name)
	if msg.status in DONE:
		frappe.throw(_("{0} is already {1}. Re-process it first.").format(name, msg.status))
	bank.cancel(msg)
	msg.status = "Ignored"
	msg.error = _("Set aside by {0}").format(frappe.session.user)
	_save(msg)
	return {"status": msg.status}


@frappe.whitelist(methods=["POST"])
def backfill(from_date: str) -> dict:
	"""Bank Transactions for messages posted before recording was turned on."""
	frappe.only_for(("Accounts Manager", "System Manager"))
	return bank.backfill(getdate(from_date))
