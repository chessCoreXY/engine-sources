# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests der Registry: jeder Ordner mit recipe.py ist eine Engine; Programmname im README

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from common import pins, registry
from common.errors import EsError
from tests.helpers import ROOT

RECIPE = "class Recipe:\n    def __init__(self, folder):\n        self.folder = folder\n"


class RegistryTest(unittest.TestCase):
    def test_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("alpha", "beta"):
                (root / name).mkdir()
                (root / name / "recipe.py").write_text(RECIPE, encoding="utf-8")
            (root / "common").mkdir()
            (root / ".hidden").mkdir()
            (root / ".hidden" / "recipe.py").write_text(RECIPE, encoding="utf-8")
            self.assertEqual(registry.engines(root), ["alpha", "beta"])
            self.assertEqual(registry.load(root, "beta").folder, root / "beta")
            shutil.rmtree(root / "beta")
            self.assertEqual(registry.engines(root), ["alpha"])
            with self.assertRaises(EsError) as caught:
                registry.load(root, "beta")
            self.assertEqual((caught.exception.code, caught.exception.rc), ("args.unknown_engine", 2))
            self.assertIn("alpha", caught.exception.message)

    def test_real_repo(self):
        engines = registry.engines(ROOT)
        self.assertIn("stockfish", engines)
        common = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "common").glob("*.py")).lower()
        for name in engines:
            recipe = registry.load(ROOT, name)
            for word in {name, recipe.binary}:
                self.assertNotIn(word, common, f"common/ kennt keine Engine ({word})")

    def test_binary_name_in_readme(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for name in registry.engines(ROOT):
            binary = json.loads((ROOT / name / "pin.json").read_text(encoding="utf-8"))["binary"]
            self.assertIn(f"`{binary}`", readme, name)
            self.assertIn(f"lib{binary}.so", readme, name)
        self.assertEqual(registry.load(ROOT, "stockfish").binary, "stockfish")

    def test_every_pin_fits_the_schema(self):
        for name in registry.engines(ROOT):
            recipe = registry.load(ROOT, name)
            self.assertEqual(pins.problems(recipe.pin, recipe.folder), [], name)
            self.assertTrue((recipe.folder / "BUILD.md").is_file(), f"{name}/BUILD.md fehlt")

    def test_binaries_are_unique(self):
        names = [registry.load(ROOT, name).binary for name in registry.engines(ROOT)]
        self.assertEqual(len(names), len(set(names)))

    def test_shared_components_are_equal(self):
        """Gleiche id in mehreren Pins, gleicher Inhalt (außer embeddedIn, evidence, note): Auf einer gemeinsamen
        Lizenzseite steht der Teil dann einmal (notice.merge). Gilt für jede Engine im Repo, ohne eine zu nennen."""
        seen = {}
        for name in registry.engines(ROOT):
            for comp in registry.load(ROOT, name).pin.get("components") or []:
                same = {key: value for key, value in comp.items() if key not in ("embeddedIn", "evidence", "note")}
                first = seen.setdefault(comp["id"], (name, same))
                with self.subTest(id=comp["id"], engines=(first[0], name)):
                    self.assertEqual(same, first[1])

    def test_engine_tests_live_in_the_folder(self):
        """Die Tests eines Engine-Pakets liegen in <engine>/tests/, nicht unter tests/: Entfernen heißt Ordner löschen.
        Ausnahme: stockfish/ ist die Vorlage der allgemeinen Tests (tests/helpers.py, Sandbox)."""
        others = sorted(set(registry.engines(ROOT)) - {"stockfish"})
        text = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "tests").glob("*.py"))
        for name in others:
            self.assertFalse((ROOT / "tests" / f"test_{name}.py").exists(), name)
            self.assertNotIn(f'"{name}"', text, f"tests/ nennt {name}: gehört nach {name}/tests/")


if __name__ == "__main__":
    unittest.main()
