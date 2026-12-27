import frappe

DEVICE_ROLE = "Modem Device"
OLD_DEVICE_ROLE = "SMS Ledger Device"


USER_ROLE = "Modem User"


def ensure_user_role():
	"""Staff who ask for payments and watch them arrive, on sites without ERPNext's accounts roles."""
	if not frappe.db.exists("Role", USER_ROLE):
		frappe.get_doc({"doctype": "Role", "role_name": USER_ROLE, "desk_access": 1}).insert(
			ignore_permissions=True
		)


def ensure_role():
	if not frappe.db.exists("Role", DEVICE_ROLE):
		frappe.get_doc(
			{
				"doctype": "Role",
				"role_name": DEVICE_ROLE,
				"desk_access": 0,
				"description": "A phone or GSM modem bridge that sends SMS alerts to Modem",
			}
		).insert(ignore_permissions=True)


def give_old_devices_the_role():
	"""Users set up as SMS Ledger devices keep sending, under the new role."""
	if not frappe.db.exists("Role", OLD_DEVICE_ROLE):
		return
	users = frappe.get_all(
		"Has Role", filters={"role": OLD_DEVICE_ROLE, "parenttype": "User"}, pluck="parent"
	)
	for user in set(users):
		doc = frappe.get_doc("User", user)
		if DEVICE_ROLE not in [r.role for r in doc.roles]:
			doc.append("roles", {"role": DEVICE_ROLE})
			doc.flags.ignore_permissions = True
			doc.save()


def after_install():
	ensure_role()
	ensure_user_role()
	from modem.migrate import import_from_sms_ledger

	if not import_from_sms_ledger():
		create_default_sources()
	# after the import, which leaves settings alone once there are any
	from modem import site

	if site.has_erpnext():
		frappe.db.set_single_value("Modem Settings", "post_to_accounts", 1)


def after_migrate():
	ensure_role()
	ensure_user_role()
	give_old_devices_the_role()


def create_default_sources():
	"""Disabled starter sources. Set the Bank Account on each and enable it."""
	defaults = [
		{
			"source_name": "M-Pesa",
			"parser": "M-Pesa",
			"senders": [{"sender_id": "MPESA", "match_type": "Exact"}],
			"must_contain": "confirmed",
			"must_not_contain": "",
			"match_names": "M-PESA\nMPESA\nSafaricom",
		},
		{
			"source_name": "KCB",
			"parser": "Bank Alert",
			"senders": [{"sender_id": "KCB", "match_type": "Starts With"}],  # KCB, KCB_BANK, KCBGroup...
			"must_contain": "",
			"must_not_contain": "otp\none time pin\nloan limit\npassword",
			"match_names": "KCB\nKCB Bank\nKCB Paybill\nKCB Paybill AC",
		},
	]
	for d in defaults:
		if frappe.db.exists("Modem Source", d["source_name"]):
			continue
		doc = frappe.get_doc({"doctype": "Modem Source", "enabled": 0, **d})
		doc.flags.ignore_mandatory = True
		doc.flags.ignore_permissions = True
		doc.bank = None
		try:
			doc.insert()
		except Exception:
			frappe.log_error(title=f"Modem: could not create default source {d['source_name']}")
