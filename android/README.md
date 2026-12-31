# Modem – Android app

Reads SMS from the senders configured under **Modem Source** in ERPNext and uploads them to
`modem.api.ingest`. Nothing else in your inbox is read or sent.

- **Live:** a receiver catches new messages as they arrive and uploads them straight away (queued
  on the phone if offline).
- **Catch-up:** every 15 minutes (and on *Sync now*) it re-reads the inbox since the last scan, so
  messages that arrived while the phone was off or the app was stopped are not missed. The first sync
  goes back the number of days set in *Modem Settings* (default 30).
- The sender list is refreshed from ERPNext on every sync, so adding a bank in ERPNext needs no app update.

- **Two M-PESA lines:** *Settings → M-PESA lines* lists the SIMs that have received messages. Type each
  one's phone number, and give the Modem Source of that line the same number in your site.

## Get the app

GitHub Actions builds it on every push to `main` that touches this folder
(`.github/workflows/android.yml`) and publishes the APK on the repository's **Releases** page. Open
that page on the phone, download the APK and install it.

**Updates.** Once a day the app looks up the newest release here and installs it. Android refuses a file
not signed with the installed app's key. Android asks once whether Modem may install apps; after that,
Android 12 and newer update without a tap and older phones show Android's own question. *Settings → Check
for updates* does it now, and *Update automatically* turns the daily check off. A Google Play build must
leave this out (the two install permissions in the manifest, and `Updater`): Play updates its own apps.

To build it yourself: open this folder in Android Studio, or run `./gradlew assembleRelease`.

**Signing.** Run `./make-signing-key.sh` once on your own computer and add the two repository secrets it names.
Keep its folder safe and out of this repository: whoever has the key can sign an update your phones accept, and
without it you can't update them. Until the secrets are set, nothing is published.

**Coming from 0.1.15 or older.** Those were signed with a key that is public in this repository, so Android won't
update them to a newer one. Uninstall Modem once, install the latest release and connect it again. Your site skips
the messages it already has.

The app uses SMS permissions, which Google Play only allows for default SMS apps, so install it
directly (side-load) rather than through Play.

## Use

1. Enter the ERPNext address (`https://...`), API key and secret of the device user.
2. *Save and test connection* → it shows which senders it is watching.
3. *Allow SMS access*.
4. On phones with aggressive battery saving (Tecno, Infinix, Xiaomi, Samsung), set the app's battery
   usage to *Unrestricted* so background syncs keep running.
