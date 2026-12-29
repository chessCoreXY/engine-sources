# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests der Laufzeitdaten: Verzeichnis nach Vertrag, build, data, record, check-apk

import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from common import apk, datatree
from common.errors import EsError
from common.fsutil import WriteGuard
from tests.helpers import make_elf, snapshot
from tests.toys import ToysCase

FILES = ["books/main.bin", "books/players/B.bin", "books/players/a.bin", "personalities/basic.ini",
         "personalities/tal.txt"]


class Index(unittest.TestCase):
    def test_contract(self):
        index = datatree.build_index("alpha", "dir", {"b/x.bin": b"12", "a.txt": b"\r\n"})
        self.assertEqual(list(index), ["format", "engine", "dataDir", "version", "files"])
        self.assertEqual([item["path"] for item in index["files"]], ["a.txt", "b/x.bin"])
        lines = "".join(f"{item['path']}\0{item['size']}\0{item['sha256']}\n" for item in index["files"])
        self.assertEqual(index["version"], hashlib.sha256(lines.encode("utf-8")).hexdigest())
        text = datatree.dumps(index)
        self.assertTrue(text.endswith("}\n") and "\r" not in text)
        self.assertEqual(datatree.parse_index(text), index)

    def test_bad_index(self):
        good = datatree.build_index("alpha", "dir", {"a": b"1", "b": b"2"})

        def broken(change):
            index = json.loads(json.dumps(good))
            change(index)
            with self.assertRaises(EsError) as caught:
                datatree.parse_index(json.dumps(index))
            self.assertEqual((caught.exception.code, caught.exception.rc), ("data.index", 1))

        broken(lambda index: index.update(format=2))
        broken(lambda index: index.update(version="0" * 64))
        broken(lambda index: index["files"].reverse())
        broken(lambda index: index["files"][0].update(path="../a"))
        broken(lambda index: index["files"][0].update(path="/a"))
        broken(lambda index: index["files"][0].update(size=-1))
        broken(lambda index: index["files"].append(dict(index["files"][0])))
        broken(lambda index: index.update(dataDir="a/b"))
        with self.assertRaises(EsError):
            datatree.parse_index("kein json")

    def test_paths(self):
        for good in ("a", "a/b.txt", "_31to80.bin", "a-b/c+d(1).bin"):
            self.assertIsNone(datatree.path_problem(good), good)
        for bad in ("", "#readme.txt", "a b", "ä", "a%20b", "../a", "a//b", "/a", "a/", "c:/x", "a\\b", "nul.txt", None):
            self.assertIsNotNone(datatree.path_problem(bad), bad)

    def test_asset_lines(self):
        index = datatree.build_index("x", "dir", {name: b"" for name in FILES})
        self.assertEqual(datatree.asset_lines(index, "assets/engines"),
                         ["assets/engines/dir.json", "assets/engines/dir/books/", "assets/engines/dir/books/players/",
                          "assets/engines/dir/personalities/"])
        self.assertEqual(datatree.asset_lines(datatree.build_index("x", "d", {"a": b""}), ""), ["d.json", "d/"])


class Build(ToysCase):
    def folder(self):
        return self.toys.root / "alpha" / "out" / "data"

    def test_tree_and_index(self):
        out = self.good(self.build("alpha"))
        self.assertIn("Laufzeitdaten alphadata: 5 Dateien", out)
        index = json.loads((self.folder() / "alphadata.json").read_bytes())
        self.assertEqual([item["path"] for item in index["files"]], FILES)
        self.assertEqual((index["engine"], index["dataDir"], index["format"]), ("alpha", "alphadata", 1))
        self.assertEqual((self.folder() / "alphadata" / "personalities" / "tal.txt").read_bytes(), b"attack\r\n")
        self.assertFalse((self.folder() / "alphadata" / "books" / "#readme.txt").exists())
        before = snapshot(self.folder())
        self.assertIn("(0 geschrieben, 0 entfernt)", self.good(self.build("alpha")))
        self.assertEqual(snapshot(self.folder()), before)
        # Fremdes im eigenen Ausgabeordner verschwindet, Geändertes wird ersetzt
        (self.folder() / "alphadata" / "alt").mkdir()
        (self.folder() / "alphadata" / "alt" / "x").write_bytes(b"x")
        (self.folder() / "alphadata" / "books" / "main.bin").write_bytes(b"anders")
        self.assertIn("(1 geschrieben, 1 entfernt)", self.good(self.build("alpha")))
        self.assertFalse((self.folder() / "alphadata" / "alt").exists())
        self.assertEqual({name: value[2] for name, value in snapshot(self.folder()).items()},
                         {name: value[2] for name, value in before.items()})

    def test_data_out(self):
        self.good(self.build("alpha", "--data-out", self.toys.tmp / "d"))
        self.assertTrue((self.toys.tmp / "d" / "alphadata.json").is_file())
        self.assertFalse(self.folder().exists())
        rc, _out, err = self.cli("record", "alpha")
        self.assertEqual(rc, 1)
        self.assertIn("record.stale", err)
        self.good(self.cli("record", "alpha", "--data", self.toys.tmp / "d"))

    def test_record(self):
        self.ready("alpha")
        index = json.loads((self.folder() / "alphadata.json").read_bytes())
        data = self.record("alpha")["data"]
        self.assertEqual(data["version"], index["version"])
        self.assertEqual((data["dataDir"], data["files"]), ("alphadata", 5))
        self.assertEqual(data["index"], hashlib.sha256((self.folder() / "alphadata.json").read_bytes()).hexdigest())
        (self.folder() / "alphadata" / "books" / "main.bin").write_bytes(b"anders")
        rc, _out, err = self.cli("record", "alpha")
        self.assertEqual(rc, 1)
        self.assertIn("passen nicht zum aktuellen Pin", err)
        self.good(self.build("alpha"))
        pin = self.toys.pin("alpha")
        pin["data"]["exclude"] = ["#*", "*.ini"]
        self.toys.write_pin("alpha", pin)
        rc, _out, err = self.cli("record", "alpha")
        self.assertEqual(rc, 1, "Daten eines anderen Pins")
        self.assertIn("record.stale", err)

    def test_unsafe_name_needs_exclude(self):
        pin = self.toys.pin("alpha")
        pin["data"]["exclude"] = []
        self.toys.write_pin("alpha", pin)
        rc, _out, err = self.build("alpha")
        self.assertEqual(rc, 4)
        self.assertIn("data.path", err)
        pin["data"].update(exclude=["*"])
        self.toys.write_pin("alpha", pin)
        rc, _out, err = self.build("alpha")
        self.assertEqual(rc, 4)
        self.assertIn("data.empty", err)

    def test_engine_without_data(self):
        self.good(self.build("beta"))
        self.assertFalse((self.toys.root / "beta" / "out" / "data").exists())
        rc, _out, err = self.cli("data", "beta", "--into", self.toys.tmp / "app")
        self.assertEqual(rc, 2)
        self.assertIn("data.none", err)


class CopyInto(ToysCase):
    def setUp(self):
        super().setUp()
        self.good(self.build("alpha"))
        self.app = self.toys.tmp / "app"
        self.into = self.app / "assets" / "engines"
        self.into.mkdir(parents=True)
        (self.app / "pubspec.yaml").write_text("name: app\nflutter:\n  assets:\n    - assets/engines/alphadata.json\n"
                                               "    - assets/engines/alphadata/books/   # Bücher\n", encoding="utf-8")

    def data(self, *extra):
        return self.cli("data", "alpha", "--into", self.into, *extra)

    def test_copy_lines_and_orphans(self):
        (self.into / "andere.txt").write_bytes(b"bleibt")
        before = (self.app / "pubspec.yaml").read_bytes()
        out = self.good(self.data())
        for line in ("assets/engines/alphadata.json", "assets/engines/alphadata/books/",
                     "assets/engines/alphadata/books/players/", "assets/engines/alphadata/personalities/"):
            self.assertIn(f"\n    - {line}\n", out)
        self.assertIn("data.pubspec_missing: 2 dieser Zeilen", out)
        self.assertEqual((self.app / "pubspec.yaml").read_bytes(), before, "die pubspec ändert der Mensch")
        source = self.toys.root / "alpha" / "out" / "data"
        self.assertEqual((self.into / "alphadata.json").read_bytes(), (source / "alphadata.json").read_bytes())
        for name in FILES:
            self.assertEqual((self.into / "alphadata" / name).read_bytes(), (source / "alphadata" / name).read_bytes())
        state = snapshot(self.into)
        self.assertIn("(0 geschrieben, 0 entfernt)", self.good(self.data()))
        self.assertEqual(snapshot(self.into), state, "nur Geändertes wird geschrieben")
        (self.into / "alphadata" / "books" / "alt.bin").write_bytes(b"x")
        out = self.good(self.data())
        self.assertIn("(0 geschrieben, 1 entfernt)", out)
        self.assertEqual((self.into / "andere.txt").read_bytes(), b"bleibt")

    def test_json_and_complete_pubspec(self):
        result = json.loads(self.good(self.data("--json")))["result"]
        text = (self.app / "pubspec.yaml").read_text(encoding="utf-8")
        (self.app / "pubspec.yaml").write_text(text + "".join(f"    - {line}\n" for line in result["missing"]),
                                               encoding="utf-8")
        self.assertIn("alle Zeilen stehen schon", self.good(self.data()))

    def test_foreign_folder_is_refused(self):
        (self.into / "alphadata").mkdir()
        (self.into / "alphadata" / "eigene.txt").write_bytes(b"nicht von hier")
        rc, _out, err = self.data()
        self.assertEqual(rc, 2)
        self.assertIn("data.not_ours", err)
        self.assertTrue((self.into / "alphadata" / "eigene.txt").is_file())

    def test_interrupted_copy_goes_on(self):
        folder = self.into / "alphadata" / "books"
        folder.mkdir(parents=True)
        (folder / "main.bin.part").write_bytes(b"halb")
        self.good(self.data())
        self.assertFalse((folder / "main.bin.part").exists())

    def test_stale_source_and_overlap(self):
        main = self.toys.root / "alpha" / "out" / "data" / "alphadata" / "books" / "main.bin"
        main.write_bytes(b"anders")
        rc, _out, err = self.data()
        self.assertEqual(rc, 1)
        self.assertIn("data.stale", err)
        rc, _out, err = self.cli("data", "alpha", "--into", self.toys.root / "alpha" / "out" / "data")
        self.assertEqual(rc, 2)
        self.assertIn("args.into", err)
        rc, _out, err = self.cli("data", "alpha")
        self.assertEqual(rc, 2)

    def test_without_pubspec(self):
        (self.app / "pubspec.yaml").unlink()
        out = self.good(self.data())
        self.assertIn("data.no_pubspec", out)
        self.assertIn("    - engines/alphadata/books/", out)

    def test_links_are_refused(self):
        target = self.toys.tmp / "woanders"
        target.mkdir()
        try:
            (self.into / "alphadata").symlink_to(target, target_is_directory=True)
        except OSError:
            self.skipTest("keine Rechte für Verknüpfungen")
        rc, _out, err = self.data()
        self.assertEqual(rc, 2)
        self.assertIn("data.link", err)
        self.assertEqual(list(target.iterdir()), [])


class CheckApk(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.files = {"a.bin": b"A", "sub/b.bin": b"BB"}
        self.index = datatree.build_index("x", "dir", self.files)
        self.record = {"data": datatree.summary(self.index, datatree.dumps(self.index))}

    def package(self, base="assets/flutter_assets/assets/engines/", change=None, name="app.apk"):
        entries = {f"{base}dir.json": datatree.dumps(self.index).encode(),
                   f"{base}dir/a.bin": b"A", f"{base}dir/sub/b.bin": b"BB"}
        if change:
            change(entries)
        path = self.tmp / name
        with zipfile.ZipFile(path, "w") as archive:
            for member, data in entries.items():
                archive.writestr(member, data)
        return path

    def codes(self, path, key="findings"):
        return [item["code"] for item in apk.check_data(path, self.record)[key]]

    def test_good(self):
        result = apk.check_data(self.package(), self.record)
        self.assertEqual((result["findings"], result["hints"], result["files"]), ([], [], 2))
        aab = self.package("base/assets/flutter_assets/x/", name="app.aab")
        self.assertEqual(apk.check_data(aab, self.record)["findings"], [])
        encoded = self.package("assets/flutter_assets/mein%20ordner/")
        self.assertEqual(apk.check_data(encoded, self.record)["findings"], [])
        self.assertIsNone(apk.check_data(self.package(), {"abis": {}})["index"])

    def test_findings(self):
        base = "assets/flutter_assets/assets/engines/"
        cases = {
            "apk.data_missing": lambda e: e.pop(f"{base}dir/sub/b.bin"),
            "apk.data_hash": lambda e: e.update({f"{base}dir/a.bin": b"X"}),
            "apk.data_index": lambda e: e.update({f"{base}dir.json": b"{kaputt"}),
            "apk.data_duplicate": lambda e: e.update({"assets/flutter_assets/zwei/dir.json": e[f"{base}dir.json"]}),
        }
        for code, change in cases.items():
            self.assertEqual(self.codes(self.package(change=change)), [code])
        self.assertEqual(self.codes(self.package(change=lambda e: e.pop(f"{base}dir.json"))), ["apk.data_missing"])
        message = apk.check_data(self.package(change=cases["apk.data_missing"]), self.record)["findings"][0]["message"]
        self.assertIn("pubspec.yaml", message)
        self.assertIn("sub", message)
        other = datatree.build_index("x", "dir", {"a.bin": b"A"})
        path = self.package(change=lambda e: e.update({f"{base}dir.json": datatree.dumps(other).encode()}))
        self.assertEqual(self.codes(path), ["apk.data_version"])
        self.assertEqual(self.codes(path, "hints"), ["apk.data_extra"])


class CheckApkCommand(ToysCase):
    def test_program_and_data(self):
        self.ready("alpha")
        source = self.toys.root / "alpha" / "out"
        path = self.toys.tmp / "app.apk"
        data = {file.relative_to(source / "data").as_posix(): file.read_bytes()
                for file in (source / "data").rglob("*") if file.is_file()}

        def write(skip=()):
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
                for abi in ("arm64-v8a", "x86_64"):
                    archive.writestr(f"lib/{abi}/libalpha1.so", self.program("alpha", abi).read_bytes())
                for name, content in data.items():
                    if name not in skip:
                        archive.writestr(f"assets/flutter_assets/assets/engines/{name}", content)

        write()
        out = self.good(self.cli("check-apk", "alpha", path, "--release"))
        self.assertIn("Laufzeitdaten 5 Dateien", out)
        write(skip=("alphadata/books/players/a.bin",))
        rc, out, err = self.cli("check-apk", "alpha", path, "--json")
        self.assertEqual(rc, 1, err)
        result = json.loads(out)
        self.assertEqual([item["code"] for item in result["findings"]], ["apk.data_missing"])
        self.assertEqual(result["result"]["data"]["files"], 4)


class Guard(unittest.TestCase):
    def test_never_into_a_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            index = datatree.build_index("x", "dir", {"a": b"1"})
            folder = Path(tmp) / "from"
            datatree._sync(folder / "dir", index, {"a": b"1"}.__getitem__, WriteGuard())
            (folder / "dir.json").write_text(datatree.dumps(index), encoding="utf-8", newline="\n")
            with self.assertRaises(EsError) as caught:
                datatree.copy_into(folder, "dir", Path(tmp) / "cache" / "x", WriteGuard([Path(tmp) / "cache"]))
            self.assertEqual(caught.exception.code, "fs.write_in_cache")
        self.assertTrue(make_elf())


if __name__ == "__main__":
    unittest.main()
