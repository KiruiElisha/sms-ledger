app_name = "modem"
app_title = "Modem"
app_publisher = "Sol"
app_description = (
	"Bank and M-PESA SMS alerts, from a phone or a GSM modem, recorded in ERPNext as Bank Transactions, "
	"matched to the entries already in the books or posted as Payment and Journal Entries"
)
app_email = "cursor953@gmail.com"
app_license = "mit"

required_apps = ["erpnext"]

after_install = "modem.install.after_install"
after_migrate = "modem.install.after_migrate"

scheduler_events = {
	"hourly": [
		"modem.posting.process_pending",
	],
}

# Phones and bridges set up for SMS Ledger keep working: its API answers under the old names too.
override_whitelisted_methods = {
	"sms_ledger.api.get_config": "modem.api.get_config",
	"sms_ledger.api.ingest": "modem.api.ingest",
	"sms_ledger.phone.dashboard": "modem.phone.dashboard",
	"sms_ledger.phone.insights": "modem.phone.insights",
	"sms_ledger.phone.activity": "modem.phone.activity",
	"sms_ledger.phone.accounts": "modem.phone.accounts",
	"sms_ledger.phone.retry": "modem.phone.retry",
	"sms_ledger.phone.recategorise": "modem.phone.recategorise",
}
