# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests: der Cache wird nur gelesen (auch .git/index bleibt gleich), Export mit LF

import unittest

from tests.helpers import SandboxCase, git, snapshot


class CacheReadonly(SandboxCase):
    def test_build_offline_leaves_cache_untouched(self):
        self.assertTrue((self.sb.cache / "stockfish" / "src" / ".git" / "index").is_file())
        before = snapshot(self.sb.cache)
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(snapshot(self.sb.cache), before)
        self.assertIn("aus dem Cache exportiert", out)

    def test_export_has_lf_despite_autocrlf(self):
        self.assertEqual(git(self.sb.cache / "stockfish" / "src", "config", "core.autocrlf"), "true")
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        exported = self.sb.root / ".cache" / "stockfish" / "src"
        for name in ("src/Makefile", "src/evaluate.h", "Copying.txt", "scripts/net.sh"):
            self.assertNotIn(b"\r\n", (exported / name).read_bytes(), name)
        stamp = (self.sb.root / ".cache" / "stockfish" / "source.json").read_text(encoding="utf-8")
        self.assertIn("scripts/net.sh", stamp)            # in Git ausführbar, fürs Quellpaket

    def test_out_in_cache_is_refused(self):
        before = snapshot(self.sb.cache)
        rc, out, err = self.build("--out", self.sb.cache / "stockfish" / "jniLibs")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("args.out_in_cache", err)
        rc, out, err = self.build("--store", self.sb.cache / "store")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("fs.write_in_cache", err)
        self.assertEqual(snapshot(self.sb.cache), before)

    def test_wrong_commit(self):
        pin = self.sb.pin
        pin["source"]["commit"] = "0123456789abcdef0123456789abcdef01234567"
        self.sb.write_pin(pin)
        before = snapshot(self.sb.cache)
        rc, out, err = self.build()
        self.assertEqual(rc, 4, out + err)
        self.assertIn("source.commit_mismatch", err)
        self.assertEqual(snapshot(self.sb.cache), before)

    def test_wrong_tree(self):
        pin = self.sb.pin
        pin["source"]["tree"] = "0" * 40
        self.sb.write_pin(pin)
        rc, out, err = self.build()
        self.assertEqual(rc, 4, out + err)
        self.assertIn("source.tree_mismatch", err)

    def test_offline_without_sources(self):
        rc, out, err = self.build("--cache", self.sb.tmp / "leer")
        self.assertEqual(rc, 0, out + err)              # der erste --cache reicht
        rc, out, err = self.build_without_cache()
        self.assertEqual(rc, 0, out + err)              # jetzt aus dem eigenen Speicher

    def build_without_cache(self):
        from unittest import mock

        from tests.helpers import FakeToolchain, run_cli
        with mock.patch("common.toolchain.find_toolchain", return_value=FakeToolchain()):
            return run_cli(["build", "stockfish", "--offline"], self.sb.root)


if __name__ == "__main__":
    unittest.main()
