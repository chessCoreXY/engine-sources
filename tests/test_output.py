# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests der Ausgabe (UTF-8 mit LF auch über eine Pipe) und der Rückgabecodes bei Ausnahmen

import codecs
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from common import cli, proc
from tests.helpers import REAL_PIN, ROOT, FakeToolchain, SandboxCase, make_elf, run_cli

URL = "https://example.org/releases/app-1.0/stockfish.tar.gz"


def run_es(*argv):
    """es.py als eigener Prozess wie in der Anleitung (-I -B), dazu ohne UTF-8-Modus: stdout ist eine Pipe, also
    nähme Python unter Windows die ANSI-Codepage."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTHON")}
    return subprocess.run([sys.executable, "-I", "-B", "-X", "utf8=0", str(ROOT / "es.py"), *map(str, argv)],
                          capture_output=True, env=env, stdin=subprocess.DEVNULL, timeout=120)


class Utf8Output(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_notice_text_through_a_pipe(self):
        record = self.tmp / "record.json"
        record.write_text(json.dumps({"source": {"commit": REAL_PIN["source"]["commit"]},
                                      "abis": {"x86_64": {"path": "lib/x86_64/libstockfish.so"}}}), encoding="utf-8")
        for fmt in ("text", "json"):
            result = run_es("notice", "stockfish", "--record", record, "--source-url", URL, "--format", fmt)
            self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))
            text = result.stdout.decode("utf-8")                 # muss UTF-8 sein, nicht cp1252
            self.assertIn("Gewährleistung", text)
            self.assertIn("Stockfish 19 – ", text if fmt == "text" else json.loads(text)["entries"][0]["texts"]["de"]
                          ["heading"])
            self.assertNotIn(b"\r\n", result.stdout)

    def test_check_apk_finding_with_symbol_through_a_pipe(self):
        aligned = make_elf(machine=62, aligns=(16384, 4096))
        record = self.tmp / "record.json"
        record.write_text(json.dumps({"source": {"commit": REAL_PIN["source"]["commit"]},
                                      "abis": {"x86_64": {"path": "lib/x86_64/libstockfish.so", "size": len(aligned),
                                                          "sha256": hashlib.sha256(aligned).hexdigest()}}}),
                          encoding="utf-8")
        package = self.tmp / "app.apk"
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("lib/x86_64/libstockfish.so", aligned)
        result = run_es("check-apk", "stockfish", package, "--record", record)
        self.assertEqual(result.returncode, 1, result.stderr.decode("utf-8", "replace"))
        self.assertIn("apk.align", result.stdout.decode("utf-8"))
        self.assertIn("≥", result.stdout.decode("utf-8"))
        result = run_es("check-apk", "stockfish", package, "--record", record, "--json")
        self.assertEqual(result.returncode, 1)
        self.assertEqual([item["code"] for item in json.loads(result.stdout.decode("utf-8"))["findings"]],
                         ["apk.align"])


class Exceptions(unittest.TestCase):
    def test_unexpected_exception_has_its_own_code(self):
        def boom(_args, _root, _ui):
            raise KeyError("kaputt")

        with mock.patch.dict(cli.COMMANDS, {"doctor": boom}):
            rc, out, err = run_cli(["doctor"], ROOT)
            self.assertEqual(rc, 70)
            self.assertIn("internal.error", err)
            self.assertIn("KeyError", err)
            rc, out, err = run_cli(["doctor", "--json"], ROOT)
            self.assertEqual(rc, 70)
            self.assertEqual(json.loads(out)["error"]["code"], "internal.error")

    def test_os_error_is_environment(self):
        def full(_args, _root, _ui):
            raise PermissionError(13, "Zugriff verweigert", "x")

        with mock.patch.dict(cli.COMMANDS, {"doctor": full}):
            rc, _out, err = run_cli(["doctor"], ROOT)
        self.assertEqual(rc, 3)
        self.assertIn("fs.error", err)


class Commands(SandboxCase):
    def test_strict_needs_reference(self):
        rc, out, err = self.build("--strict")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("args.strict", err)

    def test_reference_without_abi(self):
        reference = self.sb.tmp / "versions.json"
        reference.write_text('{"engines": {"stockfish": {"abis": {}}}}', encoding="utf-8")
        rc, out, err = self.build("--reference", reference, "--abi", "x86_64")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("nennt diese ABI nicht", out)

    def test_import_via_cli(self):
        sample = Path(__file__).resolve().parent / "fixtures" / "versions_sample.json"
        rc, out, err = run_cli(["record", "stockfish", "--import", sample], self.sb.root)
        self.assertEqual(rc, 0, out + err)
        made = self.sb.root / "stockfish" / "records" / "sf_19-imported.json"
        self.assertTrue(made.is_file())
        self.assertEqual(json.loads(made.read_text(encoding="utf-8"))["imported"]["from"], "versions_sample.json")
        rc, out, err = run_cli(["record", "stockfish", "--import", self.sb.tmp / "fehlt.json"], self.sb.root)
        self.assertEqual(rc, 2, out + err)
        self.assertIn("args.import", err)

    def test_broken_source_stamp_is_like_missing(self):
        self.assertEqual(self.build()[0], 0)
        (self.sb.root / ".cache" / "stockfish" / "source.json").write_text("{kaputt", encoding="utf-8")
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("aus dem Cache exportiert", out)


def tools_present(cmd, **_options):
    if cmd[0] == "git":
        return subprocess.CompletedProcess(cmd, 0, "git version 2.99\n", "")
    return subprocess.CompletedProcess(cmd, 0, "Android Debug Bridge version 1.0.41\n", "")


class Doctor(SandboxCase):
    def doctor(self, run=tools_present, *extra):
        tools = FakeToolchain()
        tools.ndk = self.sb.tmp / "ndk"
        with mock.patch("common.toolchain.find_toolchain", return_value=tools), \
                mock.patch("common.toolchain.find_adb", return_value="adb"), \
                mock.patch("shutil.which", return_value=None), \
                mock.patch("subprocess.run", side_effect=run):
            return run_cli(["doctor", "stockfish", *extra], self.sb.root)

    def test_allowlist_lines_checked_without_content(self):
        """Einbinde-Probe 3: doctor liest die Liste wie smoke und meldet Kodierung, Zahl und auffällige Zeilen."""
        self.sb.allow().write_bytes(codecs.BOM_UTF8 + b"emulator-5556\r\n")
        rc, out, err = self.doctor()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("vorhanden, 1 Eintrag, UTF-8 mit BOM, CRLF (Einträge werden nicht gezeigt)", out)
        self.sb.allow("R58N12ABCDE\nemulator-5556\tdevice\n")
        rc, out, err = self.doctor()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("2 Einträge", out)
        self.assertIn("Hinweis adb.allowlist_line: .local/allowed_devices, Zeile 2: Leerraum", out)
        self.assertNotIn("R58N12ABCDE", out)
        self.assertNotIn("emulator-5556", out)
        rc, out, err = self.doctor(tools_present, "--json")
        self.assertEqual(rc, 0, out + err)
        result = json.loads(out)
        self.assertEqual(result["result"]["allowlist_check"]["problem_lines"], [2])
        self.assertTrue(result["result"]["allowlist"])
        self.assertNotIn("R58N12ABCDE", out)
        self.sb.allow("# nur ein Kommentar\n")
        self.assertIn("adb.allowlist_empty", self.doctor()[1])
        self.sb.allow().write_bytes("emulator-5556\r\n".encode("utf-16-le"))
        rc, out, err = self.doctor()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("Hinweis adb.allowlist_encoding: Erlaubnisliste .local/allowed_devices enthält NUL", out)
        self.assertNotIn(str(self.sb.root), out.split("adb.allowlist_encoding")[1].splitlines()[0])

    def test_only_adb_version_and_no_list_content(self):
        calls = []

        def run(cmd, **_options):
            calls.append(cmd)
            if cmd[0] == "git":
                return subprocess.CompletedProcess(cmd, 0, "git version 2.99\n", "")
            return subprocess.CompletedProcess(cmd, 0, "Android Debug Bridge version 1.0.41\n", "")

        self.sb.allow("emulator-5556\n")
        rc, out, err = self.doctor(run)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual([cmd for cmd in calls if cmd[0] == "adb"], [["adb", "version"]])
        self.assertIn("Erlaubnisliste .local/allowed_devices: vorhanden", out)
        self.assertNotIn("emulator-5556", out)
        self.assertIn("(= Pin)", out)

    def test_without_git(self):
        def run(cmd, **_options):
            if cmd[0] == "git":
                raise FileNotFoundError(cmd[0])
            return subprocess.CompletedProcess(cmd, 0, "Android Debug Bridge version 1.0.41\n", "")

        rc, out, err = self.doctor(run)
        self.assertEqual(rc, 0, out + err)                  # der Nachbau aus dem Paket braucht kein Git
        self.assertIn("Hinweis env.git", out)
        self.assertIn("adb.allowlist_missing", out)


class Processes(unittest.TestCase):
    def test_stdin_is_closed_without_input(self):
        seen = []

        def run(cmd, **options):
            seen.append(options)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch("subprocess.run", side_effect=run):
            proc.run(["x"])
            proc.run(["x"], input="daten")
        self.assertIs(seen[0]["stdin"], subprocess.DEVNULL)
        self.assertNotIn("input", seen[0])
        self.assertEqual(seen[1]["input"], "daten")
        self.assertNotIn("stdin", seen[1])

    def test_git_env(self):
        env = proc.git_env({"GIT_DIR": "/anders", "git_work_tree": "/x", "GIT_AUTHOR_NAME": "a", "PATH": "p"})
        self.assertEqual(env, {"GIT_AUTHOR_NAME": "a", "PATH": "p", "GIT_TERMINAL_PROMPT": "0"})


if __name__ == "__main__":
    unittest.main()
