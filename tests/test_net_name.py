# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests des Netznamens (Zeile im Stil von evaluate.h) und der Prüfung gegen den Pin

import importlib.util
import tempfile
import unittest
from pathlib import Path

from common.errors import EsError
from tests.helpers import ROOT

spec = importlib.util.spec_from_file_location("recipe_under_test", ROOT / "stockfish" / "recipe.py")
recipe_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recipe_module)


class NetNameTest(unittest.TestCase):
    def test_one(self):
        text = '#define EvalFileDefaultName   "nn-0123456789ab.nnue"\n'
        self.assertEqual(recipe_module.net_names(text), [("nn-0123456789ab.nnue", "0123456789ab")])

    def test_none(self):
        self.assertEqual(recipe_module.net_names('#define Other "nn-0123456789ab.nnue"\n'), [])

    def test_two(self):
        text = ('#define EvalFileDefaultNameBig "nn-aaaaaaaaaaaa.nnue"\n'
                '#define EvalFileDefaultNameSmall "nn-bbbbbbbbbbbb.nnue"\n')
        self.assertEqual([name for name, _ in recipe_module.net_names(text)],
                         ["nn-aaaaaaaaaaaa.nnue", "nn-bbbbbbbbbbbb.nnue"])

    def test_check_tree_against_pin(self):
        recipe = recipe_module.Recipe(ROOT / "stockfish")
        with tempfile.TemporaryDirectory() as tmp:
            header = Path(tmp) / "src" / "evaluate.h"
            header.parent.mkdir()
            header.write_text('#define EvalFileDefaultName "nn-1a298aa575a0.nnue"\n', encoding="utf-8")
            recipe.check_tree(tmp)
            for text in ('#define EvalFileDefaultName "nn-0123456789ab.nnue"\n', "// nichts\n"):
                header.write_text(text, encoding="utf-8")
                with self.assertRaises(EsError) as caught:
                    recipe.check_tree(tmp)
                self.assertEqual((caught.exception.code, caught.exception.rc), ("source.tree_mismatch", 4))


if __name__ == "__main__":
    unittest.main()
