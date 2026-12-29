# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests des Quellpakets: deterministisch, SHA256SUMS, Layout, Nachbau aus dem Paket, --release

import hashlib
import json
import os
import tarfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import FakeToolchain, SandboxCase, git, run_cli


class Bundle(SandboxCase):
    def setUp(self):
        super().setUp()
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        rc, out, err = run_cli(["record", "stockfish"], self.sb.root)
        self.assertEqual(rc, 0, out + err)

    def bundle(self, out, *extra):
        if "--release" in extra and "--source-url" not in extra:     # --release verlangt den Ort des Pakets
            extra = (*extra, "--source-url", "https://example.org/{bundle}.tar.gz")
        return run_cli(["source-bundle", "stockfish", "--offline", "--label", "test-1.0", "--out", out, *extra],
                       self.sb.root)

    def archive(self, out):
        return next(Path(out).glob("*.tar.gz"))

    def test_deterministic_and_complete(self):
        first, second = self.sb.tmp / "dist1", self.sb.tmp / "dist2"
        for out in (first, second):
            rc, text, err = self.bundle(out)
            self.assertEqual(rc, 0, text + err)
        a, b = self.archive(first), self.archive(second)
        self.assertEqual(a.name, f"stockfish-sf_19-{self.sb.commit[:8]}-test-1.0.tar.gz")
        self.assertEqual(hashlib.sha256(a.read_bytes()).hexdigest(), hashlib.sha256(b.read_bytes()).hexdigest())
        sha_line = (first / f"{a.name}.sha256").read_text(encoding="utf-8")
        self.assertEqual(sha_line, f"{hashlib.sha256(a.read_bytes()).hexdigest()}  {a.name}\n")
        raw = a.read_bytes()
        self.assertEqual(raw[3] & 0x08, 0, "gzip-Kopf ohne Dateinamen")
        self.assertEqual(int.from_bytes(raw[4:8], "little"), self.sb.time)
        top = a.name[:-len(".tar.gz")]
        with tarfile.open(a) as tar:
            members = tar.getmembers()
            names = [member.name for member in members]
            self.assertEqual(names, sorted(names))
            for member in members:
                self.assertEqual((member.mtime, member.uid, member.gid, member.uname, member.gname),
                                 (self.sb.time, 0, 0, "", ""), member.name)
            files = {member.name[len(top) + 1:]: tar.extractfile(member).read() for member in members
                     if member.isfile()}
            modes = {member.name[len(top) + 1:]: member.mode for member in members if member.isfile()}
        for wanted in ("COPYING", "NOTICE", "BUILD.md", "record.json", "SHA256SUMS", "LICENSES/MIT.txt",
                       "LICENSES/CC0-1.0.txt", "store/stockfish/src/src/Makefile", "store/stockfish/source.json",
                       f"store/stockfish/nets/{self.sb.net_name}", "engine-sources/es.py",
                       "engine-sources/common/cli.py", "engine-sources/stockfish/recipe.py",
                       "engine-sources/stockfish/pin.json"):
            self.assertIn(wanted, files)
        self.assertFalse([name for name in files if name.startswith("engine-sources/stockfish/out/")])
        self.assertFalse([name for name in files if "__pycache__" in name])
        self.assertEqual(files["COPYING"], (self.sb.root / "stockfish" / "licenses" / "GPL-3.0.txt").read_bytes())
        self.assertEqual(modes["store/stockfish/src/scripts/net.sh"], 0o755)
        sums = files["SHA256SUMS"].decode().splitlines()
        self.assertEqual(len(sums), len(files) - 1)
        for line in sums:
            digest, name = line.split("  ", 1)
            self.assertEqual(hashlib.sha256(files[name]).hexdigest(), digest, name)
        self.assertIn("Nicht verbunden mit dem Stockfish-Projekt.".encode(), files["NOTICE"])
        self.assertIn(b"Not affiliated with the Stockfish project.", files["NOTICE"])
        self.assertNotIn(b"<!-- es:expected -->", files["BUILD.md"])
        record = json.loads(files["record.json"])
        for abi, item in record["abis"].items():
            self.assertIn(item["sha256"].encode(), files["BUILD.md"], abi)

    def test_build_from_extracted_bundle(self):
        out = self.sb.tmp / "dist"
        self.assertEqual(self.bundle(out)[0], 0)
        unpacked = self.sb.tmp / "unpacked"
        with tarfile.open(self.archive(out)) as tar:
            tar.extractall(unpacked, filter="data")
        top = next(unpacked.iterdir())
        tools = FakeToolchain()
        here = os.getcwd()
        os.chdir(top)                                   # wie in BUILD.md: relative Pfade im entpackten Ordner
        self.addCleanup(os.chdir, here)

        def rebuild():
            with mock.patch("common.toolchain.find_toolchain", return_value=tools):
                return run_cli(["build", "stockfish", "--store", "store", "--offline", "--out", "out/jniLibs",
                                "--work", "work"], Path("engine-sources"))

        rc, text, err = rebuild()
        self.assertEqual(rc, 0, text + err)
        self.assertIn("SHA256SUMS:", text)
        self.assertTrue((top / "out" / "jniLibs" / "x86_64" / "libstockfish.so").is_file())
        changed = top / "store" / "stockfish" / "src" / "src" / "misc.cpp"
        changed.write_bytes(changed.read_bytes() + b"// changed\n")
        rc, text, err = rebuild()
        self.assertEqual(rc, 4, text + err)
        self.assertIn("source.sums_mismatch", err)

    def test_release_needs_committed_recipe(self):
        out = self.sb.tmp / "dist"
        rc, text, err = self.bundle(out, "--release")
        self.assertEqual(rc, 1, text + err)                 # kein Git: gilt als nicht committet
        self.assertIn("bundle.recipe_dirty", err)
        git(self.sb.root.parent, "init", "--quiet", self.sb.root.name)
        git(self.sb.root, "add", "-A")
        git(self.sb.root, "commit", "--quiet", "-m", "Rezept")
        self.assertEqual(run_cli(["record", "stockfish"], self.sb.root)[0], 0)
        rc, text, err = self.bundle(out, "--release")
        self.assertEqual(rc, 0, text + err)
        recipe = self.sb.root / "stockfish" / "recipe.py"
        recipe.write_text(recipe.read_text(encoding="utf-8") + "\n# Änderung\n", encoding="utf-8")
        rc, text, err = self.bundle(out, "--release")
        self.assertEqual(rc, 1, text + err)
        self.assertIn("bundle.recipe_dirty", err)

    def commit_recipe(self):
        git(self.sb.root.parent, "init", "--quiet", self.sb.root.name)
        git(self.sb.root, "add", "-A")
        git(self.sb.root, "commit", "--quiet", "-m", "Rezept")
        rc, text, err = run_cli(["record", "stockfish"], self.sb.root)
        self.assertEqual(rc, 0, text + err)

    def test_stale_record_is_a_hint_without_release(self):
        """Ohne --release sagten notice und source-bundle nicht, dass der Beleg nicht zum
        committeten Rezept passt (etwa nach einem Commit an common/), obwohl --release genau daran scheitert."""
        self.commit_recipe()
        notice_args = ["notice", "stockfish", "--source-url", "https://example.org/sf.tar.gz"]
        rc, text, err = run_cli(notice_args, self.sb.root)
        self.assertEqual((rc, err), (0, ""), "Beleg passt: kein Hinweis")
        rc, text, err = self.bundle(self.sb.tmp / "dist1")
        self.assertEqual(rc, 0, text + err)
        self.assertNotIn("recipe_dirty", text + err)
        cli = self.sb.root / "common" / "cli.py"
        cli.write_text(cli.read_text(encoding="utf-8") + "\n# Änderung\n", encoding="utf-8")
        git(self.sb.root, "commit", "--quiet", "-am", "Werkzeug")
        rc, text, err = run_cli(notice_args, self.sb.root)
        self.assertEqual(rc, 0, text + err)
        self.assertIn("   Hinweis notice.recipe_dirty: stockfish: --release verlangt ein committetes Rezept", err)
        self.assertIn("(nur eine Probe; --release verweigert das)", err)
        self.assertNotIn("recipe_dirty", text, "das Dokument bleibt ohne Hinweis")
        rc, text, err = run_cli([*notice_args, "--release"], self.sb.root)
        self.assertEqual(rc, 1, text + err)
        self.assertIn("notice.recipe_dirty", err)
        rc, text, err = self.bundle(self.sb.tmp / "dist2")
        self.assertEqual(rc, 0, text + err)
        self.assertEqual(text.count("Hinweis bundle.recipe_dirty"), 1, text)
        self.assertEqual(run_cli(["record", "stockfish"], self.sb.root)[0], 0)
        rc, text, err = run_cli(notice_args, self.sb.root)
        self.assertEqual((rc, err), (0, ""), "neuer Beleg: kein Hinweis")

    def members(self, out):
        with tarfile.open(self.archive(out)) as tar:
            return {member.name.split("/", 1)[1]: (tar.extractfile(member).read() if member.isfile() else None)
                    for member in tar.getmembers() if "/" in member.name}

    def test_release_survives_a_record_commit(self):
        """Ein Commit, der nur einen Beleg unter records/ hinzufügt, verhindert --release nicht;
        nicht committete Belege kommen nicht ins Paket."""
        self.commit_recipe()
        records = self.sb.root / "stockfish" / "records"
        records.mkdir(exist_ok=True)
        (records / "tag-r1.json").write_text('{"tag": 1}\n', encoding="utf-8")
        git(self.sb.root, "add", "stockfish/records/tag-r1.json")
        git(self.sb.root, "commit", "--quiet", "-m", "Beleg")
        (records / "neu.json").write_text('{"nicht": "committet"}\n', encoding="utf-8")
        out = self.sb.tmp / "dist"
        rc, text, err = self.bundle(out, "--release")
        self.assertEqual(rc, 0, text + err)
        self.assertIn("bundle.untracked_skipped", text)
        files = self.members(out)
        self.assertIn("engine-sources/stockfish/records/tag-r1.json", files)
        self.assertNotIn("engine-sources/stockfish/records/neu.json", files)

    def test_release_packs_only_tracked_files(self):
        """Ignorierte Dateien (globale Ignore-Liste, .swp) kommen bei --release nicht mit."""
        self.commit_recipe()
        exclude = self.sb.root / ".git" / "info" / "exclude"
        exclude.parent.mkdir(exist_ok=True)
        old = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
        exclude.write_text(old + "*.swp\n", encoding="utf-8")
        (self.sb.root / "common" / ".cli.py.swp").write_bytes(b"editor")
        out, plain = self.sb.tmp / "dist", self.sb.tmp / "plain"
        rc, text, err = self.bundle(out, "--release")
        self.assertEqual(rc, 0, text + err)
        self.assertNotIn("engine-sources/common/.cli.py.swp", self.members(out))
        self.assertEqual(self.bundle(plain)[0], 0)
        self.assertIn("engine-sources/common/.cli.py.swp", self.members(plain))   # ohne --release: Arbeitsbaum

    def test_release_checks_licence_reuse_not_readme(self):
        """Ein committetes README.md (eine Zeile je Engine) und <engine>/tests/
        gehören nicht zur Kennung des Rezepts, LICENSE und REUSE.toml schon. Ein nicht committetes README.md hält
        --release auf: Ins Paket kommt nur Committetes."""
        self.commit_recipe()
        readme = self.sb.root / "README.md"
        readme.write_text(readme.read_text(encoding="utf-8") + "\nÄnderung\n", encoding="utf-8")
        out = self.sb.tmp / "dist"
        rc, text, err = self.bundle(out, "--release")
        self.assertEqual(rc, 1, text + err)
        self.assertIn("bundle.recipe_dirty", err)
        git(self.sb.root, "commit", "--quiet", "-am", "README")
        tests = self.sb.root / "stockfish" / "tests"
        tests.mkdir()
        (tests / "test_neu.py").write_text("# Test\n", encoding="utf-8")
        rc, text, err = self.bundle(out, "--release")      # derselbe Beleg wie vor dem Commit des README
        self.assertEqual(rc, 0, text + err)
        files = self.members(out)
        self.assertEqual(files["engine-sources/README.md"], readme.read_bytes())
        self.assertFalse([name for name in files if "/tests/" in name])
        for name in ("LICENSE", "REUSE.toml"):
            path = self.sb.root / name
            before = path.read_bytes()
            path.write_bytes(before + b"\n")
            rc, text, err = self.bundle(self.sb.tmp / "dist2", "--release")
            self.assertEqual(rc, 1, name)
            self.assertIn("bundle.recipe_dirty", err)
            path.write_bytes(before)

    def test_release_needs_source_url(self):
        """Ohne --source-url nennte NOTICE nur den Dateinamen."""
        rc, text, err = run_cli(["source-bundle", "stockfish", "--offline", "--label", "x", "--out",
                                 self.sb.tmp / "dist", "--release"], self.sb.root)
        self.assertEqual(rc, 2, text + err)
        self.assertIn("args.source_url", err)

    def test_release_with_a_broken_url(self):
        """--source-url, die sich nicht zerlegen lässt, ist ein Aufruf-Fehler (2), nicht 70."""
        out = self.sb.tmp / "dist"
        rc, text, err = self.bundle(out, "--source-url", "https://[bad/s.tgz", "--release")
        self.assertEqual(rc, 2, text + err)
        self.assertIn("args.source_url", err)
        self.assertFalse(out.exists())

    def test_release_refuses_placeholders_first(self):
        """--release lehnt < oder > in --source-url und --contact ab, bevor Rezept und Quellen geprüft werden (ohne
        Git hieße es sonst bundle.recipe_dirty)."""
        out = self.sb.tmp / "dist"
        for extra in (["--source-url", "https://github.com/<besitzer>/<repo>/releases/download/x/y.tar.gz"],
                      ["--source-url", "https://example.org/y.tar.gz", "--contact", "<kontakt>"]):
            rc, text, err = self.bundle(out, *extra, "--release")
            self.assertEqual(rc, 2, text + err)
            self.assertIn("args.placeholder", err)
        self.assertFalse(out.exists())
        rc, text, err = self.bundle(out, "--source-url", "https://example.invalid/<datei>")
        self.assertEqual(rc, 0, text + err)                 # ohne --release: lokale Probe

    def test_options_and_contents(self):
        rc, text, err = self.bundle(self.sb.tmp / "dist", "--label", "a b")
        self.assertEqual(rc, 2, text + err)
        self.assertIn("args.label", err)
        rc, text, err = run_cli(["source-bundle", "stockfish", "--offline", "--cache", self.sb.cache,
                                 "--out", self.sb.cache / "dist"], self.sb.root)
        self.assertEqual(rc, 2, text + err)
        self.assertIn("args.out_in_cache", err)
        url = "https://example.invalid/releases/download/app-1.0/stockfish.tar.gz"
        out = self.sb.tmp / "dist"
        rc, text, err = self.bundle(out, "--source-url", url, "--contact", "kontakt@example.invalid")
        self.assertEqual(rc, 0, text + err)
        self.assertIn("erzeugt mit Python", text)
        files = self.members(out)
        self.assertIn(url.encode(), files["NOTICE"])
        self.assertIn(b"kontakt@example.invalid", files["NOTICE"])
        self.assertIn(b"store/stockfish/src/AUTHORS", files["NOTICE"])
        stamp = json.loads(files["store/stockfish/source.json"])
        self.assertNotIn("from", stamp)                     # gleiches Paket, ob aus Cache oder Netz
        self.assertEqual(stamp["tree"], self.sb.tree)
        rc, text, err = self.bundle(self.sb.tmp / "ohne-url")
        self.assertIn("bundle.no_source_url", text)


if __name__ == "__main__":
    unittest.main()
