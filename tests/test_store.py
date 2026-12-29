# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests des eigenen Speichers: Tree-Id nachgerechnet, geänderter Speicher, Klon aus dem "Netz"

import json
import shutil
import unittest
from pathlib import Path
from unittest import mock

from common import fetch
from tests.helpers import FakeToolchain, SandboxCase, git, run_cli


class Store(SandboxCase):
    def setUp(self):
        super().setUp()
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        self.src = self.sb.root / ".cache" / "stockfish" / "src"
        self.stamp = json.loads((self.src.parent / "source.json").read_text(encoding="utf-8"))

    def build_from_store(self, *extra):
        with mock.patch("common.toolchain.find_toolchain", return_value=FakeToolchain()):
            return run_cli(["build", "stockfish", "--offline", *extra], self.sb.root)

    def test_tree_id_is_the_git_tree(self):
        self.assertEqual(fetch.tree_id(self.src, self.stamp["executable"]), self.sb.tree)
        self.assertNotEqual(fetch.tree_id(self.src, []), self.sb.tree)          # Ausführbar-Bit zählt
        self.assertNotIn("from", self.stamp)

    def test_changed_file_is_found_and_replaced(self):
        """Eine geänderte Datei im Speicher fällt auf."""
        misc = self.src / "src" / "misc.cpp"
        original = misc.read_bytes()
        misc.write_bytes(original + b"// geaendert\n")
        rc, out, err = self.build_from_store()
        self.assertEqual(rc, 4, out + err)
        self.assertIn("source.tree_mismatch", err)
        rc, out, err = self.build("--force")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("source.store_changed", out)
        self.assertIn("aus dem Cache exportiert", out)
        self.assertEqual(misc.read_bytes(), original)

    def test_added_or_removed_file_is_found(self):
        (self.src / "src" / "extra.cpp").write_bytes(b"// neu\n")
        rc, out, err = self.build_from_store()
        self.assertEqual(rc, 4, out + err)
        (self.src / "src" / "extra.cpp").unlink()
        (self.src / "README.md").unlink()
        rc, out, err = self.build_from_store()
        self.assertEqual(rc, 4, out + err)
        self.assertIn("source.tree_mismatch", err)

    def test_bundle_never_packs_a_changed_store(self):
        misc = self.src / "src" / "misc.cpp"
        original = misc.read_bytes()
        misc.write_bytes(original + b"// geaendert\n")
        self.assertEqual(run_cli(["record", "stockfish"], self.sb.root)[0], 0)
        rc, out, err = run_cli(["source-bundle", "stockfish", "--offline", "--out", self.sb.tmp / "dist"],
                               self.sb.root)
        self.assertEqual(rc, 4, out + err)
        self.assertIn("source.tree_mismatch", err)
        self.assertEqual(list((self.sb.tmp / "dist").glob("*.tar.gz")), [])


class Sums(unittest.TestCase):
    def test_paths_outside_and_unreadable(self):
        import tempfile
        from common.errors import EsError
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "a.txt").write_bytes(b"a")
            sums = base / "SHA256SUMS"
            for name in ("../a.txt", "/etc/passwd", "C:/x", "sub\\a.txt"):
                sums.write_text(f"{'0' * 64}  {name}\n", encoding="utf-8")
                with self.assertRaises(EsError) as caught:
                    fetch.verify_sums(sums, base)
                self.assertIn("ungültiger Pfad", caught.exception.message, name)
            sums.write_bytes(b"\xff\xfe kaputt")
            with self.assertRaises(EsError) as caught:
                fetch.verify_sums(sums, base)
            self.assertEqual((caught.exception.code, caught.exception.rc), ("source.sums_mismatch", 4))


class Network(SandboxCase):
    """Der Weg über das Netz, mit dem Test-Repo als 'entferntem' Repo (file://, also ohne Netz)."""

    def setUp(self):
        super().setUp()
        rc, out, err = self.build()                      # legt das Netz in den Speicher
        self.assertEqual(rc, 0, out + err)
        shutil.rmtree(self.sb.root / ".cache" / "stockfish" / "src")
        (self.sb.root / ".cache" / "stockfish" / "source.json").unlink()
        pin = self.sb.pin
        pin["source"]["url"] = (self.sb.cache / "stockfish" / "src").as_uri()
        self.sb.write_pin(pin)

    def network_build(self):
        with mock.patch("common.toolchain.find_toolchain", return_value=FakeToolchain()):
            return run_cli(["build", "stockfish", "--force"], self.sb.root)

    def test_clone_at_the_pin(self):
        rc, out, err = self.network_build()
        self.assertEqual(rc, 0, out + err)
        self.assertIn("aus dem Netz geklont", out)
        self.assertFalse((self.sb.root / ".work" / "stockfish" / "clone").exists())
        stamp = json.loads((self.sb.root / ".cache" / "stockfish" / "source.json").read_text(encoding="utf-8"))
        self.assertEqual((stamp["commit"], stamp["tree"]), (self.sb.commit, self.sb.tree))
        self.assertIn("scripts/net.sh", stamp["executable"])

    def test_moved_tag(self):
        repo = self.sb.cache / "stockfish" / "src"
        (repo / "src" / "misc.cpp").write_bytes(b"// neuer Stand\n")
        git(repo, "-c", "core.autocrlf=false", "commit", "--quiet", "-am", "neu")
        git(repo, "tag", "-f", "sf_19")
        rc, out, err = self.network_build()
        self.assertEqual(rc, 4, out + err)
        self.assertIn("source.commit_mismatch", err)

    def test_wrong_tree_in_pin(self):
        pin = self.sb.pin
        pin["source"]["tree"] = "0" * 40
        self.sb.write_pin(pin)
        rc, out, err = self.network_build()
        self.assertEqual(rc, 4, out + err)
        self.assertIn("source.tree_mismatch", err)


if __name__ == "__main__":
    unittest.main()
