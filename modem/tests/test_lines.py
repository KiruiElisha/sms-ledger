"""Two M-PESA lines on one site: each line's messages go to its own source and account.

bench --site <site> run-tests --app modem --module modem.tests.test_lines
"""

from unittest import mock

import frappe

from modem import api, posting
from modem.tests.test_posting import KCB, MPESA, PostingCase, _account, _gl

FIRST, SECOND = "0113000111", "0795000222"

PAID_SHOP = (
	"UAK1ABC2DE Confirmed. Ksh350.00 paid to NAIVAS SUPERMARKET on 20/1/26 at 9:10 AM.New M-PESA balance is "
	"Ksh2,620.00. Transaction cost, Ksh0.00."
)
SENT_TO_FIRST = (
	"UAK2BCD3EF Confirmed. Ksh500.00 sent to JANE  DOE 0113000111 on 20/1/26 at 10:00 AM. New M-PESA balance "
	"is Ksh93.00. Transaction cost, Ksh7.00."
)
GOT_FROM_SECOND = (
	"UAK2BCD3EF Confirmed.You have received Ksh500.00 from JANE DOE 0795000222 on 20/1/26 at 10:00 AM "
	"New M-PESA balance is Ksh1,500.00."
)
KCB_TO_SECOND = (
	"MBNHE3TF7P9589O2  KES 2,000.00 sent from 128****890 to 254****222 - JANE DOE on "
	"2026-01-21 09:46:06 AM. M-PESA REF: UAL3CDE4FG"
)
SECOND_FROM_KCB = (
	"UAL3CDE4FG Confirmed.You have received Ksh2,000.00 from KCB 1 501901 on 21/1/26 at 9:46 AM New M-PESA "
	"balance is Ksh2,093.00."
)
FIRST_FROM_KCB = (
	"UAL4DEF5GH Confirmed.You have received Ksh2,000.00 from KCB 1 501901 on 21/1/26 at 9:50 AM New M-PESA "
	"balance is Ksh3,500.00."
)


class TestLines(PostingCase):
	def setUp(self):
		super().setUp()
		company = frappe.db.get_single_value("Modem Settings", "company")
		abbr = frappe.get_cached_value("Company", company, "abbr")
		self.second = _account(company, abbr, "M-Pesa Second Line", "Bank Accounts", "Bank")
		first = frappe.get_doc("Modem Source", "M-Pesa")
		first.line_number = FIRST
		first.save(ignore_permissions=True)
		other = frappe.copy_doc(first)
		other.update(
			{"source_name": "M-Pesa 2", "account": self.second, "bank_account": None, "line_number": SECOND}
		)
		other.insert(ignore_permissions=True)
		self._clear_caches()

	def from_line(self, *messages):
		"""(sender, body, line) as the phone app uploads them."""
		out = api.ingest(
			[
				{"id": i, "sender": s, "body": b, "timestamp": 1768900000000 + i, "line": line}
				for i, (s, b, line) in enumerate(messages)
			],
			device_id="test-phone",
		)
		with mock.patch.object(frappe.db, "commit"):
			posting.process_transactions([r["name"] for r in out["results"] if r["status"] == "accepted"])
		return out

	def message(self, source):
		return frappe.get_last_doc("Modem Message", {"source": source})

	def test_a_message_is_recorded_in_the_account_of_the_line_it_came_on(self):
		self.from_line((MPESA, PAID_SHOP, "+254795000222"))
		txn = self.txn("UAK1ABC2DE")
		self.assertEqual((txn.source, txn.status), ("M-Pesa 2", "Posted"), txn.error)
		self.assertEqual(_gl(txn.journal_entry).get(self.second), -350.0)

	def test_a_message_that_does_not_say_its_line_waits_on_the_phone(self):
		out = self.from_line((MPESA, PAID_SHOP, None))
		self.assertEqual([r["status"] for r in out["results"]], ["needs_line"])
		self.assertEqual((out["needs_line"], out["accepted"]), (1, 0))
		self.assertFalse(frappe.db.exists("Modem Message", {"reference": "UAK1ABC2DE"}))

	def test_a_line_nobody_set_up_is_not_put_in_another_lines_account(self):
		out = self.from_line((MPESA, PAID_SHOP, "0722999888"))
		self.assertEqual([r["status"] for r in out["results"]], ["skipped"])

	def test_with_one_line_the_phone_need_not_say_which(self):
		frappe.delete_doc("Modem Source", "M-Pesa 2", ignore_permissions=True)
		self._clear_caches()
		self.from_line((MPESA, PAID_SHOP, None))
		self.assertEqual(self.txn("UAK1ABC2DE").source, "M-Pesa")

	def test_a_bank_message_needs_no_line(self):
		out = self.from_line(
			(KCB, KCB_TO_SECOND, None), (KCB, KCB_TO_SECOND.replace("2,000", "2,100"), SECOND)
		)
		self.assertEqual([r["status"] for r in out["results"]], ["accepted", "accepted"])

	def _one_transfer(self):
		entries = {m.journal_entry for m in map(self.message, ("M-Pesa", "M-Pesa 2")) if m.journal_entry}
		self.assertEqual(len(entries), 1)
		gl = _gl(entries.pop())
		self.assertEqual(gl[self.mpesa], 500.0)
		self.assertNotIn(self.expense, gl)
		moved = sum(
			frappe.get_all(
				"GL Entry",
				{"account": self.second, "is_cancelled": 0, "posting_date": "2026-01-20"},
				pluck="credit",
			)
		)
		self.assertEqual(moved, 507.0)

	def test_money_sent_between_your_lines_is_one_transfer(self):
		self.from_line((MPESA, SENT_TO_FIRST, SECOND), (MPESA, GOT_FROM_SECOND, FIRST))
		self._one_transfer()

	def test_money_between_your_lines_is_one_transfer_whichever_side_arrives_first(self):
		self.from_line((MPESA, GOT_FROM_SECOND, FIRST))
		self.from_line((MPESA, SENT_TO_FIRST, SECOND))
		self._one_transfer()

	def test_money_from_the_bank_is_paired_with_the_line_that_got_it(self):
		self.from_line(
			(KCB, KCB_TO_SECOND, None), (MPESA, FIRST_FROM_KCB, FIRST), (MPESA, SECOND_FROM_KCB, SECOND)
		)
		bank = self.message("KCB")
		self.assertEqual(bank.linked_transaction, self.message("M-Pesa 2").name)

	def test_the_phone_is_told_which_lines_there_are(self):
		lines = {s["source"]: s["line"] for s in api.get_config()["sources"]}
		self.assertEqual((lines["M-Pesa"], lines["M-Pesa 2"], lines["KCB"]), (FIRST, SECOND, ""))
