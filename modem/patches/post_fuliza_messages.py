import frappe


def execute():
	"""Fuliza draws and repayments used to be left Unparsed. The hourly job picks Pending ones up."""
	message = frappe.qb.DocType("Modem Message")
	(
		frappe.qb.update(message)
		.set(message.status, "Pending")
		.set(message.error, None)
		.where((message.status == "Unparsed") & message.message.like("%Fuliza M-PESA%"))
	).run()
