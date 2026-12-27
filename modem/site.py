"""What kind of site Modem is on: any Frappe site, or one with ERPNext whose accounts it may post to."""

from __future__ import annotations

import frappe
from frappe.utils import cint


def has_erpnext() -> bool:
	return "erpnext" in frappe.get_installed_apps()


def posts_to_accounts(settings=None) -> bool:
	settings = settings or frappe.get_cached_doc("Modem Settings")
	return bool(cint(settings.get("post_to_accounts"))) and has_erpnext()


def currency(settings=None) -> str:
	settings = settings or frappe.get_cached_doc("Modem Settings")
	if settings.get("company") and posts_to_accounts(settings):
		return frappe.get_cached_value("Company", settings.company, "default_currency")
	return frappe.db.get_default("currency") or "KES"


def business_name(settings=None) -> str:
	settings = settings or frappe.get_cached_doc("Modem Settings")
	return settings.get("business_name") or settings.get("company") or ""


def may_open() -> bool:
	"""Who sees Modem on the apps screen."""
	return bool(frappe.has_permission("Modem Message", "read"))
