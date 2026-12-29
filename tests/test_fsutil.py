# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests der Schreibsperre unter --cache und der Suche nach lokalen Pfaden im Programm

import os
import tempfile
import unittest
from pathlib import Path

from common.errors import EsError
from common.fsutil import WriteGuard, find_paths, is_inside


class GuardTest(unittest.TestCase):
    def test_write_in_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "Cache"
            guard = WriteGuard([cache])
            for path in (cache, cache / "a" / "b.txt"):
                with self.assertRaises(EsError) as caught:
                    guard.write_text(path, "x")
                self.assertEqual((caught.exception.code, caught.exception.rc), ("fs.write_in_cache", 2))
            guard.write_text(Path(tmp) / "neben" / "c.txt", "ok")
            self.assertEqual((Path(tmp) / "neben" / "c.txt").read_text(), "ok")
            self.assertFalse(list((Path(tmp) / "neben").glob("*.part")))
            self.assertTrue(is_inside(cache / "x", cache))
            self.assertFalse(is_inside(Path(tmp) / "Cache2", cache))

    def test_other_spelling_and_links(self):
        """Auf Dateisystemen ohne Groß-/Kleinschreibung (Windows, macOS) ist cache/x dasselbe wie Cache/x; auf den
        anderen (Linux) ist es ein anderer Ordner. Eine Verknüpfung in den Cache gilt als Cache."""
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "Cache"
            (cache / "sub").mkdir(parents=True)
            guard = WriteGuard([cache])
            other = Path(tmp) / "cache"
            if other.exists():                              # Dateisystem ohne Groß-/Kleinschreibung
                for path in (other / "x", Path(tmp) / "CACHE" / "sub" / "y"):
                    with self.assertRaises(EsError):
                        guard.write_text(path, "x")
            else:
                guard.write_text(other / "x", "ok")
                self.assertTrue((other / "x").is_file())
            link = Path(tmp) / "verweis"
            try:
                os.symlink(cache, link, target_is_directory=True)
            except (OSError, NotImplementedError):
                return                                      # Windows ohne Recht für Verknüpfungen
            with self.assertRaises(EsError):
                guard.write_text(link / "sub" / "z", "x")


class PathLeakTest(unittest.TestCase):
    def test_finds_paths_but_not_inside_embedded_data(self):
        work = Path("E:/beispiel/work")
        net = b"E:\\zufall\\" * 50
        data = b"\x7fELF code " + net + b" more code"
        self.assertEqual(find_paths(data, [work], exclude=[net]), [])
        leaked = data + b" E:\\beispiel\\work\\obj\\a.o "
        hits = find_paths(leaked, [work], exclude=[net])
        self.assertIn("e:\\beispiel\\work", hits)
        self.assertIn("\\src\\", find_paths(b"x \\src\\misc.cpp", [work]))


if __name__ == "__main__":
    unittest.main()
