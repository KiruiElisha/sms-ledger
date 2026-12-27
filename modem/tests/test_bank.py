"""Messages as Bank Transactions: recorded, matched to entries already in the books, or reconciled to their own.

bench --site <site> run-tests --app modem --module modem.tests.test_bank
"""

import frappe
from frappe.utils import flt

from modem import desk, posting
from modem.tests.test_posting import (
	FULIZA_DRAW,
	KCB,
	KCB_CREDIT,
	MPESA,
	RECEIVED,
	TILL,
	TO_KCB,
	PostingCase,
	_gl,
)


def _bank_account(company, account, name):
	bank = (
		frappe.db.exists("Bank", name) or frappe.get_doc({"doctype": "Bank", "bank_name": name}).insert().name
	)
	existing = frappe.db.get_value("Bank Account", {"account": account, "is_company_account": 1})
	if existing:
		return existing
	return (
		frappe.get_doc(
			{
				"doctype": "Bank Account",
				"account_name": name,
				"bank": bank,
				"account": account,
				"company": company,
				"is_company_account": 1,
			}
		)
		.insert(ignore_permissions=True)
		.name
	)


def _received_payment(company, account, amount, reference=None, posting_date="2025-10-20"):
	"""A Payment Entry someone already made for money received into `account`."""
	customer = (
		frappe.db.get_value("Customer", {})
		or frappe.get_doc({"doctype": "Customer", "customer_name": "Walk In", "customer_group": "Individual"})
		.insert(ignore_permissions=True)
		.name
	)
	from erpnext.accounts.party import get_party_account

	pe = frappe.new_doc("Payment Entry")
	pe.update(
		{
			"payment_type": "Receive",
			"company": company,
			"posting_date": posting_date,
			"party_type": "Customer",
			"party": customer,
			"paid_from": get_party_account("Customer", customer, company),
			"paid_to": account,
			"paid_amount": amount,
			"received_amount": amount,
			"source_exchange_rate": 1,
			"target_exchange_rate": 1,
			"reference_no": reference or "MANUAL",
			"reference_date": posting_date,
		}
	)
	pe.setup_party_account_field()
	pe.set_missing_values()
	pe.insert(ignore_permissions=True)
	pe.submit()
	return pe.name


class TestBank(PostingCase):
	def setUp(self):
		super().setUp()
		self.company = frappe.db.get_single_value("Modem Settings", "company")
		self.mpesa_bank = _bank_account(self.company, self.mpesa, "M-Pesa Wallet")
		self.kcb_bank = _bank_account(self.company, self.kcb, "KCB Current")
		for name, bank_account in (("M-Pesa", self.mpesa_bank), ("KCB", self.kcb_bank)):
			frappe.db.set_value("Modem Source", name, "bank_account", bank_account)
		frappe.db.set_single_value(
			"Modem Settings", {"record_bank_transactions": 1, "auto_reconcile": 1, "match_window_days": 3}
		)
		self._clear_caches()

	def bt(self, name):
		return frappe.get_doc("Bank Transaction", name)

	def test_money_received_becomes_a_bank_transaction_reconciled_to_its_entry(self):
		self.send((MPESA, RECEIVED))
		txn = self.txn("TJK1ABC2DE")
		self.assertEqual(txn.status, "Posted", txn.error)
		bt = self.bt(txn.bank_transaction)
		self.assertEqual((bt.docstatus, bt.bank_account, flt(bt.deposit)), (1, self.mpesa_bank, 1500.0))
		self.assertEqual(
			[(r.payment_document, r.payment_entry) for r in bt.payment_entries],
			[("Journal Entry", txn.journal_entry)],
		)
		self.assertEqual(flt(bt.unallocated_amount), 0)
		self.assertTrue(frappe.db.get_value("Journal Entry", txn.journal_entry, "clearance_date"))

	def test_a_payment_already_in_the_books_is_matched_and_nothing_new_is_posted(self):
		pe = _received_payment(self.company, self.mpesa, 1500.0, reference="TJK1ABC2DE")
		before = frappe.db.count("Journal Entry")
		self.send((MPESA, RECEIVED))
		txn = self.txn("TJK1ABC2DE")
		self.assertEqual(txn.status, "Matched", txn.error)
		self.assertEqual((txn.matched_voucher_type, txn.matched_voucher), ("Payment Entry", pe))
		self.assertFalse(txn.journal_entry)
		self.assertEqual(frappe.db.count("Journal Entry"), before)
		self.assertEqual([r.payment_entry for r in self.bt(txn.bank_transaction).payment_entries], [pe])
		self.assertTrue(frappe.db.get_value("Payment Entry", pe, "clearance_date"))

	def test_two_equal_payments_are_left_for_a_person_to_pick(self):
		_received_payment(self.company, self.mpesa, 1500.0)
		_received_payment(self.company, self.mpesa, 1500.0)
		frappe.db.set_single_value("Modem Settings", "auto_post", 0)
		self._clear_caches()
		self.send((MPESA, RECEIVED))
		txn = self.txn("TJK1ABC2DE")
		self.assertEqual(txn.status, "Unmatched", txn.error)
		self.assertEqual(len(desk.match_candidates(txn.name)), 2)

	def test_a_person_can_match_an_unmatched_message_by_hand(self):
		pe = _received_payment(self.company, self.mpesa, 1500.0)
		other = _received_payment(self.company, self.mpesa, 1500.0)
		frappe.db.set_single_value("Modem Settings", "auto_post", 0)
		self._clear_caches()
		self.send((MPESA, RECEIVED))
		txn = self.txn("TJK1ABC2DE")
		desk.match(txn.name, "Payment Entry", other)
		txn.reload()
		self.assertEqual((txn.status, txn.matched_voucher), ("Matched", other))
		self.assertFalse(frappe.db.get_value("Payment Entry", pe, "clearance_date"))

	def test_an_unmatched_message_waits_and_create_entry_posts_and_reconciles_it(self):
		frappe.db.set_single_value("Modem Settings", "auto_post", 0)
		self._clear_caches()
		self.send((MPESA, TILL))
		txn = self.txn("TJK3CDE4FG")
		self.assertEqual(txn.status, "Unmatched", txn.error)
		self.assertEqual(flt(self.bt(txn.bank_transaction).withdrawal), 350.0)

		desk.create_entry(txn.name)
		txn.reload()
		self.assertEqual(txn.status, "Posted", txn.error)
		bt = self.bt(txn.bank_transaction)
		self.assertEqual((bt.docstatus, flt(bt.unallocated_amount)), (1, 0))
		self.assertEqual(
			frappe.db.count("Bank Transaction", {"docstatus": 1, "description": ["like", f"%[{txn.name}]%"]}),
			1,
		)

	def test_a_transfer_between_your_own_accounts_clears_both_bank_transactions(self):
		self.send((MPESA, TO_KCB), (KCB, KCB_CREDIT))
		sent = frappe.get_doc("Modem Message", {"source": "M-Pesa", "reference": "TJK2BCD3EF"})
		credited = frappe.get_doc("Modem Message", {"source": "KCB"})
		self.assertEqual({sent.status, credited.status}, {"Posted", "Linked"}, (sent.error, credited.error))
		mpesa_bt, kcb_bt = self.bt(sent.bank_transaction), self.bt(credited.bank_transaction)
		# M-Pesa paid out the 2,000 and its 30 cost; KCB took in the 2,000
		self.assertEqual((flt(mpesa_bt.withdrawal), flt(kcb_bt.deposit)), (2030.0, 2000.0))
		self.assertEqual((flt(mpesa_bt.unallocated_amount), flt(kcb_bt.unallocated_amount)), (0, 0))
		transfer = sent.journal_entry or credited.journal_entry
		self.assertIn(transfer, [r.payment_entry for r in kcb_bt.payment_entries])
		self.assertEqual(_gl(transfer).get(self.kcb), 2000.0)

	def test_reprocessing_replaces_the_bank_transaction_instead_of_adding_one(self):
		self.send((MPESA, RECEIVED))
		txn = self.txn("TJK1ABC2DE")
		first = txn.bank_transaction
		posting.process_transaction(txn.name, force=True)
		txn.reload()
		self.assertEqual(txn.status, "Posted", txn.error)
		self.assertNotEqual(txn.bank_transaction, first)
		self.assertEqual(frappe.db.get_value("Bank Transaction", first, "docstatus"), 2)
		self.assertEqual(
			frappe.db.count("Bank Transaction", {"docstatus": 1, "bank_account": self.mpesa_bank}), 1
		)

	def test_setting_a_message_aside_cancels_its_bank_transaction(self):
		frappe.db.set_single_value("Modem Settings", "auto_post", 0)
		self._clear_caches()
		self.send((MPESA, TILL))
		txn = self.txn("TJK3CDE4FG")
		bt = txn.bank_transaction
		desk.ignore(txn.name)
		txn.reload()
		self.assertEqual((txn.status, txn.bank_transaction), ("Ignored", None))
		self.assertEqual(frappe.db.get_value("Bank Transaction", bt, "docstatus"), 2)

	def test_the_overview_flags_what_needs_a_person_and_shows_each_bank_account(self):
		frappe.db.set_single_value("Modem Settings", "auto_post", 0)
		self._clear_caches()
		self.send((MPESA, RECEIVED), (MPESA, TILL))
		data = desk.overview(days=3650)
		self.assertGreaterEqual(data["attention"], 1)
		self.assertEqual({s["name"]: s["bank_account"] for s in data["sources"]}["M-Pesa"], self.mpesa_bank)
		feed = desk.feed(tab="attention")
		self.assertIn("TJK3CDE4FG", [r.reference for r in feed])

	def test_a_fuliza_draw_reaches_the_bank_without_its_fee(self):
		self.send((MPESA, FULIZA_DRAW))
		msg = self.txn("TJF1ABC2DE")
		self.assertEqual(msg.status, "Posted", msg.error)
		bt = frappe.get_doc("Bank Transaction", msg.bank_transaction)
		self.assertEqual((flt(bt.deposit), flt(bt.unallocated_amount)), (40.0, 0.0))

	# ── a petty cash phone: people enter the spending, Modem checks it against the phone ──
	def spent(self, amount, submit=True):
		"""What someone in accounts enters: the amount paid, not the fee."""
		je = frappe.new_doc("Journal Entry")
		je.update({"company": self.company, "posting_date": "2025-10-21", "voucher_type": "Journal Entry"})
		expense = frappe.db.get_single_value("Modem Settings", "default_expense_account")
		je.append("accounts", {"account": expense, "debit_in_account_currency": amount})
		je.append("accounts", {"account": self.mpesa, "credit_in_account_currency": amount})
		je.insert(ignore_permissions=True)
		if submit:
			je.submit()
		return je.name

	def paid_till(self, message=TILL):
		self.send((MPESA, message))
		return self.txn("TJK3CDE4FG")

	def look_again(self):
		from unittest import mock

		from modem import bank

		with mock.patch("frappe.db.commit"), mock.patch.object(bank, "LOOK_BACK_DAYS", 5000):
			bank.look_again()

	def test_spending_entered_after_the_message_is_matched_within_the_hour(self):
		frappe.db.set_single_value("Modem Settings", "auto_post", 0)
		self._clear_caches()
		msg = self.paid_till()
		self.assertEqual(msg.status, "Unmatched")
		entry = self.spent(msg.amount)
		self.look_again()
		msg.reload()
		self.assertEqual((msg.status, msg.matched_voucher), ("Matched", entry))

	def test_the_mpesa_fee_left_out_of_an_entry_does_not_stop_the_match(self):
		frappe.db.set_single_value("Modem Settings", "auto_post", 0)
		self._clear_caches()
		msg = self.paid_till(TILL.replace("cost, Ksh0.00", "cost, Ksh7.00"))
		entry = self.spent(msg.amount)
		self.look_again()
		msg.reload()
		self.assertEqual((msg.status, msg.matched_voucher), ("Matched", entry))
		self.assertIn("7", msg.error)

	def test_entries_wait_for_approval_where_the_site_approves_them(self):
		from unittest import mock

		with mock.patch("modem.posting.get_workflow_name", return_value="Journal Entry"):
			msg = self.paid_till()
		self.assertEqual(frappe.db.get_value("Journal Entry", msg.journal_entry, "docstatus"), 0)
		self.assertTrue(msg.error)
		frappe.get_doc("Journal Entry", msg.journal_entry).submit()
		self.look_again()
		msg.reload()
		self.assertFalse(msg.error)
		self.assertEqual(self.bt(msg.bank_transaction).status, "Reconciled")

	def test_the_fee_is_posted_for_you_when_modem_may_make_entries(self):
		entry = self.spent(350)
		msg = self.paid_till(TILL.replace("cost, Ksh0.00", "cost, Ksh7.00"))
		self.assertEqual((msg.status, msg.matched_voucher), ("Matched", entry))
		self.assertEqual(_gl(msg.charges_entry).get(self.mpesa), -7.0)
		self.assertEqual(flt(self.bt(msg.bank_transaction).unallocated_amount), 0)
