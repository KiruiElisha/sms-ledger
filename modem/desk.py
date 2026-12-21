"""The Modem page in the desk: today's money, each account's balance, and the messages to deal with.

GET  modem.desk.overview          {days}
GET  modem.desk.feed              {tab, source, start}
GET  modem.desk.match_candidates  {name}
POST modem.desk.match             {name, voucher_type, voucher}
POST modem.desk.create_entry      {name}
POST modem.desk.ignore            {name}
POST modem.desk.backfill          {from_date}
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, nowdate

from modem import bank
from modem.posting import DONE, _save, process_transaction

ATTENTION = ("Unmatched", "Failed", "Unparsed")
TABS = {
	"attention": {"status": ["in", ATTENTION]},
	"matched": {"status": "Matched"},
	"posted": {"status": ["in", ["Posted", "Linked"]]},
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
			"status": ["in", ["Posted", "Matched", "Linked"]],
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
		"currency": frappe.get_cached_value("Company", settings.company, "default_currency")
		if settings.company
		else frappe.db.get_default("currency"),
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


def _sources(since) -> list[dict]:
	out = []
	for src in frappe.get_all(
		"Modem Source",
		fields=["name", "enabled", "account", "bank_account", "parser"],
		order_by="enabled desc, name asc",
	):
		latest = frappe.get_all(
			"Modem Message",
			filters={"source": src.name, "balance": [">", 0]},
			fields=["balance", "transaction_date"],
			order_by="transaction_date desc",
			limit=1,
		)
		last_seen = frappe.db.sql(
			"select max(received_at) from `tabModem Message` where source = %s", src.name
		)[0][0]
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
