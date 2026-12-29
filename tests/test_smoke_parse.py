# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests des Rauchtests mit aufgezeichneten (eigenen) Antworten, adb als Mock

import hashlib
import json
import subprocess
import unittest
from unittest import mock

from common import smoke
from tests.helpers import FIXTURES, SandboxCase, run_cli

UCI = (FIXTURES / "smoke_uci.txt").read_text(encoding="utf-8")
MULTIPV = (FIXTURES / "smoke_multipv.txt").read_text(encoding="utf-8")


class Parse(unittest.TestCase):
    def test_uci_ok(self):
        lines = smoke.lines_of(UCI.replace("\n", "\r\n"))
        result = smoke.evaluate_uci(lines, "Stockfish")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["id"], "Stockfish 99 test")
        self.assertEqual(result["bestmove"], "bestmove e7e5 ponder g1f3")

    def test_uci_failures(self):
        lines = smoke.lines_of(UCI)
        self.assertFalse(smoke.evaluate_uci(lines, "Rodent IV")["ok"])
        self.assertFalse(smoke.evaluate_uci([line for line in lines if line != "uciok"], "Stockfish")["ok"])
        self.assertFalse(smoke.evaluate_uci([*lines[:-1], "exit=124"], "Stockfish")["ok"])
        self.assertFalse(smoke.evaluate_uci([line for line in lines if not line.startswith("bestmove")],
                                            "Stockfish")["ok"])

    def test_handshake_format(self):
        text = smoke.handshake_text(smoke.lines_of(UCI))
        self.assertTrue(text.endswith("uciok\n") and not text.endswith("\n\n"))
        self.assertNotIn("\r", text)
        self.assertEqual(text.splitlines()[0], "Teststockfish 0 by test authors")
        self.assertIn("\n\n", text)                     # die Leerzeile nach id author bleibt
        self.assertEqual(smoke.handshake_text(["id name x"]), "")

    def test_multipv(self):
        lines = smoke.lines_of(MULTIPV)
        self.assertEqual(smoke.option_spin_max(lines, "MultiPV"), 256)
        self.assertEqual(smoke.multipv_count(lines), 3)
        self.assertTrue(smoke.evaluate_multipv(lines, 3)["ok"])
        two = [line for line in lines if not ("depth 10" in line and "multipv 3" in line)]
        self.assertEqual(smoke.multipv_count(two), 2)
        self.assertFalse(smoke.evaluate_multipv(two, 3)["ok"])
        small = [line.replace("max 256", "max 2") for line in lines]
        self.assertFalse(smoke.evaluate_multipv(small, 3)["ok"])

    def test_scripts(self):
        script = smoke.dialog1_script("/data/local/tmp/engine-sources/x86_64/libstockfish.so")
        self.assertIn("printf 'uci\\nisready\\nposition startpos moves e2e4\\ngo movetime 500\\n'", script)
        self.assertIn("sleep 3; printf 'quit\\n'", script)
        self.assertIn("timeout 120", script)
        script = smoke.dialog2_script("/x/libstockfish.so", "/x", 3)
        self.assertIn("setoption name MultiPV value 3", script)
        self.assertIn("go depth 10", script)
        self.assertIn("grep -q '^bestmove'", script)


class FakeDevice:
    """Antwortet wie ein Gerät mit x86_64 und übersetztem arm64 (oder wie angegeben)."""

    def __init__(self, abilist="x86_64,arm64-v8a", model="test_model", multipv=MULTIPV, push_fails=False):
        self.calls = []
        self.abilist, self.model, self.multipv, self.push_fails = abilist, model, multipv, push_fails

    def __call__(self, cmd, **options):
        self.calls.append(cmd)
        assert options.get("stdin") is subprocess.DEVNULL, "stdin des Aufrufers bleibt zu"
        text = " ".join(cmd[3:])
        code = 0
        if cmd[3] == "get-state":
            out = "device\n"
        elif cmd[3] == "push":
            out, code = ("", 1) if self.push_fails else ("1 file pushed\n", 0)
        elif "getprop sys.boot_completed" in text:
            out = "1\n"
        elif "getprop ro.product.cpu.abilist" in text:
            out = f"{self.abilist}\n"
        elif "getprop ro.product.model" in text:
            out = f"{self.model}\n"
        elif "getprop ro.build.version.release" in text:
            out = "99\n"
        elif "getprop ro.build.version.sdk" in text:
            out = "99\n"
        elif "go movetime 500" in text:
            out = UCI.replace("\n", "\r\n")
        elif "go depth 10" in text:
            out = self.multipv
        else:
            out = ""
        return subprocess.CompletedProcess(cmd, code, out, "")

    def pushes(self):
        return [cmd for cmd in self.calls if cmd[3] == "push"]

    def cleaned(self):
        return any("rm -rf /data/local/tmp/engine-sources" in " ".join(cmd) for cmd in self.calls)


class SmokeCommand(SandboxCase):
    def test_full_run(self):
        self.assertEqual(self.build()[0], 0)
        self.assertEqual(run_cli(["record", "stockfish"], self.sb.root)[0], 0)
        self.sb.allow()
        transcripts = self.sb.tmp / "transcripts"
        device = FakeDevice()
        with mock.patch("common.toolchain.find_adb", return_value="adb"), \
                mock.patch("subprocess.run", side_effect=device):
            rc, out, err = run_cli(["smoke", "stockfish", "--device", "emulator-5556", "--transcripts", transcripts],
                                   self.sb.root)
        self.assertEqual(rc, 0, out + err)
        for cmd in device.calls:
            self.assertEqual(cmd[:3], ["adb", "-s", "emulator-5556"])
        self.assertTrue(any("rm -rf /data/local/tmp/engine-sources" in " ".join(cmd) for cmd in device.calls))
        shake = (transcripts / "stockfish" / "x86_64" / "handshake.txt").read_bytes()
        self.assertEqual(shake, smoke.handshake_text(smoke.lines_of(UCI)).encode())
        uci = (transcripts / "stockfish" / "x86_64" / "uci.txt").read_text(encoding="utf-8")
        self.assertTrue(uci.startswith("> uci\n"), "Mitschnitte unter <transcripts>/<engine>/<abi>/")
        self.assertTrue((transcripts / "stockfish" / "arm64-v8a" / "multipv.txt").is_file())
        record = json.loads((self.sb.root / "stockfish" / "out" / "record.json").read_text(encoding="utf-8"))
        self.assertEqual(record["smoke"]["x86_64"]["handshake"], "sha256:" + hashlib.sha256(shake).hexdigest())
        self.assertFalse(record["smoke"]["x86_64"]["translated"])
        self.assertTrue(record["smoke"]["arm64-v8a"]["translated"])
        self.assertEqual(record["smoke"]["x86_64"]["multipv"], 3)
        self.assertEqual(record["smoke"]["x86_64"]["device"], "test_model, Android 99 (API 99)")
        self.assertNotIn("emulator-5556", json.dumps(record))

    def test_device_not_ready(self):
        self.assertEqual(self.build()[0], 0)
        self.sb.allow()

        def offline(cmd, **_options):
            return subprocess.CompletedProcess(cmd, 1, "", "error: device offline\n")

        with mock.patch("common.toolchain.find_adb", return_value="adb"), \
                mock.patch("subprocess.run", side_effect=offline):
            rc, out, err = run_cli(["smoke", "stockfish", "--device", "emulator-5556"], self.sb.root)
        self.assertEqual(rc, 3, out + err)
        self.assertIn("adb.device_state", err)

    def smoke(self, device, *extra):
        self.sb.allow()
        with mock.patch("common.toolchain.find_adb", return_value="adb"), \
                mock.patch("subprocess.run", side_effect=device):
            return run_cli(["smoke", "stockfish", "--device", "emulator-5556", *extra], self.sb.root)

    def test_nothing_tested_is_a_finding(self):
        """Gebaut nur x86_64, das Gerät kann nur arm64 und v7a: kein grünes Ergebnis."""
        self.assertEqual(self.build("--abi", "x86_64")[0], 0)
        device = FakeDevice(abilist="arm64-v8a,armeabi-v7a")
        rc, out, err = self.smoke(device)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("smoke.nothing_tested", out)
        self.assertIn("smoke.abi_not_on_device", out)
        self.assertIn("Hinweis smoke.not_built", out)            # arm64-v8a kann das Gerät, gebaut ist es nicht
        self.assertEqual(device.pushes(), [])

    def test_nothing_built(self):
        device = FakeDevice()
        rc, out, err = self.smoke(device)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("smoke.nothing_tested", out)
        self.assertEqual(out.count("Hinweis smoke.not_built"), 2)

    def test_record_mismatch_stops_before_any_adb_call(self):
        self.assertEqual(self.build()[0], 0)
        self.assertEqual(run_cli(["record", "stockfish"], self.sb.root)[0], 0)
        program = self.sb.root / "stockfish" / "out" / "jniLibs" / "arm64-v8a" / "libstockfish.so"
        program.write_bytes(program.read_bytes() + b"anders")
        device = FakeDevice()
        rc, out, err = self.smoke(device)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("record.stale", err)
        self.assertEqual(device.calls, [])

    def test_keep_and_cleanup_on_error(self):
        self.assertEqual(self.build()[0], 0)
        device = FakeDevice()
        rc, out, err = self.smoke(device, "--keep")
        self.assertEqual(rc, 0, out + err)
        self.assertFalse(device.cleaned())
        device = FakeDevice(push_fails=True)
        rc, out, err = self.smoke(device)
        self.assertEqual(rc, 3, out + err)
        self.assertIn("adb.failed", err)
        self.assertTrue(device.cleaned(), "auch nach einem Fehler wird der eigene Ordner gelöscht")

    def test_explicit_abi_missing(self):
        self.assertEqual(self.build("--abi", "x86_64")[0], 0)
        rc, out, err = self.smoke(FakeDevice(), "--abi", "arm64-v8a")
        self.assertEqual(rc, 1, out + err)
        self.assertIn("Befund smoke.failed", out)

    def test_dialog2_exit_is_checked(self):
        self.assertEqual(self.build("--abi", "x86_64")[0], 0)
        rc, out, err = self.smoke(FakeDevice(multipv=MULTIPV.replace("exit=0", "exit=137")))
        self.assertEqual(rc, 1, out + err)
        self.assertIn("smoke.multipv", out)
        self.assertIn("exit=137", out)

    def test_model_with_digits_is_not_a_serial(self):
        """Ein Gerätemodell wie 22081212UG bricht den Beleg nicht mehr ab."""
        self.assertEqual(self.build()[0], 0)
        self.assertEqual(run_cli(["record", "stockfish"], self.sb.root)[0], 0)
        rc, out, err = self.smoke(FakeDevice(model="22081212UG"))
        self.assertEqual(rc, 0, out + err)
        record = json.loads((self.sb.root / "stockfish" / "out" / "record.json").read_text(encoding="utf-8"))
        self.assertTrue(record["smoke"]["x86_64"]["device"].startswith("22081212UG"))

    def test_scripts_without_timeout(self):
        script = smoke.dialog1_script("/x/libstockfish.so")
        self.assertIn("command -v timeout", script)
        self.assertIn("| $T /x/libstockfish.so", script)


if __name__ == "__main__":
    unittest.main()
