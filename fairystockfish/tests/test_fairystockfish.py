# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests des Fairy-Stockfish-Pakets: Pin, Lizenz, Flags wie der frühere Bau, festes Datum, Aufrufe, Baum

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from common import bundle, notice, pins, registry, smoke
from common.errors import EsError
from common.fetch import Sources
from common.fsutil import sha256_file
from tests.helpers import ROOT

FOLDER = Path(__file__).resolve().parents[1]           # der Ordner der Engine
STORE = ROOT / ".cache" / FOLDER.name / "src"           # der Quellbaum im eigenen Speicher (nach es.py build)
# Der GPL-Text der FSF mit http-Links, so in Copying.txt am Pin (dort mit CRLF; hier LF)
GPL_HTTP_SHA256 = "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903"
# Flags des früheren, byte-gleichen Baus (BUILD.md)
OLD_FLAGS = {
    "arm64-v8a": "-Wall -Wcast-qual -fno-exceptions -std=c++17 -Wno-profile-instr-out-of-date -DNNUE_EMBEDDING_OFF "
                 "-stdlib=libc++ -fPIE -DUSE_PTHREADS -DNDEBUG -O3 -fno-strict-aliasing -DIS_64BIT -DUSE_POPCNT "
                 "-DUSE_NEON -flto",
    "x86_64": "-Wall -Wcast-qual -fno-exceptions -std=c++17 -Wno-profile-instr-out-of-date -DNNUE_EMBEDDING_OFF "
              "-stdlib=libc++ -fPIE -DUSE_PTHREADS -DNDEBUG -O3 -fno-strict-aliasing -DIS_64BIT -msse -msse3 "
              "-mpopcnt -DUSE_POPCNT -DUSE_SSE41 -msse4.1 -DUSE_SSSE3 -mssse3 -DUSE_SSE2 -msse2 -flto",
}
OLD_LD = "-static-libstdc++ -pie -lm -latomic -Wl,-z,max-page-size=16384"
# Programme dieses Baus (Größe, sha256)
EXPECTED = {
    "arm64-v8a": (1476416, "6806e8ec4f3e98788551e4edc97f410dc082f681926a451f67733498c4fa0839"),
    "x86_64": (1534904, "e6c66b5c2f5d692d86c1ff7b1279e26f67f04aea80799f0b4c3a27694d69ac3a"),
}
DATE_FLAGS = ["-Wno-builtin-macro-redefined", '-D__DATE__="Nov  5 2026"']
MATE_IN_ONE = "fen 6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1"

MAKEFILE = """### Source and object files
SRCS = a.cpp misc.cpp evaluate.cpp \\
\tnnue/b.cpp

largeboards = no
all = no
nnue = no

# Embed and enable NNUE
ifeq ($(nnue),no)
\tCXXFLAGS += -DNNUE_EMBEDDING_OFF
endif
"""
EVALUATE = """#include "incbin/incbin.h"
// data in the engine binary (using incbin.h)
#if !defined(_MSC_VER) && !defined(NNUE_EMBEDDING_OFF)
  INCBIN(EmbeddedNNUE, EvalFileDefaultName);
#endif
"""


def fake_tree(root, makefile=MAKEFILE, evaluate=EVALUATE, extra=None):
    """Ein kleiner Quellbaum in der Form von Fairy-Stockfish (src/Makefile, SRCS, evaluate.cpp, misc.cpp)."""
    src = Path(root) / "tree"
    (src / "src" / "nnue").mkdir(parents=True)
    (src / "src" / "incbin").mkdir()
    (src / "src" / "Makefile").write_text(makefile, encoding="utf-8")
    (src / "src" / "a.cpp").write_text("int a() { return 1; }\n", encoding="utf-8")
    (src / "src" / "misc.cpp").write_text('const char* d = __DATE__;\n', encoding="utf-8")
    (src / "src" / "evaluate.cpp").write_text(evaluate, encoding="utf-8")
    (src / "src" / "nnue" / "b.cpp").write_text("int b() { return 2; }\n", encoding="utf-8")
    (src / "src" / "incbin" / "incbin.h").write_text("#define INCBIN(NAME, FILE) /* __DATE__ */\n", encoding="utf-8")
    for name, text in (extra or {}).items():
        (src / name).write_text(text, encoding="utf-8")
    return src


class Pin(unittest.TestCase):
    def setUp(self):
        self.recipe = registry.load(ROOT, FOLDER.name)
        self.pin = self.recipe.pin

    def test_real_recipe(self):
        self.assertEqual(self.recipe.binary, "fairystockfish")
        self.assertEqual(self.recipe.abis, ["arm64-v8a", "x86_64"])
        self.assertEqual(pins.problems(self.pin, self.recipe.folder), [])
        self.assertEqual(self.pin["needed"], ["libc.so", "libm.so", "libdl.so"])
        self.assertEqual(pins.ref_kind(self.pin), "commit")
        self.assertEqual(pins.label(self.pin), "2026-11-05")
        self.assertEqual(self.pin["source"]["commit"], "4e3d0147d5b8da1b780a29f0b3e1d24311d028fa")
        for key in ("data", "nets", "modules", "runtime", "dataset", "patchedTree"):
            self.assertNotIn(key, self.pin, key)
        self.assertEqual(self.pin["patches"], [])
        self.assertFalse(pins.omitted(self.pin), "keine Datei weggelassen")

    def test_components(self):
        by_id = {comp["id"]: comp for comp in self.pin["components"]}
        self.assertEqual([comp["id"] for comp in self.pin["components"] if pins.is_program(comp)], ["fairystockfish"])
        program = by_id["fairystockfish"]
        self.assertEqual((program["kind"], program["spdx"], program["modified"]),
                         ("copyleft", "GPL-3.0-or-later", False))
        self.assertEqual(program["copyright"].split("; "),
                         ["Copyright (C) 2018-2022 Fabian Fichter",
                          "Copyright (C) 2004-2022 The Stockfish developers (see AUTHORS file)"],
                         "beide Formen der Copyright-Zeile aus den Köpfen")
        self.assertEqual((program["licenceFileUpstream"], program["authorsFile"]), ("Copying.txt", "AUTHORS"))
        # libc++ unter der gemeinsamen id (gleicher Inhalt bei allen Engines: tests/test_registry.py); incbin ist eine
        # eigene Kopie, also eine eigene id
        self.assertTrue(by_id["llvm-libcxx"]["voluntary"])
        self.assertNotIn("incbin", by_id)
        self.assertTrue(by_id["fairystockfish-incbin"]["voluntary"])
        self.assertEqual(notice.unconfirmed(self.pin), [], "jede Komponente mit evidence")

    def test_licence_texts_in_bundle(self):
        """Nur der GPL-Text des Programms (COPYING im Paket); kein Teil bringt einen eigenen Text mit."""
        self.assertEqual(bundle.licence_items(self.recipe), [])

    def test_notice(self):
        record = {"source": dict(self.pin["source"]),
                  "abis": {"x86_64": {"path": "lib/x86_64/libfairystockfish.so"}}}
        main = notice.build_notice(self.recipe, record, "https://example.org/fairystockfish.tar.gz")["entries"][0]
        self.assertEqual((main["id"], main["kind"], main["spdx"]), ("fairystockfish", "copyleft", "GPL-3.0-or-later"))
        self.assertIn("GNU GENERAL PUBLIC LICENSE", main["licenceText"])
        self.assertEqual(main["texts"]["de"]["notAffiliated"],
                         "Nicht verbunden mit dem Fairy-Stockfish-Projekt oder dem Stockfish-Projekt.")
        self.assertEqual(main["texts"]["en"]["notAffiliated"],
                         "Not affiliated with the Fairy-Stockfish project or the Stockfish project.")


class Files(unittest.TestCase):
    def test_licence_files(self):
        pin = registry.load(ROOT, FOLDER.name).pin
        for comp in pin["components"]:
            if comp.get("licenceFile"):
                self.assertEqual(sha256_file(FOLDER / comp["licenceFile"]), comp["licenceFileSha256"], comp["id"])
                self.assertNotIn(b"\r", (FOLDER / comp["licenceFile"]).read_bytes(), comp["id"])
        self.assertEqual(sha256_file(FOLDER / "licenses" / "GPL-3.0.txt"), GPL_HTTP_SHA256)
        self.assertEqual(sorted(path.name for path in (FOLDER / "licenses").iterdir()), ["GPL-3.0.txt"])

    def test_build_md(self):
        text = (FOLDER / "BUILD.md").read_text(encoding="utf-8")
        self.assertIn(bundle.MARKER, text)
        for abi, (size, digest) in EXPECTED.items():
            self.assertIn(f"`{digest[:8]}…`", text, abi)
            self.assertIn(f"{size:,} B", text, abi)
        self.assertIn('-D__DATE__="Nov  5 2026"', text)


class Recipe(unittest.TestCase):
    def setUp(self):
        self.recipe = registry.load(ROOT, FOLDER.name)

    def test_flags_as_before(self):
        """Flags wie im früheren Bau (Bedingung für Byte-Gleichheit): cxx, ld = die Zusätze des Linkers und cxx."""
        for abi, cxx in OLD_FLAGS.items():
            flags = {key: " ".join(value) for key, value in self.recipe.flags(abi).items()}
            self.assertEqual(flags["cxx"], cxx, abi)
            self.assertEqual(flags["ld"], f"{OLD_LD} {cxx}", abi)
            self.assertEqual(sorted(flags), ["cxx", "ld", "misc.cpp"], abi)

    def test_fixed_date(self):
        """__DATE__ am Tag der Commit-Zeit (UTC), wie clang es schreibt; nur für misc.cpp."""
        self.assertEqual(self.recipe.date(), "Nov  5 2026")
        self.assertEqual(self.recipe.flags("x86_64")["misc.cpp"], DATE_FLAGS)
        self.recipe.pin = dict(self.recipe.pin, source=dict(self.recipe.pin["source"], time=1797983999))
        self.assertEqual(self.recipe.date(), "Dec 22 2026")

    def test_smoke(self):
        expect = self.recipe.smoke
        self.assertEqual(smoke.recipe_problems(expect, self.recipe.pin), [])
        self.assertEqual(expect["expect_id"], "Fairy-Stockfish")
        self.assertEqual(expect["expect_lines"], ["option name UCI_Variant", "option name VariantPath"])
        self.assertEqual(expect["multipv"], 3)
        runs = smoke.search_runs(expect["searches"])
        self.assertEqual(runs, [([f"position {MATE_IN_ONE}", "go movetime 300"], ("d1d8",))])
        self.assertNotIn("env", expect)

    def test_build_calls(self):
        """Arbeitsordner src/, Quellen in SRCS-Reihenfolge, das Datum nur für misc.cpp, die Objekte vor <ld>."""
        with tempfile.TemporaryDirectory() as tmp:
            src = fake_tree(tmp)
            tools = mock.Mock()
            tools.cc.return_value = Path("clang++")
            tools.target.return_value = "--target=x86_64-linux-android24"
            calls = []
            with mock.patch("common.proc.run", side_effect=lambda cmd, **options: calls.append((cmd, options))):
                used = self.recipe.build(tools, "x86_64", Sources(src, Path(tmp) / "nets", {}), Path(tmp) / "out",
                                         Path(tmp) / "obj", 1)
        flags = self.recipe.flags("x86_64")
        self.assertEqual(used, ["src/a.cpp", "src/misc.cpp", "src/evaluate.cpp", "src/nnue/b.cpp"])
        self.assertTrue(all(options["cwd"] == src / "src" for _cmd, options in calls))
        compiles = [cmd for cmd, _options in calls[:4]]
        for cmd, name in zip(compiles, ("a.cpp", "misc.cpp", "evaluate.cpp", "nnue/b.cpp")):
            extra = DATE_FLAGS if name == "misc.cpp" else []
            self.assertEqual(cmd[:2], [Path("clang++"), "--target=x86_64-linux-android24"], name)
            self.assertEqual(cmd[2:-4], [*flags["cxx"], *extra], name)
            self.assertEqual(cmd[-4:-2], ["-c", src / "src" / name], name)
        objects = [Path(tmp) / "obj" / name for name in ("a.cpp.o", "misc.cpp.o", "evaluate.cpp.o", "nnue_b.cpp.o")]
        self.assertEqual(calls[4][0], [Path("clang++"), "--target=x86_64-linux-android24", "-o", Path(tmp) / "out",
                                       *objects, *flags["ld"]])
        self.assertEqual(len(calls), 5)

    def test_check_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.recipe.check_tree(fake_tree(tmp))
        bad = {
            "largeboards": {"makefile": MAKEFILE.replace("largeboards = no", "largeboards = yes")},
            "nnue": {"makefile": MAKEFILE.replace("nnue = no", "nnue = yes")},
            "switch": {"makefile": MAKEFILE.replace("-DNNUE_EMBEDDING_OFF", "-DNNUE_OFF")},
            "srcs": {"makefile": MAKEFILE.replace("a.cpp misc.cpp", "a.cpp fehlt.cpp misc.cpp")},
            "empty": {"makefile": MAKEFILE.replace("SRCS = a.cpp misc.cpp evaluate.cpp \\\n\tnnue/b.cpp", "SRCS =")},
            "incbin": {"evaluate": EVALUATE.replace("#if !defined(_MSC_VER) && !defined(NNUE_EMBEDDING_OFF)", "#if 1")},
            "net": {"extra": {"src/nn-0123456789ab.nnue": "x"}},
            "date": {"extra": {"src/a.cpp": "const char* t = __TIME__;\n"}},
        }
        for name, change in bad.items():
            with tempfile.TemporaryDirectory() as tmp, self.subTest(name=name):
                with self.assertRaises(EsError) as caught:
                    self.recipe.check_tree(fake_tree(tmp, **change))
                self.assertEqual(caught.exception.code, "source.tree_mismatch")


@unittest.skipUnless((STORE / "src" / "Makefile").is_file(),
                     "kein Quellbaum im eigenen Speicher (.cache/); erst es.py build")
class Store(unittest.TestCase):
    """Gegen den Quellbaum im eigenen Speicher (nur lesend)."""

    def test_tree(self):
        recipe = registry.load(ROOT, FOLDER.name)
        recipe.check_tree(STORE)
        self.assertEqual(len(recipe.names(STORE)), 29)
        copying = (STORE / "Copying.txt").read_bytes()
        self.assertIn(b"\r\n", copying, "Copying.txt hat am Pin CRLF")
        self.assertEqual(copying.replace(b"\r\n", b"\n"), (FOLDER / "licenses" / "GPL-3.0.txt").read_bytes())
        self.assertTrue((STORE / "src" / "incbin" / "UNLICENCE").is_file())
        self.assertTrue((STORE / "AUTHORS").is_file())


class Built(unittest.TestCase):
    def test_last_build_reproduces(self):
        """Wenn ein Bau vorliegt: byte-gleich zum früheren Bau (Größe und sha256 je ABI)."""
        built = {abi: FOLDER / "out" / "jniLibs" / abi / "libfairystockfish.so" for abi in EXPECTED}
        if not all(path.is_file() for path in built.values()):
            self.skipTest("kein Bau unter fairystockfish/out/jniLibs")
        for abi, path in built.items():
            data = path.read_bytes()
            self.assertEqual((len(data), hashlib.sha256(data).hexdigest()), EXPECTED[abi], abi)


if __name__ == "__main__":
    unittest.main()
