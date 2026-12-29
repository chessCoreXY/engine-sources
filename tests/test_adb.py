# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests von Adb: Gerät ist Pflicht, jeder Aufruf beginnt mit "adb -s <gerät>"

import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from common.adb import Adb
from common.errors import EsError
from tests.helpers import ROOT

FORBIDDEN = re.compile(r"""["']devices["']|kill-server|reconnect""")


class AdbTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.list = Path(self._tmp.name) / "allowed_devices"
        self.list.write_text("emulator-5556\n", encoding="utf-8")

    def test_device_is_required(self):
        for device in (None, ""):
            with mock.patch("subprocess.run") as run, self.assertRaises(EsError) as caught:
                Adb(device)
            self.assertEqual(caught.exception.code, "args.device_required")
            run.assert_not_called()

    def test_every_call_names_the_device(self):
        calls = []

        def fake(cmd, **_options):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "device\n" if "get-state" in cmd else "1\n", "")

        with mock.patch("subprocess.run", side_effect=fake):
            adb = Adb("emulator-5556", allowlist=self.list, exe="adb")
            adb.require_ready()
            adb.getprop("ro.product.cpu.abilist")
            adb.shell("echo test")
            adb.push("datei", "/data/local/tmp/x")
        self.assertTrue(calls)
        for cmd in calls:
            self.assertEqual(cmd[:3], ["adb", "-s", "emulator-5556"])
            self.assertFalse(FORBIDDEN.search(" ".join(cmd)), cmd)

    def test_source_has_no_global_adb_commands(self):
        for path in sorted((ROOT / "common").glob("*.py")):
            self.assertIsNone(FORBIDDEN.search(path.read_text(encoding="utf-8")), path.name)


if __name__ == "__main__":
    unittest.main()
