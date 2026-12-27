app_name = "modem"
app_title = "Modem"
app_publisher = "Sol"
app_description = (
	"M-PESA and bank payments, confirmed from the SMS on a phone or GSM modem. Asks customers for payments, "
	"tells your websites when they arrive, and can record them in ERPNext"
)
app_email = "cursor953@gmail.com"
app_license = "mit"
add_to_apps_screen = [
	{
		"name": "modem",
		"logo": "/assets/modem/images/modem.svg",
		"title": "Modem",
		"route": "/app/modem-money",
		"has_permission": "modem.site.may_open",
	}
]

# ERPNext is optional: with it, messages can also become entries in the accounts.
required_apps = []

after_install = "modem.install.after_install"
after_migrate = "modem.install.after_migrate"

website_route_rules = [{"from_route": "/lipa/<payment>", "to_route": "lipa"}]

# only loaded where these exist
doctype_js = {
	"Sales Invoice": "public/js/ask_for_payment.js",
	"Sales Order": "public/js/ask_for_payment.js",
}

default_log_clearing_doctypes = {"Modem Delivery": 90}

scheduler_events = {
	"cron": {
		"* * * * *": ["modem.deliveries.send_waiting", "modem.payments.expire_payments"],
	},
	"hourly": [
		"modem.posting.process_pending",
		"modem.bank.look_again",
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
