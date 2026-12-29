# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests des Baubelegs: Stempel, record.stale, nichts Privates, Import aus versions.json

import json
import tempfile
import unittest
from pathlib import Path

from common import pins, registry
from common import record as records
from common.errors import EsError
from common.fsutil import sha256_file
from tests.helpers import FIXTURES, ROOT, SandboxCase, make_elf, run_cli


class RecordTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.recipe = registry.load(ROOT, "stockfish")
        self.from_dir = self.tmp / "jniLibs"
        self.work = self.tmp / "work"
        self.program = self.from_dir / "x86_64" / "libstockfish.so"
        self.program.parent.mkdir(parents=True)
        self.program.write_bytes(make_elf(machine=62, payload=b"test"))

    def stamp(self, sha=None, key=None):
        path = records.stamp_file(self.work, "stockfish", "x86_64")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"key": key or self.recipe.stamp_key("x86_64"),
                                    "sha256": sha or sha256_file(self.program),
                                    "built": {"clang": "test clang", "host": "test-host"},
                                    "reference": {"name": "versions.json", "equal": True}}), encoding="utf-8")

    def test_record_from_folder_and_stamp(self):
        self.stamp()
        rec = records.build_record(self.recipe, self.from_dir, self.work, {"commit": "abc", "dirty": False})
        self.assertEqual(list(rec["abis"]), ["x86_64"])
        item = rec["abis"]["x86_64"]
        self.assertEqual(item["path"], "lib/x86_64/libstockfish.so")
        self.assertEqual(item["elf"], {"type": "DYN", "machine": 62, "interp": "/system/bin/linker64",
                                       "align": 16384, "needed": []})
        self.assertEqual(rec["licence"], "GPL-3.0-or-later")
        self.assertEqual(rec["reproduces"], "versions.json")
        self.assertEqual(rec["toolchain"]["clang"], "test clang")
        self.assertEqual(records.problems(rec), [])

    def test_stale(self):
        self.stamp(sha="0" * 64)
        with self.assertRaises(EsError) as caught:
            records.build_record(self.recipe, self.from_dir, self.work, {"commit": None, "dirty": True})
        self.assertEqual((caught.exception.code, caught.exception.rc), ("record.stale", 1))
        other = dict(self.recipe.stamp_key("x86_64"), ndk="29.0.0")
        self.stamp(key=other)
        with self.assertRaises(EsError):
            records.build_record(self.recipe, self.from_dir, self.work, {"commit": None, "dirty": True})

    def test_problems(self):
        for value in ("E:/irgendwo/libstockfish.so", "C:\\Users\\x", "/home/x/y", "apps/app/android/jniLibs",
                      "packages/x/test/golden/handshakes/a.txt", "emulator-5556", "emulator-5554 läuft"):
            self.assertTrue(records.problems({"x": {"y": value}}), value)
        # bekannte Seriennummern (--device, Erlaubnisliste) genau, ohne Muster
        self.assertTrue(records.problems({"x": "Gerät R58N12ABCDE9"}, ["R58N12ABCDE9"]))
        self.assertEqual(records.problems({"x": "Gerät R58N12ABCDE9"}, ["R58N99"]), [])
        clean = {"elf": {"interp": "/system/bin/linker64"}, "url": "https://example.invalid/a/b",
                 "device": "sdk_gphone64_x86_64, Android 17 (API 37)", "sha256": "ab" * 32, "flags": "-DARCH=armv8"}
        self.assertEqual(records.problems(clean, ["emulator-5556"]), [])
        # Gerätemodelle mit Ziffern und Großbuchstaben sind keine Seriennummern
        for model in ("22081212UG, Android 14 (API 34)", "23049PCD8G, Android 13 (API 33)", "SM-S918B"):
            self.assertEqual(records.problems({"smoke": {"arm64-v8a": {"device": model}}}), [], model)

    def test_import_errors(self):
        for content in (None, "{kaputt", "[1]", '{"engines": {}}'):
            path = self.tmp / "versions.json"
            if content is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(content, encoding="utf-8")
            with self.assertRaises(EsError) as caught:
                records.import_versions(path, self.recipe)
            self.assertEqual((caught.exception.code, caught.exception.rc), ("args.import", 2), content)

    def test_keep_smoke(self):
        new = {"abis": {"x86_64": {"sha256": "aa"}, "arm64-v8a": {"sha256": "bb"}}}
        old = {"abis": {"x86_64": {"sha256": "aa"}, "arm64-v8a": {"sha256": "alt"}},
               "smoke": {"x86_64": {"ok": True}, "arm64-v8a": {"ok": True}}}
        self.assertEqual(records.keep_smoke(new, old)["smoke"], {"x86_64": {"ok": True}})
        self.assertNotIn("smoke", records.keep_smoke({"abis": {}}, ["kein Objekt"]))

    def test_import(self):
        rec = records.import_versions(FIXTURES / "versions_sample.json", self.recipe)
        text = json.dumps(rec)
        self.assertNotIn("golden", text)
        self.assertNotIn('"file"', text)
        self.assertEqual(rec["handshake"], {"abi": "x86_64", "device": "test_model, Android 99 (API 99)"})
        self.assertEqual(rec["licence"], "GPL-3.0-or-later")
        self.assertEqual(rec["imported"], {"from": "versions_sample.json", "licence_there": "GPL-3.0"})
        self.assertEqual(rec["source"]["tree"], self.recipe.pin["source"]["tree"])
        self.assertEqual(rec["abis"]["x86_64"]["path"], "lib/x86_64/libstockfish.so")
        self.assertEqual(rec["nets"]["nn-1a298aa575a0.nnue"]["licence"], "CC0-1.0")
        self.assertEqual(records.problems(rec), [])

    def test_reference_formats(self):
        name, abis = records.load_reference(FIXTURES / "versions_sample.json", "stockfish")
        self.assertEqual((name, list(abis)), ("versions_sample.json", ["x86_64"]))
        own = self.tmp / "record.json"
        own.write_text(json.dumps({"abis": {"arm64-v8a": {"sha256": "aa", "size": 1}}}), encoding="utf-8")
        self.assertEqual(records.load_reference(own, "stockfish")[1], {"arm64-v8a": {"sha256": "aa", "size": 1}})


class ImportReference(SandboxCase):
    """Der Referenz-Import aus dem Baubeleg eines Werkzeugs des Programms (es.py import-reference) im Repo
    statt mit einem Skript daneben. Beispielbeleg: tests/fixtures/upstream_build_record.json."""

    def beleg(self, **changes):
        pin = self.sb.pin
        text = (FIXTURES / "upstream_build_record.json").read_text(encoding="utf-8")
        for key, value in (("<ndk>", pin["toolchain"]["ndk"]), ("<clang>", pin["toolchain"]["clang"]),
                           ("<commit>", pin["source"]["commit"]), ("<tree>", pin["source"]["tree"])):
            text = text.replace(key, value)
        data = json.loads(text)
        data.update(changes)
        path = self.sb.tmp / "build_record.json"
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return path

    def run_import(self, path, *extra):
        return run_cli(["import-reference", "stockfish", path, *extra], self.sb.root)

    def test_good(self):
        path = self.beleg()
        rc, out, err = self.run_import(path)
        self.assertEqual(rc, 0, out + err)
        target = self.sb.root / "stockfish" / "records" / f"{pins.label(self.sb.pin)}-imported.json"
        rec = json.loads(target.read_text(encoding="utf-8"))
        pin = self.sb.pin
        self.assertEqual(rec["source"], {"url": pin["source"]["url"], "ref": pin["source"]["ref"],
                                         "commit": pin["source"]["commit"], "date": pin["source"]["date"],
                                         "tree": pin["source"]["tree"]})
        self.assertEqual(rec["imported"], {"from": "build_record.json", "licence_there": None,
                                           "sha256": sha256_file(path), "tool": "tools/android_build.py"})
        self.assertEqual(rec["recipe"], {"commit": None, "dirty": None, "files": None})
        self.assertEqual(rec["toolchain"], {"ndk": pin["toolchain"]["ndk"], "clang": pin["toolchain"]["clang"],
                                            "api": 24, "host": None})
        arm = rec["abis"]["arm64-v8a"]
        self.assertEqual((arm["path"], arm["size"], arm["sha256"][:4]), ("lib/arm64-v8a/libstockfish.so", 1000, "1111"))
        self.assertEqual(arm["elf"], {"type": "DYN", "machine": 183, "interp": "/system/bin/linker64", "align": 16384,
                                      "needed": ["libdl.so", "libm.so", "libc.so"]})
        self.assertEqual(rec["abis"]["x86_64"]["elf"]["machine"], 62)
        self.assertEqual(arm["flags"]["ld"], "-static-libstdc++ -pie -Wl,-z,max-page-size=16384")
        self.assertTrue(pins.same_source(rec, pin))
        self.assertEqual(records.load_reference(target, "stockfish")[1]["x86_64"], {"sha256": "2" * 64, "size": 2000})
        self.assertEqual(records.problems(rec), [])
        own = self.sb.tmp / "eigene.json"
        rc, out, err = self.run_import(self.beleg(ndk=pin["toolchain"]["ndk"]), "--out", own, "--json")
        self.assertEqual(rc, 0, out + err)
        self.assertTrue(own.is_file())

    def test_findings_write_nothing(self):
        """dirty true, ein anderer Commit oder Tree, eine andere Werkzeugkette, ein anderes Programm: Befund (1), und
        nichts wird geschrieben."""
        target = self.sb.root / "stockfish" / "records" / f"{pins.label(self.sb.pin)}-imported.json"
        for changes, code in (({"dirty": True}, "import.dirty"), ({"commit": "0" * 40}, "import.commit"),
                              ({"tree": "0" * 40}, "import.tree"), ({"api": 21}, "import.toolchain"),
                              ({"ndk_revision": "29.0.1"}, "import.toolchain"),
                              ({"program": "anders"}, "import.program")):
            with self.subTest(changes=changes):
                rc, out, err = self.run_import(self.beleg(**changes))
                self.assertEqual(rc, 1, out + err)
                self.assertIn(code, err)
                self.assertFalse(target.exists())
        rc, out, err = self.run_import(self.beleg(dirty=True, commit="0" * 40))
        self.assertIn("import.dirty", err)
        self.assertIn("gebaut am Commit 0000", err, "alle Befunde in der Meldung")

    def test_form(self):
        """Falsche Form oder nicht lesbar: args.import (2)."""
        for changes in ({"dirty": "nein"}, {"commit": "abc"}, {"tool": ""}, {"abis": {}}, {"flags": [1]},
                        {"abis": {"mips": {"size": 1, "sha256": "1" * 64}}},
                        {"abis": {"x86_64": {"size": "1", "sha256": "1" * 64}}},
                        {"abis": {"x86_64": {"size": -5, "sha256": "1" * 64}}},
                        {"abis": {"x86_64": {"size": 0, "sha256": "1" * 64}}},
                        {"flags": {"cxx": [1, 2]}}, {"flags": {"cxx": ["-O2", None]}},
                        {"abis": {"x86_64": {"size": 1, "sha256": "1" * 64, "path": "x86_64/libanders.so"}}},
                        {"format": 2}):
            with self.subTest(changes=changes):
                rc, out, err = self.run_import(self.beleg(**changes))
                self.assertEqual(rc, 2, out + err)
                self.assertIn("args.import", err)
        path = self.sb.tmp / "kaputt.json"
        path.write_text("{", encoding="utf-8")
        self.assertEqual(self.run_import(path)[0], 2)
        self.assertEqual(self.run_import(self.sb.tmp / "fehlt.json")[0], 2)

    def test_state_in_git_object(self):
        """Der Stand darf auch im Objekt git stehen (so schreibt ihn etwa ein Bauskript des Programms: commit, tree,
        dirty, changed_files, ohne Git null und note). Ein Wert an beiden Orten muss gleich sein; changed_files über 0
        heißt nicht committet, auch wenn dirty false sagt."""
        def nested(**git):
            path = self.beleg()
            data = json.loads(path.read_text(encoding="utf-8"))
            state = {key: data.pop(key) for key in ("commit", "tree", "dirty")}
            data["git"] = {**state, "changed_files": 0, **git}
            path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            return path, data

        pin = self.sb.pin
        path, _data = nested()
        rc, out, err = self.run_import(path)
        self.assertEqual(rc, 0, out + err)
        target = self.sb.root / "stockfish" / "records" / f"{pins.label(pin)}-imported.json"
        rec = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual((rec["source"]["commit"], rec["source"]["tree"]),
                         (pin["source"]["commit"], pin["source"]["tree"]))
        self.assertEqual(rec["imported"]["sha256"], sha256_file(path))
        target.unlink()
        for git, code in (({"dirty": True, "changed_files": 2}, "import.dirty"), ({"changed_files": 1}, "import.dirty"),
                          ({"commit": "0" * 40}, "import.commit"), ({"tree": "0" * 40}, "import.tree")):
            with self.subTest(git=git):
                rc, out, err = self.run_import(nested(**git)[0])
                self.assertEqual(rc, 1, out + err)
                self.assertIn(code, err)
                self.assertFalse(target.exists())
        note = "git is missing or the sources are no git repository"
        for git in ({"commit": None, "tree": None, "dirty": None, "changed_files": None, "note": note},
                    {"changed_files": -1}, {"changed_files": "0"}):
            with self.subTest(git=git):
                rc, out, err = self.run_import(nested(**git)[0])
                self.assertEqual(rc, 2, out + err)
                self.assertIn("args.import", err)
        self.assertIn("git.note: " + note, self.run_import(nested(commit=None, note=note)[0])[2])
        path, data = nested()
        for change in ({"commit": "0" * 40}, {"git": ["x"]}):
            with self.subTest(change=change):
                path.write_text(json.dumps({**data, **change}), encoding="utf-8")
                rc, out, err = self.run_import(path)
                self.assertEqual(rc, 2, out + err)
                self.assertIn("args.import", err)
        path.write_text(json.dumps({**data, "commit": pin["source"]["commit"]}), encoding="utf-8")
        self.assertEqual(self.run_import(path)[0], 0, "derselbe Wert an beiden Orten ist gut")

    def test_private_values_refused(self):
        rc, out, err = self.run_import(self.beleg(flags={"cxx": ["-IC:/Users/x/src"]}))
        self.assertEqual(rc, 1, out + err)
        self.assertIn("record.private", err)


if __name__ == "__main__":
    unittest.main()
