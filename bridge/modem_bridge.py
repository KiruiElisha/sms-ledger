#!/usr/bin/env python3
"""Modem bridge: forward bank and M-PESA SMS from a GSM modem to Modem on an ERPNext site.

Runs on the computer the modem (a USB GSM dongle with a SIM) is plugged into, on Linux or Windows.
It reads every SMS on the SIM, keeps them in a small local database (so nothing is lost while the
site or the internet is down), deletes them from the SIM once they are safe on disk, and posts the
ones from senders Modem listens to (its Modem Sources) to the site in batches. The site keeps each
SMS once, however many times it is sent, so sending twice does no harm.

The SMS go to the same place as the phone app's: modem.api.ingest, signed in with the API key of a
user with the Modem Device role. Every few minutes the bridge asks the site (modem.api.get_config)
which senders to forward; SMS from anyone else stay on this computer.

Commands:
    python modem_bridge.py check            find the modem, show its signal and how many SMS it holds
    python modem_bridge.py check --list     the same, and the last few SMS (marks them read)
    python modem_bridge.py run              read the modem and forward, forever (the service)
    python modem_bridge.py send             forward what is queued, once
    python modem_bridge.py gammu            for gammu-smsd's RunOnReceive, instead of run

Settings come from modem_bridge.ini beside this file (or --config PATH); see modem_bridge.example.ini.
Needs Python 3.9+ and, for run and check, pyserial (python3-serial, or pip install pyserial).

Adapted from the JEMKAS pharma app's M-Pesa SMS bridge: the modem side (AT commands, PDU decoding,
long SMS, port locking) is the same code.
"""

from __future__ import annotations

import argparse
import configparser
import errno
import glob
import hashlib
import json
import logging
import os
import platform
import re
import socket
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

VERSION = "2.0"
UTC = timezone(timedelta(0))  # datetime.UTC needs Python 3.11; the bridge runs on 3.9+
HERE = Path(__file__).resolve().parent
INGEST_METHOD = "modem.api.ingest"
CONFIG_METHOD = "modem.api.get_config"
log = logging.getLogger("modem_bridge")


# ─── Settings ────────────────────────────────────────────────────────────────


class Settings:
	"""The settings file, then what the site says (Settings.apply_site), which wins where the file is blank."""

	def __init__(self, path: Path):
		cp = configparser.ConfigParser()
		if path.exists():
			cp.read(path, encoding="utf-8")
		s = cp["bridge"] if cp.has_section("bridge") else {}

		def get(key, default=""):
			return os.environ.get(f"MODEM_BRIDGE_{key.upper()}") or s.get(key, default) or default

		# Under systemd: StateDirectory= gives a private writable folder, and the journal keeps the log.
		state = os.environ.get("STATE_DIRECTORY", "").split(":")[0]
		under_systemd = bool(os.environ.get("INVOCATION_ID"))

		self.url = get("url").strip()
		token_file = get("token_file").strip()
		if token_file and not Path(token_file).is_absolute():
			token_file = str(path.resolve().parent / token_file)  # beside the settings file
		# api_key:api_secret of a user with the Modem Device role
		self.token = _read_token(get("token").strip(), token_file)
		self.device_id = get("device_id", f"modem:{socket.gethostname()}").strip()
		self.modem = self.device_id  # how the log names this bridge
		self.line = get("line").strip()  # the SIM's phone number, for a site with several M-PESA lines
		# no: leave the modem alone (another program still uses it); the queue is still sent.
		self.read_modem_local = _yes_no(get("read_modem", "yes"))
		self.port_local = get("port").strip()
		self.senders_local = get("senders").strip()
		self.baud = int(get("baud", "115200"))
		self.pin = get("pin").strip()
		self.storage = get("storage", "SM").strip().upper()
		self.poll_seconds = max(3, int(get("poll_seconds", "10")))
		self.delete_after_read = _yes_no(get("delete_after_read", "yes")) is not False
		self.busy_wait = max(10, int(get("busy_wait", "60")))
		self.status_every = max(60, int(get("config_every", "300")))
		self.database = Path(get("database", str(Path(state or HERE) / "modem_bridge.sqlite3")))
		self.log_file = get("log_file", "" if under_systemd else str(HERE / "modem_bridge.log"))
		self.batch = min(100, max(1, int(get("batch", "50"))))
		self.keep_days = int(get("keep_days", "30"))
		self.apply_site({})

	def apply_site(self, config: dict) -> None:
		"""Take what modem.api.get_config sent (or the last answer kept on disk)."""
		self.site = dict(config or {})
		self.read_modem = self.read_modem_local is not False
		self.port = self.port_local
		if self.senders_local:
			self.senders = [
				{"sender_id": _sender_key(x), "match_type": "Exact"}
				for x in self.senders_local.split(",")
				if _sender_key(x)
			]
		else:
			self.senders = [
				{"sender_id": _sender_key(r.get("sender_id")), "match_type": r.get("match_type") or "Exact"}
				for source in self.site.get("sources") or []
				for r in source.get("senders") or []
				if _sender_key(r.get("sender_id"))
			]

	def accepts(self, sender: str) -> bool:
		"""Whether Modem listens to this sender, the way modem.api.match_source compares them."""
		s = _sender_key(sender)
		for row in self.senders:
			sid, how = row["sender_id"], row["match_type"]
			if (
				(how == "Exact" and s == sid)
				or (how == "Starts With" and s.startswith(sid))
				or (how == "Contains" and sid in s)
			):
				return True
		return False

	def require(self, *keys):
		missing = [k for k in keys if not getattr(self, k)]
		if missing:
			sys.exit(f"Missing in the settings file: {', '.join(missing)}")


def _yes_no(value: str) -> bool | None:
	value = str(value or "").strip().lower()
	if value in ("1", "yes", "true", "on"):
		return True
	if value in ("0", "no", "false", "off"):
		return False
	return None


def _read_token(token: str, token_file: str) -> str:
	"""The bridge token: from the settings, else a file, else a systemd credential (LoadCredential=token:...)."""
	if token:
		return token
	paths = [Path(token_file)] if token_file else []
	creds = os.environ.get("CREDENTIALS_DIRECTORY")
	if creds:
		paths.append(Path(creds) / "token")
	for path in paths:
		try:
			value = path.read_text(encoding="utf-8").strip()
		except OSError:
			continue
		if value:
			return value
	return ""


def _sender_key(sender: str) -> str:
	return re.sub(r"[^A-Z0-9]", "", str(sender or "").upper())


# ─── Local queue ─────────────────────────────────────────────────────────────


class Queue:
	"""SQLite on disk: parts of long SMS waiting for their siblings, SMS waiting to be sent, and
	the site's last settings (so a restart without internet still knows them)."""

	def __init__(self, path: Path):
		path.parent.mkdir(parents=True, exist_ok=True)
		self.db = sqlite3.connect(str(path), timeout=30)
		self.db.execute("PRAGMA journal_mode=WAL")
		self.db.executescript(
			"""
			CREATE TABLE IF NOT EXISTS parts (
				sender TEXT, ref INTEGER, total INTEGER, seq INTEGER,
				text TEXT, received_at TEXT, stored_at TEXT,
				PRIMARY KEY (sender, ref, total, seq)
			);
			CREATE TABLE IF NOT EXISTS outbox (
				id TEXT PRIMARY KEY, sender TEXT, text TEXT, received_at TEXT,
				stored_at TEXT, sent_at TEXT, result TEXT, attempts INTEGER DEFAULT 0
			);
			CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
			"""
		)
		self.db.commit()

	def add(self, sender: str, text: str, received_at: str) -> bool:
		mid = hashlib.sha256(f"{sender}|{received_at}|{text}".encode()).hexdigest()[:32]
		cur = self.db.execute(
			"INSERT OR IGNORE INTO outbox (id, sender, text, received_at, stored_at) VALUES (?, ?, ?, ?, ?)",
			(mid, sender, text, received_at, _now()),
		)
		return cur.rowcount > 0

	def add_part(self, sender, ref, total, seq, text, received_at) -> None:
		self.db.execute(
			"INSERT OR REPLACE INTO parts VALUES (?, ?, ?, ?, ?, ?, ?)",
			(sender, ref, total, seq, text, received_at, _now()),
		)

	def assemble(self, max_wait: timedelta = timedelta(minutes=15)) -> int:
		"""Join long SMS whose parts are all here, or that waited long enough for a lost part."""
		done = 0
		groups = self.db.execute(
			"SELECT sender, ref, total, COUNT(*), MIN(stored_at), MIN(received_at) FROM parts GROUP BY sender, ref, total"
		).fetchall()
		cutoff = (datetime.now(UTC) - max_wait).isoformat()
		for sender, ref, total, count, first_stored, received_at in groups:
			if count < total and first_stored > cutoff:
				continue
			rows = self.db.execute(
				"SELECT text FROM parts WHERE sender=? AND ref=? AND total=? ORDER BY seq",
				(sender, ref, total),
			).fetchall()
			self.add(sender, "".join(r[0] for r in rows), received_at)
			self.db.execute("DELETE FROM parts WHERE sender=? AND ref=? AND total=?", (sender, ref, total))
			done += 1
		return done

	def pending(self, limit: int) -> list[tuple]:
		return self.db.execute(
			"SELECT id, sender, text, received_at FROM outbox WHERE sent_at IS NULL ORDER BY stored_at LIMIT ?",
			(limit,),
		).fetchall()

	def waiting(self) -> int:
		return self.db.execute("SELECT COUNT(*) FROM outbox WHERE sent_at IS NULL").fetchone()[0]

	def last_received(self) -> str:
		return self.db.execute("SELECT MAX(received_at) FROM outbox").fetchone()[0] or ""

	def mark_sent(self, mid: str, result: str) -> None:
		self.db.execute("UPDATE outbox SET sent_at=?, result=? WHERE id=?", (_now(), result, mid))

	def mark_tried(self, ids: list[str]) -> None:
		self.db.executemany("UPDATE outbox SET attempts = attempts + 1 WHERE id=?", [(i,) for i in ids])

	def forget_old(self, days: int) -> None:
		cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat()
		self.db.execute("DELETE FROM outbox WHERE sent_at IS NOT NULL AND sent_at < ?", (cutoff,))

	def get(self, key: str, default=None):
		row = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
		if not row:
			return default
		try:
			return json.loads(row[0])
		except ValueError:
			return default

	def put(self, key: str, value) -> None:
		self.db.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (key, json.dumps(value)))

	def commit(self) -> None:
		self.db.commit()


def _now() -> str:
	return datetime.now(UTC).isoformat()


# ─── Talking to the site ─────────────────────────────────────────────────────


class SiteRefused(Exception):
	"""The site turned the bridge away (wrong key, no Modem Device role): retrying will not help yet."""


def _millis(received_at: str) -> int | None:
	"""The SMS's own time as the milliseconds modem.api.ingest takes, like the phone app sends."""
	try:
		when = datetime.fromisoformat(received_at)
	except (TypeError, ValueError):
		return None
	if when.tzinfo is None:
		when = when.replace(tzinfo=UTC)
	return int(when.timestamp() * 1000)


def send_queued(settings: Settings, queue: Queue) -> int:
	"""Post queued SMS from senders Modem listens to. Returns how many the site answered for."""
	sent = 0
	if not settings.senders:
		log.warning("No senders to forward yet: add a Modem Source, or set senders in the settings file")
		return 0
	while True:
		rows = queue.pending(settings.batch)
		skip = [r for r in rows if not settings.accepts(r[1])]
		for r in skip:
			# Not a sender Modem listens to: stays on this computer only, never sent.
			queue.mark_sent(r[0], "not sent: sender not accepted")
		batch = [r for r in rows if r not in skip]
		queue.commit()
		if not rows:
			return sent
		if not batch:
			continue
		body = {
			"device_id": settings.device_id,
			"messages": [
				{"id": r[0], "sender": r[1], "body": r[2], "timestamp": _millis(r[3]), "line": settings.line}
				for r in batch
			],
		}
		queue.mark_tried([r[0] for r in batch])
		queue.commit()
		answer = _call(settings, INGEST_METHOD, body)
		by_id = {str(x.get("id")): x for x in answer.get("results", []) if isinstance(x, dict)}
		held = 0
		for r in batch:
			result = by_id.get(r[0])
			if result is not None and result.get("status") == "needs_line":
				held += 1  # stays queued: the site can't tell which of its lines this is
			elif result is not None:
				queue.mark_sent(r[0], json.dumps(result)[:500])
				sent += 1
		queue.commit()
		log.info(
			"Sent %s SMS: %s new, %s already there",
			len(batch),
			answer.get("accepted", 0),
			answer.get("duplicates", 0),
		)
		if held:
			log.warning(
				"%s SMS wait here: set line = <this SIM's phone number> in the settings file and restart",
				held,
			)
		if held or len(rows) < settings.batch:
			return sent


def report_status(settings: Settings, queue: Queue, status: dict) -> dict:
	"""Ask the site which senders to forward (modem.api.get_config) and keep the answer."""
	config = _call(settings, CONFIG_METHOD, None)
	if isinstance(config, dict):
		queue.put("site_config", config)
		queue.commit()
		if not config.get("enabled"):
			log.warning("Modem is switched off in Modem Settings; SMS are queued and sent once it is on")
		return config
	return {}


def _call(settings: Settings, method: str, body: dict | None) -> dict:
	url = settings.url.rstrip("/")
	if "/api/method/" in url:
		url = url.split("/api/method/")[0]
	url += f"/api/method/{method}"
	headers = {
		"Accept": "application/json",
		"Authorization": f"token {settings.token}",
		"User-Agent": f"modem-bridge/{VERSION} ({platform.system()})",
	}
	data = None
	if body is not None:
		data = json.dumps(body).encode()
		headers["Content-Type"] = "application/json"
	req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
	try:
		with urllib.request.urlopen(req, timeout=60) as resp:
			answer = json.loads(resp.read().decode() or "{}")
	except urllib.error.HTTPError as e:
		detail = e.read().decode(errors="replace")[:300]
		if e.code in (401, 403):
			raise SiteRefused(
				f"The site refused the bridge ({e.code}): check url and token, and that the user has the Modem Device role. {detail}"
			)
		raise ConnectionError(f"The site answered {e.code}: {detail}")
	message = answer.get("message")
	if not isinstance(message, dict):
		raise ConnectionError(f"Unexpected answer from the site: {str(answer)[:300]}")
	return message


# ─── Reading SMS PDUs (GSM 03.40) ────────────────────────────────────────────

GSM7 = (
	"@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
	"¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
GSM7_EXT = {
	0x0A: "\f",
	0x14: "^",
	0x28: "{",
	0x29: "}",
	0x2F: "\\",
	0x3C: "[",
	0x3D: "~",
	0x3E: "]",
	0x40: "|",
	0x65: "€",
}
assert len(GSM7) == 128


def _unpack7(data: bytes, count: int) -> list[int]:
	value = int.from_bytes(data, "little")
	return [(value >> (7 * i)) & 0x7F for i in range(count)]


def _gsm7_text(septets: list[int]) -> str:
	out, escape = [], False
	for s in septets:
		if escape:
			out.append(GSM7_EXT.get(s, " "))
			escape = False
		elif s == 0x1B:
			escape = True
		else:
			out.append(GSM7[s])
	return "".join(out)


def _semi_octets(data: bytes) -> str:
	return "".join(f"{b & 0x0F:x}{b >> 4:x}" for b in data).rstrip("f")


def _timestamp(scts: bytes) -> str:
	def bcd(b):
		return (b & 0x0F) * 10 + (b >> 4)

	year, month, day, hour, minute, second = (bcd(b) for b in scts[:6])
	tz = scts[6]
	quarters = (tz & 0x07) * 10 + (tz >> 4)
	offset = timedelta(minutes=15 * quarters) * (-1 if tz & 0x08 else 1)
	try:
		when = datetime(2000 + year, month, day, hour, minute, second, tzinfo=timezone(offset))
	except ValueError:
		return _now()
	return when.isoformat()


def decode_pdu(pdu_hex: str) -> dict | None:
	"""An incoming SMS (SMS-DELIVER) as {sender, text, received_at, concat}; None for anything else."""
	b = bytes.fromhex(pdu_hex.strip())
	i = 1 + b[0]  # skip the SMS centre's address
	first = b[i]
	i += 1
	if first & 0x03 != 0:
		return None
	has_header = bool(first & 0x40)
	digits, kind = b[i], b[i + 1]
	i += 2
	raw = b[i : i + (digits + 1) // 2]
	i += (digits + 1) // 2
	if kind & 0x70 == 0x50:  # alphanumeric sender, e.g. MPESA
		sender = _gsm7_text(_unpack7(raw, digits * 4 // 7)).strip()
	else:
		sender = ("+" if kind & 0x70 == 0x10 else "") + _semi_octets(raw)
	dcs = b[i + 1]
	i += 2
	received_at = _timestamp(b[i : i + 7])
	i += 7
	length = b[i]
	ud = b[i + 1 :]

	if dcs & 0xC0 == 0x00:
		alphabet = (dcs >> 2) & 0x03
	elif dcs & 0xF0 == 0xF0:
		alphabet = 1 if dcs & 0x04 else 0
	elif dcs & 0xF0 == 0xE0:
		alphabet = 2
	else:
		alphabet = 0

	concat, header_len = None, 0
	if has_header and ud:
		header_len = ud[0] + 1
		header, j = ud[1:header_len], 0
		while j + 1 < len(header):
			iei, ln = header[j], header[j + 1]
			value = header[j + 2 : j + 2 + ln]
			if iei == 0x00 and ln == 3:
				concat = (value[0], value[1], value[2])
			elif iei == 0x08 and ln == 4:
				concat = ((value[0] << 8) | value[1], value[2], value[3])
			j += 2 + ln

	if alphabet == 0:
		skip = (header_len * 8 + 6) // 7 if header_len else 0
		text = _gsm7_text(_unpack7(ud, length)[skip:])
	elif alphabet == 2:
		text = ud[header_len:length].decode("utf-16-be", errors="replace")
	else:
		text = ud[header_len:length].decode("latin-1")
	return {"sender": sender, "text": text, "received_at": received_at, "concat": concat}


def store_sms(queue: Queue, sms: dict) -> None:
	if sms["concat"] and sms["concat"][1] > 1:
		ref, total, seq = sms["concat"]
		queue.add_part(sms["sender"], ref, total, seq, sms["text"], sms["received_at"])
	else:
		queue.add(sms["sender"], sms["text"], sms["received_at"])


# ─── The modem (AT commands over a serial port) ──────────────────────────────


class ModemError(Exception):
	pass


class PortBusy(ModemError):
	"""Another program has the modem's port. The bridge waits rather than take it."""


def _alive(pid: int) -> bool:
	try:
		os.kill(pid, 0)
	except ProcessLookupError:
		return False
	except PermissionError:
		return True  # someone else's process, but alive
	except OSError:
		return False
	return True


def _lock_pid(path: Path) -> int | None:
	"""The process id in a UUCP-style lock file (/var/lock/LCK..ttyUSB0): text, or 4 binary bytes."""
	try:
		raw = path.read_bytes()[:64]
	except OSError:
		return None
	text = raw.decode("ascii", "replace").strip()
	if text.split() and text.split()[0].isdigit():
		return int(text.split()[0])
	if len(raw) == 4:
		return int.from_bytes(raw, sys.byteorder)
	return None


def port_in_use(port: str, lock_dirs=("/var/lock", "/run/lock", "/var/spool/locks"), proc="/proc") -> str:
	"""Who else has the modem's port, as far as this computer lets the bridge see; "" if no one.

	Linux only: a lock file naming a live process, or a process with the port open. On a
	hardened server the bridge may only see its own processes; opening the port exclusively
	then still stops it taking a port another program holds. Windows refuses a second
	program a COM port by itself.
	"""
	if os.name != "posix" or not port:
		return ""
	real = os.path.realpath(port)
	me = os.getpid()
	for folder in lock_dirs:
		lock = Path(folder) / f"LCK..{os.path.basename(real)}"
		pid = _lock_pid(lock)
		if pid and pid != me and _alive(pid):
			return f"process {pid} (lock file {lock})"
	try:
		pids = [p for p in os.listdir(proc) if p.isdigit() and int(p) != me]
	except OSError:
		return ""
	for pid in pids:
		fd_dir = os.path.join(proc, pid, "fd")
		try:
			fds = os.listdir(fd_dir)
		except OSError:
			continue  # gone, or not ours to look at
		for fd in fds:
			try:
				target = os.readlink(os.path.join(fd_dir, fd))
			except OSError:
				continue
			if target == real:
				try:
					name = Path(proc, pid, "comm").read_text().strip()
				except OSError:
					name = "?"
				return f"process {pid} ({name})"
	return ""


def _busy_error(e: Exception) -> bool:
	"""Whether opening the port failed because another program has it (not a setup problem)."""
	text = str(e).lower()
	if os.name == "posix":
		# Permission denied here means the user is not in the dialout group: a setup problem.
		return getattr(e, "errno", None) == errno.EBUSY or "busy" in text or "exclusively lock" in text
	return getattr(e, "errno", None) == errno.EACCES or "access is denied" in text or "in use" in text


def candidate_ports() -> list[str]:
	"""Serial ports a USB GSM modem could be on, stable names first. Never the built-in ttyS ports."""
	if os.name != "posix":
		try:
			from serial.tools import list_ports
		except ImportError:
			return []
		return sorted(p.device for p in list_ports.comports())
	seen, out = set(), []
	paths = (
		sorted(glob.glob("/dev/serial/by-id/*"))
		+ sorted(glob.glob("/dev/ttyUSB*"))
		+ sorted(glob.glob("/dev/ttyACM*"))
	)
	for path in paths:
		real = os.path.realpath(path)
		if real in seen or not os.path.basename(real).startswith(("ttyUSB", "ttyACM")):
			continue
		seen.add(real)
		out.append(path)
	return out


def signal_text(csq: str) -> str:
	"""+CSQ: 18,99 as "18 of 31 (-77 dBm)"."""
	m = re.search(r"(\d+)\s*,", csq or "")
	if not m:
		return csq or ""
	rssi = int(m.group(1))
	if rssi == 99:
		return "no signal reading"
	quality = "poor" if rssi < 10 else "fair" if rssi < 15 else "good" if rssi < 20 else "very good"
	return f"{rssi} of 31, {quality} ({-113 + 2 * rssi} dBm)"


class Modem:
	def __init__(self, settings: Settings, port: str):
		self.settings = settings
		self.port = port
		who = port_in_use(port)
		if who:
			raise PortBusy(f"{port} is in use by {who}")
		import serial  # pyserial

		extra = {"exclusive": True} if os.name == "posix" else {}
		try:
			self.ser = serial.Serial(port, settings.baud, timeout=1, write_timeout=10, **extra)
		except (serial.SerialException, OSError) as e:
			if _busy_error(e):
				raise PortBusy(f"{port} is in use by another program ({e})") from e
			raise
		if os.name == "posix":
			# While the bridge has the port, no other program (except root) can open it.
			try:
				import fcntl
				import termios

				fcntl.ioctl(self.ser.fileno(), termios.TIOCEXCL)
			except (ImportError, OSError, AttributeError):
				pass
		time.sleep(0.5)

	def close(self) -> None:
		try:
			self.ser.close()
		except Exception:
			pass

	def at(self, command: str, timeout: float = 10) -> list[str]:
		"""Send one AT command; the reply lines before OK. Raises ModemError on ERROR."""
		self.ser.reset_input_buffer()
		self.ser.write((command + "\r").encode())
		buf = b""
		deadline = time.monotonic() + timeout
		while time.monotonic() < deadline:
			buf += self.ser.read(self.ser.in_waiting or 1)
			lines = [ln.strip() for ln in buf.decode("latin-1").splitlines() if ln.strip()]
			if lines and lines[-1] == "OK":
				return [ln for ln in lines[:-1] if ln != command]
			if lines and (lines[-1] == "ERROR" or "CME ERROR" in lines[-1] or "CMS ERROR" in lines[-1]):
				raise ModemError(f"{command}: {lines[-1]}")
		raise ModemError(f"{command}: no answer from the modem")

	def start(self) -> None:
		for _ in range(3):
			try:
				self.at("AT", 3)
				break
			except ModemError:
				time.sleep(1)
		self.at("ATE0")
		try:
			self.at("AT+CMEE=1")
		except ModemError:
			pass
		pin = " ".join(self.at("AT+CPIN?"))
		if "SIM PIN" in pin:
			if not self.settings.pin:
				raise ModemError("The SIM asks for a PIN; set pin in the settings file.")
			self.at(f'AT+CPIN="{self.settings.pin}"', 20)
			time.sleep(5)
		elif "READY" not in pin:
			raise ModemError(f"SIM not ready: {pin}")
		self.at("AT+CMGF=0")
		store = self.settings.storage
		try:
			self.at(f'AT+CPMS="{store}","{store}","{store}"')
		except ModemError as e:
			log.warning("Could not choose SMS storage %s (%s); using the modem's default", store, e)

	def signal(self) -> str:
		try:
			return signal_text(" ".join(self.at("AT+CSQ")))
		except ModemError as e:
			return str(e)

	def info(self) -> dict:
		out = {"port": self.port}
		for key, cmd in (("maker", "AT+CGMI"), ("model", "AT+CGMM"), ("network", "AT+COPS?")):
			try:
				out[key] = " ".join(self.at(cmd)).replace("+CGMI:", "").replace("+CGMM:", "").strip()
			except ModemError as e:
				out[key] = str(e)
		out["signal"] = self.signal()
		return out

	def count(self) -> str:
		"""How many SMS the storage holds, without reading (and so marking) any."""
		try:
			m = re.search(r"\+CPMS:\s*\"?\w*\"?,?\s*(\d+)\s*,\s*(\d+)", " ".join(self.at("AT+CPMS?")))
		except ModemError as e:
			return str(e)
		return f"{m.group(1)} of {m.group(2)}" if m else "unknown"

	def list_all(self) -> list[tuple[int, str]]:
		"""Every SMS on the storage, read or not: (index, pdu)."""
		lines = self.at("AT+CMGL=4", 30)
		out = []
		for n, line in enumerate(lines):
			m = re.match(r"\+CMGL:\s*(\d+),", line)
			if m and n + 1 < len(lines):
				out.append((int(m.group(1)), lines[n + 1]))
		return out

	def delete(self, index: int) -> None:
		self.at(f"AT+CMGD={index}")


def find_modem(settings: Settings, ports: list[str] | None = None) -> Modem:
	"""Open the first serial port that answers like an SMS modem.

	If any candidate port is in use by another program, nothing is opened: a USB modem has
	several ports, and talking to one of them while another program uses its sibling would
	mean two programs reading the same SIM. Set port in the settings file to choose one by hand.
	"""
	ports = candidate_ports() if ports is None else ports
	busy = [f"{p} is in use by {who}" for p in ports for who in [port_in_use(p)] if who]
	if busy:
		raise PortBusy("; ".join(busy))
	tried = []
	for port in ports:
		try:
			modem = Modem(settings, port)
		except PortBusy:
			raise
		except Exception as e:
			tried.append(f"{port}: {e}")
			continue
		try:
			modem.at("AT", 2)
			modem.at("AT+CMGF=0", 3)  # takes SMS commands, so not a data-only or diagnostic port
			return modem
		except ModemError as e:
			tried.append(f"{port}: {e}")
			modem.close()
	if not ports:
		raise ModemError("No modem found: no USB serial ports on this computer")
	raise ModemError("No modem found among " + "; ".join(tried))


def open_modem(settings: Settings) -> Modem:
	return Modem(settings, settings.port) if settings.port else find_modem(settings)


def read_modem_once(modem: Modem, queue: Queue, delete: bool) -> int:
	"""Copy every SMS on the SIM into the queue, then (once saved) delete it from the SIM."""
	found = modem.list_all()
	saved = []
	for index, pdu in found:
		try:
			sms = decode_pdu(pdu)
		except Exception as e:  # one unreadable SMS must not stop the rest
			log.warning("SMS %s could not be read (%s); kept on the SIM", index, e)
			continue
		if sms is None:
			saved.append(index)  # a delivery report or similar: nothing to forward
			continue
		store_sms(queue, sms)
		saved.append(index)
	queue.assemble()
	queue.commit()
	if delete:
		for index in saved:
			try:
				modem.delete(index)
			except ModemError as e:
				log.warning("Could not delete SMS %s from the SIM: %s", index, e)
	return len(saved)


# ─── Commands ────────────────────────────────────────────────────────────────


def _load_site_settings(settings: Settings, queue: Queue | None) -> None:
	"""The site's settings for this modem: fresh if the site answers, else the last ones kept."""
	if queue and settings.url and settings.token:
		try:
			settings.apply_site(report_status(settings, queue, {"state": "Checking"}))
			return
		except Exception as e:
			print(f"Could not ask the site for its settings ({e})", file=sys.stderr)
	if queue:
		settings.apply_site(queue.get("site_config", {}))


def cmd_check(settings: Settings, show: bool = False) -> None:
	try:
		queue = Queue(settings.database)
	except (OSError, sqlite3.Error):
		queue = None  # another user's queue (the service's): check without it
	_load_site_settings(settings, queue)
	if not settings.read_modem:
		print("Note: read_modem is no in the settings file, so the service leaves the modem alone.")
	if not settings.port:
		print(f"Looking for the modem on: {', '.join(candidate_ports()) or 'no USB serial ports'}")
	try:
		modem = open_modem(settings)
	except PortBusy as e:
		sys.exit(f"Not opened: {e}. Stop that program first (see README: switching over).")
	except Exception as e:
		sys.exit(f"Could not open the modem: {e}")
	try:
		modem.start()
		for key, value in modem.info().items():
			print(f"{key:8}: {value}")
		print(f"SMS     : {modem.count()}")
		if show:
			found = modem.list_all()
			for index, pdu in found[-5:]:
				sms = decode_pdu(pdu)
				if sms:
					print(f"  #{index} from {sms['sender']} at {sms['received_at']}: {sms['text'][:80]}")
	finally:
		modem.close()


def cmd_send(settings: Settings) -> None:
	settings.require("url", "token")
	queue = Queue(settings.database)
	settings.apply_site(queue.get("site_config", {}))
	queue.assemble()
	queue.commit()
	print(f"Sent {send_queued(settings, queue)} SMS")


def cmd_run(settings: Settings) -> None:
	settings.require("url", "token")
	queue = Queue(settings.database)
	settings.apply_site(queue.get("site_config", {}))
	modem, modem_info, backoff = None, {}, 5
	refused_until, last_tidy, busy_until, busy_said, next_status = 0.0, 0.0, 0.0, "", 0.0
	state = "Starting"
	log.info("Modem bridge %s as %s, site %s", VERSION, settings.device_id, settings.url)

	def drop_modem():
		nonlocal modem, modem_info
		if modem:
			modem.close()
		modem, modem_info = None, {}

	while True:
		now = time.monotonic()
		if now >= next_status and now >= refused_until:
			next_status = now + settings.status_every
			try:
				settings.apply_site(report_status(settings, queue, {"state": state, **modem_info}))
			except SiteRefused as e:
				log.error("%s Waiting 10 minutes.", e)
				refused_until = now + 600
			except Exception as e:
				log.warning("Could not reach the site (%s); using the last settings it sent", e)

		if not settings.read_modem:
			if modem:
				drop_modem()
			if not state.startswith("Not reading"):
				log.warning("read_modem is no in the settings file; leaving the modem alone")
			state = "Not reading the modem: read_modem is no"
		elif time.monotonic() >= busy_until:
			try:
				if modem is None:
					modem = open_modem(settings)
					modem.start()
					modem_info = modem.info()
					log.info("Modem ready: %s", modem_info)
					backoff, busy_said, next_status = 5, "", 0.0  # tell the site at once
				read_modem_once(modem, queue, settings.delete_after_read)
				state = "Reading the modem"
				if time.monotonic() + settings.poll_seconds >= next_status:
					modem_info["signal"] = modem.signal()
			except PortBusy as e:
				state = f"Waiting for the modem: {e}"
				if str(e) != busy_said:  # say it once, not every minute
					log.warning("%s; leaving it alone and looking again every %ss", e, settings.busy_wait)
					busy_said = str(e)
				busy_until = time.monotonic() + settings.busy_wait
			except Exception as e:
				state = f"Modem problem: {e}"
				log.error("Modem: %s; trying again in %ss", e, backoff)
				drop_modem()
				time.sleep(backoff)
				backoff = min(backoff * 2, 300)
				continue

		if time.monotonic() >= refused_until:
			try:
				send_queued(settings, queue)
			except SiteRefused as e:
				log.error("%s Waiting 10 minutes.", e)
				refused_until = time.monotonic() + 600
			except Exception as e:
				log.warning("Could not reach the site (%s); the SMS stay queued", e)

		if time.monotonic() - last_tidy > 86400:
			queue.forget_old(settings.keep_days)
			queue.commit()
			last_tidy = time.monotonic()
		time.sleep(settings.poll_seconds)


def cmd_gammu(settings: Settings) -> None:
	"""gammu-smsd RunOnReceive: the SMS come in environment variables; queue them, then send."""
	settings.require("url", "token")
	queue = Queue(settings.database)
	settings.apply_site(queue.get("site_config", {}))
	env = os.environ
	when = _now()
	if int(env.get("DECODED_PARTS", "0") or 0) > 0 and env.get("DECODED_1_TEXT"):
		queue.add(env.get("SMS_1_NUMBER", ""), env["DECODED_1_TEXT"], when)
	else:
		for n in range(1, int(env.get("SMS_MESSAGES", "0") or 0) + 1):
			text = env.get(f"SMS_{n}_TEXT")
			if text:
				queue.add(env.get(f"SMS_{n}_NUMBER", ""), text, when)
	queue.commit()
	try:
		send_queued(settings, queue)
	except Exception as e:
		log.warning("Not sent yet (%s); it goes with the next SMS or `send`", e)


def main(argv=None) -> None:
	parser = argparse.ArgumentParser(
		description="Forward bank and M-PESA SMS from a GSM modem to Modem in ERPNext."
	)
	parser.add_argument("command", choices=("check", "run", "send", "gammu", "version"))
	parser.add_argument("--config", default=str(HERE / "modem_bridge.ini"))
	parser.add_argument("--list", action="store_true", help="check: also show the last few SMS")
	args = parser.parse_args(argv)
	if args.command == "version":
		print(VERSION)
		return
	settings = Settings(Path(args.config))
	handlers = [logging.StreamHandler()]
	if settings.log_file:
		from logging.handlers import RotatingFileHandler

		try:
			handlers.append(
				RotatingFileHandler(settings.log_file, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
			)
		except OSError as e:
			print(f"Logging to the screen only: cannot write {settings.log_file} ({e})", file=sys.stderr)
	logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)
	if args.command == "check":
		cmd_check(settings, args.list)
	else:
		{"run": cmd_run, "send": cmd_send, "gammu": cmd_gammu}[args.command](settings)


if __name__ == "__main__":
	main()
