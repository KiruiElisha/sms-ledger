"""Turns Modem Messages into Bank Transactions and accounting entries.

Flow per message:  parse -> de-duplicate -> classify (rules / defaults / transfer detection)
-> record the Bank Transaction -> match an entry already in the books, or post one (finding the
other side of a transfer) -> reconcile the entry to the Bank Transaction.
"""

from __future__ import annotations

import re
import string

import frappe
from frappe import _
from frappe.model.workflow import get_workflow_name
from frappe.utils import add_days, cint, date_diff, flt, get_datetime, getdate, now_datetime

from modem import bank, deliveries, payments, site
from modem.parsers import IN, OUT, information, normalize_phone, parse_message
from modem.parsers.base import (
	AIRTIME,
	DEPOSIT,
	LOANS,
	REVERSAL,
	TRANSFER_IN,
	TRANSFER_OUT,
	WITHDRAWAL,
	is_masked,
	same_phone,
)

DONE = ("Posted", "Linked", "Matched")
KEPT = "Recorded"  # read and kept, on a site (or a setting) that does not post to accounts
WAITING = ("Parsed", "Unmatched")
LOAN_ACCOUNT_NAME = "Fuliza M-PESA"
PARTY_NAME_FIELD = {"Customer": "customer_name", "Supplier": "supplier_name", "Employee": "employee_name"}


# ---------------------------------------------------------------------------
# entry points
# ---------------------------------------------------------------------------
def process_transactions(names: list[str]):
	"""Background job: process a batch in the order the messages arrived, so an
	original transaction is always posted before its reversal."""
	if not names:
		return
	ordered = frappe.get_all(
		"Modem Message",
		filters={"name": ["in", names]},
		pluck="name",
		order_by="transaction_date asc, received_at asc, creation asc",
	)
	for name in ordered:
		process_transaction(name)
		frappe.db.commit()
	frappe.publish_realtime("modem_money", {"count": len(ordered)}, after_commit=False)


def process_pending():
	"""Hourly: catch anything a background job missed."""
	names = frappe.get_all("Modem Message", filters={"status": "Pending"}, pluck="name", limit=500)
	process_transactions(names)


def process_transaction(name: str, force: bool = False):
	settings = frappe.get_cached_doc("Modem Settings")
	if not settings.enabled:
		return None
	books = site.posts_to_accounts(settings)

	txn = frappe.get_doc("Modem Message", name)
	if txn.status in DONE and not force:
		return txn

	frappe.db.savepoint("modem_txn")
	try:
		if txn.status in DONE:
			undo_posting(txn)
			unlink_counterpart(txn)
		elif txn.bank_transaction:
			bank.cancel(txn)  # parsed again from scratch, so its Bank Transaction is made again too

		source = frappe.get_cached_doc("Modem Source", txn.source)
		if not parse_into(txn, source):
			_save(txn)
			return txn

		if dup := duplicate_of(txn):
			txn.status = "Ignored"
			txn.error = _("Duplicate of {0} (same reference)").format(dup)
			_save(txn)
			return txn

		_save(txn)  # a payment counts what its messages say, so they are on file first
		payments.settle(txn)
		deliveries.message_received(txn)
		# whatever happens to the accounts below, the customer's payment stands
		frappe.db.savepoint("modem_txn")

		txn.error = None
		if not books or not settings.company:
			txn.status = "Pending" if books else KEPT  # Pending until a company is set
			_save(txn)
			return txn

		classify(txn, settings, source)
		if txn.status == "Ignored":
			_save(txn)
			return txn

		if bank.enabled(settings):
			bank.record(txn, source, settings)
			if _match_existing(txn, settings, source):
				_save(txn)
				return txn

		if not cint(settings.auto_post) and not force:
			txn.status = "Unmatched" if txn.bank_transaction else "Parsed"
			_save(txn)
			return txn

		post(txn, settings, source)
		if bank.enabled(settings):
			extra = []
			if txn.status == "Linked" and txn.linked_transaction:
				other = frappe.db.get_value("Modem Message", txn.linked_transaction, "journal_entry")
				extra = [("Journal Entry", other)] if other else []
			bank.settle(txn, source, settings, extra)
		_save(txn)
	except Exception:
		frappe.db.rollback(save_point="modem_txn")
		error = frappe.get_traceback()[-2000:]
		txn.reload()
		_reparse_quietly(txn)  # so the failed record still shows the amount and party
		txn.status = "Failed"
		txn.error = _first_line(error)
		_save(txn)
		frappe.log_error(
			title=f"Modem: {name} failed", reference_doctype="Modem Message", reference_name=name
		)
	return txn


def _match_existing(txn, settings, source) -> bool:
	"""An entry already in the books for this money: reconcile to it and make nothing new.

	The other side of a transfer between your own accounts is left to post(), which pairs the two
	messages and posts the transfer once."""
	if (
		not cint(settings.get("auto_reconcile"))
		or txn.transaction_type == REVERSAL
		or cint(txn.use_manual_values)
	):
		return False
	if find_counterpart(txn, source, settings):
		return False
	found = bank.best_match(txn, source, settings)
	if not found:
		return False
	bank.match(txn, source, settings, found)
	return True


def _reparse_quietly(txn):
	try:
		parse_into(txn, frappe.get_cached_doc("Modem Source", txn.source))
	except Exception:  # noqa: BLE001, S110 - the traceback being saved is what matters here
		pass


def _first_line(traceback: str) -> str:
	"""The exception's own message first, so the list view shows why rather than a stack frame."""
	last = traceback.strip().splitlines()[-1] if traceback.strip() else ""
	reason = last.split(": ", 1)[-1] if ": " in last else last
	return f"{reason}\n\n{traceback}"[:2000]


def _save(txn):
	txn.flags.ignore_permissions = True
	txn.flags.ignore_validate_update_after_submit = True
	txn.save()


# ---------------------------------------------------------------------------
# parsing
# ---------------------------------------------------------------------------
def parse_into(txn, source) -> bool:
	patterns = [
		{"regex": p.regex, "direction": p.direction, "transaction_type": p.transaction_type}
		for p in source.patterns
		if p.enabled
	]
	parsed = parse_message(txn.message, source.parser, patterns)
	if not parsed or not parsed.amount:
		reason = None if parsed else information(txn.message)
		needs_you = (parsed and parsed.attention) or (_looks_financial(txn.message) and not reason)
		txn.status = "Unparsed" if needs_you else "Ignored"
		txn.error = (parsed and parsed.attention) or _(reason or "No transaction found in this message")
		return False

	if (
		source.account_mask
		and parsed.account_hint
		and not _same_account(source.account_mask, parsed.account_hint)
	):
		if parsed.card:
			# money did move: say which account the card belongs to, rather than losing it or guessing
			txn.status = "Unparsed"
			txn.error = _(
				"Card {0} is not linked to an account. Add its last digits to Account Number on the Modem Source it is charged to"
			).format(parsed.card)
			return False
		txn.status = "Ignored"
		txn.error = _("Message is for account {0}, not {1}").format(parsed.account_hint, source.account_mask)
		return False

	settings = frappe.get_cached_doc("Modem Settings")
	_fill_from(txn, parsed, settings)
	if parsed.notice:
		txn.status = "Ignored"
		txn.error = _(parsed.notice)
		return False
	return True


def _fill_from(txn, parsed, settings):
	txn.update(
		{
			"reference": parsed.reference,
			"related_reference": parsed.related_reference,
			"transaction_type": parsed.transaction_type,
			"direction": parsed.direction,
			"amount": parsed.amount,
			"charges": parsed.charges or 0,
			"balance": parsed.balance,
			"account_hint": parsed.account_hint,
			"counterparty": _display_name(parsed.counterparty, settings),
			"counterparty_phone": parsed.counterparty_phone,
			"counterparty_account": parsed.counterparty_account,
			"transaction_date": transaction_date(parsed.transaction_datetime, txn.received_at),
		}
	)
	if parsed.counterparty_bank and site.has_erpnext():
		txn.counterparty_bank = ensure_bank(parsed.counterparty_bank)


# A bank SMS arrives within minutes of the transaction, so a date further than this from the phone's
# timestamp was misread: "25-09-01" read as 25 Sep 2001, or a reference number taken for a date.
DATE_TOLERANCE_DAYS = 31


def transaction_date(parsed, received_at):
	"""The date in the message when it is plausible, else when the phone received it."""
	if not received_at:
		return parsed or now_datetime()
	if parsed and abs(date_diff(getdate(parsed), getdate(received_at))) <= DATE_TOLERANCE_DAYS:
		return parsed
	return received_at


def _looks_financial(message: str) -> bool:
	return bool(re.search(r"(ksh|kes)\s?[\d,]+", message or "", re.IGNORECASE))


def _tail_digits(value: str) -> str:
	m = re.search(r"(\d+)\D*$", value or "")
	return m.group(1) if m else ""


def _same_account(mask: str, hint: str) -> bool:
	"""`mask` may list several numbers, such as an account and the card charged to it: "405, 6176"."""
	numbers = [n for n in re.split(r"[,;\n]", mask or "") if n.strip()]
	return not numbers or any(_same_number(n, hint) for n in numbers)


def _same_number(mask: str, hint: str) -> bool:
	a, b = _tail_digits(mask), _tail_digits(hint)
	if not a or not b:
		return True  # nothing comparable: don't reject
	n = min(len(a), len(b), 4)
	return a[-n:] == b[-n:]


def _display_name(name: str | None, settings) -> str | None:
	if not name:
		return None
	name = name.strip()[:140]
	return string.capwords(name) if cint(settings.title_case_names) else name


def duplicate_of(txn) -> str | None:
	if not txn.reference:
		return None
	return frappe.db.get_value(
		"Modem Message",
		{
			"source": txn.source,
			"reference": txn.reference,
			"name": ["!=", txn.name],
			"status": ["not in", ["Ignored", "Unparsed"]],
			# a Fuliza draw carries the code of the payment it covered: two movements, not a duplicate
			"transaction_type": txn.transaction_type if txn.transaction_type in LOANS else ["not in", LOANS],
		},
	)


# ---------------------------------------------------------------------------
# classification
# ---------------------------------------------------------------------------
def classify(txn, settings, source):
	"""Fills offset_account / party / posting_mode / is_transfer / rule."""
	if cint(txn.use_manual_values) and (txn.offset_account or txn.party):
		txn.is_transfer = 1 if txn.offset_account and _is_bank_or_cash(txn.offset_account) else 0
		txn.posting_mode = txn.posting_mode or settings.default_posting_mode
		return

	txn.rule = None
	txn.party_type = txn.party = txn.offset_account = None
	txn.is_transfer = 0
	txn.posting_mode = settings.default_posting_mode or "Journal Entry"

	if target := payments.books_target(txn):
		if target.company == settings.company:
			txn.party_type, txn.party = "Customer", target.customer
			txn.offset_account = _default_account(txn, settings)
			txn.posting_mode = "Payment Entry"
			return

	rule = match_rule(txn)
	if rule:
		txn.rule = rule.name
		if rule.action == "Ignore":
			txn.status = "Ignored"
			txn.error = _("Ignored by rule {0}").format(rule.name)
			return
		txn.offset_account = rule.account
		txn.party_type = rule.party_type or None
		txn.party = rule.party or None
		txn.posting_mode = rule.posting_mode or txn.posting_mode
		if rule.account and _is_bank_or_cash(rule.account):
			txn.is_transfer = 1
			txn.party_type = txn.party = None
			return
		if not txn.party:
			set_party(txn, settings)
		if not txn.offset_account:
			txn.offset_account = _default_account(txn, settings)
		return

	# reversal: undo the original's classification
	if txn.transaction_type == REVERSAL and txn.related_reference:
		orig = frappe.db.get_value(
			"Modem Message",
			{
				"source": txn.source,
				"reference": txn.related_reference,
				"transaction_type": ["not in", LOANS],
			},
			["offset_account", "party_type", "party", "is_transfer"],
			as_dict=True,
		)
		if orig and orig.offset_account:
			txn.update(
				{
					"offset_account": orig.offset_account,
					"party_type": orig.party_type,
					"party": orig.party,
					"is_transfer": orig.is_transfer,
					"posting_mode": "Journal Entry",
				}
			)
			return
	if txn.transaction_type == REVERSAL:
		# original not on file: money back reduces expenses, money taken back reduces income
		txn.offset_account = (
			settings.default_expense_account if txn.direction == IN else settings.default_income_account
		)
		txn.posting_mode = "Journal Entry"
		return

	if txn.transaction_type in LOANS:
		txn.is_transfer = 1  # borrowed or paid back: neither income nor spending
		txn.offset_account = loan_account(settings)
		txn.posting_mode = "Journal Entry"
		return

	# transfer to / from another of your configured sources
	if target := find_target_source(txn, source):
		txn.is_transfer = 1
		txn.offset_account = target.account
		return

	ttype = txn.transaction_type
	if ttype in (WITHDRAWAL, DEPOSIT) and settings.cash_account:
		txn.is_transfer = 1
		txn.offset_account = settings.cash_account
		return
	if ttype in (TRANSFER_IN, TRANSFER_OUT) and settings.savings_transfer_account:
		txn.is_transfer = 1
		txn.offset_account = settings.savings_transfer_account
		return
	if ttype == AIRTIME:
		txn.offset_account = settings.airtime_account or settings.default_expense_account
		txn.posting_mode = "Journal Entry"
		return

	set_party(txn, settings)
	txn.offset_account = _default_account(txn, settings)


def _default_account(txn, settings):
	return settings.default_income_account if txn.direction == IN else settings.default_expense_account


def loan_account(settings) -> str:
	"""Where Fuliza is owed. Made under Loans (Liabilities) the first time, unless one is set."""
	if settings.get("loan_account"):
		return settings.loan_account
	company = settings.company
	existing = frappe.db.get_value(
		"Account", {"company": company, "account_name": LOAN_ACCOUNT_NAME, "is_group": 0}
	)
	if existing:
		return existing
	parent = frappe.db.get_value(
		"Account", {"company": company, "account_name": "Loans (Liabilities)", "is_group": 1}
	)
	if not parent:
		frappe.throw(_("Set the Loan Account in Modem Settings to record Fuliza."))
	account = frappe.get_doc(
		{
			"doctype": "Account",
			"account_name": LOAN_ACCOUNT_NAME,
			"company": company,
			"parent_account": parent,
			"root_type": "Liability",
		}
	)
	account.insert(ignore_permissions=True)
	return account.name


def _is_bank_or_cash(account) -> bool:
	return frappe.get_cached_value("Account", account, "account_type") in ("Bank", "Cash")


def _get_rules():
	rules = frappe.cache.get_value("modem:rules")
	if rules is None:
		rules = frappe.get_all(
			"Modem Rule",
			filters={"enabled": 1},
			fields=[
				"name",
				"priority",
				"source",
				"direction",
				"transaction_type",
				"match_field",
				"match_type",
				"match_value",
				"action",
				"account",
				"posting_mode",
				"party_type",
				"party",
				"cost_center",
			],
			order_by="priority desc, creation asc",
		)
		frappe.cache.set_value("modem:rules", rules)
	return [frappe._dict(r) for r in rules]


def match_rule(txn):
	field_map = {
		"Counterparty": txn.counterparty,
		"Counterparty Account": txn.counterparty_account,
		"Counterparty Phone": txn.counterparty_phone,
		"Message": txn.message,
	}
	for rule in _get_rules():
		if rule.source and rule.source != txn.source:
			continue
		if rule.direction and rule.direction != txn.direction:
			continue
		if rule.transaction_type and rule.transaction_type != txn.transaction_type:
			continue
		value = (field_map.get(rule.match_field) or "").strip()
		target = (rule.match_value or "").strip()
		if not value or not target:
			continue
		if rule.match_field == "Counterparty Phone":
			value, target = normalize_phone(value) or value, normalize_phone(target) or target
		low_v, low_t = value.lower(), target.lower()
		if rule.match_type == "Equals" and low_v == low_t:
			return rule
		if rule.match_type == "Contains" and low_t in low_v:
			return rule
		if rule.match_type == "Starts With" and low_v.startswith(low_t):
			return rule
		if rule.match_type == "Regex":
			try:
				if re.search(target, value, re.IGNORECASE):
					return rule
			except re.error:
				continue
	return None


# ---------------------------------------------------------------------------
# sources / transfers
# ---------------------------------------------------------------------------
def get_sources():
	data = frappe.cache.get_value("modem:sources")
	if data is None:
		data = []
		for name in frappe.get_all("Modem Source", filters={"enabled": 1}, pluck="name"):
			doc = frappe.get_doc("Modem Source", name)
			names = {doc.source_name.lower()}
			if doc.bank:
				names.add(doc.bank.lower())
			names.update(x.strip().lower() for x in (doc.match_names or "").splitlines() if x.strip())
			data.append(
				{
					"name": doc.name,
					"account": doc.account,
					"parser": doc.parser,
					"account_mask": doc.account_mask,
					"line_number": doc.line_number,
					"names": sorted(names),
					"senders": [{"sender_id": s.sender_id, "match_type": s.match_type} for s in doc.senders],
					"must_contain": [
						x.strip().lower() for x in (doc.must_contain or "").splitlines() if x.strip()
					],
					"must_not_contain": [
						x.strip().lower() for x in (doc.must_not_contain or "").splitlines() if x.strip()
					],
				}
			)
		frappe.cache.set_value("modem:sources", data)
	return [frappe._dict(d) for d in data]


def _mentions(text: str | None, names: list[str]) -> bool:
	if not text:
		return False
	low = f" {text.lower()} "
	return any(re.search(r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z0-9])", low) for n in names if n)


def find_target_source(txn, source):
	"""Is this message a transfer to / from another of YOUR configured sources?"""
	others = [s for s in get_sources() if s.name != source.name and s.account]
	for other in others:
		# a masked number is not enough to say it is yours: a stranger's can end the same
		if is_masked(txn.counterparty_phone):
			break
		if same_phone(other.line_number, txn.counterparty_phone):
			return other
	for other in others:
		# every M-PESA line goes by the same names, so a line is only ever known by its number
		if other.line_number and _another_line(other, source, others):
			continue
		if not (
			_mentions(txn.counterparty, other.names)
			or (txn.counterparty_bank and txn.counterparty_bank.lower() in other.names)
		):
			continue
		if txn.transaction_type in (TRANSFER_IN, TRANSFER_OUT):
			return other
		# paybill to a bank: only a transfer if the account number is yours
		if (
			other.account_mask
			and txn.counterparty_account
			and _same_account(other.account_mask, txn.counterparty_account)
		):
			return other
	return None


def _another_line(other, source, others) -> bool:
	"""`other` can't be told from a second line by name alone."""
	return bool(source.line_number) or any(s.line_number and s.name != other.name for s in others)


def find_counterpart(txn, source, settings):
	"""The same money seen from the other account (e.g. M-PESA 'sent to KCB'
	and KCB 'credited from MPESA')."""
	days = cint(settings.transfer_match_days)
	if not txn.amount or not txn.transaction_date or txn.transaction_type in LOANS:
		return None
	dt = get_datetime(txn.transaction_date)
	candidates = frappe.get_all(
		"Modem Message",
		filters={
			"name": ["!=", txn.name],
			"source": ["!=", txn.source],
			"direction": OUT if txn.direction == IN else IN,
			"amount": flt(txn.amount),
			"status": ["in", ["Parsed", "Unmatched", "Posted", "Pending"]],
			"linked_transaction": ["is", "not set"],
			"transaction_type": ["not in", LOANS],
			"transaction_date": ["between", [add_days(dt, -days), add_days(dt, days)]],
		},
		fields=[
			"name",
			"source",
			"reference",
			"related_reference",
			"message",
			"counterparty",
			"status",
			"is_transfer",
			"offset_account",
		],
		order_by="transaction_date asc",
	)
	if not candidates:
		return None

	sources = {s.name: s for s in get_sources()}
	me = sources.get(source.name)
	if not me:
		return None
	candidates = [frappe._dict(c, other=sources[c.source]) for c in candidates if c.source in sources]
	# a shared code settles it, so look for one before going by names
	for c in candidates:
		if any(r and r in (c.message or "") for r in (txn.reference, txn.related_reference)) or any(
			r and r in (txn.message or "") for r in (c.reference, c.related_reference)
		):
			return c
	for c in candidates:
		other = c.other
		if me.line_number and other.line_number:
			continue  # two M-PESA lines share their names; only the code says it is one transfer
		if same_phone(other.line_number, txn.counterparty_phone) is False:
			continue  # sent to a different line
		i_name_them = _mentions(txn.counterparty, other.names) or (
			txn.is_transfer and txn.offset_account == other.account
		)
		they_name_me = _mentions(c.counterparty, me.names) or (
			c.is_transfer and c.offset_account == me.account
		)
		if (i_name_them and they_name_me) or (
			(i_name_them and not c.counterparty) or (they_name_me and not txn.counterparty)
		):
			return c
	return None


# ---------------------------------------------------------------------------
# posting
# ---------------------------------------------------------------------------
def post(txn, settings, source):
	counterpart = find_counterpart(txn, source, settings)
	if counterpart:
		return post_transfer_pair(txn, counterpart, settings, source)

	if (
		txn.is_transfer
		or not txn.party
		or txn.posting_mode != "Payment Entry"
		or txn.party_type not in ("Customer", "Supplier", "Employee")
		or not _party_in_company_currency(txn, settings, source)
	):
		txn.journal_entry = make_journal_entry(txn, settings, source)
	else:
		txn.payment_entry = make_payment_entry(txn, settings, source)
		if flt(txn.charges):
			txn.charges_entry = make_charges_entry(txn, settings, source)

	create_party_bank_account(txn)
	txn.status = "Posted"
	if is_draft("Journal Entry", txn.journal_entry) or is_draft("Payment Entry", txn.payment_entry):
		txn.error = _("Its entry is a draft until someone approves it.")


def _party_in_company_currency(txn, settings, source) -> bool:
	"""A Payment Entry here assumes one currency; anything else posts as a Journal Entry, which converts."""
	from erpnext.accounts.party import get_party_account

	party_account = get_party_account(txn.party_type, txn.party, settings.company)
	return _single_currency(settings.company, source.account, party_account)


def post_transfer_pair(txn, counterpart, settings, source):
	other_doc = frappe.get_doc("Modem Message", counterpart.name)
	other_source = frappe.get_cached_doc("Modem Source", other_doc.source)

	already_transfer = (
		other_doc.status == "Posted" and other_doc.is_transfer and other_doc.offset_account == source.account
	)

	if already_transfer:
		# the other side already moved the money; only our charges are left
		txn.is_transfer = 1
		txn.offset_account = other_source.account
		txn.party_type = txn.party = None
		if flt(txn.charges):
			txn.charges_entry = make_charges_entry(txn, settings, source)
		_link(txn, other_doc)
		txn.status = "Linked"
		txn.error = _("Transfer already recorded by {0}").format(other_doc.name)
		return

	if other_doc.status == "Posted":
		if not cint(settings.auto_fix_transfer_duplicates):
			# leave both as they are; just post ours normally
			txn.journal_entry = make_journal_entry(txn, settings, source)
			txn.status = "Posted"
			txn.error = _("Possible transfer with {0}; auto-fix is off").format(other_doc.name)
			return
		undo_posting(other_doc)

	# we post the transfer, the other side becomes 'Linked' (keeps its own charges)
	txn.is_transfer = 1
	txn.offset_account = other_source.account
	txn.party_type = txn.party = None
	txn.journal_entry = make_journal_entry(txn, settings, source)

	other_doc.is_transfer = 1
	other_doc.offset_account = source.account
	other_doc.party_type = other_doc.party = None
	if flt(other_doc.charges):
		other_doc.charges_entry = make_charges_entry(other_doc, settings, other_source)
	other_doc.status = "Linked"
	other_doc.error = _("Transfer recorded by {0}").format(txn.name)
	_link(txn, other_doc)
	if bank.enabled(settings):
		bank.settle(other_doc, other_source, settings, [("Journal Entry", txn.journal_entry)])
	_save(other_doc)
	txn.status = "Posted"


def _link(a, b):
	a.linked_transaction = b.name
	b.linked_transaction = a.name
	frappe.db.set_value("Modem Message", b.name, "linked_transaction", a.name, update_modified=False)


def unlink_counterpart(txn):
	"""Before re-processing one side of a transfer, put the other side back to
	'Parsed' so the pair is rebuilt from scratch."""
	other_name = txn.linked_transaction
	txn.linked_transaction = None
	if not other_name or not frappe.db.exists("Modem Message", other_name):
		return
	other = frappe.get_doc("Modem Message", other_name)
	other.linked_transaction = None
	if other.status == "Linked":
		undo_posting(other)
		other.status = "Parsed"
		other.error = _("Unlinked while {0} was re-processed").format(txn.name)
	_save(other)


def undo_posting(txn):
	bank.cancel(txn)
	for fieldname, doctype in (
		("journal_entry", "Journal Entry"),
		("payment_entry", "Payment Entry"),
		("charges_entry", "Journal Entry"),
	):
		name = txn.get(fieldname)
		if not name or not frappe.db.exists(doctype, name):
			txn.set(fieldname, None)
			continue
		doc = frappe.get_doc(doctype, name)
		doc.flags.ignore_permissions = True
		if doc.docstatus == 1:
			doc.cancel()
		elif doc.docstatus == 0:
			frappe.delete_doc(doctype, name, ignore_permissions=True, force=True)
		txn.set(fieldname, None)
	txn.status = "Pending"


def _cost_center(txn, settings):
	if txn.rule:
		cc = frappe.db.get_value("Modem Rule", txn.rule, "cost_center")
		if cc:
			return cc
	return settings.cost_center or frappe.get_cached_value("Company", settings.company, "cost_center")


def _row(account, debit=0.0, credit=0.0, cost_center=None, party_type=None, party=None):
	row = {
		"account": account,
		"debit_in_account_currency": flt(debit, 2),
		"credit_in_account_currency": flt(credit, 2),
		"cost_center": cost_center,
	}
	account_type = frappe.get_cached_value("Account", account, "account_type")
	if party and account_type in ("Receivable", "Payable"):
		row.update({"party_type": party_type, "party": party})
		if (party_type == "Customer" and credit) or (party_type == "Supplier" and debit):
			row["is_advance"] = "Yes"
	return row


def _remark(txn, source):
	parts = [f"{source.name} {txn.transaction_type or ''} {txn.reference or ''}".strip()]
	if txn.counterparty:
		parts.append(txn.counterparty)
	if txn.counterparty_account:
		parts.append(f"A/C {txn.counterparty_account}")
	parts.append(f"[{txn.name}]")
	parts.append(txn.message or "")
	return "\n".join(parts)[:2000]


def _new_je(txn, settings, voucher_type, remark):
	je = frappe.new_doc("Journal Entry")
	je.voucher_type = voucher_type
	je.company = settings.company
	je.posting_date = getdate(txn.transaction_date)
	je.cheque_no = (txn.reference or txn.name)[:140]
	je.cheque_date = je.posting_date
	je.pay_to_recd_from = (txn.counterparty or "")[:140] or None
	je.user_remark = remark
	je.flags.ignore_permissions = True
	je.flags.source_account = frappe.get_cached_value("Modem Source", txn.source, "account")
	return je


def _currency(account):
	return frappe.get_cached_value("Account", account, "account_currency")


def _company_currency(company):
	return frappe.get_cached_value("Company", company, "default_currency")


def _convert_rows(je, source_account):
	"""The SMS amount is in the source account's currency. Rows in another currency get it
	converted at the day's rate, and the entry is marked multi-currency, which ERPNext requires."""
	from erpnext.setup.utils import get_exchange_rate

	company_currency = _company_currency(je.company)
	source_currency = _currency(source_account) or company_currency
	if all(
		(_currency(r.account) or company_currency) == source_currency == company_currency for r in je.accounts
	):
		return
	je.multi_currency = 1
	day = str(je.posting_date)

	def to_company(currency):
		return 1 if currency == company_currency else flt(get_exchange_rate(currency, company_currency, day))

	source_rate = to_company(source_currency)
	for r in je.accounts:
		currency = _currency(r.account) or company_currency
		rate = to_company(currency)
		if not rate or not source_rate:
			frappe.throw(_("No exchange rate from {0} to {1} on {2}").format(currency, company_currency, day))
		_convert_row(r, source_rate, rate)


def _convert_row(row, source_rate, rate):
	"""Pins the row's rate to its exact company-currency value, so rounding never unbalances the entry."""
	for field in ("debit", "credit"):
		in_company = flt(flt(row.get(f"{field}_in_account_currency")) * source_rate, 2)
		in_account = flt(in_company / rate, 2)
		row.set(f"{field}_in_account_currency", in_account)
		if in_account:
			row.exchange_rate = flt(in_company / in_account, 9)
	row.exchange_rate = row.exchange_rate or rate


def _single_currency(company, *accounts) -> bool:
	return all(_currency(a) == _company_currency(company) for a in accounts)


def _finish(doc, settings):
	if doc.doctype == "Journal Entry":
		_convert_rows(doc, doc.flags.source_account)
	doc.insert(ignore_permissions=True)
	# where the site has people approve these, a message does not get to skip them
	if cint(settings.submit_entries) and not get_workflow_name(doc.doctype):
		doc.submit()
	return doc.name


def is_draft(doctype: str, name: str | None) -> bool:
	return bool(name) and frappe.db.get_value(doctype, name, "docstatus") == 0


def make_journal_entry(txn, settings, source):
	if not txn.offset_account:
		frappe.throw(_("No offset account could be determined"))
	amount, charges = flt(txn.amount, 2), flt(txn.charges, 2)
	cc = _cost_center(txn, settings)
	src = source.account
	party_type = txn.party_type if not txn.is_transfer else None
	party = txn.party if not txn.is_transfer else None

	contra = txn.is_transfer and txn.transaction_type not in LOANS
	je = _new_je(txn, settings, "Contra Entry" if contra else "Bank Entry", _remark(txn, source))
	if txn.direction == IN and txn.transaction_type in LOANS:
		# the fee is not taken from the money received: it is owed on top of it
		je.append("accounts", _row(src, debit=amount, cost_center=cc))
		if charges:
			je.append("accounts", _row(settings.charges_account, debit=charges, cost_center=cc))
		je.append("accounts", _row(txn.offset_account, credit=amount + charges, cost_center=cc))
	elif txn.direction == IN:
		je.append("accounts", _row(src, debit=amount, cost_center=cc))
		je.append(
			"accounts",
			_row(txn.offset_account, credit=amount, cost_center=cc, party_type=party_type, party=party),
		)
		if charges:
			je.append("accounts", _row(settings.charges_account, debit=charges, cost_center=cc))
			je.append("accounts", _row(src, credit=charges, cost_center=cc))
	else:
		je.append(
			"accounts",
			_row(txn.offset_account, debit=amount, cost_center=cc, party_type=party_type, party=party),
		)
		if charges:
			je.append("accounts", _row(settings.charges_account, debit=charges, cost_center=cc))
		je.append("accounts", _row(src, credit=amount + charges, cost_center=cc))
	return _finish(je, settings)


def make_charges_entry(txn, settings, source):
	charges = flt(txn.charges, 2)
	cc = _cost_center(txn, settings)
	je = _new_je(txn, settings, "Bank Entry", _("Charges: ") + _remark(txn, source))
	je.append("accounts", _row(settings.charges_account, debit=charges, cost_center=cc))
	je.append("accounts", _row(source.account, credit=charges, cost_center=cc))
	return _finish(je, settings)


def make_payment_entry(txn, settings, source):
	from erpnext.accounts.party import get_party_account

	invoice = payments.books_target(txn)
	party_account = (invoice and invoice.debit_to) or get_party_account(
		txn.party_type, txn.party, settings.company
	)
	pe = frappe.new_doc("Payment Entry")
	pe.payment_type = "Receive" if txn.direction == IN else "Pay"
	pe.company = settings.company
	pe.posting_date = getdate(txn.transaction_date)
	pe.party_type = txn.party_type
	pe.party = txn.party
	if pe.payment_type == "Receive":
		pe.paid_from, pe.paid_to = party_account, source.account
	else:
		pe.paid_from, pe.paid_to = source.account, party_account
	pe.paid_amount = pe.received_amount = flt(txn.amount, 2)
	pe.source_exchange_rate = pe.target_exchange_rate = 1
	pe.reference_no = (txn.reference or txn.name)[:140]
	pe.reference_date = pe.posting_date
	pe.cost_center = _cost_center(txn, settings)
	pe.remarks = _remark(txn, source)
	if source.bank_account:
		pe.bank_account = source.bank_account
	pe.flags.ignore_permissions = True
	pe.setup_party_account_field()
	pe.set_missing_values()
	if invoice and invoice.customer == txn.party and invoice.outstanding > 0:
		pe.append(
			"references",
			{
				"reference_doctype": invoice.doctype,
				"reference_name": invoice.name,
				"allocated_amount": min(flt(txn.amount, 2), invoice.outstanding),
			},
		)
	txn.offset_account = party_account
	return _finish(pe, settings)


# ---------------------------------------------------------------------------
# parties & banks
# ---------------------------------------------------------------------------
def set_party(txn, settings):
	if not txn.counterparty:
		return
	party_type = settings.incoming_party_type if txn.direction == IN else settings.outgoing_party_type
	party_type = party_type or ("Customer" if txn.direction == IN else "Supplier")
	party = get_or_create_party(party_type, txn.counterparty, txn.counterparty_phone, settings)
	if party:
		txn.party_type, txn.party = party_type, party


def _phone_variants(phone: str | None) -> list[str]:
	if not phone or is_masked(phone):
		return []
	p = normalize_phone(phone)
	if not p:
		return []
	out = {p}
	if p.startswith("254") and len(p) == 12:
		out.update({"0" + p[3:], "+" + p})
	return sorted(out)


def find_party_by_phone(party_type, phone):
	variants = _phone_variants(phone)
	if not variants:
		return None
	rows = frappe.db.sql(
		"""
		select dl.link_name
		from `tabContact Phone` cp
		join `tabDynamic Link` dl on dl.parent = cp.parent and dl.parenttype = 'Contact'
		where dl.link_doctype = %(party_type)s
			and replace(replace(replace(cp.phone, ' ', ''), '-', ''), '+', '') in %(variants)s
		limit 1
	""",
		{"party_type": party_type, "variants": tuple(v.lstrip("+") for v in variants)},
	)
	return rows[0][0] if rows else None


def _leaf(doctype: str, *choices) -> str | None:
	"""The first choice a party can belong to: a group such as All Customer Groups cannot hold one."""
	for choice in choices:
		if choice and not frappe.db.get_value(doctype, choice, "is_group"):
			return choice
	return frappe.db.get_value(doctype, {"is_group": 0})


def get_or_create_party(party_type, name, phone, settings):
	party = find_party_by_phone(party_type, phone)
	if party:
		return party
	name_field = PARTY_NAME_FIELD.get(party_type)
	if not name_field:
		return None
	party = frappe.db.get_value(party_type, {name_field: name}) or (
		frappe.db.exists(party_type, name) and name
	)
	if party:
		return party
	if not cint(settings.auto_create_party) or party_type not in ("Customer", "Supplier"):
		return None

	looks_like_person = bool(re.fullmatch(r"[A-Za-z'\- ]+", name)) and 2 <= len(name.split()) <= 4
	if party_type == "Customer":
		doc = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": name,
				"customer_type": "Individual" if looks_like_person else "Company",
				"customer_group": _leaf(
					"Customer Group",
					settings.customer_group,
					frappe.db.get_single_value("Selling Settings", "customer_group"),
				),
				"territory": _leaf(
					"Territory",
					settings.territory,
					frappe.db.get_single_value("Selling Settings", "territory"),
				),
			}
		)
	else:
		doc = frappe.get_doc(
			{
				"doctype": "Supplier",
				"supplier_name": name,
				"supplier_type": "Individual" if looks_like_person else "Company",
				"supplier_group": _leaf(
					"Supplier Group",
					settings.supplier_group,
					frappe.db.get_single_value("Buying Settings", "supplier_group"),
				),
			}
		)
	doc.flags.ignore_permissions = True
	doc.flags.ignore_mandatory = True
	doc.insert()

	if _phone_variants(phone):
		contact = frappe.get_doc({"doctype": "Contact", "first_name": name[:140]})
		contact.append("phone_nos", {"phone": normalize_phone(phone), "is_primary_mobile_no": 1})
		contact.append("links", {"link_doctype": party_type, "link_name": doc.name})
		contact.flags.ignore_permissions = True
		contact.insert()
	return doc.name


def ensure_bank(bank_name: str | None) -> str | None:
	if not bank_name or not site.has_erpnext():
		return None
	bank_name = bank_name.strip()[:140]
	if frappe.db.exists("Bank", bank_name):
		return bank_name
	existing = frappe.db.get_value("Bank", {"bank_name": bank_name})
	if existing:
		return existing
	if not cint(frappe.db.get_single_value("Modem Settings", "auto_create_bank")):
		return None
	doc = frappe.get_doc({"doctype": "Bank", "bank_name": bank_name})
	doc.insert(ignore_permissions=True)
	return doc.name


def create_party_bank_account(txn):
	"""Record the counterparty's bank account (e.g. a supplier paid to their
	Equity account) as a Bank Account on that party."""
	if not (txn.party and txn.counterparty_bank and txn.counterparty_account) or txn.is_transfer:
		return
	if is_masked(txn.counterparty_account) or len(re.sub(r"\D", "", txn.counterparty_account)) < 6:
		return
	if frappe.db.exists(
		"Bank Account",
		{
			"party_type": txn.party_type,
			"party": txn.party,
			"bank": txn.counterparty_bank,
			"bank_account_no": txn.counterparty_account,
		},
	):
		return
	try:
		frappe.get_doc(
			{
				"doctype": "Bank Account",
				"account_name": txn.party[:120],
				"bank": txn.counterparty_bank,
				"party_type": txn.party_type,
				"party": txn.party,
				"bank_account_no": txn.counterparty_account,
				"is_company_account": 0,
			}
		).insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		pass
