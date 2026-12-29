# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests der Datensätze im Pin (dataset, datasets) und der Namen der Lizenztexte im Quellpaket

import copy
import json
import tempfile
import unittest
from pathlib import Path

from common import bundle, notice, pins, registry
from common.base import BaseRecipe
from common.errors import EsError
from tests.helpers import ROOT

TREE_A = "a" * 40
TREE_B = "b" * 40
SUM = "sha256:" + "c" * 64


def toy_pin():
    """Ein Pin mit Patches, Daten und zwei Datensätzen (groß ist der ganze Baum, klein lässt Bücher weg)."""
    return {
        "engine": "toy", "binary": "toy", "licence": "GPL-3.0-or-later", "copying": "COPYING",
        "source": {"url": "https://example.org/toy.git", "ref": "main", "refKind": "commit", "commit": "1" * 40,
                   "tree": TREE_A, "date": "2026-01-02", "time": 1767312000},
        "toolchain": {"ndk": "30.0.16248370", "clang": "clang", "api": 24},
        "abis": ["x86_64"],
        "patches": [{"file": "patches/a.patch", "sha256": "d" * 64, "newline": "lf", "licence": "GPL-3.0-or-later",
                     "note": {"de": "a", "en": "a"}, "date": "2026-11-07"}],
        "patchedTree": "sha256:" + "e" * 64,
        "data": {"dir": "toy", "folders": [{"from": "books"}], "origin": {"de": "alles", "en": "all"}},
        "dataset": "gross",
        "datasets": {
            "gross": {"note": {"de": "alles", "en": "all"}},
            "klein": {"note": {"de": "ohne Bücher Dritter", "en": "without third-party books"},
                      "exclude": ["books/third-*.bin"], "keptTree": TREE_B, "patchedTree": SUM,
                      "excludeNote": {"de": "Lizenz offen", "en": "licence open"},
                      "origin": {"de": "ohne Bücher Dritter", "en": "without third-party books"},
                      "withoutComponents": ["toy-third"]},
        },
        "components": [
            {"id": "toy", "kind": "copyleft", "name": "Toy Engine", "spdx": "GPL-3.0-or-later",
             "project": {"de": "dem Toy-Projekt", "en": "the Toy project"}, "modified": True, "evidence": "Test"},
            {"id": "toy-third", "kind": "free", "name": "Bücher Dritter", "spdx": "NOASSERTION", "embeddedIn": "toy"},
        ],
    }


class WithDataset(unittest.TestCase):
    def test_without_fields_the_pin_stays(self):
        pin = toy_pin()
        del pin["dataset"], pin["datasets"]
        self.assertIs(pins.with_dataset(pin), pin)
        self.assertIsNone(pins.dataset(pin))
        self.assertEqual(pins.dataset_problems(pin), [])

    def test_first_set_keeps_the_pin(self):
        pin = toy_pin()
        chosen = pins.with_dataset(pin, "toy")
        self.assertEqual(chosen["source"], pin["source"])
        self.assertEqual(chosen["patchedTree"], pin["patchedTree"])
        self.assertEqual([comp["id"] for comp in chosen["components"]], ["toy", "toy-third"])
        self.assertEqual(pins.dataset(chosen), "gross")
        self.assertEqual(pins.problems(chosen), [])

    def test_second_set_switches_everything(self):
        pin = toy_pin()
        pin["dataset"] = "klein"
        before = copy.deepcopy(pin)
        chosen = pins.with_dataset(pin, "toy")
        self.assertEqual(pin, before, "der geladene Pin bleibt unverändert")
        self.assertEqual(chosen["source"]["exclude"], ["books/third-*.bin"])
        self.assertEqual(chosen["source"]["keptTree"], TREE_B)
        self.assertEqual(chosen["patchedTree"], SUM)
        self.assertEqual(chosen["data"]["origin"]["en"], "without third-party books")
        self.assertEqual([comp["id"] for comp in chosen["components"]], ["toy"])
        self.assertEqual(pins.problems(chosen), [])
        self.assertNotEqual(pins.stamp_source(chosen), pins.stamp_source(pins.with_dataset(toy_pin())))

    def test_unknown_name_and_component(self):
        pin = toy_pin()
        pin["dataset"] = "mittel"
        with self.assertRaises(EsError) as caught:
            pins.with_dataset(pin, "toy")
        self.assertEqual((caught.exception.code, caught.exception.rc), ("pin.invalid", 4))
        self.assertIn("gross, klein", caught.exception.message)
        pin = toy_pin()
        pin["dataset"] = "klein"
        pin["datasets"]["klein"]["withoutComponents"] = ["gibt-es-nicht"]
        with self.assertRaises(EsError) as caught:
            pins.with_dataset(pin, "toy")
        self.assertIn("gibt-es-nicht", caught.exception.message)

    def test_problems(self):
        pin = toy_pin()
        pin["datasets"]["klein"]["farbe"] = "rot"
        del pin["datasets"]["klein"]["patchedTree"], pin["datasets"]["gross"]["note"]
        pin["datasets"]["klein"]["keptTree"] = "sha256:" + "0" * 64
        found = "\n".join(pins.dataset_problems(pin))
        for part in ("datasets[klein]: unbekanntes Feld 'farbe'", "datasets[gross].note",
                     "datasets[klein].patchedTree fehlt", "datasets[klein].keptTree"):
            self.assertIn(part, found)
        pin = toy_pin()
        del pin["dataset"]
        self.assertTrue(pins.dataset_problems(pin), "datasets ohne dataset")

    def test_recipe_uses_the_chosen_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "toy"
            folder.mkdir()
            pin = toy_pin()
            pin["dataset"] = "klein"
            (folder / "pin.json").write_text(json.dumps(pin), encoding="utf-8")
            recipe = BaseRecipe(folder)
        self.assertEqual(recipe.dataset, "klein")
        self.assertEqual(recipe.pin["source"]["keptTree"], TREE_B)
        self.assertEqual(recipe.pin["patchedTree"], SUM)

    def test_real_engines(self):
        """Jede Engine mit Datensätzen: jeder Satz passt zum Schema."""
        for name in registry.engines(ROOT):
            raw = json.loads((ROOT / name / "pin.json").read_text(encoding="utf-8"))
            for chosen in raw.get("datasets") or {}:
                with self.subTest(engine=name, dataset=chosen):
                    pin = pins.with_dataset({**raw, "dataset": chosen}, name)
                    self.assertEqual(pins.problems(pin, ROOT / name), [])


class LicenceNames(unittest.TestCase):
    class Fake:
        def __init__(self, folder, components):
            self.folder = Path(folder)
            self.pin = {"components": components}

    def test_names_from_the_files(self):
        comps = [{"id": "prog", "kind": "permissive", "licenceFile": "licenses/MIT-Prog.txt"},
                 {"id": "a", "kind": "free", "embeddedIn": "prog", "licenceFile": "licenses/MIT-a.txt"},
                 {"id": "b", "kind": "free", "embeddedIn": "prog", "licenceFile": "licenses/MIT-a.txt"},
                 {"id": "c", "kind": "free", "embeddedIn": "prog", "licenceFile": "licenses/MIT.txt"},
                 {"id": "d", "kind": "free", "embeddedIn": "prog"}]
        names = [name for name, _path, _exe in bundle.licence_items(self.Fake("x", comps))]
        self.assertEqual(names, ["LICENSES/MIT-a.txt", "LICENSES/MIT.c.txt"], "einmal je Datei; MIT.txt ist das Rezept")

    def test_stockfish_unchanged(self):
        names = [name for name, _path, _exe in bundle.licence_items(registry.load(ROOT, "stockfish"))]
        self.assertEqual(names, ["LICENSES/CC0-1.0.txt"])


class LicenceLine(unittest.TestCase):
    def test_line_licence(self):
        self.assertEqual(notice.line_licence("CC0-1.0", "de"), "CC0-1.0")
        self.assertEqual(notice.line_licence("NOASSERTION", "de"), "Lizenz nicht angegeben")
        self.assertEqual(notice.line_licence("NOASSERTION", "en"), "licence not stated")
        names = {"de": "gemeinfrei (Test)", "en": "public domain (test)"}
        self.assertEqual(notice.line_licence("LicenseRef-Test", "en", names), "public domain (test)")
        self.assertEqual(notice.line_licence("LicenseRef-Test", "de", names), "gemeinfrei (Test)")
        self.assertEqual(notice.line_licence("MIT", "de", names), "MIT", "SPDX-Kennungen bleiben, wie sie sind")
        for name in ("Zlib", "NOASSERTION"):
            self.assertIn(name, notice.LICENCES)
        self.assertFalse([name for name in notice.LICENCES if name.startswith("LicenseRef-")],
                         "eigene Kennungen bringen ihren Namen im Pin mit (licenceName), nicht in common/")

    def test_licence_ref_needs_its_name(self):
        pin = toy_pin()
        pin["components"].append({"id": "teil", "kind": "free", "name": "Teil", "spdx": "LicenseRef-Teil",
                                  "embeddedIn": pin["components"][0]["id"]})
        self.assertIn("components[teil].licenceName fehlt", "\n".join(pins.component_problems(pin)))
        pin["components"][-1]["licenceName"] = {"de": "frei"}
        self.assertIn("components[teil].licenceName: de und en verlangt", "\n".join(pins.component_problems(pin)))
        pin["components"][-1]["licenceName"] = {"de": "frei", "en": "free"}
        pin["components"][-1]["displayName"] = {"en": "part"}
        self.assertIn("components[teil].displayName: de und en verlangt", "\n".join(pins.component_problems(pin)))
        pin["components"][-1]["displayName"] = {"de": "Teil", "en": "part"}
        self.assertEqual(pins.component_problems(pin), [])


if __name__ == "__main__":
    unittest.main()
