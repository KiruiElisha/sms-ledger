# Copyright (c) 2026, Sol and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_to_date, cint, flt, now_datetime

from modem import payments, site


class ModemPayment(Document):
	def autoname(self):
		# The name is the pay page's address: anyone who has it can open the page, so it cannot be guessed
		self.name = frappe.generate_hash(length=20)

	@property
	def pay_url(self) -> str:
		return payments.pay_url(self.name)

	def before_insert(self):
		settings = frappe.get_cached_doc("Modem Settings")
		self.status = "Waiting"
		self.paid_amount = 0
		self.currency = self.currency or site.currency(settings)
		self.account_number = (self.account_number or "").strip() or payments.new_account_number()
		self.expires_at = self.expires_at or add_to_date(
			now_datetime(), minutes=cint(settings.payment_minutes) or 60
		)

	def validate(self):
		if flt(self.amount) <= 0:
			frappe.throw(_("The amount must be more than 0."))
		if self.phone:
			phone = payments.normalize_phone(self.phone)
			if not phone or not phone.isdigit() or not 9 <= len(phone) <= 15:
				frappe.throw(_("{0} is not a phone number.").format(self.phone))
			self.phone = phone
