"""Posting to ERPNext is now a setting. Sites that were posting go on posting."""

import frappe

from modem import site


def execute():
	if site.has_erpnext():
		frappe.db.set_single_value("Modem Settings", "post_to_accounts", 1)
