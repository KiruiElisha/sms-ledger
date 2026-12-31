"""Generic bank-alert parser (used for KCB and any other bank).

Banks don't publish their SMS templates and change wording often, so this
parser works from keywords instead of one fixed template:

  direction   credited / received / deposited  vs  debited / withdrawn / sent / paid
  amount      first KES/Ksh figure that isn't a balance, charge or fee
  balance     "Bal", "Avail Bal", "Balance is" + figure
  charges     "charge(s)", "fee", "cost" + figure
  reference   "Ref", "Ref No", "Reference", "Txn ID", "Transaction ID", or an
              M-PESA code mentioned in the message
  party       "from X" (credits) / "to X" (debits)
  own account "A/C ****1234", "account 1234XXXX5678"

If a bank's wording doesn't fit, add a regex on the Modem Source (Patterns
table) — custom patterns are always tried before this parser.
"""

from __future__ import annotations

import re

from .base import (
	BANK_CREDIT,
	BANK_DEBIT,
	IN,
	OUT,
	ParsedTransaction,
	clean_name,
	detect_bank,
	is_phone,
	normalize_text,
	parse_amount,
	parse_datetime,
	split_name_and_number,
)

F = re.IGNORECASE

CUR = r"(?:KES|Ksh|KSH|Kshs|KShs)\.?\s?"
NUM = r"([\d,]+(?:\.\d{1,2})?)"
AMOUNT_RE = re.compile(CUR + NUM, F)

CREDIT_WORDS = re.compile(
	r"\b(credited|received|deposited|deposit\s+of|has\s+been\s+paid\s+into|incoming|cr\b)", F
)
DEBIT_WORDS = re.compile(
	r"\b(debited|withdrawn|withdrawal|sent\s+to|sent\s+from|paid\s+to|payment\s+to|purchase|transferred\s+to|dr\b)",
	F,
)

BALANCE_RE = re.compile(
	r"(?:avail(?:able)?\.?\s*|actual\s*|ledger\s*|new\s*|a/c\s*)?bal(?:ance)?\.?\s*(?:is|of)?\s*:?\s*"
	+ CUR
	+ NUM,
	F,
)
CHARGE_RE = re.compile(
	r"(?:charges?|fees?|transaction\s+cost|excise\s+duty)\s*(?:of|is|:)?\s*" + CUR + NUM, F
)
REF_RE = re.compile(
	r"(?:ref(?:erence)?\.?\s*(?:no\.?|number|code)?|txn\s*(?:id|ref)|transaction\s*(?:id|ref(?:erence)?|code)|"
	r"mpesa\s*(?:ref|code)|m-pesa\s*(?:ref|code))\s*[:#.\-]?\s*([A-Z0-9][A-Z0-9\-/]{4,})",
	F,
)
# KCB starts its own alerts with the transaction code: "MBNHE3TF7P9589O2 KES 2,000.00 sent from ..."
LEAD_REF_RE = re.compile(r"^([A-Z0-9]{8,24})\b")
MPESA_REF_RE = re.compile(r"m-?pesa\s*(?:ref(?:erence)?|code)\.?\s*[:#\-]?\s*([A-Z0-9]{10})\b", F)
SENT_FROM_RE = re.compile(r"\bsent\s+from\s+([\dXx\*]{3,})", F)
# KCB's notice to whoever received money it sent to M-PESA or another wallet. The money is
# recorded by the wallet's own message, so this one posts nothing.
RECIPIENT_NOTICE_RE = re.compile(r"\bconfirmed\b.*\breceived\s+from\b.*\bvia\s+[A-Za-z]", F)
LEADING_NUMBER_RE = re.compile(r"^(\+?[\d\*xX]{6,})\s*-\s*(.+)$")
MPESA_CODE_RE = re.compile(r"\b([A-Z]{1,3}[A-Z0-9]{7,9})\b")
ACCOUNT_RE = re.compile(
	r"(?:a/c|acc(?:ount)?|acct)\.?\s*(?:no\.?|number)?\s*(?:ending\s*(?:in|with)?\s*)?:?\s*([\dXx\*]{3,}[\dXx\*\-]*)",
	F,
)

MASKED = r"[\dXx]+\*+\d{3,}"
AMOUNT = r"(?P<amount>[\d,]+(?:\.\d{1,2})?)"
WHEN = r"(?P<date>\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})\s+(?P<time>\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?)"
COST_RE = re.compile(r"\bcost\s+" + CUR + NUM, F)

# KCB's own wording for money leaving an account:
#   "MBN... Completed. Your SEND TO M-PESA request of KES 400.00 from 128****001 to 254****002 - JANE at ..."
#   "KES 2,000.00 SEND TO KCB from 128****001 to - ACME LTD 135****002 on ..."
#   "Successful! KES 925.00 paid from 128****001 to eCITIZEN for ABC on ..."
SEND_RES = [
	re.compile(
		rf"^(?P<ref>[A-Z0-9]{{8,24}})\s+Completed\.\s*Your\s+SEND\s+TO\s+(?P<via>[\w\-]+)\s+request\s+of\s+{CUR}{AMOUNT}"
		rf"\s+from\s+(?P<own>{MASKED})\s+to\s+(?P<to>.+?)\s+at\s+{WHEN}\s+has\s+been\s+processed\s+successfully",
		F,
	),
	re.compile(
		rf"^(?:(?P<ref>[A-Z0-9]{{8,24}})\s+)?{CUR}{AMOUNT}\s+SEND\s+TO\s+(?P<via>[\w\-]+)\s+from\s+(?P<own>{MASKED})"
		rf"\s+to\s+(?P<to>.+?)\s+on\s+{WHEN}",
		F,
	),
	re.compile(
		rf"^Successful!\s*{CUR}{AMOUNT}\s+paid\s+from\s+(?P<own>{MASKED})"
		rf"\s+to\s+(?P<to>.+?)\s+(?:for\s+\S+\s+)?on\s+{WHEN}",
		F,
	),
]
# "KES 419.00 paid on KCB card 4180***0001 at SHOP on 08/12/2026 10:00am. Bal KES 2,547.42."
# The clock is 24-hour with am/pm stuck on the end ("15:00pm").
CARD_PAID_RE = re.compile(
	r"^(?P<currency>[A-Z]{3})\s?"
	+ AMOUNT
	+ r"\s+(?:paid|transaction\s+made)\s+on\s+\w+\s+card\s+(?P<card>[\dXx*]+)"
	r"\s+at\s+(?P<shop>.+?)\s+on\s+(?P<date>\d{1,2}/\d{1,2}/\d{4})\s+(?P<time>\d{1,2}:\d{2})\s*(?:[ap]m)?\s*[.,]",
	F,
)
CARD_REVERSED_RE = re.compile(
	r"\bcard\s+(?P<card>[\dXx*]+)\s+transaction\s+(?P<currency>[A-Z]{3})\s?"
	+ AMOUNT
	+ r"\s+at\s+(?P<shop>.+?)"
	r"\s+on\s+(?P<date>\d{1,2}/\d{1,2}/\d{4})\s+(?P<time>\d{1,2}:\d{2})\s*(?:[ap]m)?\s+has\s+been\s+reversed",
	F,
)
DECLINED_RE = re.compile(r"\bhas\s+been\s+declined\b", F)

DATE_PATTERNS = [
	# 20/10/2025 at 3:15 PM | 20-10-2025 15:15 | 2025-10-20 15:15:00
	re.compile(
		r"(\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4})\s*(?:at\s*)?(\d{1,2}:\d{2}(?::\d{2})?\s*(?:[AP]M)?)?", F
	),
	re.compile(r"(\d{4}-\d{2}-\d{2})\s*(?:at\s*)?(\d{1,2}:\d{2}(?::\d{2})?)?", F),
	# 20-Oct-2025 / 20 Oct 2025
	re.compile(
		r"(\d{1,2}[\s\-/][A-Za-z]{3,9}[\s\-/]\d{2,4})\s*(?:at\s*)?(\d{1,2}:\d{2}(?::\d{2})?\s*(?:[AP]M)?)?", F
	),
]

# "from JOHN DOE on ..." / "to JOHN DOE via ..."
PARTY_STOP = r"(?=\s+(?:on|ref|reference|via|at|for|through|using|in|into|txn|transaction|a/c|acc|account|bal|avail|is|has|date)\b|[.,;]|$)"
FROM_RE = re.compile(r"\bfrom\s+(.+?)" + PARTY_STOP, F)
TO_RE = re.compile(r"\b(?:to|paid\s+to|sent\s+to|payment\s+to)\s+(.+?)" + PARTY_STOP, F)
NOT_PARTY = re.compile(r"^(?:your|you|the|a/c|account|acc|ac|mobile|wallet|kes|ksh)\b", F)


def _first_amount(text: str) -> float | None:
	"""First currency figure that is not labelled as a balance / charge."""
	for m in AMOUNT_RE.finditer(text):
		before = text[max(0, m.start() - 30) : m.start()].lower()
		if re.search(r"bal(ance)?|charge|fee|cost|duty|limit", before):
			continue
		amount = parse_amount(m.group(1))
		if amount:
			return amount
	return None


def _party(text: str, direction: str) -> tuple[str | None, str | None]:
	regex = FROM_RE if direction == IN else TO_RE
	for m in regex.finditer(text):
		candidate = clean_name(m.group(1))
		if not candidate or NOT_PARTY.match(candidate):
			continue
		if re.fullmatch(r"[\d\s,.]+", candidate):  # just a number
			continue
		if AMOUNT_RE.match(candidate):
			continue
		if lead := LEADING_NUMBER_RE.match(candidate):  # "254****381 - JOHN DOE"
			return clean_name(lead.group(2)), lead.group(1)
		return split_name_and_number(candidate)
	return None, None


def _datetime(text: str):
	for regex in DATE_PATTERNS:
		for m in regex.finditer(text):
			dt = parse_datetime(m.group(1), (m.group(2) or "").replace(".", ""))
			if dt:
				return dt
	return None


def parse(
	body: str, transaction_type_credit: str = BANK_CREDIT, transaction_type_debit: str = BANK_DEBIT
) -> ParsedTransaction | None:
	text = normalize_text(body)
	if DECLINED_RE.search(text):
		return None
	if known := _card(text, transaction_type_credit, transaction_type_debit) or _send(
		text, transaction_type_debit
	):
		return known
	if not AMOUNT_RE.search(text):
		return None

	credit = CREDIT_WORDS.search(text)
	debit = DEBIT_WORDS.search(text)
	if credit and debit:
		# whichever keyword appears first describes the transaction
		direction = IN if credit.start() < debit.start() else OUT
	elif credit:
		direction = IN
	elif debit:
		direction = OUT
	else:
		return None

	amount = _first_amount(text)
	if not amount:
		return None

	bal_m = BALANCE_RE.search(text)
	charge_m = CHARGE_RE.search(text)
	reference, related = _references(text)
	acct_m = ACCOUNT_RE.search(text) or SENT_FROM_RE.search(text)
	party, number = _party(text, direction)

	return ParsedTransaction(
		direction=direction,
		transaction_type=transaction_type_credit if direction == IN else transaction_type_debit,
		amount=amount,
		reference=reference,
		related_reference=related,
		charges=parse_amount(charge_m.group(1)) or 0.0 if charge_m else 0.0,
		balance=parse_amount(bal_m.group(1)) if bal_m else None,
		counterparty=party,
		counterparty_phone=number if is_phone(number) else None,
		counterparty_account=number if number and not is_phone(number) else None,
		counterparty_bank=detect_bank(party),
		transaction_datetime=_datetime(text),
		account_hint=acct_m.group(1) if acct_m else None,
		notice=_notice(text),
	)


def _send(text: str, transaction_type: str) -> ParsedTransaction | None:
	m = next((m for regex in SEND_RES if (m := regex.search(text))), None)
	if not m:
		return None
	found = m.groupdict()
	name, number = _name_and_masked_number(found["to"])
	reference, related = _references(text)
	cost = COST_RE.search(text)
	# KCB to KCB can be another account of yours: the bank and the account number tell
	bank = detect_bank("KCB") if (found.get("via") or "").upper() == "KCB" else detect_bank(name)
	return ParsedTransaction(
		direction=OUT,
		transaction_type=transaction_type,
		amount=parse_amount(found["amount"]),
		reference=found.get("ref") or (reference if reference != related else None),
		related_reference=related,
		charges=parse_amount(cost.group(1)) or 0.0 if cost else 0.0,
		counterparty=name,
		counterparty_account=number,
		counterparty_bank=bank,
		transaction_datetime=parse_datetime(m.group("date"), m.group("time")),
		account_hint=m.group("own"),
	)


def _name_and_masked_number(text: str) -> tuple[str | None, str | None]:
	""" "254****002 - JANE", "- ACME LTD 135****002", "135****002" or "eCITIZEN"."""
	number = re.search(MASKED, text)
	name = re.sub(MASKED, "", text).strip(" -")
	return (clean_name(name) if name else None), (number.group(0) if number else None)


def _card(text: str, credit: str, debit: str) -> ParsedTransaction | None:
	paid = CARD_PAID_RE.search(text)
	m = paid or CARD_REVERSED_RE.search(text)
	if not m:
		return None
	currency = m.group("currency").upper()
	shop = m.group("shop")
	bal_m = BALANCE_RE.search(text)
	attention = None
	if currency not in ("KES", "KSH"):
		what = "paid at" if paid else "returned by"
		attention = (
			f"{currency} {m.group('amount')} {what} {shop} by card. The message doesn't give the amount in "
			"shillings: record it from your bank statement"
		)
	return ParsedTransaction(
		direction=OUT if paid else IN,
		transaction_type=debit if paid else credit,
		amount=0.0 if attention else parse_amount(m.group("amount")),
		balance=parse_amount(bal_m.group(1)) if bal_m else None,
		counterparty=None if re.fullmatch(r"\+?[\d\s]+", shop) else clean_name(shop),
		transaction_datetime=parse_datetime(m.group("date"), m.group("time")),
		account_hint=m.group("card"),
		card=m.group("card"),
		attention=attention,
	)


def _notice(text: str) -> str | None:
	if RECIPIENT_NOTICE_RE.search(text):
		return "Notice to the recipient of a bank transfer: the receiving wallet's own message records it"
	return None


def _lead_reference(text: str) -> str | None:
	m = LEAD_REF_RE.match(text)
	code = m.group(1) if m else ""
	return code if re.search(r"\d", code) and re.search(r"[A-Z]", code) else None


def _references(text: str) -> tuple[str | None, str | None]:
	"""The bank's own reference, and the M-PESA code that pairs it with the M-PESA message."""
	mpesa_m = MPESA_REF_RE.search(text)
	related = mpesa_m.group(1).upper() if mpesa_m else None
	reference = _lead_reference(text)
	ref_m = REF_RE.search(text)
	if not reference and ref_m:
		reference = ref_m.group(1).strip("-/.").upper()
	if not reference:
		code_m = MPESA_CODE_RE.search(text)
		if code_m and re.search(r"\d", code_m.group(1)):
			reference = code_m.group(1)
	if (
		not related
		and reference
		and re.fullmatch(r"[A-Z0-9]{10}", reference)
		and re.search(r"m-?pesa", text, F)
	):
		related = reference  # keep the M-PESA code so the matching M-PESA message can be paired
	return reference, related
