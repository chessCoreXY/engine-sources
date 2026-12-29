# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests der Erlaubnisliste: ohne erlaubtes Gerät kein adb-Aufruf; BOM, UTF-16, auffällige Zeilen

import codecs
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from common.devices import check_device, inspect_allowlist, known_entries, line_problem, parse_allowlist
from common.errors import EsError
from tests.helpers import SandboxCase, run_cli

CRLF_LINE = "emulator-5556\r\n"


class DeviceCheck(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.list = Path(self._tmp.name) / "allowed_devices"
        self.list.write_text("emulator-5556\n", encoding="utf-8")

    def code(self, device, allowlist=None):
        with self.assertRaises(EsError) as caught:
            check_device(device, self.list if allowlist is None else allowlist)
        return caught.exception.code, caught.exception.rc

    def test_device_missing_or_empty(self):
        self.assertEqual(self.code(None), ("args.device_required", 2))
        self.assertEqual(self.code(""), ("args.device_required", 2))
        self.assertEqual(self.code("   "), ("args.device_required", 2))

    def test_android_serial_is_ignored(self):
        with mock.patch.dict(os.environ, {"ANDROID_SERIAL": "emulator-5556"}):
            self.assertEqual(self.code(None), ("args.device_required", 2))

    def test_allowlist_missing(self):
        self.assertEqual(self.code("emulator-5556", Path(self._tmp.name) / "fehlt"), ("adb.allowlist_missing", 3))

    def test_not_allowed(self):
        for device in ("emulator-5554", "R58N12ABCDE", "emulator-55", "emulator-55560", "EMULATOR-5556"):
            self.assertEqual(self.code(device), ("args.device_not_allowed", 2), device)

    def test_allowed_with_crlf_spaces_comments(self):
        self.list.write_bytes(b"# Kommentar\r\n\r\n   emulator-5556  \r\n# emulator-5554\r\n")
        self.assertEqual(check_device("emulator-5556", self.list), "emulator-5556")
        self.assertEqual(parse_allowlist(self.list.read_text()), ["emulator-5556"])
        self.assertEqual(self.code("emulator-5554"), ("args.device_not_allowed", 2))

    def test_written_by_windows_shells(self):
        """Einbinde-Probe 3: 'echo … > datei' in PowerShell schreibt eine BOM (5.1: UTF-16LE, eingestellt oft UTF-8
        mit CRLF); beides wird gelesen, ebenso eine BOM am Anfang einer angehängten Zeile."""
        appended = b"# a\n" + codecs.BOM_UTF8 + b"emulator-5556\n"
        for data, encoding in ((codecs.BOM_UTF8 + CRLF_LINE.encode(), "UTF-8 mit BOM"),
                               (codecs.BOM_UTF16_LE + CRLF_LINE.encode("utf-16-le"), "UTF-16LE mit BOM"),
                               (codecs.BOM_UTF16_BE + CRLF_LINE.encode("utf-16-be"), "UTF-16BE mit BOM"),
                               (appended, "UTF-8"),
                               (CRLF_LINE.encode(), "UTF-8")):
            self.list.write_bytes(data)
            self.assertEqual(check_device("emulator-5556", self.list), "emulator-5556", data)
            self.assertEqual(inspect_allowlist(self.list)["encoding"], encoding, data)
            self.assertEqual(self.code("emulator-5554"), ("args.device_not_allowed", 2), data)
        self.assertEqual(inspect_allowlist(self.list)["newline"], "CRLF")

    def test_unreadable_encoding_is_reported(self):
        for data in (CRLF_LINE.encode("utf-16-le"),                      # UTF-16 ohne BOM
                     b"emulator-5556" + bytes([0xFF]) + b"\n",           # kein UTF-8
                     codecs.BOM_UTF8 + bytes([0xC3, 0x28])):             # BOM, dann kaputtes UTF-8
            self.list.write_bytes(data)
            with self.assertRaises(EsError) as caught:
                check_device("emulator-5556", self.list)
            self.assertEqual((caught.exception.code, caught.exception.rc), ("adb.allowlist_encoding", 3), data)
            self.assertIn("Set-Content -Encoding ascii", caught.exception.message)
            self.assertIsInstance(known_entries(self.list), list)        # für die Beleg-Prüfung nie ein Fehler
        self.assertEqual(known_entries(Path(self._tmp.name) / "fehlt"), [])

    def test_line_problems_without_showing_entries(self):
        self.assertIsNone(line_problem("emulator-5556"))
        self.assertIsNone(line_problem("192.168.1.20:5555"))
        self.assertIn("Leerraum", line_problem("emulator-5556\tdevice"))
        self.assertIn("U+2010", line_problem("emulator" + chr(0x2010) + "5556"))
        self.list.write_text("R58N12ABCDE\nemulator-5556\tdevice\n\n# kommentar\n", encoding="utf-8")
        info = inspect_allowlist(self.list)
        self.assertEqual((info["entries"], [number for number, _ in info["problems"]]), (2, [2]))
        with self.assertRaises(EsError) as caught:
            check_device("emulator-5556", self.list)
        message = caught.exception.message
        self.assertEqual(caught.exception.code, "args.device_not_allowed")
        self.assertIn("2 Einträge", message)
        self.assertIn("Zeile 2: Leerraum", message)
        self.assertNotIn("R58N12ABCDE", message)

    def test_missing_list_says_how_to_write_it(self):
        with self.assertRaises(EsError) as caught:
            check_device("emulator-5556", Path(self._tmp.name) / "fehlt")
        self.assertIn("Set-Content -Encoding ascii .local/allowed_devices emulator-5556", caught.exception.message)
        self.assertIn("ohne BOM", caught.exception.message)


class SmokeRefusesWithoutAllowedDevice(SandboxCase):
    """Über den Befehl: in jedem abgelehnten Fall wird subprocess.run nie aufgerufen."""

    def refuse(self, argv, code, rc):
        with mock.patch("subprocess.run") as run:
            result, out, err = run_cli(["smoke", "stockfish", *argv], self.sb.root)
        self.assertEqual(result, rc, out + err)
        self.assertIn(code, err)
        run.assert_not_called()

    def test_no_device(self):
        with mock.patch.dict(os.environ, {"ANDROID_SERIAL": "emulator-5556"}):
            self.refuse([], "args.device_required", 2)
        self.refuse(["--device", ""], "args.device_required", 2)

    def test_no_allowlist(self):
        self.refuse(["--device", "emulator-5556"], "adb.allowlist_missing", 3)

    def test_not_in_allowlist(self):
        self.sb.allow()
        for device in ("emulator-5554", "R58N12ABCDE", "emulator-55"):
            self.refuse(["--device", device], "args.device_not_allowed", 2)

    def test_unreadable_allowlist(self):
        self.sb.allow().write_bytes(CRLF_LINE.encode("utf-16-le"))      # UTF-16 ohne BOM
        self.refuse(["--device", "emulator-5556"], "adb.allowlist_encoding", 3)


if __name__ == "__main__":
    unittest.main()
