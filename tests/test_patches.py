# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests der Patches: nur auf die Arbeitskopie, LF und CRLF, unabhängig von Git-Einstellungen

import json
import os
import unittest
from pathlib import Path
from unittest import mock

from common import patches
from tests.helpers import git
from tests.toys import PATCH_ONE, PATCH_TWO, ToysCase, sha


class Text(unittest.TestCase):
    def test_touched(self):
        self.assertEqual(patches.touched(PATCH_ONE), ["src/one.cpp"])
        self.assertEqual(patches.touched(PATCH_ONE + PATCH_TWO), ["src/one.cpp", "src/two.cpp"])
        new = ("diff --git a/n.txt b/n.txt\nnew file mode 100644\n--- /dev/null\n+++ b/n.txt\n@@ -0,0 +1,2 @@\n"
               "+--- a/kein.txt\n++++ b/kopf.txt\n")
        self.assertEqual(patches.touched(new), ["n.txt"], "Zeilen im Abschnitt sind keine Köpfe")
        moved = "diff --git a/x b/y\nsimilarity index 100%\nrename from x\nrename to y\n"
        self.assertEqual(patches.touched(moved), ["x", "y"])
        self.assertEqual(patches.touched("nur Text\n"), [])

    def test_crlf_only_in_hunks(self):
        lines = patches.with_crlf(PATCH_TWO).split("\n")
        self.assertIn("--- a/src/two.cpp", lines)
        self.assertIn("@@ -1,3 +1,4 @@", lines)
        self.assertIn(" // zwei\r", lines)
        self.assertIn("+// neu\r", lines)
        self.assertIn(" \r", lines, "eine leere Kontextzeile wird zu Leerzeichen und CRLF")
        self.assertEqual(lines[-1], "")
        mark = "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n\\ No newline at end of file\n+b\n\\ No newline at end of file\n"
        result = patches.with_crlf(mark)
        self.assertIn("-a\r\n\\ No newline at end of file\n+b\r\n\\ No newline", result)


class Apply(ToysCase):
    def tree(self, rel):
        return self.toys.root / ".work" / "alpha" / "tree" / rel

    def store(self, rel):
        return self.toys.root / ".cache" / "alpha" / "src" / rel

    def test_only_the_copy_changes(self):
        out = self.good(self.build("alpha"))
        self.assertIn("Arbeitskopie: 2 Patches, 2 Datei(en) geändert, Baum sha256:", out)
        self.assertEqual(self.tree("src/one.cpp").read_bytes(), b"// eins\nint one() { return 11; }\n\n")
        self.assertEqual(self.tree("src/two.cpp").read_bytes(), b"// zwei\r\n// neu\r\n\r\nint two() { return 2; }\r\n")
        self.assertEqual(self.tree("src/three.cpp").read_bytes(), b"// drei\n")
        self.assertEqual(self.store("src/one.cpp").read_bytes(), b"// eins\nint one() { return 1; }\n\n")
        self.assertIn(b"return 11", self.program("alpha", "x86_64").read_bytes())
        for path in self.tools.calls[0]["sources"]:
            self.assertIn("tree", Path(path).parts)
        self.assertIn(f"-I{(self.toys.root / 'alpha' / 'compat').as_posix()}", self.tools.calls[0]["cflags"])
        self.assertTrue(self.tools.calls[0]["cxx"])
        # zweiter Lauf: Arbeitskopie nachgerechnet, nichts neu
        out = self.good(self.build("alpha"))
        self.assertIn("(nachgerechnet)", out)
        self.assertEqual(out.count("unverändert"), 2)

    def test_record_and_stamp_name_the_patches(self):
        self.ready("alpha")
        record = self.record("alpha")
        pin = self.toys.pin("alpha")
        self.assertEqual([item["sha256"] for item in record["patches"]], [item["sha256"] for item in pin["patches"]])
        self.assertRegex(record["patchedTree"], r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(record["abis"]["x86_64"]["flags"], {"cxx": "-O2 -I<compat>", "ld": "-pie"})
        stamp = json.loads((self.toys.root / ".work" / "alpha" / "x86_64" / "stamp.json").read_text(encoding="utf-8"))
        self.assertEqual(stamp["key"]["patches"]["patches/one.patch"], {"sha256": sha(PATCH_ONE.encode()),
                                                                         "newline": "lf"})
        # der Pin darf die Prüfsumme des gepatchten Baums festhalten
        pin["patchedTree"] = record["patchedTree"]
        self.toys.write_pin("alpha", pin)
        self.good(self.build("alpha"))
        pin["patchedTree"] = "sha256:" + "0" * 64
        self.toys.write_pin("alpha", pin)
        rc, _out, err = self.build("alpha")
        self.assertEqual(rc, 4)
        self.assertIn("patch.tree_mismatch", err)
        self.assertFalse(self.tree("src/one.cpp").exists(), "keine halbe oder falsche Arbeitskopie")

    def test_changed_copy_is_replaced(self):
        self.good(self.build("alpha"))
        self.tree("src/one.cpp").write_bytes(b"// von Hand\n")
        out = self.good(self.build("alpha", "--force"))
        self.assertIn("2 Datei(en) geändert", out)
        self.assertIn(b"return 11", self.tree("src/one.cpp").read_bytes())

    def test_inside_another_git_repo(self):
        """Der Arbeitsordner liegt wie in echt in einem Git-Repo: git apply ließe dort Dateien still aus."""
        git(self.toys.tmp, "init", "--quiet", "repo")
        self.good(self.build("alpha"))
        self.assertIn(b"return 11", self.tree("src/one.cpp").read_bytes())
        self.assertFalse((self.toys.root / ".work" / "alpha" / ".no-git").exists())

    def test_independent_of_git_settings(self):
        config = self.toys.tmp / "gitconfig"
        config.write_text("[core]\n\tautocrlf = true\n\teol = crlf\n[apply]\n\twhitespace = fix\n"
                          "\tignoreWhitespace = change\n", encoding="utf-8")
        self.good(self.build("alpha"))
        wanted = self.tree("src/two.cpp").read_bytes(), self.tree("src/one.cpp").read_bytes()
        environ = {"GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.autocrlf",
                   "GIT_CONFIG_VALUE_0": "true", "GIT_DIR": str(self.toys.cache / "alpha" / "src" / ".git")}
        with mock.patch.dict(os.environ, environ):
            self.good(self.build("alpha", "--force", "--store", self.toys.tmp / "s2", "--work", self.toys.tmp / "w2"))
        tree = self.toys.tmp / "w2" / "alpha" / "tree" / "src"
        self.assertEqual(((tree / "two.cpp").read_bytes(), (tree / "one.cpp").read_bytes()), wanted)

    def test_silent_skip_is_found(self):
        """Meldet git apply Erfolg, ohne etwas zu ändern, ist das ein Fehler."""
        real = patches.proc.run

        def run(cmd, **options):
            if "apply" in cmd:
                return mock.Mock(returncode=0, stdout="", stderr="")
            return real(cmd, **options)

        with mock.patch("common.patches.proc.run", side_effect=run):
            rc, _out, err = self.build("alpha")
        self.assertEqual(rc, 4)
        self.assertIn("aber unverändert: src/one.cpp", err)

    def change_patch(self, text, **meta):
        pin = self.toys.pin("alpha")
        path = self.toys.root / "alpha" / "patches" / "one.patch"
        path.write_bytes(text.encode("utf-8"))
        pin["patches"][0].update(sha256=sha(text.encode("utf-8")), **meta)
        self.toys.write_pin("alpha", pin)
        return self.build("alpha")

    def test_failures(self):
        cases = (
            (PATCH_ONE.replace("return 1;", "return 5;"), "passt nicht auf die Quellen"),
            (PATCH_ONE.replace("src/one.cpp", "../one.cpp"), "unzulässiger Pfad"),
            (PATCH_ONE.replace("src/one.cpp", "src/gibtesnicht.cpp"), "passt nicht auf die Quellen"),
            ("kein Patch\n", "kein Abschnitt 'diff' gefunden"),
            (PATCH_ONE.replace("\n", "\r\n"), "patch.newline"),
        )
        for text, message in cases:
            rc, _out, err = self.change_patch(text)
            self.assertEqual(rc, 4, message)
            self.assertIn(message, err)
        rc, _out, err = self.change_patch(PATCH_ONE, newline="crlf")        # falsches Zeilenende der Quellen
        self.assertEqual(rc, 4)
        self.assertIn("patch.failed", err)
        self.assertEqual(self.store("src/one.cpp").read_bytes(), b"// eins\nint one() { return 1; }\n\n")

    def test_wrong_hash_and_missing_file(self):
        path = self.toys.root / "alpha" / "patches" / "one.patch"
        path.write_bytes(path.read_bytes() + b"\n")
        rc, _out, err = self.build("alpha")
        self.assertEqual(rc, 4)
        self.assertIn("patch.hash", err)
        path.unlink()
        rc, _out, err = self.build("alpha")
        self.assertEqual(rc, 4)
        self.assertIn("patches/one.patch fehlt", err)

    def test_new_and_deleted_files(self):
        text = ("Neu und weg\n\ndiff --git a/src/neu.h b/src/neu.h\nnew file mode 100644\n--- /dev/null\n"
                "+++ b/src/neu.h\n@@ -0,0 +1 @@\n+// neu\ndiff --git a/src/three.cpp b/src/three.cpp\n"
                "deleted file mode 100644\n--- a/src/three.cpp\n+++ /dev/null\n@@ -1 +0,0 @@\n-// drei\n")
        rc, out, err = self.change_patch(text)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.tree("src/neu.h").read_bytes(), b"// neu\n")
        self.assertFalse(self.tree("src/three.cpp").exists())
        self.assertTrue(self.store("src/three.cpp").is_file())

    def test_new_patch_makes_the_program_stale(self):
        self.ready("alpha")
        text = PATCH_ONE.replace("return 11", "return 12")
        rc, out, err = self.change_patch(text)
        self.assertEqual(rc, 0, out + err)
        self.assertNotIn("unverändert", out)
        self.assertIn(b"return 12", self.program("alpha", "x86_64").read_bytes())

    def test_changes_in_extra_file_make_the_program_stale(self):
        self.good(self.build("alpha"))
        (self.toys.root / "alpha" / "compat" / "extra.h").write_bytes(b"// anders\n")
        self.assertNotIn("unverändert", self.good(self.build("alpha")))


class CopyTree(ToysCase):
    def test_go_builds_in_a_copy(self):
        self.good(self.build("gamma"))
        store = self.toys.root / ".cache" / "gamma" / "src"
        self.assertEqual((store / "go.mod").read_bytes(), b"module example.invalid/gamma\n")
        self.assertFalse((store / "go.sum").exists())
        self.assertIn(b"go 1.27.3", (self.go.calls[0]["tree"] / "go.mod").read_bytes())
        # der Bau hat die Arbeitskopie verändert: der nächste Lauf legt sie neu an
        self.assertIn("ohne Patch, 0 Datei(en) geändert", self.good(self.build("gamma", "--force")))


if __name__ == "__main__":
    unittest.main()
