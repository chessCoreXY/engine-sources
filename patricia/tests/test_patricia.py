# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests des Patricia-Pakets: Pin, weggelassene Dateien, Patches mit CRLF, Lizenztexte, Rezept

import json
import re
import tempfile
import unittest
from pathlib import Path

from common import bundle, notice, patches, pins, registry, smoke
from common.errors import EsError
from common.fetch import Sources
from common.fsutil import read_json, sha256_file
from tests.helpers import COPYRIGHT, ROOT

FOLDER = Path(__file__).resolve().parents[1]           # der Ordner der Engine
STORE = ROOT / ".cache" / "patricia"
DRIVE = re.compile(r"(?:^|[\s(\"'])[A-Za-z]:[\\/]|\\Users\\|/home/")
NETS = ["feanor.nnue", "finarfin.nnue", "fingolfin.nnue"]
OMITTED = ["Patricia_logo.png", "gui/Patricia-Linux.zip", "gui/Patricia-Windows.zip"]
# Flags des früheren, byte-gleichen Baus
OLD_FLAGS = {
    "arm64-v8a": {"cxx": "-O3 -std=c++20 -ffast-math -pthread -DNDEBUG -fPIE", "ld": "-pthread -static-libstdc++ -pie"},
    "x86_64": {"cxx": "-O3 -std=c++20 -ffast-math -pthread -DNDEBUG -msse4.1 -mpopcnt -fPIE",
               "ld": "-pthread -static-libstdc++ -pie"},
}


class FakeTools:
    """Nimmt den Aufruf von compile_link auf, ohne zu übersetzen."""

    def __init__(self):
        self.calls = []

    def compile_link(self, abi, out, files, cflags, ldflags, *, cwd, jobs, objdir, cxx=True):
        self.calls.append({"abi": abi, "files": [(Path(path), list(extra)) for path, extra in files],
                           "cflags": list(cflags), "ldflags": list(ldflags), "cwd": Path(cwd), "cxx": cxx})


def fake_tree(root, nets=NETS, files=NETS):
    src = Path(root) / "src"
    (src / "engine" / "src" / "fathom" / "src").mkdir(parents=True)
    (src / "engine" / "nets").mkdir(parents=True)
    (src / "engine" / "src" / "patricia.cpp").write_text("int main() {}\n", encoding="utf-8")
    (src / "engine" / "src" / "fathom" / "src" / "tbprobe.c").write_text("// c\n", encoding="utf-8")
    lines = [f'INCBIN(nnue{index}, "nets/{name}");' for index, name in enumerate(nets)]
    (src / "engine" / "src" / "nnue.h").write_text("#include \"incbin.h\"\r\n" + "\r\n".join(lines) + "\r\n",
                                                   encoding="utf-8")
    for name in files:
        (src / "engine" / "nets" / name).write_bytes(b"\0net")
    return src


class Pin(unittest.TestCase):
    def test_real_recipe(self):
        recipe = registry.load(ROOT, "patricia")
        self.assertEqual(recipe.binary, "patricia")
        self.assertEqual(recipe.abis, ["arm64-v8a", "x86_64"])
        self.assertEqual(pins.problems(recipe.pin, recipe.folder), [])
        self.assertEqual(recipe.pin["needed"], ["libc.so", "libm.so", "libdl.so"])
        self.assertIsNone(recipe.pin.get("data"), "Patricia liest beim Start keine Dateien")

    def test_omitted_files(self):
        source = registry.load(ROOT, "patricia").pin["source"]
        self.assertEqual(sorted(source["exclude"]), OMITTED)
        self.assertRegex(source["keptTree"], r"^[0-9a-f]{40}$")
        self.assertNotEqual(source["keptTree"], source["tree"])

    def test_flags_as_before(self):
        recipe = registry.load(ROOT, "patricia")
        for abi, want in OLD_FLAGS.items():
            got = {key: " ".join(value) for key, value in recipe.flags(abi).items()}
            self.assertEqual(got, want, abi)

    def test_components(self):
        """MIT-Programm, Teil Barrier mit GPL-Text; gemeinsame Teile wie bei Stockfish."""
        pin = registry.load(ROOT, "patricia").pin
        by_id = {comp["id"]: comp for comp in pin["components"]}
        self.assertEqual([comp["id"] for comp in pin["components"] if pins.is_program(comp)], ["patricia"])
        self.assertEqual(by_id["patricia"]["kind"], "permissive")
        self.assertEqual(by_id["patricia-barrier"]["spdx"], "GPL-3.0-or-later")
        self.assertTrue(by_id["patricia"]["modified"])
        # libc++ unter der gemeinsamen id (gleicher Inhalt bei allen Engines: tests/test_registry.py)
        self.assertIn("llvm-libcxx", by_id)
        self.assertNotIn("incbin", by_id, "eine andere Kopie als bei Stockfish: eigene id")

    def test_also_under_gpl(self):
        """Wegen der Klasse Barrier steht das Programm als Ganzes vorsorglich auch unter GPL-3.0-or-later. Sein Eintrag
        bekommt den Satz „Ihre Rechte“ und den GPL-Text."""
        recipe = registry.load(ROOT, "patricia")
        program = {comp["id"]: comp for comp in recipe.pin["components"]}["patricia"]
        self.assertEqual(program["alsoUnder"]["spdx"], "GPL-3.0-or-later")
        self.assertEqual(program["alsoUnder"]["licenceFile"], "licenses/GPL-3.0.txt")
        record = {"source": dict(recipe.pin["source"]), "abis": {"x86_64": {"path": "lib/x86_64/libpatricia.so"}}}
        main = notice.build_notice(recipe, record, "https://example.org/patricia.tar.gz")["entries"][0]
        self.assertEqual((main["id"], main["kind"], main["spdx"]), ("patricia", "permissive", "MIT"))
        self.assertIn("GNU GENERAL PUBLIC LICENSE", main["alsoUnder"]["licenceText"])
        self.assertIn("Copyright (c) 2024 Adam Kulju", main["licenceText"])
        self.assertEqual(main["texts"]["de"]["rights"],
                         "Ihre Rechte: Sie dürfen das Patricia-Programm nach der GPL nutzen, untersuchen, ändern und "
                         "weitergeben. Die Nutzungsbedingungen dieser App und von Google Play schränken diese Rechte "
                         "nicht ein.")
        self.assertIn("under the GPL you may use, study, change and share the Patricia program",
                      main["texts"]["en"]["rights"])

    def test_licence_names_in_bundle(self):
        """Drei Lizenztexte: COPYING (MIT von Patricia), GPL für Barrier, MIT von Fathom; keiner doppelt (auch der Text
        von alsoUnder steht nur einmal da)."""
        names = [name for name, _path, _exe in bundle.licence_items(registry.load(ROOT, "patricia"))]
        self.assertEqual(len(names), len(set(names)), names)
        self.assertEqual(names, ["LICENSES/GPL-3.0.txt", "LICENSES/MIT-Fathom.txt"])
        self.assertNotIn("LICENSES/MIT.txt", names, "das ist der Text des Rezepts")

    def test_smoke_fields(self):
        recipe = registry.load(ROOT, "patricia")
        runs = smoke.search_runs(recipe.smoke["searches"])
        self.assertEqual(len(runs), 4)
        self.assertEqual(runs[0], (["position startpos", "go nodes 100000"], ("e2e4",)),
                         "zuerst, frisch nach uci und isready: go nodes ohne Zeitangabe endet an der Knotengrenze "
                         "(Tiefe 12 braucht 130 416 Knoten) und prüft so patches/patricia-go-nodes.patch")
        self.assertEqual([lines[1] for lines, _moves in runs].count("go nodes 100000"), 1)
        self.assertEqual({moves for _lines, moves in runs[1:]}, {("d1d8",)})
        self.assertEqual({lines[1] for lines, _moves in runs[1:]}, {"go movetime 300"})
        self.assertEqual(recipe.smoke["multipv"], 3)
        self.assertNotIn("env", recipe.smoke)

    def test_go_nodes_head_names_smoke_search(self):
        """Der Kopf von patricia-go-nodes.patch beschreibt genau die Suche, die der Rauchtest schickt."""
        recipe = registry.load(ROOT, "patricia")
        first = recipe.smoke["searches"][0]
        text = (FOLDER / "patches" / "patricia-go-nodes.patch").read_text("utf-8")
        head = text[:text.index("diff --git ")]
        self.assertIn(f'"position {first["position"]}", "go {first["go"]}", expected "bestmove {first["bestmove"]}"',
                      " ".join(head.split()))
        self.assertNotIn("es.py", head[head.index("The smoke test"):], "die Prüfung ohne Werkzeugnamen beschrieben")


class Files(unittest.TestCase):
    def test_licence_files(self):
        pin = registry.load(ROOT, "patricia").pin
        for comp in pin["components"]:
            if comp.get("licenceFile"):
                self.assertEqual(sha256_file(FOLDER / comp["licenceFile"]), comp["licenceFileSha256"], comp["id"])
                self.assertNotIn(b"\r", (FOLDER / comp["licenceFile"]).read_bytes(), comp["id"])
        self.assertEqual((FOLDER / "licenses" / "GPL-3.0.txt").read_bytes(),
                         (ROOT / "stockfish" / "licenses" / "GPL-3.0.txt").read_bytes())
        self.assertIn("Copyright (c) 2024 Adam Kulju", (FOLDER / "licenses" / "MIT-Patricia.txt").read_text("utf-8"))

    def test_patches(self):
        recipe = registry.load(ROOT, "patricia")
        loaded = patches.load(recipe)
        self.assertEqual([patch.files for patch in loaded],
                         [["engine/src/search.h", "engine/src/uci.h"], ["engine/src/uci.h"], ["engine/src/uci.h"]])
        self.assertEqual([Path(patch.file).name for patch in loaded],
                         ["patricia-stop-race.patch", "patricia-quit-eof.patch", "patricia-go-nodes.patch"],
                         "go-nodes ändert die Zeile direkt vor einem Abschnitt von stop-race: diese Reihenfolge")
        for patch in loaded:
            head = patch.text[:patch.text.index("diff --git ")]
            lines = head.split("\n")
            self.assertEqual(lines[0], "SPDX-License-Identifier: MIT", patch.file)
            self.assertEqual(patch.meta["licence"], "MIT")
            self.assertEqual(lines[1], COPYRIGHT, patch.file)
            self.assertIn(f"(modified {patch.meta['date']})", lines[2], patch.file)
            self.assertFalse([line for line in lines if line.startswith(("---", "+++", "@@"))], patch.file)
            self.assertIsNone(DRIVE.search(head), patch.file)
            self.assertEqual(patch.newline, "crlf")
            prepared = patch.prepared()
            self.assertIn(b"\r\n", prepared)
            self.assertTrue(prepared.startswith(b"SPDX-License-Identifier: MIT\n"), "Kopfzeilen bleiben mit LF")


class Recipe(unittest.TestCase):
    def test_build(self):
        recipe = registry.load(ROOT, "patricia")
        with tempfile.TemporaryDirectory() as tmp:
            src = fake_tree(tmp)
            tools = FakeTools()
            used = recipe.build(tools, "arm64-v8a", Sources(src, Path(tmp) / "nets", {}), Path(tmp) / "patricia",
                                Path(tmp) / "obj", 2)
            embedded = recipe.embedded(Sources(src, Path(tmp) / "nets", {}))
            self.assertTrue(all(path.is_file() for path in embedded))
        call = tools.calls[0]
        self.assertEqual(used, ["engine/src/patricia.cpp", "engine/src/fathom/src/tbprobe.c"])
        self.assertEqual([extra for _path, extra in call["files"]], [[], ["-x", "c++"]])
        self.assertEqual(call["cwd"], src / "engine", "incbin liest nets/… relativ zum Arbeitsordner")
        self.assertEqual(call["cflags"], OLD_FLAGS["arm64-v8a"]["cxx"].split())
        self.assertTrue(call["cxx"])
        self.assertEqual(sorted(path.name for path in embedded), NETS)

    def test_check_tree(self):
        recipe = registry.load(ROOT, "patricia")
        with tempfile.TemporaryDirectory() as tmp:
            recipe.check_tree(fake_tree(tmp))
        for nets, files in ((NETS[:2], NETS), (NETS, NETS[:2]), (NETS + ["neu.nnue"], NETS + ["neu.nnue"])):
            with tempfile.TemporaryDirectory() as tmp, self.subTest(nets=nets, files=files):
                with self.assertRaises(EsError) as caught:
                    recipe.check_tree(fake_tree(tmp, nets, files))
                self.assertEqual(caught.exception.code, "source.tree_mismatch")


@unittest.skipUnless((STORE / "src" / "LICENSE").is_file(),
                     "kein Quellbaum im eigenen Speicher (.cache/); erst es.py build")
class Store(unittest.TestCase):
    """Gegen den Quellbaum im eigenen Speicher (nur lesend)."""

    def test_licences_equal_upstream(self):
        src = STORE / "src"
        self.assertEqual((src / "LICENSE").read_bytes(), (FOLDER / "licenses" / "MIT-Patricia.txt").read_bytes())
        self.assertEqual((src / "engine" / "src" / "fathom" / "LICENSE.txt").read_bytes(),
                         (FOLDER / "licenses" / "MIT-Fathom.txt").read_bytes())
        registry.load(ROOT, "patricia").check_tree(src)

    def test_omitted_in_store(self):
        stamp = read_json(STORE / "source.json")
        self.assertEqual(stamp.get("omitted"), OMITTED)
        for name in OMITTED:
            self.assertFalse((STORE / "src" / name).exists(), name)
        self.assertFalse((STORE / "src" / "gui").exists(), "der leere Ordner geht mit")
        self.assertEqual(json.loads((FOLDER / "pin.json").read_text("utf-8"))["source"]["keptTree"],
                         stamp.get("keptTree"))


if __name__ == "__main__":
    unittest.main()
