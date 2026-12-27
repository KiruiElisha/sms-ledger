"""Each money message becomes an ERPNext Bank Transaction, reconciled to the entry that explains it.

The Bank Transaction is ERPNext's own record of a line on a bank statement. An SMS alert is that
line, seen as it happens. So the money a message moves on its source's bank account is recorded as
one, and then:

- an entry already in the books for that money (a Payment Entry or Journal Entry on the same account,
  same amount, near the same date) is reconciled to it: the message is Matched, nothing new is made;
- otherwise the entry the message makes (posting.py) is reconciled to it: the message is Posted.

Either way the Bank Reconciliation Tool and the Bank Reconciliation Statement show it as cleared.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, today

from modem import site
from modem.parsers import IN
from modem.parsers.base import LOANS

LOOK_BACK_DAYS = 45
VOUCHER_FIELDS = (
	("journal_entry", "Journal Entry"),
	("payment_entry", "Payment Entry"),
	("charges_entry", "Journal Entry"),
)


def movement(msg) -> float:
	"""What the message moved on its own account: charges come out of the same account, except a
	loan's fee, which is added to what is owed."""
	amount, charges = flt(msg.amount, 2), flt(msg.charges, 2)
	if msg.transaction_type in LOANS:
		return amount
	return flt(amount - charges if msg.direction == IN else amount + charges, 2)


def enabled(settings) -> bool:
	return bool(cint(settings.get("record_bank_transactions")))


def _bank_account(source) -> str | None:
	return source.get("bank_account") or None


def _live(name: str | None) -> bool:
	return bool(name) and frappe.db.get_value("Bank Transaction", name, "docstatus") == 1


# ---------------------------------------------------------------------------
# recording
# ---------------------------------------------------------------------------
def record(msg, source, settings) -> str | None:
	"""The message's Bank Transaction, made and submitted the first time it is asked for."""
	if not enabled(settings) or not _bank_account(source) or not msg.amount:
		return None
	if _live(msg.bank_transaction):
		return msg.bank_transaction

	amount = movement(msg)
	if amount <= 0:
		return None
	bt = frappe.new_doc("Bank Transaction")
	bt.date = getdate(msg.transaction_date)
	bt.bank_account = source.bank_account
	bt.company = settings.company
	bt.currency = frappe.get_cached_value("Account", source.account, "account_currency")
	if msg.direction == IN:
		bt.deposit = amount
	else:
		bt.withdrawal = amount
	bt.reference_number = (msg.reference or msg.name)[:140]
	bt.transaction_type = (msg.transaction_type or "")[:50] or None
	bt.description = f"{msg.message or ''}\n\n[{msg.name}]"[:1000]
	if bt.meta.has_field("bank_party_name") and msg.counterparty:
		bt.bank_party_name = msg.counterparty[:140]
	if bt.meta.has_field("bank_party_account_number") and msg.counterparty_account:
		bt.bank_party_account_number = msg.counterparty_account[:140]
	if msg.party_type and msg.party and not msg.is_transfer:
		bt.party_type, bt.party = msg.party_type, msg.party
	bt.flags.ignore_permissions = True
	bt.insert()
	bt.submit()
	msg.bank_transaction = bt.name
	return bt.name


def cancel(msg):
	"""Before a message is processed again: its Bank Transaction goes, and a fresh one is made."""
	name = msg.bank_transaction
	msg.bank_transaction = None
	msg.matched_voucher_type = msg.matched_voucher = None
	if not _live(name):
		return
	bt = frappe.get_doc("Bank Transaction", name)
	bt.flags.ignore_permissions = True
	bt.cancel()


# ---------------------------------------------------------------------------
# matching what is already in the books
# ---------------------------------------------------------------------------
def _allocated(doctype: str) -> set[str]:
	"""Vouchers of this type already reconciled to a Bank Transaction."""
	return set(
		frappe.get_all(
			"Bank Transaction Payments",
			filters={"payment_document": doctype, "docstatus": 1},
			pluck="payment_entry",
		)
	)


def candidates(msg, source, settings) -> list[dict]:
	"""Submitted, uncleared entries on the source's account for the same money, best first."""
	gl = source.account
	amount = movement(msg)
	# people enter what they paid, not the M-Pesa fee on top: 500 for a message that moved 507
	bare = flt(msg.amount, 2) if msg.direction != IN and msg.transaction_type not in LOANS else amount
	if not gl or amount <= 0 or not msg.transaction_date:
		return []
	day = getdate(msg.transaction_date)
	days = max(cint(settings.get("match_window_days")), 0)
	window = [add_days(day, -days), add_days(day, days)]
	deposit = msg.direction == IN
	ours = {msg.get(f) for f, _dt in VOUCHER_FIELDS} - {None}
	out = []

	pe_filters = {
		"docstatus": 1,
		"company": settings.company,
		"posting_date": ["between", window],
		"clearance_date": ["is", "not set"],
	}
	if deposit:
		pe_filters.update({"paid_to": gl, "received_amount": amount})
	else:
		pe_filters.update({"paid_from": gl, "paid_amount": ["in", [amount, bare]]})
	taken = _allocated("Payment Entry")
	for pe in frappe.get_all(
		"Payment Entry",
		filters=pe_filters,
		fields=["name", "posting_date", "reference_no", "party_type", "party", "party_name", "paid_amount"],
	):
		if pe.name in taken or pe.name in ours:
			continue
		out.append(
			{
				"doctype": "Payment Entry",
				"name": pe.name,
				"date": pe.posting_date,
				"reference": pe.reference_no,
				"party_type": pe.party_type,
				"party": pe.party,
				"party_name": pe.party_name or pe.party,
				"amount": amount if deposit else flt(pe.paid_amount, 2),
			}
		)

	taken = _allocated("Journal Entry")
	rows = frappe.db.sql(
		"""
		select je.name, je.posting_date, je.cheque_no, je.pay_to_recd_from,
			abs(sum(jea.debit_in_account_currency - jea.credit_in_account_currency)) as moved
		from `tabJournal Entry` je
		join `tabJournal Entry Account` jea on jea.parent = je.name
		where je.docstatus = 1 and je.company = %(company)s
			and je.posting_date between %(from)s and %(to)s
			and je.clearance_date is null
			and jea.account = %(gl)s
		group by je.name, je.posting_date, je.cheque_no, je.pay_to_recd_from
		having round(sum(if(%(deposit)s, jea.debit_in_account_currency, jea.credit_in_account_currency)
			- if(%(deposit)s, jea.credit_in_account_currency, jea.debit_in_account_currency)), 2)
			in (%(amount)s, %(bare)s)
		""",
		{
			"company": settings.company,
			"from": window[0],
			"to": window[1],
			"gl": gl,
			"amount": amount,
			"bare": bare,
			"deposit": 1 if deposit else 0,
		},
		as_dict=True,
	)
	for je in rows:
		if je.name in taken or je.name in ours:
			continue
		out.append(
			{
				"doctype": "Journal Entry",
				"name": je.name,
				"date": je.posting_date,
				"reference": je.cheque_no,
				"party_type": None,
				"party": None,
				"party_name": je.pay_to_recd_from,
				"amount": flt(je.moved, 2),
			}
		)

	for c in out:
		c["score"] = _score(c, msg, day)
	out.sort(key=lambda c: (-c["score"], abs((getdate(c["date"]) - day).days)))
	return out


def _score(c: dict, msg, day) -> int:
	score = 0
	ref = (msg.reference or "").strip().upper()
	if ref and ref in (c.get("reference") or "").upper():
		score += 4
	if msg.party and c.get("party") == msg.party:
		score += 2
	elif msg.counterparty and c.get("party_name") and msg.counterparty.lower() in c["party_name"].lower():
		score += 1
	if getdate(c["date"]) == day:
		score += 1
	return score


def best_match(msg, source, settings) -> dict | None:
	"""One entry clearly about this money, or None when there is none or it is a toss-up."""
	found = candidates(msg, source, settings)
	if not found:
		return None
	if len(found) == 1:
		return found[0]
	top, second = found[0], found[1]
	# a reference in both, or a clear lead, decides it; equal candidates are left for a person
	if top["score"] >= 4 and second["score"] < 4:
		return top
	if top["score"] > second["score"] + 1:
		return top
	return None


# ---------------------------------------------------------------------------
# reconciling
# ---------------------------------------------------------------------------
def voucher_amount(doctype: str, name: str, gl: str) -> float:
	"""How much a voucher moved on the bank account, either way."""
	if doctype == "Payment Entry":
		pe = frappe.db.get_value(
			"Payment Entry", name, ["paid_from", "paid_to", "paid_amount", "received_amount"], as_dict=True
		)
		if not pe:
			return 0.0
		return flt(pe.received_amount if pe.paid_to == gl else pe.paid_amount if pe.paid_from == gl else 0)
	rows = frappe.get_all(
		"Journal Entry Account",
		filters={"parent": name, "account": gl},
		fields=["debit_in_account_currency", "credit_in_account_currency"],
	)
	return abs(sum(flt(r.debit_in_account_currency) - flt(r.credit_in_account_currency) for r in rows))


def reconcile(bank_transaction: str, vouchers: list[tuple[str, str]], gl: str) -> bool:
	"""Reconcile submitted vouchers to the Bank Transaction, as ERPNext's own tool does."""
	bt = frappe.get_doc("Bank Transaction", bank_transaction)
	if bt.docstatus != 1:
		return False
	left = flt(bt.unallocated_amount)
	have = {(r.payment_document, r.payment_entry) for r in bt.payment_entries}
	rows = []
	for doctype, name in vouchers:
		if not name or (doctype, name) in have or left <= 0:
			continue
		if frappe.db.get_value(doctype, name, "docstatus") != 1:
			continue  # a draft is not in the books yet
		amount = min(voucher_amount(doctype, name, gl), left)
		if amount <= 0:
			continue
		rows.append({"payment_doctype": doctype, "payment_name": name, "amount": amount})
		left = flt(left - amount, 2)
	if not rows:
		return False
	bt.flags.ignore_permissions = True
	bt.add_payment_entries(rows)
	for step in (
		"validate_duplicate_references",
		"allocate_payment_entries",
		"update_allocated_amount",
		"set_status",
	):
		if hasattr(bt, step):
			getattr(bt, step)()
	bt.save()
	return True


def settle(msg, source, settings, extra: list[tuple[str, str]] | None = None) -> bool:
	"""After posting: record the message's Bank Transaction and reconcile its own entries to it."""
	name = record(msg, source, settings)
	if not name:
		return False
	vouchers = [(dt, msg.get(f)) for f, dt in VOUCHER_FIELDS if msg.get(f)]
	vouchers += extra or []
	return reconcile(name, vouchers, source.account)


def match(msg, source, settings, voucher: dict) -> None:
	"""Reconcile the message to an entry that was already in the books."""
	name = record(msg, source, settings)
	if not name:
		frappe.throw(_("Set a Bank Account on source {0} to match its messages.").format(source.name))
	if not reconcile(name, [(voucher["doctype"], voucher["name"])], source.account):
		frappe.throw(
			_("{0} {1} could not be reconciled to this message.").format(voucher["doctype"], voucher["name"])
		)
	msg.matched_voucher_type, msg.matched_voucher = voucher["doctype"], voucher["name"]
	msg.status = "Matched"
	msg.error = None
	fee = flt(movement(msg) - voucher_amount(voucher["doctype"], voucher["name"], source.account), 2)
	if fee > 0 and fee == flt(msg.charges, 2):
		_add_fee(msg, source, settings, fee)


def _add_fee(msg, source, settings, fee: float):
	"""The matched entry left out the M-Pesa fee, so the account would drift from the phone by it."""
	from modem.posting import is_draft, make_charges_entry

	if not cint(settings.auto_post) or not settings.charges_account:
		msg.error = _("The entry leaves out the {0} fee.").format(fee)
		return
	msg.charges_entry = make_charges_entry(msg, settings, source)
	if is_draft("Journal Entry", msg.charges_entry):
		msg.error = _("The {0} fee is a draft entry until someone approves it.").format(fee)
	else:
		settle(msg, source, settings)


def look_again():
	"""Hourly: people often enter a payment after its message came, or approve an entry later."""
	settings = frappe.get_cached_doc("Modem Settings")
	if not settings.enabled or not enabled(settings) or not site.posts_to_accounts(settings):
		return
	from modem.posting import _match_existing, _save

	since = add_days(today(), -LOOK_BACK_DAYS)
	waiting = frappe.get_all(
		"Modem Message",
		filters={"status": "Unmatched", "transaction_date": [">=", since]},
		pluck="name",
		order_by="transaction_date asc",
	)
	drafts = frappe.get_all(
		"Modem Message",
		filters={
			"status": ["in", ["Posted", "Matched"]],
			"error": ["is", "set"],
			"transaction_date": [">=", since],
		},
		pluck="name",
	)
	for name in waiting + drafts:
		frappe.db.savepoint("modem_again")
		try:
			msg = frappe.get_doc("Modem Message", name)
			source = frappe.get_cached_doc("Modem Source", msg.source)
			if msg.status == "Unmatched":
				changed = _match_existing(msg, settings, source)
			elif changed := settle(msg, source, settings):
				msg.error = None
			if changed:
				_save(msg)
		except Exception:
			frappe.db.rollback(save_point="modem_again")
			frappe.log_error(title=f"Modem: {name} could not be matched again")
		frappe.db.commit()


# ---------------------------------------------------------------------------
# history
# ---------------------------------------------------------------------------
def backfill(from_date: str, limit: int = 2000) -> dict:
	"""Bank Transactions for messages posted before recording was turned on, reconciled to their entries."""
	from modem.posting import _save

	settings = frappe.get_cached_doc("Modem Settings")
	if not enabled(settings):
		frappe.throw(_("Turn on Record Bank Transactions in Modem Settings first."))
	names = frappe.get_all(
		"Modem Message",
		filters={
			"status": ["in", ["Posted", "Linked"]],
			"transaction_date": [">=", from_date],
			"bank_transaction": ["is", "not set"],
		},
		pluck="name",
		order_by="transaction_date asc",
		limit=limit,
	)
	done = failed = 0
	for name in names:
		msg = frappe.get_doc("Modem Message", name)
		source = frappe.get_cached_doc("Modem Source", msg.source)
		frappe.db.savepoint("modem_backfill")
		try:
			extra = []
			if msg.status == "Linked" and msg.linked_transaction:
				other = frappe.db.get_value("Modem Message", msg.linked_transaction, "journal_entry")
				extra = [("Journal Entry", other)] if other else []
			settle(msg, source, settings, extra)
			_save(msg)
			done += 1
		except Exception:  # noqa: BLE001 - one bad message must not stop the rest
			frappe.db.rollback(save_point="modem_backfill")
			frappe.log_error(
				title=f"Modem: backfill of {name} failed",
				reference_doctype="Modem Message",
				reference_name=name,
			)
			failed += 1
		frappe.db.commit()
	return {"recorded": done, "failed": failed, "remaining": max(len(names) - done - failed, 0)}
