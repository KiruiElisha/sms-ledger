"""Asking for payments and settling them from SMS, on any Frappe site (ERPNext not needed).

bench --site <site> run-tests --app modem --module modem.tests.test_payments
"""

import json
from unittest import mock

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, add_to_date, now_datetime, today
from frappe.utils.data import get_datetime
from frappe.utils.password import get_decrypted_password

from modem import api, deliveries, pay, payments

PHONE = "0712000111"


def sms(code, amount, sender="JANE DOE 0712000111"):
	day = now_datetime()
	return (
		f"{code} Confirmed.You have received Ksh{amount:,.2f} from {sender} on {day.day}/{day.month}/"
		f"{day.strftime('%y')} at {day.strftime('%I:%M %p').lstrip('0')} New M-PESA balance is Ksh9,000.00."
	)


def paybill_sms(code, amount, account):
	day = now_datetime()
	return (
		f"{code} Confirmed. on {day.day}/{day.month}/{day.strftime('%y')} at {day.strftime('%I:%M %p')} "
		f"Ksh{amount:,.2f} received from JOHN DOE 2547******99. Account Number {account} "
		"New Utility balance is Ksh90,000.00"
	)


class TestPayments(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(self.clean_up)
		# keeps every commit in the code under test out of the site
		for target in ("frappe.db.commit",):
			patcher = mock.patch(target)
			patcher.start()
			self.addCleanup(patcher.stop)
		frappe.db.set_single_value(
			"Modem Settings", {"enabled": 1, "post_to_accounts": 0, "business_name": "Duka"}
		)
		frappe.db.delete("Modem Source")
		frappe.db.delete("Modem Message")
		frappe.db.delete("Modem Payment")
		self.till = frappe.get_doc(
			{
				"doctype": "Modem Source",
				"source_name": "Test Till",
				"enabled": 1,
				"parser": "M-Pesa",
				"senders": [{"sender_id": "MPESA", "match_type": "Exact"}],
				"takes_payments": 1,
				"pay_method": "Paybill",
				"pay_number": "600 100",
				"pay_name": "DUKA LTD",
			}
		).insert()
		frappe.cache.delete_keys("modem_code_tries")
		frappe.clear_document_cache("Modem Settings", "Modem Settings")

	def clean_up(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.local.request = None
		frappe.cache.delete_value("modem:sources")
		frappe.clear_document_cache("Modem Settings", "Modem Settings")

	def receive(self, body, sender="MPESA", at=None):
		at = int((at or now_datetime()).timestamp() * 1000)
		with (
			mock.patch("frappe.enqueue") as queued,
			mock.patch.object(
				api,
				"_to_system_datetime",
				side_effect=lambda t: get_datetime(now_datetime()) if t == at else None,
			),
		):
			got = api.ingest(messages=[{"id": "1", "sender": sender, "body": body, "timestamp": at}])
		self.assertTrue(queued.called or not got["accepted"])
		from modem.posting import process_transactions

		with mock.patch("frappe.enqueue"):
			process_transactions([r["name"] for r in got["results"] if r.get("name")])
		return frappe.get_doc("Modem Message", got["results"][0]["name"])

	def ask(self, amount=1500, **details):
		return payments.request_payment(amount, **details)

	def status(self, payment):
		return frappe.db.get_value("Modem Payment", payment.name, "status")

	# ── matching ──
	def test_money_from_the_customers_phone_settles_the_payment_without_erpnext(self):
		payment = self.ask(phone=PHONE)
		msg = self.receive(sms("TKA1ABC2DE", 1500))
		self.assertEqual((msg.status, msg.payment), ("Recorded", payment.name))
		payment.reload()
		self.assertEqual(
			(payment.status, payment.mpesa_code, payment.paid_by),
			(
				"Paid",
				"TKA1ABC2DE",
				"Jane Doe"
				if frappe.db.get_single_value("Modem Settings", "title_case_names")
				else "JANE DOE",
			),
		)

	def test_another_phone_or_another_amount_is_left_for_a_person(self):
		payment = self.ask(phone=PHONE)
		self.receive(sms("TKA1ABC2DE", 1500, "MARY WAMBUI 0722000222"))
		self.receive(sms("TKA2ABC2DE", 1400))
		self.assertEqual(self.status(payment), "Waiting")

	def test_a_paybill_account_number_settles_it_and_part_payments_add_up(self):
		payment = self.ask(1000)
		self.receive(paybill_sms("TKA1ABC2DE", 400, payment.account_number.lower()))
		self.assertEqual(self.status(payment), "Part Paid")
		self.receive(paybill_sms("TKA2ABC2DE", 600, payment.account_number))
		payment.reload()
		self.assertEqual((payment.status, payment.paid_amount), ("Paid", 1000))

	def test_cents_are_asked_for_as_whole_shillings(self):
		payment = self.ask(99.5, phone=PHONE)
		self.assertEqual(payments.to_pay(99.5), 100)
		self.receive(sms("TKA1ABC2DE", 100))
		self.assertEqual(self.status(payment), "Paid")

	def test_a_masked_phone_settles_only_when_one_customer_fits(self):
		first = self.ask(phone="0712000111")
		self.receive(sms("TKA1ABC2DE", 1500, "JANE DOE 2547******11"))
		self.assertEqual(self.status(first), "Paid")
		second, third = self.ask(phone="0712000111"), self.ask(phone="0799999911")
		self.receive(sms("TKA2ABC2DE", 1500, "JANE DOE 2547******11"))
		self.assertEqual((self.status(second), self.status(third)), ("Waiting", "Waiting"))

	def test_money_that_came_before_the_payment_was_asked_for_does_not_settle_it(self):
		payment = self.ask(phone=PHONE)
		frappe.db.set_value("Modem Payment", payment.name, "creation", add_to_date(now_datetime(), hours=2))
		self.receive(sms("TKA1ABC2DE", 1500))
		self.assertEqual(self.status(payment), "Waiting")

	def test_late_money_still_settles_an_expired_payment_but_not_a_cancelled_one(self):
		late = self.ask(phone=PHONE)
		late.db_set("expires_at", add_to_date(now_datetime(), minutes=-5))
		payments.expire_payments()
		self.assertEqual(self.status(late), "Expired")
		self.receive(sms("TKA1ABC2DE", 1500))
		self.assertEqual(self.status(late), "Paid")
		cancelled = self.ask(phone=PHONE)
		pay.cancel_payment(cancelled)
		self.receive(sms("TKA2ABC2DE", 1500))
		self.assertEqual(self.status(cancelled), "Cancelled")

	def test_one_message_settles_one_payment_even_when_processed_again(self):
		from modem.posting import process_transaction

		first, second = self.ask(phone=PHONE), self.ask(phone=PHONE)
		msg = self.receive(sms("TKA1ABC2DE", 1500))
		process_transaction(msg.name, force=True)
		self.assertEqual({self.status(first), self.status(second)}, {"Waiting", "Paid"})

	def test_a_reversal_takes_the_payment_back(self):
		payment = self.ask(phone=PHONE)
		self.receive(sms("TKA1ABC2DE", 1500))
		day = now_datetime()
		self.receive(
			"TKA9ABC2DE Confirmed. Reversal of transaction TKA1ABC2DE has been successfully reversed. Ksh1,500.00 "
			f"is debited from your M-PESA account on {day.day}/{day.month}/{day.strftime('%y')} at 10:00 AM. New "
			"M-PESA account balance is Ksh0.00."
		)
		payment.reload()
		self.assertEqual((payment.status, payment.paid_amount), ("Reversed", 0))

	# ── the code ──
	def test_the_customers_code_settles_it_before_or_after_the_message_comes(self):
		before = self.ask(700)
		self.assertTrue(payments.claim(before.name, "tka1abc2de")["waiting"])
		self.receive(sms("TKA1ABC2DE", 700, "SOMEONE ELSE 0722000222"))
		self.assertEqual(self.status(before), "Paid")
		after = self.ask(800)
		self.receive(sms("TKA2ABC2DE", 800, "SOMEONE ELSE 0722000222"))
		self.assertTrue(payments.claim(after.name, "TKA2ABC2DE")["ok"])
		self.assertEqual(self.status(after), "Paid")

	def test_a_code_cannot_be_used_twice_or_for_another_amount(self):
		first, second, bigger = self.ask(700), self.ask(700), self.ask(7000)
		self.receive(sms("TKA1ABC2DE", 700, "SOMEONE ELSE 0722000222"))
		self.assertFalse(payments.claim(bigger.name, "TKA1ABC2DE")["ok"])
		self.assertTrue(payments.claim(first.name, "TKA1ABC2DE")["ok"])
		self.assertFalse(payments.claim(second.name, "TKA1ABC2DE")["ok"])
		self.assertEqual((self.status(second), self.status(bigger)), ("Waiting", "Waiting"))

	def test_codes_cannot_be_tried_without_end(self):
		payment = self.ask(700)
		answers = [pay.enter_code.__wrapped__(payment.name, f"TKA{i}ABC2DE") for i in range(10)]
		self.assertTrue(answers[0]["ok"])
		self.assertFalse(answers[-1]["ok"])

	# ── other websites ──
	def site(self, **values):
		doc = frappe.get_doc(
			{
				"doctype": "Modem Connected Site",
				"site_name": "Shop",
				"site_url": "https://shop.example.com",
				"callback_url": "https://shop.example.com/paid",
				**values,
			}
		)
		key = doc.new_key()
		doc.insert()
		frappe.db.set_value(doc.doctype, doc.name, "creation", add_days(today(), -1))
		frappe.clear_document_cache(doc.doctype, doc.name)
		return doc, key

	def call(self, method, key, **data):
		frappe.local.response = frappe._dict()
		with mock.patch("frappe.get_request_header", return_value=key), mock.patch("frappe.enqueue"):
			return frappe.call(getattr(pay, method).__wrapped__, cmd="x", **data)

	def test_a_website_asks_checks_and_is_told_when_it_is_paid(self):
		site, key = self.site()
		asked = self.call(
			"create", key, amount=1500, id="order-77", phone=PHONE, return_url="https://shop.example.com/done"
		)
		self.assertEqual((asked["status"], asked["to_pay"]), ("waiting", 1500))
		self.assertEqual(asked["pay_to"][0]["number"], "600100")
		self.assertEqual(asked["pay_to"][0]["account"], asked["account_number"])
		again = self.call("create", key, amount=1500, id="order-77")
		self.assertEqual(again["payment"], asked["payment"])
		self.assertIn("error", self.call("create", key, amount=9, id="order-77"))

		self.receive(sms("TKA1ABC2DE", 1500))
		self.assertEqual(self.call("status", key, id="order-77")["status"], "paid")
		delivery = frappe.get_last_doc("Modem Delivery")
		self.assertEqual(delivery.event, "payment.paid")
		with mock.patch("modem.deliveries.requests.post") as post:
			post.return_value = mock.Mock(status_code=200, text="ok")
			self.assertEqual(deliveries.send(delivery.name), "Delivered")
			body, headers = post.call_args.kwargs["data"].decode(), post.call_args.kwargs["headers"]
		self.assertEqual(json.loads(body)["payment"]["code"], "TKA1ABC2DE")
		at, sent = headers["X-Modem-Signature"].split(",")
		secret = site.get_password("callback_secret")
		self.assertEqual(sent, "v1=" + deliveries.signature(secret, body, int(at[2:])))

	def test_a_wrong_key_or_another_sites_payment_gets_nothing(self):
		_site, key = self.site()
		asked = self.call("create", key, amount=10)
		self.assertIn("error", self.call("status", "wrong", payment=asked["payment"]))
		self.assertEqual(frappe.local.response["http_status_code"], 401)
		_other, other_key = self.site(site_name="Other", site_url="https://other.example.com")
		self.assertIn("error", self.call("status", other_key, payment=asked["payment"]))
		self.assertIn("error", self.call("create", key, amount=10, return_url="https://evil.example.com/"))

	def test_a_site_that_is_down_is_tried_again_and_nothing_is_lost(self):
		_site, key = self.site()
		self.call("create", key, amount=1500, phone=PHONE)
		self.receive(sms("TKA1ABC2DE", 1500))
		name = frappe.get_last_doc("Modem Delivery").name
		with mock.patch("modem.deliveries.requests.post", side_effect=deliveries.requests.ConnectionError):
			self.assertEqual(deliveries.send(name), "Waiting")
		doc = frappe.get_doc("Modem Delivery", name)
		self.assertGreater(get_datetime(doc.next_try), now_datetime())

	def test_a_daraja_site_gets_every_payment_as_safaricom_sends_it(self):
		self.site(callback_format="Daraja C2B", send="Every payment received")
		self.receive(paybill_sms("TKA1ABC2DE", 1500, "INV-9"))
		body = json.loads(frappe.get_last_doc("Modem Delivery").payload)
		self.assertEqual(
			(body["TransID"], body["TransAmount"], body["BusinessShortCode"], body["BillRefNumber"]),
			("TKA1ABC2DE", "1500.00", "600100", "INV-9"),
		)
		self.assertEqual((body["OrgAccountBalance"], body["TransactionType"]), ("", "Pay Bill"))

	def test_another_app_that_fails_does_not_undo_the_payment(self):
		payment = self.ask(phone=PHONE)
		real = frappe.get_hooks

		def hooks(name=None, *args, **kwargs):
			return (
				["modem.tests.test_payments.boom"]
				if name == "modem_payment_changed"
				else real(name, *args, **kwargs)
			)

		with mock.patch("frappe.get_hooks", side_effect=hooks):
			self.receive(sms("TKA1ABC2DE", 1500))
		self.assertEqual(self.status(payment), "Paid")

	def test_a_connected_phone_may_send_messages_and_nothing_else(self):
		from modem import desk

		phone = desk.connect_phone("Counter phone")
		user = frappe.db.get_value("User", {"api_key": phone["key"]})
		self.assertEqual(get_decrypted_password("User", user, "api_secret"), phone["secret"])
		frappe.set_user(user)
		self.assertEqual(api.get_config()["user"], user)
		for refused in (desk.payment_feed, desk.overview, desk.connections):
			self.assertRaises(frappe.PermissionError, refused)
		self.assertRaises(frappe.PermissionError, desk.connect_phone, "another")
		self.assertRaises(frappe.PermissionError, desk.connect_site, "another")
		frappe.set_user("Administrator")
		self.assertTrue([p for p in desk.connections()["phones"] if p["user"] == user and p["last_seen"]])


def boom(_payment):
	raise ValueError("another app's bug")
