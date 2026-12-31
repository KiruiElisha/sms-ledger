"""Checks for the modem bridge that need no modem and no site: python -m unittest bridge/test_modem_bridge.py"""

import errno
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import modem_bridge as b


def _pack7(septets, fill_bits=0):
	value = 0
	for n, s in enumerate(septets):
		value |= s << (fill_bits + 7 * n)
	length = (fill_bits + 7 * len(septets) + 7) // 8
	return value.to_bytes(length, "little")


def _septets(text):
	out = []
	for ch in text:
		if ch in b.GSM7:
			out.append(b.GSM7.index(ch))
		else:
			ext = {v: k for k, v in b.GSM7_EXT.items()}[ch]
			out += [0x1B, ext]
	return out


def _alnum_address(name):
	sep = _septets(name)
	raw = _pack7(sep)
	digits = (len(sep) * 7 + 3) // 4
	return bytes([digits, 0xD0]) + raw


def _deliver(text, sender="MPESA", concat=None, ucs2=False):
	"""An SMS-DELIVER PDU the way a modem lists it."""
	smsc = bytes([0x07, 0x91, 0x52, 0x07, 0x00, 0x00, 0x00, 0xF1])
	first = 0x04 | (0x40 if concat else 0)
	scts = bytes([0x62, 0x21, 0x61, 0x90, 0x03, 0x54, 0x21])  # 26-12-16 09:30:45 +03:00
	header = b""
	if concat:
		ref, total, seq = concat
		header = bytes([0x05, 0x00, 0x03, ref, total, seq])
	if ucs2:
		body = header + text.encode("utf-16-be")
		ud = bytes([len(body)]) + body
		dcs = 0x08
	else:
		sep = _septets(text)
		if header:
			fill = (7 - (len(header) * 8) % 7) % 7
			skip = (len(header) * 8 + fill) // 7
			packed = header + _pack7(sep, fill)
			ud = bytes([skip + len(sep)]) + packed
		else:
			ud = bytes([len(sep)]) + _pack7(sep)
		dcs = 0x00
	pdu = smsc + bytes([first]) + _alnum_address(sender) + bytes([0x00, dcs]) + scts + ud
	return pdu.hex().upper()


SMS = (
	"RKL51ZDR4F Confirmed. on 16/12/26 at 9:30 AM Ksh1,500.00 received from 254712345678 "
	"JANE DOE. Account Number A/001 New Utility balance is Ksh152,345.00"
)


class TestDecode(unittest.TestCase):
	def test_classic_example(self):
		sms = b.decode_pdu("07917283010010F5040BC87238880900F10000993092516195800AE8329BFD4697D9EC37")
		self.assertEqual((sms["sender"], sms["text"]), ("27838890001", "hellohello"))

	def test_mpesa_sender_and_time(self):
		sms = b.decode_pdu(_deliver("Hi [there] €5"))
		self.assertEqual(sms["sender"], "MPESA")
		self.assertEqual(sms["text"], "Hi [there] €5")
		self.assertEqual(sms["received_at"], "2026-12-16T09:30:45+03:00")
		self.assertIsNone(sms["concat"])

	def test_long_sms_in_two_parts(self):
		first, second = SMS[:120], SMS[120:]
		one = b.decode_pdu(_deliver(first, concat=(7, 2, 1)))
		two = b.decode_pdu(_deliver(second, concat=(7, 2, 2)))
		self.assertEqual((one["text"], one["concat"]), (first, (7, 2, 1)))
		self.assertEqual((two["text"], two["concat"]), (second, (7, 2, 2)))

	def test_unicode_sms(self):
		sms = b.decode_pdu(_deliver("Malipo ✓ yamepokelewa", ucs2=True))
		self.assertEqual(sms["text"], "Malipo ✓ yamepokelewa")


class TestQueue(unittest.TestCase):
	def setUp(self):
		self.dir = tempfile.TemporaryDirectory()
		self.addCleanup(self.dir.cleanup)
		self.queue = b.Queue(Path(self.dir.name) / "q.sqlite3")

	def test_same_sms_queued_once(self):
		self.assertTrue(self.queue.add("MPESA", SMS, "2026-12-16T09:30:45+03:00"))
		self.assertFalse(self.queue.add("MPESA", SMS, "2026-12-16T09:30:45+03:00"))
		self.assertEqual(len(self.queue.pending(10)), 1)

	def test_parts_join_in_order(self):
		for seq, text in ((2, SMS[120:]), (1, SMS[:120])):
			b.store_sms(
				self.queue,
				{"sender": "MPESA", "text": text, "received_at": "t", "concat": (9, 2, seq)},
			)
		self.assertEqual(self.queue.assemble(), 1)
		self.assertEqual(self.queue.pending(10)[0][2], SMS)

	def test_lost_part_is_sent_after_waiting(self):
		b.store_sms(
			self.queue, {"sender": "MPESA", "text": SMS[:120], "received_at": "t", "concat": (3, 2, 1)}
		)
		self.assertEqual(self.queue.assemble(), 0)
		self.assertEqual(self.queue.assemble(max_wait=timedelta(seconds=-1)), 1)


class TestSettings(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.dir = Path(tmp.name)
		self.ini = self.dir / "modem_bridge.ini"
		self.ini.write_text("[bridge]\nurl = https://example.com\ntoken = key:secret\n")

	def settings(self, **env):
		clean = {k: v for k, v in os.environ.items() if not k.startswith("MODEM_BRIDGE_")}
		clean.pop("CREDENTIALS_DIRECTORY", None)
		clean.pop("STATE_DIRECTORY", None)
		clean.pop("INVOCATION_ID", None)
		with mock.patch.dict(os.environ, {**clean, **env}, clear=True):
			return b.Settings(self.ini)

	def test_the_modem_is_read_unless_the_settings_file_says_no(self):
		self.assertTrue(self.settings().read_modem)
		self.assertFalse(self.settings(MODEM_BRIDGE_READ_MODEM="no").read_modem)

	def test_senders_come_from_the_sources_modem_listens_to(self):
		settings = self.settings()
		self.assertFalse(settings.accepts("MPESA"))  # nothing from the site yet: nothing goes
		settings.apply_site(
			{
				"sources": [
					{"source": "M-Pesa", "senders": [{"sender_id": "MPESA", "match_type": "Exact"}]},
					{"source": "KCB", "senders": [{"sender_id": "KCB", "match_type": "Starts With"}]},
				]
			}
		)
		self.assertTrue(settings.accepts("MPESA"))
		self.assertTrue(settings.accepts("M-PESA"))
		self.assertTrue(settings.accepts("KCB_BANK"))
		self.assertFalse(settings.accepts("+254712345678"))
		self.assertFalse(settings.accepts("SAFARICOM"))

	def test_senders_in_the_settings_file_win(self):
		settings = self.settings(MODEM_BRIDGE_SENDERS="EQUITY")
		settings.apply_site({"sources": [{"senders": [{"sender_id": "MPESA", "match_type": "Exact"}]}]})
		self.assertEqual((settings.accepts("EQUITY"), settings.accepts("MPESA")), (True, False))

	def test_token_from_systemd_credential(self):
		self.ini.write_text("[bridge]\nurl = https://example.com\n")
		(self.dir / "token").write_text("key:s3cret\n")
		settings = self.settings(CREDENTIALS_DIRECTORY=str(self.dir))
		self.assertEqual(settings.token, "key:s3cret")

	def test_state_folder_and_journal_under_systemd(self):
		settings = self.settings(STATE_DIRECTORY="/var/lib/modem-bridge", INVOCATION_ID="x")
		self.assertEqual(settings.database, Path("/var/lib/modem-bridge/modem_bridge.sqlite3"))
		self.assertEqual(settings.log_file, "")


@unittest.skipUnless(os.name == "posix", "lock files and /proc are Linux")
class TestPortInUse(unittest.TestCase):
	def setUp(self):
		self.dir = tempfile.TemporaryDirectory()
		self.addCleanup(self.dir.cleanup)
		self.root = Path(self.dir.name)
		(self.root / "lock").mkdir()
		(self.root / "proc").mkdir()
		self.port = str(self.root / "ttyUSB7")
		Path(self.port).write_text("")

	def busy(self):
		return b.port_in_use(self.port, lock_dirs=(str(self.root / "lock"),), proc=str(self.root / "proc"))

	def test_free_port(self):
		self.assertEqual(self.busy(), "")

	def test_lock_file_of_a_live_process(self):
		(self.root / "lock" / "LCK..ttyUSB7").write_text(f"{os.getppid():>10}\n")
		self.assertIn(str(os.getppid()), self.busy())

	def test_stale_lock_file_is_ignored(self):
		(self.root / "lock" / "LCK..ttyUSB7").write_text("999999999\n")
		self.assertEqual(self.busy(), "")

	def test_process_holding_the_port(self):
		fd = self.root / "proc" / "4242" / "fd"
		fd.mkdir(parents=True)
		os.symlink(os.path.realpath(self.port), fd / "5")
		(self.root / "proc" / "4242" / "comm").write_text("asprime\n")
		self.assertEqual(self.busy(), "process 4242 (asprime)")

	def test_modem_does_not_open_a_busy_port(self):
		settings = mock.Mock(baud=115200)
		serial = mock.Mock()
		with mock.patch.object(b, "port_in_use", return_value="process 4242 (asprime)"):
			with mock.patch.dict("sys.modules", {"serial": serial}):
				with self.assertRaises(b.PortBusy):
					b.Modem(settings, self.port)
		serial.Serial.assert_not_called()

	def test_busy_or_setup_problem(self):
		self.assertTrue(b._busy_error(OSError(errno.EBUSY, "Device or resource busy")))
		self.assertTrue(b._busy_error(Exception("Could not exclusively lock port /dev/ttyUSB0")))
		self.assertFalse(b._busy_error(OSError(errno.EACCES, "Permission denied")))


class _FakeSerial:
	"""A serial port that answers OK to every command when it is a modem's, and ERROR otherwise."""

	SerialException = OSError

	def __init__(self, modems):
		self.modems = modems
		self.opened = []

	def Serial(self, port, *args, **kwargs):
		self.opened.append(port)
		port_obj = mock.Mock()
		port_obj.in_waiting = 0
		port_obj.fileno.side_effect = OSError("not a real port")
		port_obj.read.side_effect = lambda n: b"\r\nOK\r\n" if port in self.modems else b"\r\nERROR\r\n"
		return port_obj


class TestFindModem(unittest.TestCase):
	def setUp(self):
		patcher = mock.patch.object(b.time, "sleep")
		patcher.start()
		self.addCleanup(patcher.stop)
		self.settings = mock.Mock(baud=115200)

	def find(self, ports, modems, busy=()):
		serial = _FakeSerial(modems)
		in_use = lambda port: "process 4242 (asprime)" if port in busy else ""
		with mock.patch.object(b, "port_in_use", side_effect=in_use):
			with mock.patch.dict("sys.modules", {"serial": serial}):
				return b.find_modem(self.settings, ports), serial

	def test_finds_the_port_that_answers_like_a_modem(self):
		modem, serial = self.find(["/dev/ttyUSB0", "/dev/ttyUSB2"], modems={"/dev/ttyUSB2"})
		self.assertEqual(modem.port, "/dev/ttyUSB2")
		self.assertEqual(serial.opened, ["/dev/ttyUSB0", "/dev/ttyUSB2"])

	def test_opens_nothing_while_another_program_has_a_port(self):
		serial = _FakeSerial({"/dev/ttyUSB1"})
		with mock.patch.object(
			b, "port_in_use", side_effect=lambda p: "asprime" if p == "/dev/ttyUSB2" else ""
		):
			with mock.patch.dict("sys.modules", {"serial": serial}):
				with self.assertRaises(b.PortBusy):
					b.find_modem(self.settings, ["/dev/ttyUSB1", "/dev/ttyUSB2"])
		self.assertEqual(serial.opened, [])

	def test_no_modem(self):
		with self.assertRaises(b.ModemError):
			self.find(["/dev/ttyACM0"], modems=set())
		with self.assertRaises(b.ModemError):
			self.find([], modems=set())

	def test_signal_text(self):
		self.assertEqual(b.signal_text("+CSQ: 18,99"), "18 of 31, good (-77 dBm)")
		self.assertEqual(b.signal_text("+CSQ: 99,99"), "no signal reading")


class TestSite(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.queue = b.Queue(Path(tmp.name) / "q.sqlite3")
		self.settings = mock.Mock(
			url="https://site.example/",
			token="key:secret",
			device_id="modem:shop",
			batch=50,
			line="0700000001",
		)
		self.settings.accepts = lambda sender: sender == "MPESA"
		self.settings.senders = [{"sender_id": "MPESA", "match_type": "Exact"}]

	def answer(self, payload):
		resp = mock.MagicMock()
		resp.__enter__.return_value.read.return_value = json.dumps({"message": payload}).encode()
		return resp

	def test_asking_the_site_keeps_its_answer(self):
		config = {"enabled": 1, "sources": [{"source": "M-Pesa", "senders": [{"sender_id": "MPESA"}]}]}
		with mock.patch.object(b.urllib.request, "urlopen", return_value=self.answer(config)) as op:
			self.assertEqual(b.report_status(self.settings, self.queue, {}), config)
		req = op.call_args[0][0]
		self.assertEqual(req.full_url, "https://site.example/api/method/modem.api.get_config")
		self.assertEqual(req.get_header("Authorization"), "token key:secret")
		self.assertEqual(self.queue.get("site_config"), config)

	def test_queued_sms_go_to_ingest_like_the_phone_apps(self):
		self.queue.add("MPESA", "TJK1 Confirmed. Ksh100.00 received", "2026-12-21T09:30:00+03:00")
		self.queue.add("+254700000000", "Personal message", "2026-12-21T09:31:00+03:00")
		self.queue.commit()
		mpesa_id = self.queue.pending(10)[0][0]
		answer = {"accepted": 1, "duplicates": 0, "results": [{"id": mpesa_id, "status": "accepted"}]}
		with mock.patch.object(b.urllib.request, "urlopen", return_value=self.answer(answer)) as op:
			self.assertEqual(b.send_queued(self.settings, self.queue), 1)
		req = op.call_args[0][0]
		self.assertEqual(req.full_url, "https://site.example/api/method/modem.api.ingest")
		body = json.loads(req.data)
		self.assertEqual(body["device_id"], "modem:shop")
		self.assertEqual([m["sender"] for m in body["messages"]], ["MPESA"])  # the personal SMS stays here
		self.assertEqual(body["messages"][0]["timestamp"], 1797834600000)
		self.assertEqual(body["messages"][0]["line"], "0700000001")
		self.assertEqual(self.queue.waiting(), 0)

	def test_an_sms_whose_line_the_site_needs_stays_queued(self):
		self.queue.add("MPESA", "TJK1 Confirmed. Ksh100.00 received", "2026-12-21T09:30:00+03:00")
		self.queue.commit()
		answer = {"needs_line": 1, "results": [{"id": self.queue.pending(10)[0][0], "status": "needs_line"}]}
		with mock.patch.object(b.urllib.request, "urlopen", return_value=self.answer(answer)):
			self.assertEqual(b.send_queued(self.settings, self.queue), 0)
		self.assertEqual(self.queue.waiting(), 1)

	def test_refused(self):
		err = b.urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(b"no"))
		with mock.patch.object(b.urllib.request, "urlopen", side_effect=err):
			with self.assertRaises(b.SiteRefused):
				b.report_status(self.settings, self.queue, {})


if __name__ == "__main__":
	unittest.main()
