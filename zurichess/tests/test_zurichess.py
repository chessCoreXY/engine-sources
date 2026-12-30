# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests des Zurichess-Pakets: Pin mit Commit und Go-Modul, Flags, Lizenztexte, Rezept

import tempfile
import unittest
from pathlib import Path

from common import bundle, gomod, pins, registry
from common.fetch import Sources
from common.fsutil import sha256_file
from tests.helpers import ROOT

FOLDER = Path(__file__).resolve().parents[1]           # der Ordner der Engine
STORE = ROOT / ".cache" / "zurichess"
GO_SUM = ("bitbucket.org/zurichess/board v1.0.0 h1:vtq0KLo13pW2nkri6s62mVFjdiKUWKRDUhTNSkhjvb8=\n"
          "bitbucket.org/zurichess/board v1.0.0/go.mod h1:2sn0Md21W9Fj8hsujZHEdy+I8Y6Rd7fiFtc9f6UX78A=\n")
# CPU-Stufe je ABI
LEVELS = {"arm64-v8a": {"GOARM64": "v8.0"}, "x86_64": {"GOAMD64": "v2"}}


class FakeGo:
    """Nimmt den Aufruf von tools.go.build auf, ohne zu bauen."""

    def __init__(self):
        self.calls = []

    def build(self, tools, abi, **kwargs):
        self.calls.append({"abi": abi, **kwargs})
        return kwargs["out"]


class FakeTools:
    def __init__(self):
        self.go = FakeGo()


class Pin(unittest.TestCase):
    def setUp(self):
        self.recipe = registry.load(ROOT, "zurichess")

    def test_real_recipe(self):
        recipe = self.recipe
        self.assertEqual(recipe.binary, "zurichess")
        self.assertEqual(pins.problems(recipe.pin, recipe.folder), [])
        self.assertEqual((pins.kind(recipe.pin), pins.ref_kind(recipe.pin)), ("git", "commit"))
        self.assertEqual(pins.go_version(recipe.pin), "1.27.3")
        self.assertEqual(recipe.pin["needed"], ["libc.so", "libdl.so", "liblog.so"], "liblog.so vom cgo-Starter")
        self.assertTrue(recipe.copy_tree, "Go schreibt go.mod: nie im Speicher bauen")
        self.assertEqual(gomod.sum_lines(recipe.pin["modules"]), GO_SUM)

    def test_flags(self):
        """Wie der frühere Bau; buildTime ist das Datum des Commits aus dem Pin."""
        self.assertEqual(self.recipe.pin["source"]["date"], "2018-11-24")
        for abi in self.recipe.abis:
            flags = self.recipe.flags(abi)
            self.assertEqual(" ".join(flags["build"]),
                             "-trimpath -ldflags=-s -w -linkmode=external -X main.buildTime=2018-11-24", abi)
            self.assertEqual(flags["env"], LEVELS[abi], abi)

    def test_components(self):
        comps = {comp["id"]: comp for comp in self.recipe.pin["components"]}
        self.assertEqual([key for key, comp in comps.items() if pins.is_program(comp)], ["zurichess"])
        self.assertEqual(comps["zurichess"]["kind"], "permissive")
        self.assertEqual(comps["go-memmove-amd64"]["spdx"], "MIT")
        names = [name for name, _path, _exe in bundle.licence_items(self.recipe)]
        self.assertEqual(names, ["LICENSES/BSD-3-Clause-board.txt", "LICENSES/BSD-3-Clause-go.txt",
                                 "LICENSES/MIT-inferno.txt"])

    def test_licence_files(self):
        for comp in self.recipe.pin["components"]:
            path = FOLDER / comp["licenceFile"]
            self.assertEqual(sha256_file(path), comp["licenceFileSha256"], comp["id"])
            self.assertNotIn(b"\r", path.read_bytes(), comp["id"])

    def test_smoke_fields(self):
        self.assertEqual(self.recipe.smoke, {"expect_id": "zurichess", "multipv": 3, "translated": False})


class Recipe(unittest.TestCase):
    def test_build(self):
        recipe = registry.load(ROOT, "zurichess")
        with tempfile.TemporaryDirectory() as tmp:
            sources = Sources(Path(tmp) / "tree", Path(tmp) / "nets", {}, modules=Path(tmp) / "gomod",
                              work=Path(tmp) / "work")
            tools = FakeTools()
            used = recipe.build(tools, "arm64-v8a", sources, Path(tmp) / "zurichess", Path(tmp) / "obj", 2)
        call = tools.go.calls[0]
        self.assertEqual(used, [])
        self.assertEqual(call["package"], "./zurichess")
        self.assertEqual((call["tree"], call["work"], call["folder"]),
                         (sources.src, sources.work / "go", sources.modules))
        self.assertEqual(call["modules"], recipe.pin["modules"])
        self.assertEqual(call["env"], {"GOARM64": "v8.0"})

    def test_module_in_store(self):
        module = registry.load(ROOT, "zurichess").pin["modules"][0]
        mod, archive = gomod.names(module)
        if not (STORE / "gomod" / archive).is_file():
            self.skipTest("kein Modul im eigenen Speicher (.cache/); erst es.py build zurichess")
        self.assertIsNone(gomod.check_zip(STORE / "gomod" / archive, module))
        self.assertIsNone(gomod.check_mod(STORE / "gomod" / mod, module))


if __name__ == "__main__":
    unittest.main()
