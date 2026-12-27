"""What the phone app shows: the month's money, the activity feed, and fixing a message.

GET  modem.phone.dashboard      {month: "2026-10"}
GET  modem.phone.insights       {month: "2026-10"}
GET  modem.phone.activity       {start, page_length, status}
GET  modem.phone.accounts
POST modem.phone.retry          {name}
POST modem.phone.recategorise   {name, account, remember}
GET  modem.phone.payments_list  {start}
POST modem.phone.ask            {amount, phone, description}

Same access as the upload API: the Modem Device role, or an accounts manager.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import add_days, add_months, cint, flt, get_first_day, get_last_day, getdate, nowdate

from modem import payments, site
from modem.api import _check_access
from modem.posting import process_transaction

IN, OUT = "In", "Out"
NEEDS_ATTENTION = ("Failed", "Unparsed", "Unmatched")
COUNTED = ("Posted", "Matched", "Recorded")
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
	"offset_account",
	"is_transfer",
	"error",
	"message",
	"payment",
]


def _month_range(month: str | None):
	first = get_first_day(getdate(f"{month}-01") if month else nowdate())
	return first, get_last_day(first)


def _counted(first, last) -> list[dict]:
	"""Money that moved this month, each transfer once (its linked side is skipped)."""
	return frappe.get_all(
		"Modem Message",
		filters={"status": ["in", COUNTED], "transaction_date": ["between", [first, f"{last} 23:59:59"]]},
		fields=[
			"direction",
			"amount",
			"charges",
			"is_transfer",
			"counterparty",
			"offset_account",
			"transaction_date",
		],
	)


def _totals(rows: list[dict]) -> dict:
	money_in = sum(flt(r.amount) for r in rows if r.direction == IN and not r.is_transfer)
	money_out = sum(flt(r.amount) for r in rows if r.direction == OUT and not r.is_transfer)
	charges = sum(flt(r.charges) for r in rows)
	return {"in": money_in, "out": money_out, "charges": charges, "net": money_in - money_out - charges}


def _daily(rows: list[dict], last, days: int = 14) -> list[dict]:
	end = min(getdate(last), getdate(nowdate()))
	series = {str(add_days(end, -i)): {"in": 0.0, "out": 0.0} for i in range(days - 1, -1, -1)}
	for r in rows:
		day = str(getdate(r.transaction_date))
		if day in series and not r.is_transfer:
			series[day]["in" if r.direction == IN else "out"] += flt(r.amount)
	return [{"date": d, **v} for d, v in series.items()]


def _top(rows: list[dict], key: str, limit: int = 5) -> list[dict]:
	"""Where the money went: spending grouped by payee or by account."""
	spent: dict[str, float] = {}
	for r in rows:
		if r.direction == OUT and not r.is_transfer and r.get(key):
			spent[r[key]] = spent.get(r[key], 0.0) + flt(r.amount)
	ranked = sorted(spent.items(), key=lambda kv: kv[1], reverse=True)[:limit]
	return [{"label": label, "amount": amount} for label, amount in ranked]


def _balances(last) -> list[dict]:
	"""Each source's balance as its latest message up to the month's end stated it."""
	out = []
	for source in frappe.get_all("Modem Source", filters={"enabled": 1}, pluck="name"):
		latest = frappe.get_all(
			"Modem Message",
			filters={"source": source, "balance": [">", 0], "transaction_date": ["<=", f"{last} 23:59:59"]},
			fields=["balance", "transaction_date"],
			order_by="transaction_date desc",
			limit=1,
		)
		if latest:
			out.append(
				{
					"source": source,
					"balance": flt(latest[0].balance),
					"as_of": str(latest[0].transaction_date),
				}
			)
	return out


@frappe.whitelist(methods=["GET"])
def dashboard(month: str | None = None) -> dict:
	_check_access()
	first, last = _month_range(month)
	rows = _counted(first, last)
	return {
		"month": str(first)[:7],
		"currency": site.currency(),
		"totals": _totals(rows),
		"daily": _daily(rows, last),
		"top_payees": _top(rows, "counterparty"),
		"top_accounts": _top(rows, "offset_account"),
		"balances": _balances(last),
		"attention": frappe.db.count("Modem Message", {"status": ["in", NEEDS_ATTENTION]}),
	}


WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _change(now: float, before: float) -> float | None:
	"""Percent change on last month; None when last month had nothing to compare with."""
	return round((now - before) * 100 / abs(before), 1) if before else None


def _ranked(rows: list[dict], direction: str, key: str, limit: int) -> list[dict]:
	"""Money one way grouped by `key`, the biggest `limit` and the rest folded into Other."""
	sums: dict[str, float] = {}
	for r in rows:
		if r.direction == direction and not r.is_transfer:
			label = (r.get(key) or "Uncategorised").split(" - ")[0]
			sums[label] = sums.get(label, 0.0) + flt(r.amount)
	ranked = sorted(sums.items(), key=lambda kv: kv[1], reverse=True)
	out = [{"label": label, "amount": amount} for label, amount in ranked[:limit]]
	if rest := sum(amount for _label, amount in ranked[limit:]):
		out.append({"label": "Other", "amount": rest})
	return out


def _weekdays(rows: list[dict]) -> list[dict]:
	spent = [0.0] * 7
	for r in rows:
		if r.direction == OUT and not r.is_transfer:
			spent[getdate(r.transaction_date).weekday()] += flt(r.amount)
	return [{"label": day, "amount": amount} for day, amount in zip(WEEKDAYS, spent, strict=True)]


def _trend(first, months: int = 6) -> list[dict]:
	"""Money in and out for this month and the five before it."""
	start = get_first_day(add_months(first, -(months - 1)))
	totals = {str(add_months(start, i))[:7]: {"in": 0.0, "out": 0.0} for i in range(months)}
	for r in _counted(start, get_last_day(first)):
		month = str(getdate(r.transaction_date))[:7]
		if month in totals and not r.is_transfer:
			totals[month]["in" if r.direction == IN else "out"] += flt(r.amount)
	return [{"month": m, **v} for m, v in totals.items()]


def _biggest(rows: list[dict], limit: int = 5) -> list[dict]:
	spent = [r for r in rows if r.direction == OUT and not r.is_transfer]
	spent.sort(key=lambda r: flt(r.amount), reverse=True)
	return [
		{
			"label": (r.counterparty or r.offset_account or "").split(" - ")[0],
			"amount": flt(r.amount),
			"date": str(getdate(r.transaction_date)),
		}
		for r in spent[:limit]
	]


def _stats(rows: list[dict], totals: dict, first, last, today=None) -> dict:
	days = (min(getdate(last), getdate(today or nowdate())) - getdate(first)).days + 1
	return {
		"transactions": sum(1 for r in rows if not r.is_transfer),
		"average_daily_out": totals["out"] / max(days, 1),
		"savings_rate": round(totals["net"] * 100 / totals["in"], 1) if totals["in"] else None,
		"charges_share": round(totals["charges"] * 100 / totals["out"], 1) if totals["out"] else None,
	}


@frappe.whitelist(methods=["GET"])
def insights(month: str | None = None) -> dict:
	"""The month against the last, where money came from and went, and how it has moved over six months."""
	_check_access()
	first, last = _month_range(month)
	rows = _counted(first, last)
	totals = _totals(rows)
	before = _totals(_counted(*_month_range(str(add_months(first, -1))[:7])))
	return {
		"month": str(first)[:7],
		"currency": site.currency(),
		"totals": totals,
		"previous": before,
		"change": {k: _change(totals[k], before[k]) for k in totals},
		"categories": _ranked(rows, OUT, "offset_account", 5),
		"sources": _ranked(rows, IN, "counterparty", 5),
		"weekdays": _weekdays(rows),
		"trend": _trend(first),
		"biggest": _biggest(rows),
		"stats": _stats(rows, totals, first, last),
	}


@frappe.whitelist(methods=["GET"])
def activity(start=0, page_length=30, status: str | None = None) -> list[dict]:
	_check_access()
	filters = {"status": ["in", NEEDS_ATTENTION]} if status == "attention" else {}
	if status and status != "attention":
		filters["status"] = status
	return frappe.get_all(
		"Modem Message",
		filters=filters,
		fields=FEED_FIELDS,
		order_by="transaction_date desc, creation desc",
		start=cint(start),
		page_length=min(cint(page_length) or 30, 100),
	)


@frappe.whitelist(methods=["GET"])
def accounts() -> list[dict]:
	"""Income and expense accounts a message can be filed under."""
	_check_access()
	if not site.posts_to_accounts():
		return []
	company = frappe.db.get_single_value("Modem Settings", "company")
	return frappe.get_all(
		"Account",
		filters={
			"company": company,
			"is_group": 0,
			"disabled": 0,
			"root_type": ["in", ["Income", "Expense"]],
		},
		fields=["name", "account_name", "root_type"],
		order_by="root_type asc, account_name asc",
	)


def _payment(p) -> dict:
	return {
		"name": p.name,
		"status": payments.current_status(p),
		"amount": flt(p.amount),
		"paid_amount": flt(p.paid_amount),
		"description": p.description,
		"phone": p.phone,
		"paid_by": p.paid_by,
		"code": p.mpesa_code,
		"asked_at": str(p.creation),
		"pay_url": payments.pay_url(p.name),
	}


@frappe.whitelist(methods=["GET"])
def payments_list(start=0) -> dict:
	"""Payments asked for, newest first."""
	_check_access()
	rows = frappe.get_all(
		"Modem Payment",
		fields=[
			"name",
			"status",
			"amount",
			"paid_amount",
			"description",
			"phone",
			"paid_by",
			"mpesa_code",
			"creation",
			"expires_at",
		],
		order_by="creation desc",
		start=cint(start),
		page_length=30,
	)
	return {"currency": site.currency(), "payments": [_payment(p) for p in rows]}


@frappe.whitelist(methods=["POST"])
def ask(amount: float, phone: str | None = None, description: str | None = None) -> dict:
	"""Ask a customer for a payment; the answer has the link to send them."""
	_check_access()
	return _payment(
		payments.request_payment(flt(amount), phone=phone or None, description=description or None)
	)


def _summary(name: str) -> dict:
	return frappe.get_all("Modem Message", filters={"name": name}, fields=FEED_FIELDS)[0]


@frappe.whitelist(methods=["POST"])
def retry(name: str) -> dict:
	_check_access()
	process_transaction(name, force=True)
	return _summary(name)


@frappe.whitelist(methods=["POST"])
def recategorise(name: str, account: str, remember: int = 0) -> dict:
	"""File a message under another account, re-posting it; optionally for this payee from now on."""
	_check_access()
	if not site.posts_to_accounts():
		frappe.throw(_("This site does not record messages in accounts."))
	if frappe.db.get_value("Account", account, "root_type") not in ("Income", "Expense"):
		frappe.throw(_("Pick an income or expense account"))
	txn = frappe.get_doc("Modem Message", name)
	txn.use_manual_values = 1
	txn.offset_account = account
	txn.flags.ignore_permissions = True
	txn.save()
	if cint(remember) and txn.counterparty:
		_remember(txn, account)
	process_transaction(name, force=True)
	return _summary(name)


def _remember(txn, account: str):
	rule = {
		"match_field": "Counterparty",
		"match_type": "Equals",
		"match_value": txn.counterparty,
		"direction": txn.direction,
	}
	if existing := frappe.db.get_value("Modem Rule", rule, "name"):
		frappe.db.set_value("Modem Rule", existing, "account", account)
	else:
		doc = frappe.get_doc(
			{
				**rule,
				"doctype": "Modem Rule",
				"rule_name": f"{txn.counterparty} ({txn.direction})"[:140],
				"enabled": 1,
				"priority": 5,
			}
		)
		doc.update({"action": "Post", "account": account})
		doc.insert(ignore_permissions=True)
	frappe.cache.delete_value("modem:rules")
