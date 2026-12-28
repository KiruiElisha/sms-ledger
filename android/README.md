# Modem – Android app

Reads SMS from the senders configured under **Modem Source** in ERPNext and uploads them to
`modem.api.ingest`. Nothing else in your inbox is read or sent.

- **Live:** a receiver catches new messages as they arrive and uploads them straight away (queued
  on the phone if offline).
- **Catch-up:** every 15 minutes (and on *Sync now*) it re-reads the inbox since the last scan, so
  messages that arrived while the phone was off or the app was stopped are not missed. The first sync
  goes back the number of days set in *Modem Settings* (default 30).
- The sender list is refreshed from ERPNext on every sync, so adding a bank in ERPNext needs no app update.

## Get the app

Google Play is the way to give the app to other people: `docs/GOOGLE_PLAY.md` has every step and answer.

GitHub Actions (`.github/workflows/android.yml`) builds each push to `main` that touches this folder. Once the
signing key is set it publishes two files on the repository's **Releases** page: an `.aab` to upload to Play, and an
APK for a phone you manage yourself. In Kenya and some other countries Google Play Protect blocks an APK that reads
SMS when it comes from a browser, a chat or a file manager; the Play version isn't blocked.

To build it yourself: open this folder in Android Studio, or run `./gradlew assembleRelease`.

**Signing.** Run `./make-signing-key.sh` once on your own computer and add the two repository secrets it names. Keep
its folder safe and out of this repository: whoever has the key can publish an update your phones accept.

**Coming from 0.1.10 or older.** Those versions were `com.smsledger.app`, signed with a key that was public in this
repository. This is a separate app (`cloud.nergaa.modem`): uninstall the old one, install this one and connect it
again. Your site skips the messages it already has.

## Use

1. Enter the ERPNext address (`https://...`), API key and secret of the device user.
2. *Save and test connection* → it shows which senders it is watching.
3. Read what the app collects, choose *Agree*, then allow SMS access.
4. On phones with aggressive battery saving (Tecno, Infinix, Xiaomi, Samsung), set the app's battery
   usage to *Unrestricted* so background syncs keep running.
