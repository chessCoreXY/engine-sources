# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests: die Flags des Rezepts sind genau die des Baubelegs (Bedingung für Byte-Gleichheit)

import json
import tempfile
import unittest
from pathlib import Path

from common import registry
from tests.helpers import FIXTURES, ROOT


class FlagsTest(unittest.TestCase):
    def setUp(self):
        self.recipe = registry.load(ROOT, "stockfish")

    def test_flags_equal_reference(self):
        reference = json.loads((FIXTURES / "flags_reference.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(reference), sorted(self.recipe.abis))
        for abi, flags in reference.items():
            mine = self.recipe.flags(abi)
            self.assertEqual(" ".join(mine["cxx"]), flags["cxx"], abi)
            self.assertEqual(" ".join(mine["ld"]), flags["ld"], abi)

    def test_git_defines_only_for_misc(self):
        self.assertEqual(self.recipe.defines(), ["-DGIT_SHA=edb0d9db", "-DGIT_DATE=20260905"])
        with tempfile.TemporaryDirectory() as tmp:
            makefile = Path(tmp) / "src" / "Makefile"
            makefile.parent.mkdir()
            makefile.write_text("SRCS = a.cpp misc.cpp \\\n\tnnue/b.cpp\n", encoding="utf-8")
            sources = self.recipe.sources(tmp)
        self.assertEqual([(path.name, extra) for path, extra in sources],
                         [("a.cpp", []), ("misc.cpp", self.recipe.defines()), ("b.cpp", [])])

    def test_stamp_key_changes_with_flags_and_pin(self):
        key = self.recipe.stamp_key("x86_64")
        self.assertNotEqual(key, self.recipe.stamp_key("arm64-v8a"))
        self.assertEqual(key["source"]["commit"], "edb0d9db6731067ec50ce619ff372b463bc4dd5d")
        self.assertEqual(key["ndk"], "30.0.16248370")
        self.assertEqual(key["api"], 24)


if __name__ == "__main__":
    unittest.main()
