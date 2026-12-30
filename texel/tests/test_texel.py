# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests des Texel-Pakets: Pin, CMake-Optionen (früherer Bau plus zwei Zusätze), Lizenztexte, Rezept

import re
import tempfile
import unittest
from pathlib import Path

from common import bundle, fetch, pins, registry
from common.fetch import Sources
from common.fsutil import sha256_file
from tests.helpers import ROOT

FOLDER = Path(__file__).resolve().parents[1]           # der Ordner der Engine
STORE = ROOT / ".cache" / "texel"
DRIVE = re.compile(r"[A-Za-z]:[\\/]|\\Users\\|/home/")
# Optionen des früheren Baus, noch ohne die zwei Zusätze
OLD_OPTIONS = {
    "arm64-v8a": "-DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-24 -DANDROID_STL=c++_static "
                 "-DCMAKE_BUILD_TYPE=Release -DUSE_CTZ=on -DUSE_PREFETCH=on -DUSE_NEON=on",
    "x86_64": "-DANDROID_ABI=x86_64 -DANDROID_PLATFORM=android-24 -DANDROID_STL=c++_static "
              "-DCMAKE_BUILD_TYPE=Release -DUSE_CTZ=on -DUSE_PREFETCH=on -DUSE_SSSE3=on -DUSE_POPCNT=on",
}
# die zwei Zusätze zum früheren Bau (BUILD.md): Quellpfade ohne lokalen Ordner, keine Build-ID
EXTRA = ['-DCMAKE_C_FLAGS="-ffile-prefix-map=<src>=texel"', '-DCMAKE_CXX_FLAGS="-ffile-prefix-map=<src>=texel"',
         "-DCMAKE_EXE_LINKER_FLAGS=-Wl,--build-id=none"]


class FakeCMake:
    """Nimmt den Aufruf von tools.cmake.build auf und legt ein Programm hin."""

    def __init__(self):
        self.calls = []

    def build(self, tools, *, source, tree, target, options, jobs, artifact=None):
        self.calls.append({"source": Path(source), "tree": Path(tree), "target": target, "options": list(options)})
        Path(tree).mkdir(parents=True, exist_ok=True)
        made = Path(tree) / target
        made.write_bytes(b"\x7fELF texel")
        return made


class FakeTools:
    def __init__(self):
        self.cmake = FakeCMake()


class Pin(unittest.TestCase):
    def setUp(self):
        self.recipe = registry.load(ROOT, "texel")

    def test_real_recipe(self):
        recipe = self.recipe
        self.assertEqual(recipe.binary, "texel")
        self.assertEqual(pins.problems(recipe.pin, recipe.folder), [])
        self.assertEqual((pins.kind(recipe.pin), pins.ref_kind(recipe.pin)), ("git", "tag"))
        self.assertEqual(pins.cmake_version(recipe.pin), "3.22.1")
        self.assertEqual(recipe.pin["needed"], ["libc.so", "libm.so", "libdl.so"])
        self.assertIsNone(recipe.pin.get("nets"), "das Netz liegt im Baum")
        self.assertIsNone(recipe.pin.get("data"))

    def test_omitted_font(self):
        source = self.recipe.pin["source"]
        self.assertEqual(source["exclude"], ["app/bookgui/ChessCases.ttf"])
        self.assertEqual(source["keptTree"], "54c06fafe76af78ccb365e73fcbdfea5d41e4251")

    def test_options_are_the_old_ones_plus_two(self):
        for abi in self.recipe.abis:
            options = self.recipe.flags(abi)["cmake"]
            self.assertEqual(" ".join(options[:-len(EXTRA)]), OLD_OPTIONS[abi], abi)
            self.assertEqual(options[-len(EXTRA):], EXTRA, abi)
            self.assertIsNone(DRIVE.search(" ".join(options)), abi)

    def test_components(self):
        comps = {comp["id"]: comp for comp in self.recipe.pin["components"]}
        self.assertEqual([key for key, comp in comps.items() if pins.is_program(comp)], ["texel"])
        self.assertEqual(comps["gaviota-probing"]["spdx"], "MIT")
        # libc++ unter der gemeinsamen id (gleicher Inhalt bei allen Engines: tests/test_registry.py)
        self.assertIn("llvm-libcxx", comps)
        # eigene Kennungen bringen ihren Namen im Pin mit, nicht in common/notice.py
        self.assertEqual(comps["lzma-sdk"]["licenceName"]["de"], "gemeinfrei (LZMA SDK)")
        self.assertEqual(comps["syzygy-probing"]["licenceName"]["en"], "free, without restrictions")
        self.assertNotIn("incbin", comps, "eine andere Kopie als bei Stockfish: eigene id")
        names = [name for name, _path, _exe in bundle.licence_items(self.recipe)]
        self.assertEqual(names, ["LICENSES/MIT-gaviota.txt", "LICENSES/Unlicense-incbin.txt"])

    def test_licence_files(self):
        for comp in self.recipe.pin["components"]:
            if comp.get("licenceFile"):
                path = FOLDER / comp["licenceFile"]
                self.assertEqual(sha256_file(path), comp["licenceFileSha256"], comp["id"])
                self.assertNotIn(b"\r", path.read_bytes(), comp["id"])

    def test_smoke_fields(self):
        self.assertEqual(self.recipe.smoke, {"expect_id": "Texel", "multipv": 3})


class Recipe(unittest.TestCase):
    def test_build(self):
        recipe = registry.load(ROOT, "texel")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src dir"
            src.mkdir()
            out = Path(tmp) / "work" / "x86_64" / "texel"
            tools = FakeTools()
            used = recipe.build(tools, "x86_64", Sources(src, Path(tmp) / "nets", {}), out, Path(tmp) / "obj", 2)
            self.assertEqual(out.read_bytes(), b"\x7fELF texel")
            embedded = recipe.embedded(Sources(src, Path(tmp) / "nets", {}))
        call = tools.cmake.calls[0]
        self.assertEqual(used, [])
        self.assertEqual((call["source"], call["tree"], call["target"]), (src, out.parent / "cmake", "texel"))
        self.assertIn(f'-DCMAKE_CXX_FLAGS="-ffile-prefix-map={src.as_posix()}=texel"', call["options"])
        self.assertFalse([option for option in call["options"] if "<" in option])
        self.assertEqual(embedded, [src / "nndata.tbin.compr"])

    def test_store_without_font(self):
        src = STORE / "src"
        stamp = fetch.read_source_stamp(STORE / "source.json")
        if not src.is_dir() or not stamp:
            self.skipTest("kein Quellbaum im eigenen Speicher (.cache/); erst es.py build texel")
        source = registry.load(ROOT, "texel").pin["source"]
        self.assertEqual(fetch.tree_id(src, stamp.get("executable", [])), source["keptTree"])
        self.assertFalse((src / "app" / "bookgui" / "ChessCases.ttf").exists())
        self.assertEqual(sha256_file(src / "COPYING"), sha256_file(FOLDER / "licenses" / "GPL-3.0.txt"))


if __name__ == "__main__":
    unittest.main()
