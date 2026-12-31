# Modem

Knows when you are paid, from the SMS that says so. An Android phone or a GSM modem passes on the M-PESA
and bank messages you already receive; Modem reads each one, settles the payment it belongs to, and tells
your website, shop or app. Works on **any Frappe site** (v15, v16). Where ERPNext is installed it can also
keep the books.

- **Ask for a payment**: an amount, what it is for, and a link the customer opens to see where to pay.
  The page turns to *Payment received* by itself.
- **Any website can use it**: a small API with a key, and signed calls back when money arrives, in Modem's
  own format or exactly as Daraja sends a C2B confirmation.
- **The accounts** (optional, ERPNext): each message becomes a Bank Transaction, matched to an entry already
  in the books or to one Modem makes.

## Instead of Daraja?

It replaces Daraja for *knowing a payment came*: no shortcode approval, no credentials, any till, paybill or
phone number whose messages reach you. Know the difference before you switch:

| | Daraja | Modem |
|---|---|---|
| Prompt on the customer's phone (STK push) | Yes | No, an SMS cannot start one. The customer pays from the M-PESA menu |
| Told of a payment | By Safaricom | When the SMS reaches your phone, usually seconds |
| Needs | Approved shortcode and keys | A phone or modem that stays on, with signal and data |
| If it is offline | Not affected | Payments confirm late, when it is back. None are lost while the SMS is on the phone |

Trust is the phone's: whoever holds a connected phone's key can report a payment. Give each phone its own
key (**Connect a phone**), and disable its user if it is lost.

## How a payment is matched

1. The **M-PESA code** the customer typed on the pay page (for the exact amount).
2. The **account number** on a paybill payment: each payment gets its own. Part payments add up.
3. The customer's **phone and the exact amount**, when only one waiting payment fits.

Anything less certain is left for a person (**Use for a payment**). One message settles one payment. Money
that comes up to a week after a payment expired still settles it, and a reversal takes it back.

## API for websites

*Modem, Connect, Connect a website* gives a key. Send it as `X-Modem-Key`, from your server only.

```bash
curl -X POST https://<site>/api/method/modem.pay.create \
  -H "X-Modem-Key: <key>" -H "Content-Type: application/json" \
  -d '{"amount": 1500, "id": "order-77", "phone": "0712345678", "description": "Order 77",
       "return_url": "https://shop.example.com/thanks"}'
```

The answer (under `message`) has `payment`, `status`, `pay_url` to send the customer to, and `pay_to` if you
draw your own page. The same `id` twice gives the same payment, so a retry is safe.
`modem.pay.status` and `modem.pay.cancel` take `payment` or `id`.

Give a **callback address** to be told instead of asking. Each call carries
`X-Modem-Signature: t=<unix time>,v1=<hex>`, where `v1` is HMAC-SHA256 of `<t>.<body>` with the signing secret:

```python
t, v1 = (part.split("=", 1)[1] for part in header.split(","))
good = hmac.compare_digest(v1, hmac.new(secret, f"{t}.{body}".encode(), "sha256").hexdigest())
```

Calls that fail are tried again for two days (*Deliveries to websites* in the page's menu). With the format set
to **Daraja C2B** and *Every payment received*, an app that already takes Safaricom's confirmation needs only
a new address; `OrgAccountBalance` is always empty.

Another app on the same site can use the hook `modem_payment_changed = ["app.path.method"]`, called with the payment.

## Install

```bash
cd ~/frappe-bench
bench get-app https://github.com/KiruiElisha/sms-ledger
bench --site <site> install-app modem
bench --site <site> migrate
```

Installing creates the roles **Modem Device** (phones) and **Modem User** (staff who ask for payments and
watch them arrive), and two disabled starter sources: **M-Pesa** and **KCB**.

Then open **Modem** and go to **Connect**: turn on a source and say how customers pay there, and connect a phone.

### Moving from SMS Ledger

Install `modem` on a site that has `sms_ledger`: the install (and a patch on migrate) copies the
settings, sources, rules and every message across with the same names, and gives devices with the old
*SMS Ledger Device* role the new one. Phones on the old app keep working: the old `sms_ledger.*` API
paths are mapped to Modem. Then:

1. Set a **Bank Account** on each Modem Source (one per wallet / bank; the ledger account is filled from it).
2. Optional: *Modem Settings → Record Past Messages* creates Bank Transactions for messages already posted.
3. `bench --site <site> uninstall-app sms_ledger` once you are happy.

## Set up (ERPNext)

1. **Accounts.** Make sure you have ledger accounts for each wallet / bank (account type *Bank*), e.g.
   `M-Pesa - SIL`, `KCB - SIL`, plus an income account, an expense account and a charges account
   (e.g. `Bank Charges - SIL`). Optional: `Cash - SIL` for agent withdrawals, `M-Shwari - SIL`, an airtime
   expense account.
2. **Modem Settings.** Company, default income / expense / charges accounts, and the optional ones above.
   - *Record Bank Transactions*, *Match Existing Entries*, *Match Window (Days)* and *Create Entries
     When Nothing Matches* control the bank side (all on by default).
3. **Modem Source** (one per institution). For each starter source set the **Bank Account** (an ERPNext
   Bank Account linked to the ledger account; it is what Bank Transactions are recorded against), check the
   **Sender IDs** match what your phone shows (open a real message: the sender is shown at the top), and
   tick **Enabled**.
   - *Message Must Contain / Must Not Contain* stop look-alike messages (promos, OTPs, loan offers) from
     being picked up.
   - *Your Account Number*: on the KCB source, put your account number (or the last 4 digits). Alerts for
     other accounts are ignored, and M-PESA paybill payments to that account are recognised as transfers
     instead of expenses.
   - *Phone Number of This Line*: only with two or more M-PESA lines. M-PESA messages never say which of
     your numbers they are about, so make one source per line, each with its own account and number, then in
     the phone app open **Settings → M-PESA lines** and type the number of each SIM. A message whose SIM has
     no number yet waits on the phone, so it can't land in the wrong account. Update the phone app before
     giving a second source a number: older versions don't say which SIM a message came on. A GSM modem
     bridge takes its number from `line` in its settings file.
   - *Also Known As*: how this account is named in other sources' messages (e.g. `KCB`, `KCB M-PESA`).
   - Use **Test Message** on the source to paste a real SMS and see exactly what is extracted.
   - Another bank: add a source with parser **Bank Alert**, its sender ID and keywords. If its wording
     isn't understood, add a regex under **Custom Patterns** (named groups: `amount` required; `reference`,
     `party`, `phone`, `account`, `bank`, `balance`, `charges`, `date`, `time` optional).
4. **Phone.** *Modem, Connect, Connect a phone* makes its user and shows the key and secret for the app.

Sites that had Modem before keep recording in the accounts; *Modem Settings, Record In ERPNext Accounts* turns it off.

### A petty cash phone

For a phone whose spending people enter themselves, so Modem checks the books instead of writing them:

- Set the source's account to the petty cash ledger account, and turn off *Create Entries When Nothing Matches*.
- Each SMS then waits under **Needs you** until its entry exists. Entries made up to 45 days later are found within
  the hour, also when they leave out the M-PESA fee (the message then says so; post the fee yourself).
- The card compares the phone's balance with the ledger: **Books agree**, or **Books say** another amount.
- Cash taken out at an agent leaves the phone; what it is then spent on sends no SMS.

Where the site has an approval workflow on Journal or Payment Entries, whatever Modem makes stays a draft until
someone approves it.

## Matching (automatic reconciliation)

Before creating anything, Modem looks for an uncleared Payment Entry or Journal Entry on the same ledger
account with the same net amount (amount less charges for money in, plus charges for money out) within
the match window. Candidates score for the reference (+4), the party (+2 by link, +1 by name) and the
same date (+1). One candidate, or a clear winner, is reconciled to the Bank Transaction and the message
becomes **Matched**; two equally likely ones (say two customers paying the same amount that day) are left
**Unmatched** for a person to pick with **Match an Entry**.

## The Modem page

At `/app/modem-money`. Each account is a SIM card with its latest balance. **Money** is every message, by day, and
what needs a person; **Payments** is who has been asked and who has paid; **Connect** sets up pay numbers, phones
and websites.

## How messages are posted

| Message | Entry |
|---|---|
| Money received (M-PESA received, bank credit) | Dr Source account / Cr income account. Sender created as **Customer** |
| Money sent, paybill, till (buy goods), bank debit | Dr expense account / Cr Source account. Recipient created as **Supplier** |
| Transaction cost / bank charges | Dr charges account (same entry, or a separate one for Payment Entries) |
| Agent withdrawal / deposit | Transfer to / from the Cash account |
| M-Shwari, KCB M-PESA, savings transfers | Transfer to the matching source, else the Savings / Wallet Transfer account |
| Airtime | Airtime expense account |
| Reversal | Opposite of the original transaction's entry |
| Fuliza draw | Money in from the Loan Account; the access fee is a bank charge and is owed on top |
| Fuliza repayment | Paid back to the Loan Account |
| Failed, Fuliza limit notices, promos, OTPs | Ignored |

**Journal Entry** (default) posts straight to income / expense, which is what Profit and Loss needs.
The party is created and linked on the Modem Message, and its name goes in *Pay To / Recd From*.
**Payment Entry** (per rule, or as default in settings) posts against the party's receivable / payable
so you can match it to invoices with *Payment Reconciliation*.

### Rules (Modem Rule)

Rules run before the defaults, highest priority first. Examples:

| Match | Action |
|---|---|
| Counterparty contains `KPLC` | Account `Electricity - SIL` |
| Counterparty contains `NAIVAS` | Account `Office Supplies - SIL` |
| Counterparty Phone equals `0712345678`, direction In | Party Type Customer, Party `John Doe`, Posting Mode Payment Entry |
| Counterparty contains `SAFARICOM HOME` | Account `Internet - SIL` |
| Message contains `Okoa` | Ignore |

### Transfers between your own accounts

Sending M-PESA to your KCB account produces two messages: M-PESA "sent to KCB ... for account ..." and
KCB "credited ... from MPESA". Same amount, opposite directions, within the match window (settings), and
either a shared reference or each side naming the other → recorded **once** as a Contra Entry between the
two ledger accounts. The second message is marked **Linked** (its own charges are still posted). If the
first side was already posted as income / expense, it is cancelled and replaced automatically (switch off
in settings).

### Duplicates

- Every message is fingerprinted (sender + text, ignoring the phone timestamp). Re-sending the same SMS
  does nothing.
- A transaction code / bank reference already posted for the same source marks the new message
  **Ignored – Duplicate**.

### Statuses

`Pending` → `Matched` (reconciled to an entry already in the books), `Posted` / `Linked`, or
`Unmatched` (Bank Transaction recorded, no entry yet), `Parsed` (auto-post off, bank side off), `Ignored` (not a transaction, duplicate or
rule), `Unparsed` (has an amount but the wording wasn't understood — add a pattern), `Failed` (see the
error; fix and click **Process**). To override one message, tick *Use My Party and Account*, set them,
save and **Re-process**. Re-processing cancels the entries and the Bank Transaction made earlier;
**Set Aside** cancels the Bank Transaction.

`Recorded` is for sites that do not keep accounts here. An hourly job picks up anything still `Pending`, and looks
again for entries made or approved since.

## Phone app

Download the latest `modem-<version>.apk` from this repository's **Releases** page on the phone and
install it (allow installs from your browser when Android asks). Every push to `main` that changes
`android/` builds a new one; it installs over the old version. Setup steps are in `android/README.md`.
Android only — iOS does not let apps read SMS.

## GSM modem

`bridge/modem_bridge.py` reads SMS from a USB GSM modem (AT commands, PDU mode) on any always-on Linux
box and sends them to `modem.api.ingest`, so the site can stay on Frappe Cloud. It queues messages while
offline and fetches the sender filters from the site. Setup: `bridge/README.md`.

## Tests

```bash
# the parsers (no Frappe needed)
cd apps/modem && python -m unittest modem.tests.test_parsers -v
python -m unittest bridge/test_modem_bridge.py -v

# payments, on any site
bench --site <site> run-tests --module modem.tests.test_payments

# everything, on a site with ERPNext
bench --site <site> run-tests --app modem
```

## Note on KCB wording

Safaricom's M-PESA formats are well documented. KCB does not publish its SMS templates, so the KCB
source uses a keyword-based parser (credited / debited, KES amount, Ref, Bal, A/C ****1234) rather than
one fixed template. Paste a few of your real KCB alerts into **Test Message**; if a field comes out wrong,
add a Custom Pattern for that wording.
