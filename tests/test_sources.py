# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests der Quellarten: Git-Commit ohne Tag, Zip (sha256, Baum, sicheres Auspacken), Pin-Schema

import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from common import archive, fetch, filelist, pins
from common.errors import EsError
from common.fsutil import WriteGuard
from tests.helpers import git, snapshot
from tests.toys import ToysCase, sha, zip_bytes

BACKSLASH = chr(92)


class CommitSource(ToysCase):
    def test_from_cache(self):
        before = snapshot(self.toys.cache)
        out = self.good(self.build("delta"))
        self.assertIn("aus dem Cache exportiert (git archive), HEAD", out)
        self.assertEqual(snapshot(self.toys.cache), before)
        self.good(self.cli("record", "delta"))
        record = self.record("delta")
        self.assertEqual(set(record["source"]), {"url", "ref", "commit", "date", "tree"})
        self.assertEqual(record["source"]["tree"], self.toys.pin("delta")["source"]["tree"])
        self.assertEqual(record["toolchain"]["cmake"], "3.22.1")
        self.assertNotIn("patches", record)
        call = self.cmake.calls[0]
        self.assertIn("-DANDROID_ABI=arm64-v8a", call["options"])
        src = (self.toys.root / ".cache" / "delta" / "src").as_posix()
        self.assertIn(f"-DCMAKE_CXX_FLAGS=-ffile-prefix-map={src}=delta", call["options"])
        self.assertIn("<src>", record["abis"]["x86_64"]["flags"]["cmake"])      # kein lokaler Pfad im Beleg

    def test_from_network_by_commit(self):
        """Der Weg über das Netz (file://): genau dieser Commit, auch wenn der Zweig weiter ist."""
        repo = self.toys.cache / "delta" / "src"
        (repo / "CMakeLists.txt").write_bytes(b"project(neu)\n")
        git(repo, "-c", "core.autocrlf=false", "commit", "--quiet", "-am", "neuer Stand")
        out = self.good(self.cli("build", "delta"))
        self.assertIn("   hole file://", out)
        self.assertIn("aus dem Netz geklont, HEAD", out)
        self.assertEqual((self.toys.root / ".cache" / "delta" / "src" / "CMakeLists.txt").read_bytes(),
                         b"project(delta)\n")
        self.assertFalse((self.toys.root / ".work" / "delta" / "clone").exists())

    def test_commit_not_in_any_branch(self):
        pin = self.toys.pin("delta")
        pin["source"]["commit"] = "0123456789abcdef0123456789abcdef01234567"
        self.toys.write_pin("delta", pin)
        rc, _out, err = self.cli("build", "delta")
        self.assertEqual(rc, 4)
        self.assertIn("source.commit_mismatch", err)

    def test_fallback_without_single_commits(self):
        """Ein Server, der einzelne Commits nicht hergibt: alle Zweige holen."""
        real = fetch.proc.run
        seen = []

        def run(cmd, **options):
            if "--depth" in cmd and "fetch" in cmd:
                seen.append(cmd)
                return mock.Mock(returncode=128, stdout="", stderr="unadvertised object")
            return real(cmd, **options)

        with mock.patch("common.fetch.proc.run", side_effect=run):
            self.good(self.cli("build", "delta"))
        self.assertEqual(len(seen), 1)


class ZipSource(ToysCase):
    def test_from_cache_and_store(self):
        before = snapshot(self.toys.cache)
        out = self.good(self.build("beta"))
        self.assertIn("aus dem Cache kopiert, beta-v1.zip (sha256 geprüft)", out)
        self.assertIn("ausgepackt, V1.0 (beta-v1, Baum geprüft)", out)
        self.assertEqual(snapshot(self.toys.cache), before)
        self.assertFalse(self.tools.calls[0]["cxx"], "C statt C++")
        stamp = json.loads((self.toys.root / ".cache" / "beta" / "source.json").read_text(encoding="utf-8"))
        self.assertEqual(stamp["executable"], ["source/make.sh"])
        out = self.good(self.cli("build", "beta", "--offline"))
        self.assertIn("Speicher, beta-v1.zip (sha256 geprüft)", out)
        self.assertIn("Speicher, V1.0 (Baum nachgerechnet)", out)
        self.assertEqual(out.count("unverändert"), 2)
        self.good(self.cli("record", "beta"))
        source = self.record("beta")["source"]
        self.assertEqual(source["kind"], "zip")
        self.assertEqual(source["sha256"], self.toys.pin("beta")["source"]["sha256"])
        self.assertNotIn("commit", source)

    def test_changed_store_is_found(self):
        self.good(self.build("beta"))
        main = self.toys.root / ".cache" / "beta" / "src" / "source" / "main.c"
        original = main.read_bytes()
        main.write_bytes(b"// geaendert\n")
        out = self.good(self.cli("build", "beta", "--offline"))         # das Archiv im Speicher stimmt ja
        self.assertIn("source.store_changed", out)
        self.assertEqual(main.read_bytes(), original)
        (main.parent / "neu.c").write_bytes(b"x")
        self.assertIn("source.store_changed", self.good(self.cli("build", "beta", "--offline")))
        self.assertFalse((main.parent / "neu.c").exists())

    def test_wrong_archive(self):
        path = self.toys.cache / "beta" / "beta-v1.zip"
        path.write_bytes(path.read_bytes() + b"x")
        rc, out, err = self.build("beta")
        self.assertEqual(rc, 4, out + err)
        self.assertIn("source.archive_hash", out)
        self.assertIn("source.offline_missing", err)

    def test_changed_archive_in_store(self):
        self.good(self.build("beta"))
        stored = self.toys.root / ".cache" / "beta" / "beta-v1.zip"
        stored.write_bytes(stored.read_bytes() + b"x")
        self.assertIn("source.store_changed", self.good(self.build("beta")))
        self.assertEqual(stored.read_bytes(), (self.toys.cache / "beta" / "beta-v1.zip").read_bytes())

    def test_wrong_tree_in_pin(self):
        pin = self.toys.pin("beta")
        real = pin["source"]["tree"]
        pin["source"]["tree"] = "sha256:" + "0" * 64
        self.toys.write_pin("beta", pin)
        rc, _out, err = self.build("beta")
        self.assertEqual(rc, 4)
        self.assertIn("source.tree_mismatch", err)
        self.assertIn(real, err, "die Meldung nennt den echten Wert (so kommt er beim ersten Mal in den Pin)")

    def test_download(self):
        """Ohne Cache kommt das Archiv aus dem Netz (urlopen als Mock), gegen Größe und sha256 des Pins."""
        data = (self.toys.cache / "beta" / "beta-v1.zip").read_bytes()
        import io
        with mock.patch("urllib.request.urlopen", side_effect=lambda request, timeout: io.BytesIO(data)) as opened:
            out = self.good(self.cli("build", "beta"))
        self.assertIn("lade https://example.org/downloads/beta-v1.zip", out)
        self.assertEqual(opened.call_count, 1)


class SafeZip(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def extract(self, entries, root="r"):
        path = self.tmp / "a.zip"
        path.write_bytes(entries if isinstance(entries, bytes) else zip_bytes(entries))
        return archive.extract(path, root, self.tmp / "out", WriteGuard())

    def test_good(self):
        self.assertEqual(self.extract([("r/", b"", 0o40755), ("r/a.txt", b"a", 0o100644), ("r/b/c.sh", b"c", 0o100755)]),
                         ["b/c.sh"])
        self.assertEqual(filelist.walk(self.tmp / "out"), ["a.txt", "b/c.sh"])
        self.assertEqual(self.extract([("x.txt", b"a", 0o100644)], root=""), [])

    def test_bad_entries(self):
        good = ("r/a.txt", b"a", 0o100644)
        cases = {
            "nach außen": [good, ("r/../../evil.txt", b"x", 0o100644)],
            "absolut": [good, ("/evil.txt", b"x", 0o100644)],
            "Laufwerk": [good, ("C:/evil.txt", b"x", 0o100644)],
            "Verknüpfung": [good, ("r/link", b"/etc/passwd", 0o120777)],
            "Gerätedatei": [good, ("r/dev", b"", 0o020666)],
            "außerhalb der Wurzel": [good, ("other/a.txt", b"x", 0o100644)],
            "Wurzel als Präfix": [good, ("rr/a.txt", b"x", 0o100644)],
            "Groß und klein": [good, ("r/A.TXT", b"x", 0o100644)],
            "Datei und Ordner": [good, ("r/a.txt/b", b"x", 0o100644)],
            "nicht ASCII": [good, ("r/ä.txt", b"x", 0o100644)],
            "reservierter Name": [good, ("r/aux.c", b"x", 0o100644)],
            "Punkt am Ende": [good, ("r/x./y", b"x", 0o100644)],
            "leer": [("r/", b"", 0o40755)],
        }
        for what, entries in cases.items():
            with self.subTest(what), self.assertRaises(EsError) as caught:
                self.extract(entries)
            self.assertEqual((caught.exception.code, caught.exception.rc), ("source.zip", 4), what)
            self.assertFalse((self.tmp / "out").exists(), what)
            self.assertFalse((self.tmp / "out.part").exists(), what)
        self.assertEqual(sorted(path.name for path in self.tmp.iterdir()), ["a.zip"])

    def test_backslash(self):
        self.assertIsNotNone(archive.name_problem(f"r{BACKSLASH}a.txt"))
        self.assertIsNotNone(archive.name_problem("r/\x01"))
        self.assertIsNone(archive.name_problem("r/switch cover.odg"))

    def test_limits_and_broken(self):
        with mock.patch.object(archive, "MAX_FILES", 1), self.assertRaises(EsError):
            self.extract([("r/a", b"a", 0o100644), ("r/b", b"b", 0o100644)])
        with mock.patch.object(archive, "MAX_BYTES", 3), self.assertRaises(EsError):
            self.extract([("r/a", b"aaaa", 0o100644)])
        with self.assertRaises(EsError) as caught:
            self.extract(b"PK kein Zip")
        self.assertEqual(caught.exception.code, "source.zip")
        data = bytearray(zip_bytes([("r/a", b"aaaaaaaaaaaaaaaaaaaa", 0o100644)]))
        data[data.index(b"aaaaaaaaaaaaaaaaaaaa")] ^= 1                  # CRC falsch
        with self.assertRaises(EsError):
            self.extract(bytes(data))
        self.assertFalse((self.tmp / "out.part").exists())

    def test_duplicate(self):
        path = self.tmp / "a.zip"
        with self.assertWarns(UserWarning), zipfile.ZipFile(path, "w") as packed:
            packed.writestr("r/a", b"1")
            packed.writestr("r/a", b"2")
        with self.assertRaises(EsError):
            archive.extract(path, "r", self.tmp / "out", WriteGuard())


class FileList(unittest.TestCase):
    def test_rule_is_the_contract(self):
        entries = [{"path": "b", "size": 1, "sha256": "bb"}, {"path": "a/x", "size": 12, "sha256": "aa"}]
        self.assertEqual(filelist.version(entries), sha(b"a/x\x0012\x00aa\nb\x001\x00bb\n"))
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Z").write_bytes(b"1")
            (Path(tmp) / "a").write_bytes(b"2")
            (Path(tmp) / "a-b").mkdir()
            (Path(tmp) / "a-b" / "c").write_bytes(b"3")
            (Path(tmp) / "leer").mkdir()
            self.assertEqual(filelist.walk(tmp), ["Z", "a", "a-b/c"])       # Codepunkte: Großbuchstaben zuerst


class PinSchema(ToysCase):
    def test_toys_fit(self):
        for name in ("alpha", "beta", "gamma", "delta"):
            self.assertEqual(pins.problems(self.toys.pin(name), self.toys.root / name), [], name)

    def test_problems(self):
        pin = self.toys.pin("alpha")
        pin["source"].update(commit="abc", refKind="branch", date="gestern")
        pin["patches"][0]["newline"] = "cr"
        del pin["patches"][1]["note"]["en"]
        pin["components"][0]["modified"] = False
        pin["data"]["dir"] = "../x"
        pin["binary"] = "Alpha 1"
        text = " | ".join(pins.problems(pin, self.toys.root / "alpha"))
        for part in ("source.commit", "refKind", "source.date", "patches[0].newline", "patches[1].note",
                     "modified muss true sein", "data.dir", "binary"):
            self.assertIn(part, text)
        self.toys.write_pin("alpha", pin)
        rc, _out, err = self.build("alpha")
        self.assertEqual(rc, 4)
        self.assertIn("pin.invalid", err)

    def test_relative(self):
        for good in ("a", "a/b.txt", ".hidden/x"):
            self.assertTrue(pins.relative(good), good)
        for bad in ("", "/a", "a//b", "../a", "a/../b", "a/./b", "C:/a", f"a{BACKSLASH}b", "a/", None, 3):
            self.assertFalse(pins.relative(bad), bad)

    def test_labels(self):
        from common import bundle, registry
        names = {name: bundle.bundle_name(registry.load(self.toys.root, name), "app-1") for name in ("alpha", "beta")}
        commit = self.toys.pin("alpha")["source"]["commit"]
        self.assertEqual(names["alpha"], f"alpha-2026-01-02-{commit[:8]}-app-1")
        self.assertEqual(names["beta"], f"beta-V1.0-{self.toys.pin('beta')['source']['sha256'][:8]}-app-1")

    def test_store_survives_removed_cache(self):
        self.good(self.build("alpha"))
        shutil.rmtree(self.toys.cache, onexc=lambda func, path, _error: (Path(path).chmod(0o700), func(path)))
        self.assertIn("Tree nachgerechnet", self.good(self.cli("build", "alpha", "--offline")))


if __name__ == "__main__":
    unittest.main()
