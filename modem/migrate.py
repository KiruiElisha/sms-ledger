"""Bring an SMS Ledger install's data into Modem, on the same site.

SMS Ledger was this app's old name. Its records live in their own tables (SMS Transaction, SMS
Source, ...), so installing Modem next to it copies them across once:

- settings, sources (with their senders and patterns) and rules, unchanged;
- every SMS Transaction as a Modem Message with the same name, status and entries, so the
  Journal and Payment Entries it made stay linked.

Nothing is posted again and nothing in SMS Ledger changes. Once Modem shows the messages, uninstall
SMS Ledger. Bank Transactions for the old messages are made only when asked
(Modem Settings > Record Past Messages), since they show up in bank reconciliation.
"""

from __future__ import annotations

import frappe

TABLES = (
	("SMS Ledger Rule", "Modem Rule"),
	("SMS Source", "Modem Source"),
	("SMS Source Sender", "Modem Source Sender"),
	("SMS Source Pattern", "Modem Source Pattern"),
	("SMS Transaction", "Modem Message"),
)
CHILD_PARENT = {"SMS Source Sender": "SMS Source", "SMS Source Pattern": "SMS Source"}


def _columns(doctype: str) -> list[str]:
	return [c[0] for c in frappe.db.sql(f"show columns from `tab{doctype}`")]


def _copy(old: str, new: str) -> int:
	if not frappe.db.table_exists(old) or not frappe.db.table_exists(new):
		return 0
	before = frappe.db.count(new)
	shared = [c for c in _columns(old) if c in set(_columns(new))]
	cols = ", ".join(f"`{c}`" for c in shared)
	child = old in CHILD_PARENT
	select = ", ".join("%(parent)s" if child and c == "parenttype" else f"`{c}`" for c in shared)
	frappe.db.sql(
		f"insert ignore into `tab{new}` ({cols}) select {select} from `tab{old}`",
		{"parent": "Modem Source"},
	)
	return frappe.db.count(new) - before


def _copy_settings() -> int:
	rows = frappe.db.sql(
		"select field, value from `tabSingles` where doctype = 'SMS Ledger Settings'", as_dict=True
	)
	if not rows or frappe.db.sql("select 1 from `tabSingles` where doctype = 'Modem Settings' limit 1"):
		return 0
	fields = {df.fieldname for df in frappe.get_meta("Modem Settings").fields}
	# settings SMS Ledger never had start as a new install would have them
	values = {"record_bank_transactions": "1", "auto_reconcile": "1", "match_window_days": "3"}
	values.update({r.field: r.value for r in rows if r.field in fields})
	for field, value in values.items():
		frappe.db.sql(
			"insert into `tabSingles` (doctype, field, value) values ('Modem Settings', %s, %s)",
			(field, value),
		)
	return len(values)


def import_from_sms_ledger() -> bool:
	"""True when there was an SMS Ledger install to bring across."""
	if not frappe.db.table_exists("SMS Transaction"):
		return False
	copied = {new: _copy(old, new) for old, new in TABLES}
	copied["Modem Settings"] = _copy_settings()
	from modem.install import give_old_devices_the_role

	give_old_devices_the_role()
	frappe.clear_cache()
	for key in ("modem:sources", "modem:rules"):
		frappe.cache.delete_value(key)
	frappe.db.commit()
	print(f"Modem: brought across from SMS Ledger {copied}")
	return True
