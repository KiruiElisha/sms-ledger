# Copyright (c) 2026, Sol and contributors
# For license information, please see license.txt

import secrets
from urllib.parse import urlparse

import frappe
from frappe import _
from frappe.model.document import Document

from modem.pay import hash_key


class ModemConnectedSite(Document):
	def validate(self):
		for field in ("site_url", "callback_url"):
			value = (self.get(field) or "").strip().rstrip("/" if field == "site_url" else "")
			self.set(field, value or None)
			if value and (urlparse(value).scheme not in ("http", "https") or not urlparse(value).netloc):
				frappe.throw(_("{0} must start with https://").format(self.meta.get_label(field)))
		if self.callback_url and not self.get("callback_secret"):
			self.callback_secret = secrets.token_hex(24)

	def new_key(self) -> str:
		"""Makes the key and keeps only its fingerprint. The old key stops working."""
		key = f"modem_{secrets.token_urlsafe(32)}"
		self.key_hash, self.key_hint = hash_key(key), f"{key[:10]}…{key[-4:]}"
		return key
