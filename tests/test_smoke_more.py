# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests des Rauchtests: Zusatzsuchen, Umgebung und Daten, übersetzte ABIs, ohne MultiPV

import json
import shutil
import subprocess
import unittest
from unittest import mock

from common import smoke
from common.errors import EsError
from tests.helpers import run_cli
from tests.test_smoke_parse import UCI, FakeDevice
from tests.toys import ToysCase

MATE = "bestmove d1d8"
SEARCHES = "id name Stockfish 99 test\nuciok\nreadyok\n" + f"info depth 1\n{MATE}\n" * 3 + "exit=0\n"
SEARCH = {"position": "fen 6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1", "go": "movetime 300", "bestmove": "d1d8",
          "repeat": 3}


class Device(FakeDevice):
    """Dazu: Zusatzsuchen und Daten."""

    def __init__(self, searches=SEARCHES, **options):
        super().__init__(**options)
        self.searches = searches

    def __call__(self, cmd, **options):
        if "searches.out" in " ".join(cmd[3:]):
            self.calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, self.searches, "")
        return super().__call__(cmd, **options)

    def texts(self):
        return [" ".join(cmd[3:]) for cmd in self.calls]


class Parts(unittest.TestCase):
    def test_runs(self):
        runs = smoke.search_runs([SEARCH, {"position": "startpos", "go": "depth 1", "bestmove": ["e2e4", "d2d4"]}])
        self.assertEqual(len(runs), 4)
        self.assertEqual(runs[0][0], ["position fen 6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1", "go movetime 300"])
        self.assertEqual(runs[3][1], ("e2e4", "d2d4"))
        self.assertEqual(smoke.search_runs(None), [])
        for bad in ("fen '; rm -rf /'", "fen %s", "fen a\nquit", "fen $(id)"):
            with self.assertRaises(EsError) as caught:
                smoke.search_runs([dict(SEARCH, position=bad)])
            self.assertEqual(caught.exception.code, "smoke.recipe")

    def test_scripts(self):
        runs = smoke.search_runs([SEARCH])
        script = smoke.dialog3_script("/x/libalpha1.so", "/x", runs, {"HOME1": "/x/data dir"})
        self.assertIn("HOME1='/x/data dir' $T /x/libalpha1.so", script)
        self.assertEqual(script.count("position fen"), 3)
        for number in (1, 2, 3):
            self.assertIn(f"-ge {number} ] && break", script)
        self.assertTrue(script.index("-ge 3") < script.index("quit"))
        # ohne Umgebung bleibt der erste Dialog, wie er war
        plain = smoke.dialog1_script("/x/libalpha1.so")
        self.assertIn("printf 'quit\\n'; } | $T /x/libalpha1.so 2>&1; echo \"exit=$?\"", plain)
        self.assertIn("A=1 B=2 $T", smoke.dialog1_script("/x", {"B": "2", "A": "1"}))

    def test_evaluate(self):
        runs = smoke.search_runs([SEARCH])
        lines = smoke.lines_of(SEARCHES)
        self.assertTrue(smoke.evaluate_searches(lines, runs)["ok"])
        wrong = smoke.evaluate_searches(smoke.lines_of(SEARCHES.replace(MATE, "bestmove a1b1", 1)), runs)
        self.assertIn("Suche 1: 'bestmove a1b1' statt d1d8", wrong["errors"])
        few = smoke.evaluate_searches(smoke.lines_of(SEARCHES.replace(f"{MATE}\n", "", 1)), runs)
        self.assertIn("2 bestmove für 3 Suchen", few["errors"])
        self.assertFalse(smoke.evaluate_searches(smoke.lines_of(SEARCHES.replace("exit=0", "exit=139")), runs)["ok"])
        self.assertEqual(smoke.evaluate_lines(smoke.lines_of(UCI), ["id name Stockfish"]), [])
        self.assertEqual(len(smoke.evaluate_lines(smoke.lines_of(UCI), ["option name Fehlt"])), 1)


class Run(ToysCase):
    def smoke(self, name, device, *extra):
        path = self.toys.root / ".local" / "allowed_devices"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"emulator-5556\n")
        with mock.patch("common.toolchain.find_adb", return_value="adb"), \
                mock.patch("subprocess.run", side_effect=device):
            return run_cli(["smoke", name, "--device", "emulator-5556", *extra], self.toys.root)

    def test_searches_env_and_data(self):
        self.ready("alpha")
        device, transcripts = Device(), self.toys.tmp / "t"
        out = self.good(self.smoke("alpha", device, "--transcripts", transcripts))
        self.assertIn("3 Zusatzsuchen", out)
        self.assertNotIn("MultiPV", out)
        data = "/data/local/tmp/engine-sources/data/alphadata"
        pushed = [cmd for cmd in device.pushes() if cmd[5] == "/data/local/tmp/engine-sources/data/"]
        self.assertEqual(len(pushed), 1, "die Daten einmal je Lauf")
        self.assertTrue(pushed[0][4].replace("\\", "/").endswith("alpha/out/data/alphadata"))
        runs = [text for text in device.texts() if "libalpha1.so" in text and "printf" in text]
        self.assertEqual(len(runs), 4)                                   # zwei ABIs, je uci und Zusatzsuchen
        for text in runs:
            self.assertIn(f"ALPHAHOME={data} $T", text)
        self.assertFalse([text for text in device.texts() if "go depth 10" in text])
        record = self.record("alpha")["smoke"]["x86_64"]
        self.assertEqual(record["searches"], [MATE] * 3)
        self.assertNotIn("multipv", record)
        self.assertEqual(record["data"], self.record("alpha")["data"]["version"], "mit welchen Daten getestet")
        self.assertTrue((transcripts / "alpha" / "x86_64" / "searches.txt").is_file())
        self.assertFalse((transcripts / "alpha" / "x86_64" / "multipv.txt").exists())
        self.assertTrue(device.cleaned())

    def test_wrong_move(self):
        self.ready("alpha")
        rc, out, _err = self.smoke("alpha", Device(searches=SEARCHES.replace(MATE, "bestmove a1b1", 1)))
        self.assertEqual(rc, 1)
        self.assertIn("Befund smoke.searches", out)

    def test_data_checked_before_any_adb_call(self):
        self.ready("alpha")
        (self.toys.root / "alpha" / "out" / "data" / "alphadata" / "books" / "main.bin").write_bytes(b"anders")
        device = Device()
        rc, _out, err = self.smoke("alpha", device)
        self.assertEqual(rc, 1)
        self.assertIn("record.stale", err)
        shutil.rmtree(self.toys.root / "alpha" / "out" / "data")
        rc, _out, err = self.smoke("alpha", device)
        self.assertEqual(rc, 1)
        self.assertIn("data.missing", err)
        self.assertEqual(device.calls, [])

    def test_translated_abi_is_skipped(self):
        self.ready("gamma")
        device = Device()
        out = self.good(self.smoke("gamma", device))
        self.assertIn("Hinweis smoke.translated_skipped: arm64-v8a", out)
        self.assertEqual([cmd[4].replace("\\", "/").split("/")[-2] for cmd in device.pushes()], ["x86_64"])
        self.assertEqual(list(self.record("gamma")["smoke"]), ["x86_64"], "Übersprungenes steht nicht im Beleg")
        # nativ läuft es
        out = self.good(self.smoke("gamma", Device(abilist="arm64-v8a,armeabi-v7a")))
        self.assertEqual(set(self.record("gamma")["smoke"]), {"x86_64", "arm64-v8a"})

    def test_only_a_translated_abi_is_no_green_result(self):
        self.good(self.build("gamma", "--abi", "arm64-v8a"))
        rc, out, _err = self.smoke("gamma", Device())
        self.assertEqual(rc, 1)
        self.assertIn("smoke.nothing_tested", out)

    def test_multipv_only_when_asked(self):
        self.ready("delta", "beta")
        device = Device()
        self.assertIn("MultiPV 3", self.good(self.smoke("delta", device)))
        device = Device()
        self.assertNotIn("MultiPV", self.good(self.smoke("beta", device)))
        result = json.dumps(self.record("beta")["smoke"])
        self.assertNotIn("multipv", result)

    def test_env_without_data_is_a_recipe_error(self):
        path = self.toys.root / "beta" / "recipe.py"
        path.write_text(path.read_text(encoding="utf-8").replace('{"expect_id": "Stockfish 99"}',
                        '{"expect_id": "Stockfish 99", "env": {"X": "{dataDir}"}}'), encoding="utf-8")
        self.good(self.build("beta"))
        rc, _out, err = self.smoke("beta", Device())
        self.assertEqual(rc, 4)
        self.assertIn("smoke.recipe", err)


if __name__ == "__main__":
    unittest.main()
