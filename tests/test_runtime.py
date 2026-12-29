# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests: Laufzeitdateien im Pin, Befehl runtime, Rauchtest mit Argumenten, check-apk

import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from common import apk, pins, runtime, smoke
from common.errors import EsError
from common.fsutil import WriteGuard
from tests.helpers import REAL_PIN, SandboxCase, make_elf, run_cli
from tests.test_smoke_parse import FakeDevice


def sha(data):
    return hashlib.sha256(data).hexdigest()


def zip_bytes(members):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


X86 = make_elf(machine=62, interp=None, payload=b"x86_64 runtime library")
ARM = make_elf(machine=183, interp=None, payload=b"arm64 runtime library")
X86_2 = make_elf(machine=62, interp=None, payload=b"x86_64 runtime library, second choice")
ARM_2 = make_elf(machine=183, interp=None, payload=b"arm64 runtime library, second choice")
AAR = zip_bytes({"AndroidManifest.xml": b"<manifest/>", "jni/x86_64/librt.so": X86_2, "jni/arm64-v8a/librt.so": ARM_2})
MODEL = b"model bytes\n" * 64


def plain(data):
    return {"size": len(data), "sha256": sha(data)}


RUNTIME = {
    "librt.so": {"kind": "library", "minApi": 17, "note": {"de": "Test", "en": "test"}, "choices": [
        {"id": "rt-plain", "version": "1", "from": "Test", "abis": {"x86_64": plain(X86), "arm64-v8a": plain(ARM)}},
        {"id": "rt-aar", "version": "2", "from": "Test", "archive": {"file": "rt.aar", **plain(AAR)},
         "abis": {"x86_64": {"member": "jni/x86_64/librt.so", **plain(X86_2)},
                  "arm64-v8a": {"member": "jni/arm64-v8a/librt.so", **plain(ARM_2)}}}]},
    "model.bin": {"kind": "model", **plain(MODEL), "from": "Test"},
}


def place(base, engine="stockfish", aar=True, library=True, model=True):
    """Dateien im Aufbau <base>/<engine>/runtime/…"""
    folder = Path(base) / engine / "runtime"
    if library:
        for abi, data in (("x86_64", X86), ("arm64-v8a", ARM)):
            (folder / "rt-plain" / abi).mkdir(parents=True, exist_ok=True)
            (folder / "rt-plain" / abi / "librt.so").write_bytes(data)
    folder.mkdir(parents=True, exist_ok=True)
    if aar:
        (folder / "rt.aar").write_bytes(AAR)
    if model:
        (folder / "model.bin").write_bytes(MODEL)
    return folder


class Schema(unittest.TestCase):
    def test_good_and_absent(self):
        self.assertEqual(runtime.problems({"runtime": RUNTIME}), [])
        self.assertEqual(runtime.problems({}), [])
        self.assertEqual(runtime.entries({}), {})
        pin = json.loads(json.dumps(REAL_PIN))
        self.assertEqual(pins.problems(pin), [], "ohne runtime wie bisher")
        pin["runtime"] = RUNTIME
        self.assertEqual(pins.problems(pin), [])

    def test_bad(self):
        cases = {
            "kind": {"x.so": {"kind": "tool"}},
            "eine Bibliothek heißt": {"x.bin": {"kind": "library", "choices": RUNTIME["librt.so"]["choices"]}},
            "choices": {"x.so": {"kind": "library", "choices": []}},
            "unbekanntes Feld 'path'": {"m.bin": {"kind": "model", "path": "x", **plain(MODEL)}},
            "size und sha256": {"m.bin": {"kind": "model", "size": 1}},
            "member: genau mit archive": {"x.so": {"kind": "library", "choices": [
                {"id": "a", "version": "1", "from": "T", "abis": {"x86_64": {"member": "x", **plain(X86)}}}]}},
            "abis:": {"x.so": {"kind": "library", "choices": [
                {"id": "a", "version": "1", "from": "T", "abis": {"mips": plain(X86)}}]}},
            "id doppelt": {"x.so": {"kind": "library", "choices": [
                {"id": "a", "version": "1", "from": "T", "abis": {"x86_64": plain(X86)}},
                {"id": "a", "version": "2", "from": "T", "abis": {"x86_64": plain(X86)}}]}},
            "Name aus Buchstaben": {"../x.so": {"kind": "model", **plain(MODEL)}},
            "url: https": {"m.bin": {"kind": "model", "url": "http://example.invalid/m", **plain(MODEL)}},
        }
        for text, value in cases.items():
            with self.subTest(text):
                found = runtime.problems({"runtime": value})
                self.assertTrue(any(text in problem for problem in found), found)
        self.assertEqual(runtime.problems({"runtime": []}), ["runtime: Objekt {Name: Eintrag} verlangt"])
        only_x86 = {"x.so": {"kind": "library", "choices": [
            {"id": "a", "version": "1", "from": "T", "abis": {"x86_64": plain(X86)}}]}}
        self.assertEqual(runtime.problems({"runtime": only_x86, "abis": ["x86_64"]}), [])
        self.assertIn("runtime[x.so].choices[0][a].abis: keine Datei für arm64-v8a (jede Wahl deckt alle ABIs des Pins "
                      "ab)", runtime.problems({"runtime": only_x86, "abis": ["arm64-v8a", "x86_64"]}))

    def test_choices_and_matches(self):
        pin = {"runtime": RUNTIME}
        self.assertEqual(runtime.choice(pin, "librt.so")["id"], "rt-plain", "Vorgabe: die erste Wahl")
        self.assertEqual(runtime.expected(pin, "librt.so", "x86_64", "rt-aar")["member"], "jni/x86_64/librt.so")
        self.assertEqual(runtime.matches(pin, "librt.so", len(ARM_2), sha(ARM_2)), ("rt-aar", "arm64-v8a"))
        self.assertIsNone(runtime.matches(pin, "librt.so", 1, sha(b"x")))
        with self.assertRaises(EsError) as caught:
            runtime.choice(pin, "librt.so", "gibt-es-nicht")
        self.assertEqual((caught.exception.code, caught.exception.rc), ("runtime.choice", 2))
        with self.assertRaises(EsError) as caught:
            runtime.entry(pin, "fehlt.so")
        self.assertEqual(caught.exception.code, "runtime.unknown")


class Find(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.store, self.cache, self.work = self.tmp / "store", self.tmp / "cache", self.tmp / "work"
        self.pin = {"runtime": RUNTIME}
        self.guard = WriteGuard([self.cache])

    def find(self, name, abi=None, **options):
        return runtime.find("stockfish", self.pin, name, abi, store=self.store, caches=[self.cache], work=self.work,
                            guard=self.guard, **options)

    def test_cache_direct_archive_and_model(self):
        place(self.cache)
        found = self.find("librt.so", "x86_64")
        self.assertEqual((found["path"].read_bytes(), found["choice"], found["origin"]), (X86, "rt-plain", "Cache"))
        found = self.find("librt.so", "arm64-v8a", wanted="rt-aar")
        self.assertEqual(found["path"], self.work / "stockfish" / "runtime" / "rt-aar" / "arm64-v8a" / "librt.so")
        self.assertEqual(found["path"].read_bytes(), ARM_2)
        self.assertIn("rt.aar", found["origin"])
        self.assertEqual(self.find("model.bin")["path"].read_bytes(), MODEL)
        self.assertFalse(list(self.cache.rglob("*.part")), "im Cache wird nie geschrieben")

    def test_store_first_and_bad_copies_skipped(self):
        place(self.cache)
        place(self.store, library=False, aar=False)
        self.assertEqual(self.find("model.bin")["origin"], "Speicher")
        (self.store / "stockfish" / "runtime" / "model.bin").write_bytes(b"anders")
        ui = mock.Mock()
        self.assertEqual(self.find("model.bin", ui=ui)["origin"], "Cache")
        self.assertEqual(ui.hint.call_args[0][0], "runtime.hash")

    def test_missing(self):
        with self.assertRaises(EsError) as caught:
            self.find("librt.so", "x86_64")
        self.assertEqual((caught.exception.code, caught.exception.rc), ("runtime.offline_missing", 4))
        self.assertIn("stockfish/runtime/rt-plain/x86_64/librt.so", caught.exception.message)
        with self.assertRaises(EsError) as caught:
            self.find("model.bin", offline=False)
        self.assertEqual(caught.exception.code, "runtime.missing", "ohne url im Pin kein Netz")
        place(self.cache, library=False, model=False)
        with self.assertRaises(EsError) as caught:
            runtime.find("stockfish", self.pin, "librt.so", "x86_64", store=self.store, caches=[self.cache],
                         wanted="rt-aar")
        self.assertEqual(caught.exception.code, "runtime.missing", "ein Archiv braucht einen Arbeitsordner")

    def test_wrong_member(self):
        bad = zip_bytes({"jni/x86_64/librt.so": X86})            # anderes Mitglied, Archiv-sha256 passt zum Pin
        pin = json.loads(json.dumps(self.pin))
        pin["runtime"]["librt.so"]["choices"][1]["archive"].update(plain(bad))
        self.pin = pin
        (self.cache / "stockfish" / "runtime").mkdir(parents=True)
        (self.cache / "stockfish" / "runtime" / "rt.aar").write_bytes(bad)
        with self.assertRaises(EsError) as caught:
            self.find("librt.so", "x86_64", wanted="rt-aar")
        self.assertEqual(caught.exception.code, "runtime.hash")
        with self.assertRaises(EsError) as caught:
            self.find("librt.so", "arm64-v8a", wanted="rt-aar")
        self.assertEqual(caught.exception.code, "runtime.missing")


class Command(SandboxCase):
    def setUp(self):
        super().setUp()
        pin = self.sb.pin
        pin["runtime"] = RUNTIME
        self.sb.write_pin(pin)
        place(self.sb.cache)

    def runtime(self, *extra):
        return run_cli(["runtime", "stockfish", "--cache", self.sb.cache, "--offline", *extra], self.sb.root)

    def test_libraries_models_choices(self):
        rc, out, err = self.runtime()
        self.assertEqual(rc, 2, out + err)
        self.assertIn("runtime.choice_required", err, "zwei Wahlen: --choice ist Pflicht")
        rc, out, err = self.runtime("--choice", "rt-plain")
        self.assertEqual(rc, 0, out + err)
        out_dir = self.sb.root / "stockfish" / "out" / "runtime"
        self.assertEqual((out_dir / "jniLibs" / "x86_64" / "librt.so").read_bytes(), X86)
        self.assertEqual((out_dir / "jniLibs" / "arm64-v8a" / "librt.so").read_bytes(), ARM)
        self.assertFalse((out_dir / "models").exists(), "Vorgabe: nur Bibliotheken")
        rc, out, err = self.runtime("--choice", "rt-plain")
        self.assertEqual(out.count("unverändert"), 2, out)
        rc, out, err = self.runtime("--choice", "rt-aar", "--abi", "x86_64", "--name", "librt.so", "--name",
                                    "model.bin", "--json")
        self.assertEqual(rc, 0, out + err)
        files = {item["path"]: item for item in json.loads(out)["result"]["files"]}
        self.assertEqual(files["jniLibs/x86_64/librt.so"]["choice"], "rt-aar")
        self.assertEqual((out_dir / "jniLibs" / "x86_64" / "librt.so").read_bytes(), X86_2)
        self.assertEqual((out_dir / "models" / "model.bin").read_bytes(), MODEL)

    def test_errors(self):
        for extra, code, rc in ((["--name", "fehlt.so"], "runtime.unknown", 2), (["--choice", "x"], "runtime.choice", 2),
                                (["--choice", "rt-plain", "--out", self.sb.cache / "stockfish" / "x"],
                                 "args.out_in_cache", 2)):
            with self.subTest(extra=extra):
                got, out, err = self.runtime(*extra)
                self.assertEqual(got, rc, out + err)
                self.assertIn(code, err)
        got, out, err = run_cli(["runtime", "stockfish", "--offline", "--choice", "rt-plain"], self.sb.root)
        self.assertEqual(got, 4, out + err)
        self.assertIn("runtime.offline_missing", err)
        pin = self.sb.pin
        del pin["runtime"]
        self.sb.write_pin(pin)
        got, out, err = self.runtime()
        self.assertEqual(got, 2)
        self.assertIn("runtime.none", err)

    def test_pin_schema_stops_every_command(self):
        pin = self.sb.pin
        pin["runtime"]["model.bin"]["kind"] = "tool"
        self.sb.write_pin(pin)
        got, out, err = self.runtime()
        self.assertEqual(got, 4, out + err)
        self.assertIn("pin.invalid", err)


SMOKE_ARGS = ('smoke = {"expect_id": "Stockfish", "multipv": 3, "args": ["--model", "{dir}/model.bin", "--seed", "1"], '
              '"runtime": ["librt.so", "model.bin"]}')


class Smoke(SandboxCase):
    def setUp(self):
        super().setUp()
        pin = self.sb.pin
        pin["runtime"] = RUNTIME
        self.sb.write_pin(pin)
        recipe = self.sb.root / "stockfish" / "recipe.py"
        text = recipe.read_text(encoding="utf-8")
        old = 'smoke = {"expect_id": "Stockfish", "multipv": 3}'
        self.assertIn(old, text)
        recipe.write_text(text.replace(old, SMOKE_ARGS), encoding="utf-8")
        self.assertEqual(self.build()[0], 0)
        self.assertEqual(run_cli(["record", "stockfish"], self.sb.root)[0], 0)
        self.sb.allow()

    def smoke(self, device, *extra):
        with mock.patch("common.toolchain.find_adb", return_value="adb"), \
                mock.patch("subprocess.run", side_effect=device):
            return run_cli(["smoke", "stockfish", "--device", "emulator-5556", *extra], self.sb.root)

    def test_files_and_arguments(self):
        place(self.sb.cache)
        device = FakeDevice()
        rc, out, err = self.smoke(device, "--cache", self.sb.cache, "--runtime-choice", "rt-aar")
        self.assertEqual(rc, 0, out + err)
        pushed = {cmd[5] for cmd in device.pushes()}
        for abi in ("x86_64", "arm64-v8a"):
            folder = f"/data/local/tmp/engine-sources/{abi}"
            self.assertTrue({f"{folder}/libstockfish.so", f"{folder}/librt.so", f"{folder}/model.bin"} <= pushed)
            runs = [" ".join(cmd[3:]) for cmd in device.calls if f"{folder}/libstockfish.so --model" in " ".join(cmd)]
            self.assertEqual(len(runs), 2, "uci und MultiPV, je mit den Argumenten")
            for text in runs:
                self.assertIn(f"$T {folder}/libstockfish.so --model {folder}/model.bin --seed 1 ", text)
        record = json.loads((self.sb.root / "stockfish" / "out" / "record.json").read_text(encoding="utf-8"))
        self.assertEqual(record["smoke"]["x86_64"]["runtime"],
                         {"librt.so": {**plain(X86_2), "choice": "rt-aar"}, "model.bin": plain(MODEL)})
        self.assertNotIn(str(self.sb.cache), json.dumps(record))
        # die Wahl aus dem Archiv: hochgeladen wird das ausgepackte Mitglied, nicht die erste Wahl
        local = {cmd[5]: Path(cmd[4]) for cmd in device.pushes()}
        self.assertEqual(local["/data/local/tmp/engine-sources/x86_64/librt.so"].read_bytes(), X86_2)
        self.assertEqual(local["/data/local/tmp/engine-sources/arm64-v8a/librt.so"].read_bytes(), ARM_2)

    def test_missing_file_only_for_an_untested_abi(self):
        """Fehlt eine Laufzeitdatei nur für eine ABI, die das Gerät nicht testet, ist das ein Hinweis; würde
        die ABI getestet, bricht smoke ab, bevor etwas hochgeladen wird."""
        place(self.sb.cache)
        (self.sb.cache / "stockfish" / "runtime" / "rt-plain" / "arm64-v8a" / "librt.so").unlink()
        device = FakeDevice(abilist="x86_64")
        rc, out, err = self.smoke(device, "--cache", self.sb.cache)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("Hinweis smoke.runtime_missing: arm64-v8a", out)
        self.assertEqual({cmd[5].rsplit("/", 2)[1] for cmd in device.pushes()}, {"x86_64"})
        record = json.loads((self.sb.root / "stockfish" / "out" / "record.json").read_text(encoding="utf-8"))
        self.assertTrue(record["smoke"]["x86_64"]["ok"])
        device = FakeDevice()                               # x86_64 und arm64-v8a (übersetzt): beide würden getestet
        rc, out, err = self.smoke(device, "--cache", self.sb.cache)
        self.assertEqual(rc, 4, out + err)
        self.assertIn("runtime.offline_missing", err)
        self.assertEqual(device.pushes(), [], "nichts hochgeladen")
        recipe = self.sb.root / "stockfish" / "recipe.py"
        recipe.write_text(recipe.read_text(encoding="utf-8").replace('"multipv": 3,', '"multipv": 3, "translated": False,'),
                          encoding="utf-8")
        self.assertEqual(self.build()[0], 0)
        self.assertEqual(run_cli(["record", "stockfish"], self.sb.root)[0], 0)
        device = FakeDevice()                               # arm64-v8a nur übersetzt, und das Rezept verbietet das
        rc, out, err = self.smoke(device, "--cache", self.sb.cache)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("Hinweis smoke.runtime_missing: arm64-v8a", out)
        self.assertIn("Hinweis smoke.translated_skipped: arm64-v8a", out)

    def test_missing_file_stops_before_adb(self):
        place(self.sb.cache, model=False)
        device = FakeDevice()
        rc, out, err = self.smoke(device, "--cache", self.sb.cache)
        self.assertEqual(rc, 4, out + err)
        self.assertIn("runtime.offline_missing", err)
        self.assertEqual(device.calls, [], "kein adb-Aufruf vor der Prüfung der Laufzeitdateien")

    def test_unknown_name_is_a_recipe_error(self):
        pin = self.sb.pin
        del pin["runtime"]["model.bin"]
        self.sb.write_pin(pin)
        device = FakeDevice()
        rc, out, err = self.smoke(device, "--cache", self.sb.cache)
        self.assertEqual(rc, 4, out + err)
        self.assertIn("smoke.recipe", err)
        self.assertEqual(device.calls, [])


class KeepSmoke(unittest.TestCase):
    def test_only_with_pinned_runtime_files(self):
        """record übernahm einen Rauchtest, der mit einem anderen Modell oder einer anderen Bibliothek lief. Jetzt
        nur, wenn jede sha256 unter runtime noch zum Pin passt (Modell: seine; Bibliothek: eine Wahl dieser ABI)."""
        from common import record
        pin = {"runtime": RUNTIME}
        both = ["librt.so", "model.bin"]

        def kept(files, abi="x86_64", names=both):
            old = {"abis": {abi: {"sha256": "1"}}, "smoke": {abi: {"ok": True, "runtime": files}}}
            return "smoke" in record.keep_smoke({"abis": {abi: {"sha256": "1"}}}, old, pin, names)

        model = {"sha256": sha(MODEL)}
        self.assertTrue(kept({"librt.so": {"sha256": sha(X86), "choice": "rt-plain"}, "model.bin": model}))
        self.assertTrue(kept({"librt.so": {"sha256": sha(X86_2)}, "model.bin": model}), "die zweite Wahl")
        self.assertFalse(kept({"librt.so": {"sha256": sha(X86)}, "model.bin": {"sha256": sha(b"anderes Modell")}}))
        self.assertFalse(kept({"librt.so": {"sha256": sha(ARM)}, "model.bin": model}), "Datei einer anderen ABI")
        self.assertFalse(kept({"fehlt.so": {"sha256": sha(X86)}}, names=["fehlt.so"]), "Name nicht mehr im Pin")
        self.assertTrue(kept({"librt.so": {"sha256": sha(ARM)}}, abi="arm64-v8a", names=["librt.so"]))
        old = {"abis": {"x86_64": {"sha256": "1"}}, "smoke": {"x86_64": {"ok": True}}}
        self.assertIn("smoke", record.keep_smoke({"abis": {"x86_64": {"sha256": "1"}}}, old, pin), "ohne runtime")

    def test_names_from_the_recipe(self):
        """Die verlangten Namen kommen aus smoke.runtime des Rezepts. Ein altes
        Ergebnis ohne runtime, während das Rezept Laufzeitdateien nennt, oder mit weniger, mehr oder anderen Namen
        fällt weg, auch wenn jede genannte sha256 zum Pin passt."""
        from common import record
        pin = {"runtime": RUNTIME}
        lib, model = {"sha256": sha(X86)}, {"sha256": sha(MODEL)}

        def kept(result, names):
            old = {"abis": {"x86_64": {"sha256": "1"}}, "smoke": {"x86_64": result}}
            return "smoke" in record.keep_smoke({"abis": {"x86_64": {"sha256": "1"}}}, old, pin, names)

        both = ["librt.so", "model.bin"]
        self.assertTrue(kept({"ok": True, "runtime": {"librt.so": lib, "model.bin": model}}, both))
        self.assertFalse(kept({"ok": True}, both), "altes Ergebnis ohne runtime")
        self.assertFalse(kept({"ok": True, "runtime": {}}, both), "leeres runtime")
        self.assertFalse(kept({"ok": True, "runtime": {"librt.so": lib}}, both), "weniger Namen")
        self.assertFalse(kept({"ok": True, "runtime": {"librt.so": lib, "model.bin": model}}, ["librt.so"]),
                         "mehr Namen als das Rezept")
        self.assertFalse(kept({"ok": True, "runtime": {"librt.so": lib}}, None), "Rezept ohne runtime, Ergebnis mit")
        self.assertFalse(kept({"ok": True, "runtime": ["librt.so"]}, ["librt.so"]), "kein Objekt")
        self.assertTrue(kept({"ok": True}, None), "beides ohne runtime: wie bei jeder Engine ohne Laufzeitdateien")
        self.assertTrue(kept({"ok": True}, []), "leere Liste im Rezept: keine")
        old = {"abis": {"x86_64": {"sha256": "1"}}, "smoke": {"x86_64": {"ok": True}}}
        self.assertIn("smoke", record.keep_smoke({"abis": {"x86_64": {"sha256": "1"}}}, old), "ohne pin ungeprüft")

    def test_record_command_takes_the_names_from_the_recipe(self):
        """record (cli) gibt smoke.runtime des Rezepts weiter."""
        from common import cli
        calls = []

        def fake(record, old, pin=None, names=None):
            calls.append(names)
            return record

        class Recipe:
            name, smoke, pin = "x", {"expect_id": "x", "runtime": ["librt.so"]}, {}

        fake_record = {"abis": {}, "recipe": {}}
        with mock.patch.object(cli, "_load", return_value=Recipe()), \
                mock.patch.object(cli.records, "build_record", return_value=fake_record), \
                mock.patch.object(cli.records, "recipe_state", return_value={}), \
                mock.patch.object(cli.records, "keep_smoke", side_effect=fake), \
                mock.patch.object(cli.WriteGuard, "write_text"), tempfile.TemporaryDirectory() as tmp:
            rc, out, err = run_cli(["record", "x", "--out", Path(tmp) / "r.json"], Path(tmp))
        self.assertEqual((rc, calls), (0, [["librt.so"]]), out + err)


class SmokeParts(unittest.TestCase):
    def test_scripts_without_args_unchanged(self):
        remote, folder = "/x/libengine.so", "/x"
        for args in (None, []):
            self.assertEqual(smoke.dialog1_script(remote, {"A": "1"}, args), smoke.dialog1_script(remote, {"A": "1"}))
            self.assertEqual(smoke.dialog2_script(remote, folder, 3, None, args), smoke.dialog2_script(remote, folder, 3))
            runs = smoke.search_runs([{"position": "startpos", "go": "depth 1", "bestmove": "e2e4"}])
            self.assertEqual(smoke.dialog3_script(remote, folder, runs, None, args),
                             smoke.dialog3_script(remote, folder, runs))
        self.assertIn("$T /x/libengine.so --file '/x/a b' 2>&1", smoke.dialog1_script(remote, None, ["--file", "/x/a b"]))

    def test_recipe_problems(self):
        good = {"expect_id": "X", "args": ["--model", "{dir}/m.bin"], "runtime": ["m.bin"]}
        self.assertEqual(smoke.recipe_problems(good), [])
        self.assertEqual(smoke.recipe_problems(good, {"runtime": {"m.bin": {}}}), [])
        self.assertIn("smoke.runtime: 'm.bin' steht nicht unter runtime im Pin", smoke.recipe_problems(good, {}))
        for bad in ({"args": "--model"}, {"args": ["{home}/m"]}, {"args": [1]}, {"runtime": "m.bin"},
                    {"runtime": [""]}):
            with self.subTest(bad=bad):
                self.assertTrue(smoke.recipe_problems({"expect_id": "X", **bad}))


def package(path, files, stored=()):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data, zipfile.ZIP_STORED if name in stored else zipfile.ZIP_DEFLATED)
    return path


class CheckRuntime(unittest.TestCase):
    PROGRAM = {"lib/x86_64/libprog.so": make_elf(machine=62), "lib/arm64-v8a/libprog.so": make_elf(machine=183)}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.pin = {"runtime": RUNTIME}
        self.model = "assets/flutter_assets/assets/models/model.bin"

    def check(self, files, stored=(), name="app.apk"):
        return apk.check_runtime(package(self.tmp / name, files, stored), self.pin, "prog")

    def codes(self, result, key="findings"):
        return sorted((item["code"], item["abi"] or "") for item in result[key])

    def test_good(self):
        result = self.check({**self.PROGRAM, "lib/x86_64/librt.so": X86, "lib/arm64-v8a/librt.so": ARM_2,
                             self.model: MODEL}, stored={self.model})
        self.assertEqual((result["findings"], result["hints"]), ([], []))
        self.assertIn("lib/x86_64/librt.so: Wahl rt-plain des Pins, byte-gleich", result["lines"])
        self.assertIn("lib/arm64-v8a/librt.so: Wahl rt-aar des Pins, byte-gleich", result["lines"])
        self.assertIn(f"{self.model}: Modell model.bin wie im Pin, unkomprimiert", result["lines"])

    def test_findings(self):
        result = self.check({**self.PROGRAM, "lib/x86_64/librt.so": ARM, self.model: b"anders"})
        self.assertEqual(self.codes(result), [("apk.model_compressed", ""), ("apk.model_hash", ""),
                                              ("apk.runtime_elf_machine", "x86_64"),
                                              ("apk.runtime_missing", "arm64-v8a")])
        self.assertEqual(self.codes(result, "hints"), [("apk.runtime_unknown", "x86_64")])

    def test_only_abis_with_the_program_and_absent_model(self):
        result = self.check({"lib/x86_64/libprog.so": make_elf(machine=62), "lib/x86_64/librt.so": X86,
                             "lib/armeabi-v7a/libflutter.so": b"x"})
        self.assertEqual(result["findings"], [])
        self.assertEqual(self.codes(result, "hints"), [("apk.model_absent", "")])

    def test_aab(self):
        files = {"base/lib/x86_64/libprog.so": make_elf(machine=62), "base/lib/x86_64/librt.so": X86,
                 "feature/lib/x86_64/librt.so": X86, "base/assets/flutter_assets/model.bin": MODEL,
                 "BundleConfig.pb": b""}
        result = self.check(files, name="app.aab")
        self.assertEqual(self.codes(result), [("apk.runtime_duplicate", "x86_64")])
        self.assertEqual(self.codes(result, "hints"), [("apk.model_compression_unchecked", "")])

    def test_command(self):
        """check-apk nimmt die Befunde der Laufzeitdateien mit auf (nur mit runtime im Pin)."""
        with tempfile.TemporaryDirectory() as tmp:
            from tests.helpers import Sandbox
            sb = Sandbox(tmp)
            pin = sb.pin
            pin["runtime"] = RUNTIME
            sb.write_pin(pin)
            x86 = make_elf(machine=62, payload=b"program")
            record = Path(tmp) / "record.json"
            record.write_text(json.dumps({"source": {"commit": pin["source"]["commit"]},
                                          "abis": {"x86_64": {"path": "lib/x86_64/libstockfish.so", "size": len(x86),
                                                              "sha256": sha(x86)}}}), encoding="utf-8")
            app = package(Path(tmp) / "app.apk", {"lib/x86_64/libstockfish.so": x86, "lib/x86_64/librt.so": X86})
            rc, out, err = run_cli(["check-apk", "stockfish", app, "--record", record], sb.root)
            self.assertEqual(rc, 0, out + err)
            self.assertIn("lib/x86_64/librt.so: Wahl rt-plain des Pins, byte-gleich", out)
            self.assertIn("Hinweis apk.model_absent", out)
            app = package(Path(tmp) / "app2.apk", {"lib/x86_64/libstockfish.so": x86})
            rc, out, err = run_cli(["check-apk", "stockfish", app, "--record", record], sb.root)
            self.assertEqual(rc, 1, out + err)
            self.assertIn("Befund apk.runtime_missing", out)


class DoctorCountsSchemaFindings(SandboxCase):
    def test_bad_runtime_is_code_4(self):
        """doctor meldet einen Pin, der nicht zum Schema passt, mit Rückgabe 4 (vorher 70: SOURCE fehlte im Import)."""
        pin = self.sb.pin
        pin["runtime"] = {"x.so": {"kind": "tool"}}
        self.sb.write_pin(pin)
        with mock.patch("common.toolchain.find_adb", side_effect=EsError("adb.missing", "kein adb", 3)), \
                mock.patch("subprocess.run", side_effect=FileNotFoundError):
            rc, out, err = run_cli(["doctor", "stockfish"], self.sb.root)
        self.assertEqual(rc, 4, out + err)
        self.assertIn("Befund pin.invalid: stockfish: pin.json: runtime[x.so].kind", out)


if __name__ == "__main__":
    unittest.main()
