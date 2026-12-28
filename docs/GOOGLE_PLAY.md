# Putting Modem on Google Play

What to do, in order, with the text to paste. Play's forms change; if a question here isn't there, answer from
[PRIVACY.md](PRIVACY.md), which describes what the app really does.

## 1. Before you start

1. **Developer account:** <https://play.google.com/console>, one-off fee. Choose an *organisation* account if you can
   prove the business (Google asks for a D-U-N-S number). New *personal* accounts must first run a closed test with
   a group of testers for two weeks; Play Console shows the current numbers.
2. **Signing key:** run `android/make-signing-key.sh` on your computer and add the two GitHub secrets it names.
3. **Build:** GitHub → Actions → *Android app* → *Run workflow* on `main`. The release then has `modem-….aab`.
4. **A demo site for Google's reviewers.** They must be able to use the app, so they need a site with made-up
   transactions and an API key limited to the *Modem Device* role. Never give them a real company's site.
5. **A short video** of the SMS consent screen and a payment being recorded (step 5).

## 2. Create the app

- Name: `Modem by NERGAA` · Language: English (UK) · App · Free
- Category: Business · Email: director@nergaa.cloud · Website: https://www.nergaa.cloud
- Privacy policy: `https://github.com/KiruiElisha/sms-ledger/blob/main/docs/PRIVACY.md`
- App signing: accept *Play App Signing*. Google keeps the final key; yours becomes the upload key.

The app's ID is `cloud.nergaa.modem`. It can never change after the first upload.

## 3. Store listing

**Short description** (80 characters at most)

> Turn payment SMS into records on your own ERPNext site, as they arrive.

**Full description**

> Modem records your business's payments from the SMS your phone already gets.
>
> Connect it to your ERPNext site and choose which payment senders to follow, such as mobile money and your banks.
> When a payment message arrives, Modem sends it to your site, which records the amount, the reference and who paid.
>
> • See money in, money out and charges for each month
> • See where the money went, and your balances
> • Check any message, fix its account, or try it again
> • Works offline: messages wait until your site has them
> • Bring in older messages to fill in your history
>
> You stay in control. Modem sends only messages from the senders your site lists, and only to your site. Every other
> message stays on your phone. There are no ads and no tracking.
>
> You need an ERPNext site with the Modem app installed.
>
> Modem is made by NERGAA. It is not made or endorsed by Safaricom, any bank, or Frappe.

**Graphics:** `docs/play/icon-512.png`, `docs/play/feature-1024x500.png`, and at least two phone screenshots. Take
those from the demo site, never from real transactions.

## 4. SMS declaration (App content → Sensitive permissions)

This is the part Google checks hardest. The app isn't the phone's default SMS app, so it needs an exception.

- Permissions: `READ_SMS`, `RECEIVE_SMS`
- Use: **SMS-based money management**. If the form doesn't offer it, stop and read
  [Google's current list](https://support.google.com/googleplay/android-developer/answer/10208820). Don't pick a use
  that isn't true: Google removes apps for it.

**What the app does with them**

> Modem's only purpose is to record a business's payments from its transaction SMS. RECEIVE_SMS records a payment when
> its message arrives. READ_SMS picks up messages missed while the phone was off or offline, and imports past
> transactions when the user asks. Without these permissions the app has no function.
>
> The app filters by sender on the device. Only messages from the payment senders the user's organisation listed are
> sent, over HTTPS, to the ERPNext site the user connected. Other messages are not sent or saved. Data isn't used for
> advertising, credit scoring or anything else.
>
> No other API can do this. The SMS Retriever and User Consent APIs are for one-time codes, and mobile money and bank
> alerts are sent only as SMS.

## 5. The video

Record the phone's screen, on the demo site with made-up messages: open the app, connect, show the *Modem reads your
payment SMS* screen, tap Agree, allow SMS, then show a payment appear under Activity. Upload it to YouTube as unlisted
and paste the link.

## 6. Data safety

| Question | Answer |
|---|---|
| Does the app collect or share user data? | Collects: yes. Shares: no (it goes only to the site the user connects) |
| Encrypted in transit? | Yes |
| Can users ask for deletion? | Yes: director@nergaa.cloud, or the organisation that runs their site |
| Messages → SMS or MMS | Collected, required, for app functionality |
| Financial info → Purchase history, and Other financial info | Collected, required, for app functionality |
| Personal info → Name, Phone number | Collected (inside payment messages), required, for app functionality |
| Device or other IDs | Collected, required, for app functionality |

## 7. The other forms

- **App access:** all of it needs a sign-in. Give the demo site's address, API key and secret, and say: "Settings →
  enter the three values → Save and test connection → Agree → allow SMS."
- **Ads:** none. **Target audience:** 18 and over. **Government app, health:** no.
- **Financial features:** the app only keeps records. It doesn't lend, move money, or give advice.
- **Content rating:** answer no to everything; it comes out as suitable for all.

## 8. Release

1. Testing → **Internal testing** → upload the `.aab` → add your own email → install it from the link on your phone.
   This proves the app works before Google's full review.
2. Then closed testing if your account needs it, then **Production**, Kenya first.

If Google refuses the SMS permissions, reply to the refusal with the text in step 4 and the video. Until it's
approved, use the APK only on phones you manage.
