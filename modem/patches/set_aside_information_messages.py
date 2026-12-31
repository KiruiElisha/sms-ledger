import frappe

from modem.parsers import information


def execute():
	"""Balance checks, declined cards and loan offers used to wait under Needs attention."""
	for row in frappe.get_all(
		"Modem Message", filters={"status": "Unparsed"}, fields=["name", "message"], limit_page_length=0
	):
		if reason := information(row.message):
			frappe.db.set_value(
				"Modem Message", row.name, {"status": "Ignored", "error": reason}, update_modified=False
			)
