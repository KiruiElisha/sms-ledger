"""HTTP API used by the phone app (and the desk buttons).

Phone app authentication: token auth of an ERPNext user that has the
"Modem Device" role.
    Authorization: token <api_key>:<api_secret>

GET  /api/method/modem.api.get_config
POST /api/method/modem.api.ingest   {"device_id": "...", "messages": [
        {"id": "<phone row id>", "sender": "MPESA", "body": "...", "timestamp": 1729500000000,
         "line": "<phone number of the SIM it arrived on, optional>"}, ...]}
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

import frappe
from frappe import _
from frappe.utils import cint, convert_utc_to_system_timezone, now_datetime

from modem import site
from modem.parsers import message_hash, parse_message
from modem.parsers.base import normalize_phone, same_phone
from modem.posting import _same_account, get_sources, process_transaction

DEVICE_ROLE = "Modem Device"
ALLOWED_ROLES = {DEVICE_ROLE, "System Manager", "Accounts Manager"}
MAX_BATCH = 500


def _check_access():
	if frappe.session.user == "Guest" or not ALLOWED_ROLES.intersection(frappe.get_roles()):
		frappe.throw(_("Not permitted"), frappe.PermissionError)


def _check_in():
	"""Remember that this device asked, so the Modem page can say when a phone has gone quiet."""
	frappe.cache.hset("modem:checkins", frappe.session.user, str(now_datetime()))


def checkins() -> dict:
	seen = frappe.cache.hgetall("modem:checkins") or {}
	return {frappe.safe_decode(user): at for user, at in seen.items()}


def _norm_sender(value: str) -> str:
	return re.sub(r"[^A-Z0-9]", "", (value or "").upper())


def match_source(sender: str, body: str, line: str | None = None):
	"""The enabled source whose sender IDs and keyword filters accept this message.

	One bank can have several sources, one per account. The account the money moved in decides
	between them: a transfer from one account to another names both. M-PESA never says which of your
	numbers a message is about, so there the line it arrived on decides."""
	accepted = _on_line(_sources_accepting(sender, body), line)
	if len(accepted) > 1:
		parsed = next((p for s in accepted if (p := parse_message(body, s.parser or "Bank Alert"))), None)
		if parsed and parsed.account_hint:
			for src in accepted:
				if src.account_mask and _same_account(src.account_mask, parsed.account_hint):
					return src
	return accepted[0] if accepted else None


def _on_line(sources: list, line: str | None) -> list:
	"""The sources this line may be recorded in. Never another line's source: that would put the money
	in the wrong account without anyone noticing."""
	if not line:
		return [] if needs_line(sources) else sources
	mine = [s for s in sources if s.line_number and same_phone(s.line_number, line)]
	return mine or [s for s in sources if not s.line_number]


def needs_line(sources: list) -> bool:
	"""Only the line can choose between these sources."""
	return len({normalize_phone(s.line_number) for s in sources if s.line_number}) > 1


def _sources_accepting(sender: str, body: str) -> list:
	accepted = []
	s = _norm_sender(sender)
	low = (body or "").lower()
	for src in get_sources():
		ok = False
		for row in src.senders:
			sid = _norm_sender(row["sender_id"])
			if not sid:
				continue
			mt = row.get("match_type") or "Exact"
			if (
				(mt == "Exact" and s == sid)
				or (mt == "Starts With" and s.startswith(sid))
				or (mt == "Contains" and sid in s)
			):
				ok = True
				break
		if not ok:
			continue
		if src.must_contain and not any(k in low for k in src.must_contain):
			continue
		if src.must_not_contain and any(k in low for k in src.must_not_contain):
			continue
		accepted.append(src)
	return accepted


def _to_system_datetime(timestamp_ms) -> datetime | None:
	try:
		ts = int(timestamp_ms) / 1000.0
	except (TypeError, ValueError):
		return None
	utc = datetime.fromtimestamp(ts, tz=timezone.utc).replace(tzinfo=None)
	return convert_utc_to_system_timezone(utc).replace(tzinfo=None)


@frappe.whitelist(methods=["GET", "POST"])
def get_config():
	_check_access()
	if DEVICE_ROLE in frappe.get_roles():
		_check_in()
	settings = frappe.get_cached_doc("Modem Settings")
	return {
		"enabled": cint(settings.enabled),
		"sync_days_back": cint(settings.sync_days_back) or 30,
		"server_time": str(now_datetime()),
		"user": frappe.session.user,
		"business_name": site.business_name(settings),
		"sources": [
			{
				"source": s.name,
				"line": s.line_number or "",
				"senders": [
					{"sender_id": r["sender_id"], "match_type": r.get("match_type") or "Exact"}
					for r in s.senders
				],
			}
			for s in get_sources()
		],
	}


@frappe.whitelist(methods=["POST"])
def ingest(messages=None, device_id=None):
	_check_access()
	messages = frappe.parse_json(messages) if isinstance(messages, str) else (messages or [])
	if not isinstance(messages, list):
		frappe.throw(_("messages must be a list"))
	if len(messages) > MAX_BATCH:
		frappe.throw(_("Send at most {0} messages per request").format(MAX_BATCH))

	results, new_names = [], []
	for m in messages:
		m = frappe._dict(m or {})
		sender, body = (m.sender or "").strip(), (m.body or "").strip()
		if not sender or not body:
			results.append({"id": m.id, "status": "invalid"})
			continue
		line = re.sub(r"[^\d+]", "", str(m.line or ""))[:20]
		source = match_source(sender, body, line)
		if not source:
			waiting = not line and needs_line(_sources_accepting(sender, body))
			results.append({"id": m.id, "status": "needs_line" if waiting else "skipped"})
			continue

		h = message_hash(sender, body)
		existing = frappe.db.get_value("Modem Message", {"message_hash": h}, "name")
		if existing:
			results.append({"id": m.id, "status": "duplicate", "name": existing})
			continue

		frappe.db.savepoint("sms_ingest")
		received_at = _to_system_datetime(m.timestamp) or now_datetime()
		try:
			doc = frappe.get_doc(
				{
					"doctype": "Modem Message",
					"source": source.name,
					"sender": sender[:140],
					"message": body,
					"message_hash": h,
					"received_at": received_at,
					# the SMS's own date replaces this once parsed; until then the feed sorts by arrival
					"transaction_date": received_at,
					"device_id": (device_id or m.device_id or "")[:140],
					"line_number": line,
					"status": "Pending",
				}
			)
			doc.flags.ignore_permissions = True
			doc.insert()
		except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
			frappe.db.rollback(save_point="sms_ingest")
			results.append(
				{
					"id": m.id,
					"status": "duplicate",
					"name": frappe.db.get_value("Modem Message", {"message_hash": h}, "name"),
				}
			)
			continue
		new_names.append(doc.name)
		results.append({"id": m.id, "status": "accepted", "name": doc.name})

	if new_names:
		frappe.enqueue(
			"modem.posting.process_transactions",
			queue="short",
			names=new_names,
			enqueue_after_commit=True,
			timeout=1500,
		)

	return {
		"accepted": len(new_names),
		"duplicates": sum(1 for r in results if r["status"] == "duplicate"),
		"needs_line": sum(1 for r in results if r["status"] == "needs_line"),
		"skipped": sum(1 for r in results if r["status"] in ("skipped", "invalid")),
		"results": results,
	}


@frappe.whitelist()
def reprocess(name: str):
	"""Desk button. Cancels any entries already made for this message and runs it again."""
	frappe.has_permission("Modem Message", "write", doc=name, throw=True)
	if site.posts_to_accounts() and not frappe.has_permission("Journal Entry", "cancel"):
		frappe.throw(_("You need permission to cancel Journal Entries to re-process."))
	txn = process_transaction(name, force=True)
	return {"status": txn.status if txn else None, "error": txn.error if txn else None}


@frappe.whitelist()
def process_selected(names):
	"""List-view action: process Pending / Parsed / Failed messages."""
	names = frappe.parse_json(names) if isinstance(names, str) else names
	frappe.has_permission("Modem Message", "write", throw=True)
	done = []
	for name in names or []:
		status = frappe.db.get_value("Modem Message", name, "status")
		if status in ("Pending", "Parsed", "Failed", "Unparsed"):
			txn = process_transaction(name, force=True)
			done.append({"name": name, "status": txn.status if txn else None})
	return done


@frappe.whitelist()
def test_parse(source: str, message: str, sender: str | None = None):
	"""Modem Source 'Test Message' button: shows what the parser extracts, without saving."""
	frappe.has_permission("Modem Source", "read", doc=source, throw=True)
	src = frappe.get_doc("Modem Source", source)
	patterns = [
		{"regex": p.regex, "direction": p.direction, "transaction_type": p.transaction_type}
		for p in src.patterns
		if p.enabled
	]
	parsed = parse_message(message, src.parser, patterns)
	accepted_by = None
	if sender:
		match = match_source(sender, message)
		accepted_by = match.name if match else None
	return {
		"parsed": parsed.as_dict() if parsed else None,
		"accepted_by_source": accepted_by,
	}
