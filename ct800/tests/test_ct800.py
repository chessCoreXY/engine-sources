# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests des CT800-Pakets: Pin mit Zip und Auswahl, Flags wie der frühere Bau, Lizenztexte, Rezept

import tempfile
import unittest
from pathlib import Path

from common import bundle, filelist, omit, pins, registry, smoke
from common.fetch import Sources
from common.fsutil import sha256_file
from tests.helpers import ROOT

FOLDER = Path(__file__).resolve().parents[1]           # der Ordner der Engine
STORE = ROOT / ".cache" / "ct800"
# Muster zum Weglassen
EXCLUDE = ["binaries/*", "documentation/*", "source/application/*", "source/tool_bin/*", "source/make_ct800fw.*",
           "source/arm-gcc-link.ld", "tools/crctool/*", "*.exe"]
FILES = ["play.c", "kpk.c", "eval.c", "move_gen.c", "hashtables.c", "search.c", "util.c", "book.c", "kpk_table.c",
         "bookdata.c"]
# Flags des früheren, byte-gleichen Baus
OLD_C = {
    "arm64-v8a": "-Wall -Wextra -Wstrict-prototypes -Wshadow -O2 -flto -std=c99 -fno-strict-aliasing "
                 "-fno-strict-overflow -fno-common -ffunction-sections -fdata-sections -DNDEBUG -fPIE",
    "x86_64": "-Wall -Wextra -Wstrict-prototypes -Wshadow -O2 -flto -std=c99 -fno-strict-aliasing "
              "-fno-strict-overflow -fno-common -ffunction-sections -fdata-sections -DNDEBUG -msse4.1 -mpopcnt -fPIE",
}


class FakeTools:
    """Nimmt den Aufruf von compile_link auf, ohne zu übersetzen."""

    def __init__(self):
        self.calls = []

    def compile_link(self, abi, out, files, cflags, ldflags, *, cwd, jobs, objdir, cxx=True):
        self.calls.append({"abi": abi, "files": [(Path(path), list(extra)) for path, extra in files],
                           "cflags": list(cflags), "cwd": Path(cwd), "cxx": cxx})


class Pin(unittest.TestCase):
    def setUp(self):
        self.recipe = registry.load(ROOT, "ct800")

    def test_real_recipe(self):
        recipe = self.recipe
        self.assertEqual(recipe.binary, "ct800")
        self.assertEqual(recipe.abis, ["arm64-v8a", "x86_64"])
        self.assertEqual(pins.problems(recipe.pin, recipe.folder), [])
        self.assertEqual(pins.kind(recipe.pin), "zip")
        self.assertEqual(recipe.pin["needed"], ["libc.so", "libdl.so"])
        self.assertIsNone(recipe.pin.get("data"), "CT800 liest beim Start keine Dateien")
        self.assertEqual(recipe.pin["patches"], [])

    def test_omitted_files(self):
        source = self.recipe.pin["source"]
        self.assertEqual(source["exclude"], EXCLUDE)
        self.assertEqual(source["keptTree"], "sha256:a609231c52ec573523fcbb0c0e77674ef4b0afb2c76f7f016769028a484b3e2e")
        self.assertIn("WEBDINGS.TTF", source["excludeNote"]["de"])
        names = ["COPYING.txt", "documentation/doc_manual/WEBDINGS.TTF", "source/application-uci/play.c",
                 "tools/booktool/booktool.exe", "tools/booktool/bookdata.txt", "tools/kpk/LICENSE"]
        self.assertEqual(omit.chosen(names, ["documentation/*", "*.exe"]),
                         ["documentation/doc_manual/WEBDINGS.TTF", "tools/booktool/booktool.exe"])

    def test_flags_as_before(self):
        """Die Flags sind genau die des früheren, byte-gleichen Baus (Bedingung für Byte-Gleichheit)."""
        for abi in self.recipe.abis:
            got = {key: " ".join(value) for key, value in self.recipe.flags(abi).items()}
            self.assertEqual(got, {"c": OLD_C[abi], "ld": f"{OLD_C[abi]} -fuse-ld=lld -pie -Wl,--gc-sections"}, abi)

    def test_components(self):
        comps = {comp["id"]: comp for comp in self.recipe.pin["components"]}
        self.assertEqual([key for key, comp in comps.items() if pins.is_program(comp)], ["ct800"])
        self.assertEqual(comps["pfkpk"]["spdx"], "BSD-2-Clause")
        for name in ("Althoff", "Georgopoulos", "van Kervinck"):
            self.assertIn(name, comps["ct800"]["copyright"])
        names = [name for name, _path, _exe in bundle.licence_items(self.recipe)]
        self.assertEqual(names, ["LICENSES/BSD-2-Clause-pfkpk.txt"])

    def test_licence_files(self):
        for comp in self.recipe.pin["components"]:
            path = FOLDER / comp["licenceFile"]
            self.assertEqual(sha256_file(path), comp["licenceFileSha256"], comp["id"])
            self.assertNotIn(b"\r", path.read_bytes(), comp["id"])
        # der ältere Text der FSF (Links mit http), so im Quellbaum von CT800 (tests/test_headers.py kennt beide)
        self.assertEqual(sha256_file(FOLDER / "licenses" / "GPL-3.0.txt"),
                         "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903")

    def test_smoke_fields(self):
        runs = smoke.search_runs(self.recipe.smoke["searches"])
        self.assertEqual(runs, [(["position fen 6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1", "go movetime 300"],
                                 ("d1d8",))])
        self.assertNotIn("multipv", self.recipe.smoke, "CT800 kennt kein MultiPV")


class Recipe(unittest.TestCase):
    def test_build(self):
        recipe = registry.load(ROOT, "ct800")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            uci = src / "source" / "application-uci"
            uci.mkdir(parents=True)
            for name in FILES:
                (uci / name).write_text("/* c */\n", encoding="utf-8")
            tools = FakeTools()
            used = recipe.build(tools, "x86_64", Sources(src, Path(tmp) / "nets", {}), Path(tmp) / "ct800",
                                Path(tmp) / "obj", 2)
        call = tools.calls[0]
        self.assertEqual(used, [f"source/application-uci/{name}" for name in FILES])
        self.assertEqual([path.name for path, _extra in call["files"]], FILES)
        self.assertEqual(call["cwd"], uci)
        self.assertFalse(call["cxx"])
        self.assertIn("-msse4.1", call["cflags"])

    def test_store_has_only_the_rest(self):
        src = STORE / "src"
        if not src.is_dir():
            self.skipTest("kein Quellbaum im eigenen Speicher (.cache/); erst es.py build ct800")
        kept = registry.load(ROOT, "ct800").pin["source"]["keptTree"]
        self.assertEqual("sha256:" + filelist.folder_version(src), kept)
        self.assertFalse(list(src.rglob("*.TTF")) + list(src.rglob("*.exe")))


if __name__ == "__main__":
    unittest.main()
