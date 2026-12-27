# Modem

Reads M-PESA and bank SMS alerts (KCB and any other bank) from an Android phone or a GSM modem, records
each one as an ERPNext **Bank Transaction**, and reconciles it: against an entry already in the books when
there is one, or against a Journal / Payment Entry it creates. The money moving through your wallets and
bank accounts then shows up in Profit and Loss, the General Ledger and Bank Reconciliation without typing.

```
Android phone ─┐
               ├──▶ modem.api.ingest ──▶ Modem Message
GSM modem ─────┘    (bridge/)                │ parse, de-duplicate, classify (rules → transfers → defaults)
                                             ▼
                                   Bank Transaction (submitted)
                                             │
                    ┌────────────────────────┴─────────────────────────┐
         an uncleared entry matches                              nothing matches
         (same amount, ± match window)                                  │
                    │                                   auto-create on? ─┴─ off → Unmatched (you decide)
                    ▼                                                    ▼
                 Matched                              Journal Entry / Payment Entry → Posted
                    └──────────── Bank Transaction reconciled ───────────┘
```

Works on ERPNext v15 and v16.

## Install

```bash
cd ~/frappe-bench
bench get-app https://github.com/KiruiElisha/sms-ledger
bench --site <site> install-app modem
bench --site <site> migrate
```

Installing creates a **Modem Device** role and two disabled starter sources: **M-Pesa** and **KCB**.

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
   - *Also Known As*: how this account is named in other sources' messages (e.g. `KCB`, `KCB M-PESA`).
   - Use **Test Message** on the source to paste a real SMS and see exactly what is extracted.
   - Another bank: add a source with parser **Bank Alert**, its sender ID and keywords. If its wording
     isn't understood, add a regex under **Custom Patterns** (named groups: `amount` required; `reference`,
     `party`, `phone`, `account`, `bank`, `balance`, `charges`, `date`, `time` optional).
4. **Device user.** Create a User (e.g. `sms-device@yourco.com`), give it only the **Modem Device**
   role, then *Settings → API Access → Generate Keys*. Put the key and secret in the phone app.

## Matching (automatic reconciliation)

Before creating anything, Modem looks for an uncleared Payment Entry or Journal Entry on the same ledger
account with the same net amount (amount less charges for money in, plus charges for money out) within
the match window. Candidates score for the reference (+4), the party (+2 by link, +1 by name) and the
same date (+1). One candidate, or a clear winner, is reconciled to the Bank Transaction and the message
becomes **Matched**; two equally likely ones (say two customers paying the same amount that day) are left
**Unmatched** for a person to pick with **Match an Entry**.

## The Modem page

*Modem* in the sidebar opens a dashboard: money in, money out, charges and what needs you this period, a
daily chart, the phones and modems and when each was last heard from, one card per source, and the
message feed with tabs (Needs you, Matched, Created, Set aside, All). From a row you can match it to an
entry, create the entry, or set it aside.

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

An hourly job picks up anything still `Pending`.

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

# SMS in through the phone API, entries out, on a site with ERPNext
bench --site <site> run-tests --app modem
```

## Note on KCB wording

Safaricom's M-PESA formats are well documented. KCB does not publish its SMS templates, so the KCB
source uses a keyword-based parser (credited / debited, KES amount, Ref, Bal, A/C ****1234) rather than
one fixed template. Paste a few of your real KCB alerts into **Test Message**; if a field comes out wrong,
add a Custom Pattern for that wording.
