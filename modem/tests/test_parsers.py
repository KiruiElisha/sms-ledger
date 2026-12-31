"""Parser tests. Run without a bench:

    cd apps/modem && python -m unittest modem.tests.test_parsers -v

or inside a bench:  bench --site <site> run-tests --module modem.tests.test_parsers
"""

import unittest
from datetime import datetime

from modem.parsers import PARSER_BANK, PARSER_MPESA, information, message_hash, normalize_phone, parse_message
from modem.parsers.base import same_phone


def mp(body):
	return parse_message(body, PARSER_MPESA)


class TestMpesa(unittest.TestCase):
	def test_received(self):
		t = mp(
			"TJK3ABC12D Confirmed.You have received Ksh1,500.00 from JOHN DOE 0712345678 on 20/10/25 "
			"at 3:15 PM  New M-PESA balance is Ksh12,345.67. Earn interest daily on Ziidi MMF,Dial *334#"
		)
		self.assertEqual(t.reference, "TJK3ABC12D")
		self.assertEqual(t.direction, "In")
		self.assertEqual(t.transaction_type, "Received")
		self.assertEqual(t.amount, 1500.0)
		self.assertEqual(t.counterparty, "JOHN DOE")
		self.assertEqual(t.counterparty_phone, "0712345678")
		self.assertEqual(t.balance, 12345.67)
		self.assertEqual(t.transaction_datetime, datetime(2025, 10, 20, 15, 15))

	def test_received_masked_phone(self):
		t = mp(
			"UAB1CDE2FG Confirmed.You have received Ksh250.00 from MARY WANJIKU 2547******678 on 3/1/26 at 9:05 AM "
			"New M-PESA balance is Ksh900.00."
		)
		self.assertEqual(t.counterparty, "MARY WANJIKU")
		self.assertEqual(t.counterparty_phone, "2547******678")

	def test_received_from_bank(self):
		t = mp(
			"TJK3ABC12E Confirmed.You have received Ksh10,000.00 from KCB 1234567 on 21/10/25 at 10:00 AM "
			"New M-PESA balance is Ksh20,000.00."
		)
		self.assertEqual(t.counterparty, "KCB")
		self.assertEqual(t.counterparty_bank, "KCB Bank")
		self.assertEqual(t.counterparty_account, "1234567")
		self.assertIsNone(t.counterparty_phone)

	def test_received_from_kcb_drops_the_paybill_digits_from_the_name(self):
		t = mp(
			"UJQIGBPD21 Confirmed.You have received Ksh2,000.00 from KCB 1 501901 on 26/10/26 at 9:46 AM "
			"New M-PESA balance is Ksh2,028.97. See all your balances now https://saf.cx/kWQpy."
		)
		self.assertEqual(
			(t.counterparty, t.counterparty_bank, t.counterparty_account), ("KCB", "KCB Bank", "501901")
		)
		self.assertEqual((t.amount, t.balance), (2000.0, 2028.97))

	def test_sent_to_a_name_without_a_number(self):
		t = mp(
			"UJRIGBTXTO Confirmed. Ksh30.00 sent to LAMECK  OKEMWA on 27/10/26 at 10:13 AM. New M-PESA balance "
			"is Ksh1,151.97. Transaction cost, Ksh0.00. Amount you can transact within the day is 499,820.00."
		)
		self.assertEqual(
			(t.direction, t.amount, t.charges, t.counterparty), ("Out", 30.0, 0.0, "LAMECK OKEMWA")
		)
		self.assertEqual(t.transaction_datetime, datetime(2026, 10, 27, 10, 13))

	def test_sent(self):
		t = mp(
			"TJK3ABC12F Confirmed. Ksh1,000.00 sent to JANE DOE 0722000000 on 20/10/25 at 10:01 AM. "
			"New M-PESA balance is Ksh5,000.00. Transaction cost, Ksh13.00. Amount you can transact within the day is 498,000.00."
		)
		self.assertEqual(
			(t.direction, t.transaction_type, t.amount, t.charges), ("Out", "Sent", 1000.0, 13.0)
		)
		self.assertEqual(t.counterparty, "JANE DOE")
		self.assertEqual(t.counterparty_phone, "0722000000")

	def test_paybill(self):
		t = mp(
			"TJK3ABC12G Confirmed. Ksh2,000.00 sent to KPLC PREPAID for account 12345678901 on 20/10/25 at 9:00 AM "
			"New M-PESA balance is Ksh3,000.00. Transaction cost, Ksh33.00.Amount you can transact within the day is 499,000.00."
		)
		self.assertEqual(t.transaction_type, "Paybill")
		self.assertEqual(t.counterparty, "KPLC PREPAID")
		self.assertEqual(t.counterparty_account, "12345678901")
		self.assertEqual(t.charges, 33.0)

	def test_paybill_to_bank(self):
		t = mp(
			"TJK3ABC12H Confirmed. Ksh5,000.00 sent to KCB Paybill AC for account 1234567890123 on 22/10/25 at 8:10 AM "
			"New M-PESA balance is Ksh1,000.00. Transaction cost, Ksh34.00."
		)
		self.assertEqual(t.counterparty_bank, "KCB Bank")
		self.assertEqual(t.counterparty_account, "1234567890123")

	def test_buy_goods(self):
		t = mp(
			"TJK3ABC12J Confirmed. Ksh350.00 paid to NAIVAS SUPERMARKET. on 20/10/25 at 1:22 PM.New M-PESA balance is "
			"Ksh2,650.00. Transaction cost, Ksh0.00. Amount you can transact within the day is 499,650.00."
		)
		self.assertEqual(
			(t.transaction_type, t.counterparty, t.amount), ("Buy Goods", "NAIVAS SUPERMARKET", 350.0)
		)

	def test_withdraw(self):
		t = mp(
			"TJK3ABC12K Confirmed.on 20/10/25 at 4:00 PMWithdraw Ksh2,000.00 from 123456 - JOHN AGENT SHOP Kasarani "
			"New M-PESA balance is Ksh1,000.00. Transaction cost, Ksh29.00."
		)
		self.assertEqual(
			(t.transaction_type, t.direction, t.amount, t.charges), ("Withdrawal", "Out", 2000.0, 29.0)
		)
		self.assertEqual(t.counterparty_account, "123456")
		self.assertEqual(t.counterparty, "JOHN AGENT SHOP Kasarani")
		self.assertEqual(t.transaction_datetime, datetime(2025, 10, 20, 16, 0))

	def test_deposit(self):
		t = mp(
			"TJK3ABC12L Confirmed. On 20/10/25 at 11:00 AM Give Ksh5,000.00 cash to MAMA MBOGA AGENT New M-PESA balance is Ksh6,000.00."
		)
		self.assertEqual((t.transaction_type, t.direction, t.amount), ("Deposit", "In", 5000.0))

	def test_airtime(self):
		t = mp(
			"TJK3ABC12M confirmed.You bought Ksh100.00 of airtime on 20/10/25 at 8:00 AM.New M-PESA balance is Ksh900.00. Transaction cost, Ksh0.00."
		)
		self.assertEqual((t.transaction_type, t.direction, t.amount), ("Airtime", "Out", 100.0))

	def test_mshwari(self):
		t = mp(
			"TJK3ABC12N Confirmed.Ksh500.00 transferred to M-Shwari account on 20/10/25 at 2:00 PM. M-PESA balance is Ksh400.00 .New M-Shwari saving account balance is Ksh1,500.00."
		)
		self.assertEqual(
			(t.transaction_type, t.direction, t.counterparty), ("Transfer Out", "Out", "M-Shwari")
		)
		t = mp(
			"TJK3ABC12P Confirmed.Ksh300.00 transferred from M-Shwari account on 21/10/25 at 2:00 PM. M-Shwari balance is Ksh1,200.00 .M-PESA balance is Ksh700.00 ."
		)
		self.assertEqual((t.transaction_type, t.direction, t.amount), ("Transfer In", "In", 300.0))

	def test_reversal(self):
		t = mp(
			"TJK3ABC12Q Confirmed. Reversal of transaction TJK3ABC12F has been successfully reversed on 20/10/25 at 5:00 PM "
			"and Ksh1,000.00 is credited to your M-PESA account. New M-PESA balance is Ksh6,000.00."
		)
		self.assertEqual(
			(t.transaction_type, t.direction, t.related_reference), ("Reversal", "In", "TJK3ABC12F")
		)

	def test_ignored(self):
		self.assertIsNone(
			mp("Failed. You do not have enough money in your M-PESA account to send Ksh5,000.00.")
		)
		self.assertIsNone(mp("Your Fuliza M-PESA limit has been increased to Ksh2,000."))
		self.assertIsNone(mp("Y'ello! Dial *334# for great offers."))

	def test_fuliza_draw(self):
		t = mp(
			"TJF3CDE4FG Confirmed. Fuliza M-PESA amount is Ksh 200.00. Access Fee charged Ksh 2.00. Total Fuliza "
			"M-PESA outstanding amount is Ksh202.00 due on 29/12/26. To check daily charges, Dial *334#OK Select "
			"Query Charges"
		)
		self.assertEqual((t.direction, t.transaction_type), ("In", "Loan Received"))
		self.assertEqual((t.amount, t.charges, t.reference), (200.0, 2.0, "TJF3CDE4FG"))
		self.assertIsNone(t.balance)

	def test_fuliza_repayment(self):
		full = (
			"TJF4DEF5GH\n Confirmed. Ksh 250.50 from your {0}M-PESA has been used to fully pay your outstanding "
			"Fuliza M-PESA. Available Fuliza M-PESA limit is Ksh 600.00. Your {0}M-PESA balance is 1749.50."
		)
		for wallet in ("", "Fuliza "):
			t = mp(full.format(wallet))
			self.assertEqual((t.direction, t.transaction_type), ("Out", "Loan Repayment"))
			self.assertEqual((t.amount, t.charges, t.balance), (250.50, 0.0, 1749.50))
		t = mp(
			"TJF5EFG6HI\n Confirmed. Ksh 90.00 from your M-PESA has been used to partially pay your outstanding "
			"Fuliza M-PESA. Your available Fuliza M-PESA limit is Ksh 410.00. Your M-PESA balance is 0.00."
		)
		self.assertEqual((t.transaction_type, t.amount, t.balance), ("Loan Repayment", 90.0, 0.0))

	def test_a_fuliza_advert_leaves_a_withdrawal_alone(self):
		t = mp(
			"TJF6FGH7IJ Confirmed.on 25/6/24 at 6:26 PMWithdraw Ksh100.00 from 123456 - SAMPLE AGENT New M-PESA "
			"balance is Ksh500.00. Transaction cost, Ksh11.00. Lipa Fuliza na Bonga points with 100 bonga points"
		)
		self.assertEqual((t.transaction_type, t.amount, t.balance), ("Withdrawal", 100.0, 500.0))


class TestBankAlerts(unittest.TestCase):
	def test_credit(self):
		t = parse_message(
			"Dear JOHN, your KCB A/C ****4521 has been credited with KES 5,000.00 from JANE WAMBUI on "
			"20/10/2025 at 10:15 AM. Ref: FT25293XYZ12. Avail Bal KES 25,300.50",
			PARSER_BANK,
		)
		self.assertEqual((t.direction, t.amount, t.balance), ("In", 5000.0, 25300.5))
		self.assertEqual(t.reference, "FT25293XYZ12")
		self.assertEqual(t.counterparty, "JANE WAMBUI")
		self.assertEqual(t.account_hint, "****4521")
		self.assertEqual(t.transaction_datetime, datetime(2025, 10, 20, 10, 15))

	def test_debit_with_charges(self):
		t = parse_message(
			"KES 2,000.00 has been debited from your account 1234XXXX4521 on 21-10-2025 14:02 to EQUITY BANK "
			"via Pesalink. Charges KES 50.00. Ref 8822ABCD. Bal KES 23,250.50",
			PARSER_BANK,
		)
		self.assertEqual((t.direction, t.amount, t.charges, t.balance), ("Out", 2000.0, 50.0, 23250.5))
		self.assertEqual(t.counterparty_bank, "Equity Bank")
		self.assertEqual(t.reference, "8822ABCD")

	def test_credit_from_mpesa_keeps_code(self):
		t = parse_message(
			"Your account ****4521 has been credited with KES 5,000.00 from MPESA. MPESA Ref TJK3ABC12H "
			"on 22/10/2025. Avail Bal KES 30,000.00",
			PARSER_BANK,
		)
		self.assertEqual(t.related_reference, "TJK3ABC12H")
		self.assertEqual(t.direction, "In")

	def test_kcb_send_to_mpesa_keeps_both_codes(self):
		t = parse_message(
			"MBNHE3TF7P9589O2  KES 2,000.00 sent from 128****079 to 254****381 - ELISHA KIPKEMOI KIRUI on "
			"2026-10-26 09:46:06 AM. M-PESA REF: UJQIGBPD21",
			PARSER_BANK,
		)
		self.assertEqual((t.direction, t.amount), ("Out", 2000.0))
		self.assertEqual((t.reference, t.related_reference), ("MBNHE3TF7P9589O2", "UJQIGBPD21"))
		self.assertEqual((t.counterparty, t.counterparty_phone), ("ELISHA KIPKEMOI KIRUI", "254****381"))
		self.assertEqual(t.account_hint, "128****079")
		self.assertEqual(t.transaction_datetime, datetime(2026, 10, 26, 9, 46, 6))
		self.assertIsNone(t.notice)

	def test_kcb_notice_to_the_recipient_is_marked_as_a_notice(self):
		t = parse_message(
			"MBNHE3TF7P9589O2 Confirmed.  KES 2,000.00 received from ELISHA KIPKEMOI KIRUI - 128****079 on "
			"2026-10-26 09:46:06 AM via KCB.",
			PARSER_BANK,
		)
		self.assertEqual(t.reference, "MBNHE3TF7P9589O2")
		self.assertIn("Notice to the recipient", t.notice)

	def test_no_money(self):
		self.assertIsNone(
			parse_message("Dear customer, your KCB loan limit is now available. Dial *522#", PARSER_BANK)
		)


class TestKcbPayments(unittest.TestCase):
	def test_send_to_mpesa_request(self):
		t = parse_message(
			"MBNAB1CD2EF3GH4I Completed. Your SEND TO M-PESA request of KES 1,500.00 from 128****001 to 254****002 - "
			"JANE WAMBUI at 2026-09-08 12:20:10 PM has been processed successfully. Transaction cost KES 15.00 Incl. "
			"Tax Amount KES 1.50. M-PESA REF: UI8EX1ABCD. Pata extra cash with a flexible Mobile Loan.",
			PARSER_BANK,
		)
		self.assertEqual((t.direction, t.amount, t.charges), ("Out", 1500.0, 15.0))
		self.assertEqual((t.reference, t.related_reference), ("MBNAB1CD2EF3GH4I", "UI8EX1ABCD"))
		self.assertEqual((t.counterparty, t.counterparty_account), ("JANE WAMBUI", "254****002"))
		self.assertEqual(t.account_hint, "128****001")
		self.assertEqual(t.transaction_datetime, datetime(2026, 9, 8, 12, 20, 10))

	def test_send_between_kcb_accounts_names_the_other_account(self):
		for to, name in (("135****002", None), ("- ACME LTD 135****002", "ACME LTD")):
			t = parse_message(
				f"KES 4,000.00 SEND TO KCB from 128****001 to {to} on 2026-12-07 01:47:25 PM. Cost KES 30.00 incl. Tax.",
				PARSER_BANK,
			)
			self.assertEqual((t.direction, t.amount, t.charges, t.reference), ("Out", 4000.0, 30.0, None))
			self.assertEqual((t.counterparty, t.counterparty_account), (name, "135****002"))
			self.assertEqual((t.account_hint, t.counterparty_bank), ("128****001", "KCB Bank"))

	def test_bill_paid_from_the_app(self):
		t = parse_message(
			"Successful! KES 925.00 paid from 128****001 to eCITIZEN COLLECTIONS KES for ABCDEFGH on 10/09/2026 16:03:53 "
			"via KCB mobile. Transaction Reference MBNAB1CD2EF3GH4J.",
			PARSER_BANK,
		)
		self.assertEqual((t.direction, t.amount), ("Out", 925.0))
		self.assertEqual((t.counterparty, t.reference), ("eCITIZEN COLLECTIONS KES", "MBNAB1CD2EF3GH4J"))

	def test_card_payment_in_shillings(self):
		for text in (
			"KES 419.00 paid on KCB card 4180***0001 at CORNER SHOP on 08/12/2026 15:00pm. Bal KES 2,547.42. For enquiries call 0711",
			"KES 419.00 transaction made on KCB card 4180***0001 at CORNER SHOP on 08/12/2026 15:00pm, Avail balance KES 2,547.42 Enquiries call 0711",
		):
			t = parse_message(text, PARSER_BANK)
			self.assertEqual((t.direction, t.amount, t.balance), ("Out", 419.0, 2547.42))
			self.assertEqual(
				(t.counterparty, t.card, t.account_hint), ("CORNER SHOP", "4180***0001", "4180***0001")
			)
			self.assertEqual(t.transaction_datetime, datetime(2026, 12, 8, 15, 0))

	def test_card_payment_in_dollars_never_guesses_the_shillings(self):
		t = parse_message(
			"USD 23.20 paid on KCB card 4180***0001 at A WEBSITE on 21/12/2026 15:00pm. Bal KES 171.21. For enquiries call 0711",
			PARSER_BANK,
		)
		self.assertEqual(t.amount, 0)
		self.assertIn("USD 23.20 paid at A WEBSITE", t.attention)

	def test_card_payment_returned(self):
		t = parse_message(
			"Your KCB credit card 4180***0001 transaction KES 50.00 at A SHOP on 08/05/2026 10:00am has been reversed.",
			PARSER_BANK,
		)
		self.assertEqual((t.direction, t.amount, t.counterparty), ("In", 50.0, "A SHOP"))

	def test_messages_that_move_no_money_say_why(self):
		for parser, text, why in (
			(
				PARSER_BANK,
				"The actual balance for account 128****001 KCB bank is KES 48.20 and available balance is KES 48.20.",
				"Balance",
			),
			(
				PARSER_BANK,
				"USD 33.18 transaction made on KCB card 4180***0001 at A SHOP on 07/11/2026 15:33pm has been declined. "
				"Reason - Insufficient funds.Bal KESKES 0.00. Queries call 0711.",
				"Declined",
			),
			(
				PARSER_BANK,
				"MBNAB1CD2EF3GH4K Completed. Your MOBI LOAN request of KES 300.00 to 128****001 at 2026-12-21 09:25:13 AM "
				"has been submitted and is now being processed.",
				"Loan request",
			),
			(
				PARSER_BANK,
				"Dear JANE, you qualify for a loan of KES 2800.00. To borrow, dial *522#",
				"Loan offer",
			),
			(
				PARSER_MPESA,
				"UJAIG9QNYY Confirmed . Your M-Shwari Deposit Account balance is Ksh89.03 .Transaction cost Ksh 0.00.",
				"Balance",
			),
		):
			self.assertIsNone(parse_message(text, parser), text)
			self.assertIn(why, information(text) or "")

	def test_a_transfer_that_also_states_the_balance_is_not_a_balance_check(self):
		self.assertIsNone(
			information("Dear JANE, you have successfully transferred KES 5. Available balance of KES 9.00")
		)


class TestCustomPattern(unittest.TestCase):
	def test_custom_pattern_first(self):
		patterns = [
			{
				"regex": r"Txn (?P<reference>\w+): (?P<party>.+?) paid KES (?P<amount>[\d,.]+) on (?P<date>\d{2}/\d{2}/\d{4})",
				"direction": "In",
				"transaction_type": "Custom",
			}
		]
		t = parse_message(
			"Txn ABC123: PETER OTIENO paid KES 750.00 on 05/10/2026 to your till", PARSER_BANK, patterns
		)
		self.assertEqual((t.reference, t.counterparty, t.amount), ("ABC123", "PETER OTIENO", 750.0))
		self.assertEqual(t.transaction_datetime, datetime(2026, 10, 5))


class TestHelpers(unittest.TestCase):
	def test_hash_ignores_whitespace(self):
		self.assertEqual(message_hash("MPESA", "a  b\nc"), message_hash("mpesa ", "a b c"))

	def test_phone(self):
		self.assertEqual(normalize_phone("0712 345 678"), "254712345678")
		self.assertEqual(normalize_phone("+254712345678"), "254712345678")

	def test_the_same_line_however_it_is_written_or_masked(self):
		self.assertTrue(same_phone("0795000222", "+254795000222"))
		self.assertTrue(same_phone("0795000222", "254****222"))
		self.assertTrue(same_phone("0795***222", "254795000222"))
		self.assertFalse(same_phone("0113000111", "254****222"))
		self.assertFalse(same_phone("0113000111", "0795000222"))
		self.assertIsNone(same_phone("0113000111", None))


if __name__ == "__main__":
	unittest.main()
