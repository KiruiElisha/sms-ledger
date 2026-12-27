import frappe


def execute():
	"""The page was called "modem", like the workspace, so its address always opened the workspace."""
	if frappe.db.exists("Page", "modem"):
		frappe.delete_doc("Page", "modem", force=True, ignore_permissions=True)
