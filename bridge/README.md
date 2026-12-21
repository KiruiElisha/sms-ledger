# Modem bridge

Sends bank and M-PESA SMS from a USB GSM modem (a dongle with a SIM) to Modem on your ERPNext site.
Use it where the alerts go to a SIM in a modem instead of, or as well as, a phone running the Modem
app. The SMS arrive in the same place as the phone's and are treated the same way: each becomes a
Modem Message, then a Bank Transaction, matched or posted.

It runs on the computer the modem is plugged into, Linux or Windows, and:

1. reads every SMS on the SIM (AT commands, long SMS joined back together);
2. keeps them in a small local database, then deletes them from the SIM;
3. sends the ones from senders your Modem Sources listen to (MPESA, KCB, ...) to the site.
   Anything else, such as personal SMS, stays on that computer and is never sent;
4. holds them while the site or the internet is down, and sends them later.

## On the site

1. Make a user for the modem, say `modem@yourcompany.com`, with only the **Modem Device** role.
2. On that user: **Settings > API Access > Generate Keys**. Keep the key and secret.
3. Check your **Modem Sources** list the senders the SIM receives from.

## On the modem's computer

Needs Python 3.9 or newer and pyserial.

### Linux (Debian, Ubuntu, Raspberry Pi OS)

```bash
sudo apt install python3 python3-serial
sudo mkdir -p /opt/modem-bridge /etc/modem-bridge
sudo cp modem_bridge.py /opt/modem-bridge/
sudo cp modem_bridge.example.ini /etc/modem-bridge/modem_bridge.ini   # set url
echo 'API_KEY:API_SECRET' | sudo tee /etc/modem-bridge/token >/dev/null
sudo chmod 600 /etc/modem-bridge/token
python3 /opt/modem-bridge/modem_bridge.py check --config /etc/modem-bridge/modem_bridge.ini
sudo cp modem-bridge.service /etc/systemd/system/
sudo systemctl enable --now modem-bridge
journalctl -u modem-bridge -f
```

### Windows

1. Install Python from python.org, then `py -m pip install pyserial`.
2. Put `modem_bridge.py` and a filled-in `modem_bridge.ini` (with `token = key:secret`) in
   `C:\modem_bridge`.
3. `py C:\modem_bridge\modem_bridge.py check` shows the modem, its signal and the SMS on it.
4. Run `py C:\modem_bridge\modem_bridge.py run` at start-up: Task Scheduler, "At startup", run
   whether the user is signed in or not.

## Commands

| Command | What it does |
| --- | --- |
| `check` | Finds the modem and shows its make, signal and how many SMS it holds. `--list` also shows the last few. |
| `run` | Reads the modem and forwards, forever. This is the service. |
| `send` | Sends what is queued, once. |
| `gammu` | For gammu-smsd's `RunOnReceive`, if gammu already owns the modem. |

## Another program already uses the modem

Only one program can talk to the modem. The bridge never opens a port another program has open; it
waits and tries again every minute. Set `read_modem = no` to keep it away from the modem entirely
until you switch over.

## Tests

`python3 -m unittest bridge/test_modem_bridge.py` needs no modem and no site.

The modem side of this bridge comes from the JEMKAS pharma app's M-Pesa SMS bridge.
