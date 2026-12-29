# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests fürs Weglassen von Quelldateien (source.exclude): Speicher, Bau, Daten, Quellpaket, Nachbau

import json
import os
import shutil
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from common import fetch, filelist, omit, pins, record
from common.errors import EsError
from common.fsutil import WriteGuard
from tests.helpers import run_cli, snapshot
from tests.toys import ToysCase

NOTE = {"de": "Lizenz ungeklärt.", "en": "Licence unclear."}


class Parts(unittest.TestCase):
    def test_chosen(self):
        names = ["a.ttf", "doc/a.ttf", "doc/sub/b.txt", "src/a.c"]
        self.assertEqual(omit.chosen(names, ["doc/*"]), ["doc/a.ttf", "doc/sub/b.txt"])
        self.assertEqual(omit.chosen(names, ["*.ttf", "doc/*"]), ["a.ttf", "doc/a.ttf", "doc/sub/b.txt"])
        for pattern in ("*.exe", "*.TTF", "doc"):
            with self.assertRaises(EsError) as caught:
                omit.chosen(names, ["*.ttf", pattern])
            self.assertEqual((caught.exception.code, caught.exception.rc), ("source.exclude", 4))

    def test_remove(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            for rel in ("doc/a/b.txt", "doc/c.txt", "src/x.c"):
                (src / rel).parent.mkdir(parents=True, exist_ok=True)
                (src / rel).write_bytes(b"x")
            self.assertEqual(omit.remove(src, ["doc/*"], WriteGuard()), ["doc/a/b.txt", "doc/c.txt"])
            self.assertEqual([path.name for path in src.iterdir()], ["src"], "leere Ordner gehen mit")
            with self.assertRaises(EsError) as caught:
                omit.remove(src, ["src/*"], WriteGuard([Path(tmp)]))
            self.assertEqual(caught.exception.code, "fs.write_in_cache")


class Omit(ToysCase):
    def pin_omit(self, name, exclude, kept=None):
        """Trägt exclude in den Pin ein und liefert ihn; kept wird aus dem Cache nachgerechnet."""
        pin = self.toys.pin(name)
        tree = self.toys.tmp / f"kept-{name}"
        if pin["source"]["kind"] == "git":
            shutil.copytree(self.toys.cache / name / "src", tree, ignore=shutil.ignore_patterns(".git"))
        else:
            shutil.copytree(self.toys.tmp / f"{name}-tree" / pin["source"]["root"], tree)
        omit.remove(tree, exclude, WriteGuard())
        got = fetch.tree_id(tree) if pin["source"]["kind"] == "git" else "sha256:" + filelist.folder_version(tree)
        pin["source"].update(exclude=exclude, keptTree=kept or got, excludeNote=NOTE)
        self.toys.write_pin(name, pin)
        return pin

    def store(self, name):
        return self.toys.root / ".cache" / name

    def unpack(self, name):
        unpacked = self.toys.tmp / f"unpacked-{name}"
        with tarfile.open(next((self.toys.tmp / "dist").glob(f"{name}-*.tar.gz"))) as tar:
            tar.extractall(unpacked, filter="data")
        return next(unpacked.iterdir())

    def bundle(self, name):
        return self.cli("source-bundle", name, "--offline", "--label", "app-1", "--out", self.toys.tmp / "dist")

    def rebuild(self, name, top):
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(top)
        try:
            with mock.patch("common.toolchain.find_toolchain", return_value=self.tools), \
                    mock.patch("common.hosttools.checks", self.checks):
                return run_cli(["build", name, "--store", "store", "--offline", "--out", "out/jniLibs", "--work", "work",
                                "--reference", "record.json", "--strict"], Path("engine-sources"))
        finally:
            os.chdir(here)

    def test_git(self):
        before = snapshot(self.toys.cache)
        pin = self.pin_omit("alpha", ["books/players/*", "src/three.cpp"])
        out = self.good(self.build("alpha"))
        self.assertIn("weggelassen: 3 Datei(en) laut source.exclude, Rest geprüft", out)
        self.assertEqual(snapshot(self.toys.cache), before)
        names = filelist.walk(self.store("alpha") / "src")
        self.assertNotIn("src/three.cpp", names)
        self.assertNotIn("books/players/a.bin", names)
        # auch aus Arbeitskopie und Laufzeitdaten weg
        self.assertEqual(filelist.walk(self.toys.root / ".work" / "alpha" / "tree"), names)
        data = json.loads((self.toys.root / "alpha" / "out" / "data" / "alphadata.json").read_text(encoding="utf-8"))
        self.assertEqual([item["path"] for item in data["files"]],
                         ["books/main.bin", "personalities/basic.ini", "personalities/tal.txt"])
        self.assertIn("Tree nachgerechnet", self.good(self.cli("build", "alpha", "--offline")))
        self.good(self.cli("record", "alpha"))
        source = self.record("alpha")["source"]
        self.assertEqual((source["keptTree"], source["exclude"]), (pin["source"]["keptTree"], pin["source"]["exclude"]))
        self.assertEqual(source["tree"], pin["source"]["tree"])

    def test_git_bundle_and_rebuild(self):
        self.pin_omit("alpha", ["books/players/*"])
        self.ready("alpha")
        self.good(self.bundle("alpha"))
        top = self.unpack("alpha")
        self.assertFalse((top / "store" / "alpha" / "src" / "books" / "players").exists())
        text = (top / "OMITTED").read_text(encoding="utf-8")
        for part in ("de: Lizenz ungeklärt.", "en: Licence unclear.", "2 Dateien / files:", "  books/players/B.bin\n",
                     "  books/players/a.bin\n"):
            self.assertIn(part, text)
        out = self.good(self.rebuild("alpha", top))
        self.assertEqual(out.count("Referenz record.json: gleich"), 2)

    def test_zip_bundle_and_rebuild_without_the_archive(self):
        self.pin_omit("beta", ["doc/*"])
        self.good(self.build("beta"))
        self.assertTrue((self.store("beta") / "beta-v1.zip").is_file())
        self.assertFalse((self.store("beta") / "src" / "doc").exists())
        self.good(self.cli("record", "beta"))
        self.good(self.bundle("beta"))
        top = self.unpack("beta")
        self.assertEqual(sorted(path.name for path in (top / "store" / "beta").iterdir()), ["source.json", "src"],
                         "das Archiv liegt nicht bei: es enthielte die weggelassenen Dateien")
        out = self.good(self.rebuild("beta", top))
        self.assertIn("Speicher, V1.0 (Baum nachgerechnet)", out)
        self.assertEqual(out.count("Referenz record.json: gleich"), 2)

    def test_changed_rest_is_found(self):
        for name, file in (("alpha", "src/one.cpp"), ("beta", "source/main.c")):
            self.pin_omit(name, ["books/players/*"] if name == "alpha" else ["doc/*"])
            self.good(self.build(name))
            path = self.store(name) / "src" / file
            original = path.read_bytes()
            path.write_bytes(b"anders")
            self.assertIn("source.store_changed", self.good(self.build(name)))
            self.assertEqual(path.read_bytes(), original, name)

    def test_wrong_rest(self):
        for name, exclude, zero in (("alpha", "src/three.cpp", "0" * 40), ("beta", "doc/*", "sha256:" + "0" * 64)):
            real = self.pin_omit(name, [exclude], kept=zero)
            rc, _out, err = self.build(name)
            self.assertEqual(rc, 4, name)
            self.assertIn("source.kept_mismatch", err)
            self.assertIn(zero, err)
            self.assertNotEqual(real["source"]["keptTree"], real["source"]["tree"])

    def test_pattern_without_hit(self):
        self.pin_omit("alpha", ["src/three.cpp"])
        pin = self.toys.pin("alpha")
        pin["source"]["exclude"].append("fonts/*")
        self.toys.write_pin("alpha", pin)
        rc, _out, err = self.build("alpha")
        self.assertEqual(rc, 4)
        self.assertIn("'fonts/*'", err)

    def test_switching_on_and_off(self):
        """Ein Speicher ohne Auswahl gilt nicht für einen Pin mit Auswahl und umgekehrt; der alte Beleg auch nicht."""
        plain = self.toys.pin("alpha")
        self.ready("alpha")
        self.pin_omit("alpha", ["src/three.cpp"])
        self.assertFalse(pins.same_source(self.record("alpha"), self.toys.pin("alpha")))
        rc, _out, err = self.bundle("alpha")
        self.assertEqual(rc, 1)
        self.assertIn("record.stale", err)
        out = self.good(self.build("alpha"))
        self.assertIn("anderer Datensatz: 1 weitere Datei(en) weggelassen", out)     # aus dem eigenen Speicher
        self.assertNotIn("unverändert", out)
        self.toys.write_pin("alpha", plain)
        self.good(self.build("alpha"))
        self.assertTrue((self.store("alpha") / "src" / "src" / "three.cpp").is_file())

    def test_imported_record_still_belongs(self):
        pin = self.pin_omit("beta", ["doc/*"])
        imported = {"source": record._imported_source(pin, {"sha256": pin["source"]["sha256"]}), "imported": {}}
        self.assertTrue(pins.same_source(imported, pin))

    def test_schema(self):
        pin = self.pin_omit("alpha", ["src/three.cpp"])
        self.assertEqual(pins.problems(pin, self.toys.root / "alpha"), [])
        for change, part in (({"exclude": []}, "source.exclude"), ({"exclude": "x"}, "source.exclude"),
                             ({"keptTree": "sha256:" + "0" * 64}, "source.keptTree"),
                             ({"keptTree": None}, "source.keptTree"), ({"excludeNote": {"de": "x"}}, "excludeNote")):
            bad = {**pin, "source": {**pin["source"], **change}}
            self.assertIn(part, " | ".join(pins.source_problems(bad)))
        without = {key: value for key, value in pin["source"].items() if key not in ("exclude", "excludeNote")}
        self.assertIn("source.exclude", " | ".join(pins.source_problems({**pin, "source": without})))

    def test_nothing_changes_without_the_field(self):
        pin = self.toys.pin("alpha")
        self.assertEqual(set(pins.stamp_source(pin)), {"url", "ref", "commit", "tree"})
        self.assertEqual(set(pins.record_source(pin)), {"url", "ref", "commit", "date", "tree"})
        self.assertEqual(pins.built_tree(pin), pin["source"]["tree"])


class NoticeData(ToysCase):
    def test_origin_of_the_data_is_named(self):
        self.ready("alpha", "delta")
        entry = json.loads(self.good(self.cli("notice", "alpha", "--source-url", "https://example.invalid/a")))
        self.assertEqual(entry["entries"][0]["texts"]["de"]["data"], "Mitgelieferte Dateien: aus dem Quellbaum.")
        self.assertEqual(entry["entries"][0]["texts"]["en"]["data"], "Included files: from the source tree.")
        entry = json.loads(self.good(self.cli("notice", "delta", "--source-url", "https://example.invalid/d")))
        self.assertNotIn("data", entry["entries"][0]["texts"]["de"])


if __name__ == "__main__":
    unittest.main()
