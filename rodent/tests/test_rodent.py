# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests des Rodent-Pakets: Pin und Datensätze, Patches, Ersatz-Header, Lizenztexte, Rezept

import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from common import datatree, filelist, notice, omit, patches, pins, registry, smoke
from common.errors import EsError
from common.fetch import Sources
from common.fsutil import read_json, sha256_file
from tests.helpers import COPYRIGHT, ROOT

FOLDER = Path(__file__).resolve().parents[1]           # der Ordner der Engine
STORE = ROOT / ".cache" / "rodent"
DRIVE = re.compile(r"(?:^|[\s(\"'])[A-Za-z]:[\\/]|\\Users\\|/home/")
# Flags des früheren, byte-gleichen Baus
OLD_FLAGS = {
    "arm64-v8a": {"cxx": "-O3 -std=c++14 -DNDEBUG -fno-rtti -finline-functions -w -pthread -fPIE -I<compat>",
                  "ld": "-pthread -static-libstdc++ -pie"},
    "x86_64": {"cxx": "-O3 -std=c++14 -DNDEBUG -fno-rtti -finline-functions -w -pthread -msse4.1 -mpopcnt -fPIE "
                      "-I<compat>", "ld": "-pthread -static-libstdc++ -pie"},
}


def recipe_class():
    return type(registry.load(ROOT, "rodent"))


def copy_with(tmp, dataset):
    """Eine Kopie des Ordners rodent/ (ohne out/) mit einem anderen ``dataset`` im Pin; liefert das Rezept."""
    folder = Path(tmp) / "rodent"
    shutil.copytree(FOLDER, folder, ignore=shutil.ignore_patterns("out", "__pycache__"))
    pin = json.loads((folder / "pin.json").read_text(encoding="utf-8"))
    pin["dataset"] = dataset
    (folder / "pin.json").write_text(json.dumps(pin, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return recipe_class()(folder)


class FakeTools:
    """Nimmt den Aufruf von compile_link auf, ohne zu übersetzen."""

    def __init__(self):
        self.calls = []

    def compile_link(self, abi, out, files, cflags, ldflags, *, cwd, jobs, objdir, cxx=True):
        self.calls.append({"abi": abi, "files": [(Path(path), list(extra)) for path, extra in files],
                           "cflags": list(cflags), "ldflags": list(ldflags), "cwd": Path(cwd), "cxx": cxx})


def fake_tree(root, home=True, wordexp=True):
    src = Path(root) / "src"
    folder = src / "sources" / "src"
    folder.mkdir(parents=True)
    (folder / "rodenthome.cpp").write_text('getenv("RODENT4HOME");\n' if home else "/sdcard/Rodent4/\n",
                                           encoding="utf-8")
    (folder / "util.cpp").write_text("#include <wordexp.h>\n" if wordexp else "\n", encoding="utf-8")
    for name in ("search.cpp", "attacks.cpp", "eval_pawn.cpp", "eval.cpp", "rodent.h"):
        (folder / name).write_text("// x\n", encoding="utf-8")
    return src


class Pin(unittest.TestCase):
    def test_schema_for_each_dataset(self):
        pin = json.loads((FOLDER / "pin.json").read_text(encoding="utf-8"))
        self.assertEqual(pin["dataset"], "full", "Vorgabe ist full")
        self.assertEqual(sorted(pin["datasets"]), ["full", "minimal"])
        with tempfile.TemporaryDirectory() as tmp:
            for name in pin["datasets"]:
                with self.subTest(dataset=name):
                    target = Path(tmp) / name
                    recipe = copy_with(target, name)
                    self.assertEqual(pins.problems(recipe.pin, recipe.folder), [])
                    self.assertEqual(recipe.dataset, name)

    def test_full_and_minimal(self):
        with tempfile.TemporaryDirectory() as tmp:
            full = copy_with(Path(tmp) / "a", "full").pin
            minimal = copy_with(Path(tmp) / "b", "minimal").pin
        chosen = json.loads((FOLDER / "pin.json").read_text(encoding="utf-8"))["datasets"]["minimal"]
        self.assertEqual(full["source"]["exclude"], ["mac/rodentIV"])
        self.assertIn("rodent-books-third", [comp["id"] for comp in full["components"]])
        self.assertEqual(minimal["source"]["exclude"], chosen["exclude"])
        self.assertEqual(minimal["source"]["keptTree"], chosen["keptTree"])
        self.assertEqual(minimal["patchedTree"], chosen["patchedTree"])
        self.assertNotEqual(minimal["patchedTree"], full["patchedTree"])
        self.assertEqual(minimal["data"]["origin"], chosen["origin"])
        self.assertNotIn("rodent-books-third", [comp["id"] for comp in minimal["components"]])
        self.assertEqual(len(minimal["components"]), len(full["components"]) - 1)
        self.assertNotEqual(pins.stamp_source(full), pins.stamp_source(minimal), "der Datensatz gehört zum Stempel")
        third = {comp["id"]: comp for comp in full["components"]}["rodent-books-third"]
        self.assertEqual(third["spdx"], "NOASSERTION", "die Lizenz der 21 Bücher bleibt ungeklärt")
        self.assertIn("no licence", third["evidence"], "full: der Beleg sagt offen, dass keine Lizenz genannt ist")
        self.assertEqual(notice.unconfirmed(full), [], "full: belegt, die Freigabe ist nicht mehr gesperrt")
        self.assertEqual(notice.unconfirmed(minimal), [], "minimal: frei")

    def test_prebuilt_program_left_out(self):
        """mac/rodentIV (fertiges Programm für macOS) fehlt in beiden Datensätzen."""
        pin = json.loads((FOLDER / "pin.json").read_text(encoding="utf-8"))
        self.assertEqual(pin["source"]["exclude"], ["mac/rodentIV"])
        self.assertIn("mac/rodentIV", pin["datasets"]["minimal"]["exclude"])
        self.assertNotIn("exclude", pin["datasets"]["full"], "full ist der Pin selbst")

    def test_unknown_dataset(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(EsError) as caught:
                copy_with(tmp, "gross")
        self.assertEqual((caught.exception.code, caught.exception.rc), ("pin.invalid", 4))
        self.assertIn("full, minimal", caught.exception.message)

    def test_without_datasets(self):
        """Ohne die beiden Felder gilt der Pin unverändert (die Auswahl lässt sich entfernen)."""
        pin = json.loads((FOLDER / "pin.json").read_text(encoding="utf-8"))
        del pin["dataset"], pin["datasets"]
        self.assertIs(pins.with_dataset(pin), pin)
        self.assertEqual(pins.problems(pin, FOLDER), [])

    def test_real_recipe(self):
        recipe = registry.load(ROOT, "rodent")
        self.assertEqual(recipe.binary, "rodent4")
        self.assertEqual(recipe.abis, ["arm64-v8a", "x86_64"])
        self.assertEqual(pins.problems(recipe.pin, recipe.folder), [])
        self.assertEqual(datatree.data_dir(recipe.pin), "rodent4")
        self.assertEqual(recipe.pin["needed"], ["libc.so", "libm.so", "libdl.so"])

    def test_flags_as_before(self):
        recipe = registry.load(ROOT, "rodent")
        for abi, want in OLD_FLAGS.items():
            got = {key: " ".join(value) for key, value in recipe.flags(abi).items()}
            self.assertEqual(got, want, abi)

    def test_shared_component(self):
        """libc++ unter der gemeinsamen id; dass sie bei allen Engines gleich ist, prüft tests/test_registry.py."""
        ids = [comp["id"] for comp in registry.load(ROOT, "rodent").pin["components"]]
        self.assertIn("llvm-libcxx", ids)

    def test_name_with_space_is_joined(self):
        """„das Rodent-IV-Programm“ (Durchkopplung im Satz „Ihre Rechte“)."""
        recipe = registry.load(ROOT, "rodent")
        record = {"source": pins.record_source(recipe.pin), "abis": {"x86_64": {"path": "lib/x86_64/librodent4.so"}}}
        result = notice.build_notice(recipe, record, "https://example.invalid/r.tar.gz")
        main = next(entry for entry in result["entries"] if entry["id"] == "rodent")
        self.assertIn("das Rodent-IV-Programm", main["texts"]["de"]["rights"])
        self.assertIn("the Rodent IV program", main["texts"]["en"]["rights"])

    def test_smoke_fields(self):
        recipe = registry.load(ROOT, "rodent")
        runs = smoke.search_runs(recipe.smoke["searches"])
        self.assertEqual(len(runs), 3)
        self.assertEqual({moves for _lines, moves in runs}, {("d1d8",)})
        self.assertEqual(recipe.smoke["env"], {"RODENT4HOME": "{dataDir}"})
        self.assertNotIn("multipv", recipe.smoke, "mit Buch spielt Rodent in der Grundstellung ohne Suche")


class Files(unittest.TestCase):
    def test_licence_files(self):
        pin = registry.load(ROOT, "rodent").pin
        for comp in pin["components"]:
            if comp.get("licenceFile"):
                self.assertEqual(sha256_file(FOLDER / comp["licenceFile"]), comp["licenceFileSha256"], comp["id"])
        self.assertEqual((FOLDER / "licenses" / "GPL-3.0.txt").read_bytes(),
                         (ROOT / "stockfish" / "licenses" / "GPL-3.0.txt").read_bytes())

    def test_patches(self):
        recipe = registry.load(ROOT, "rodent")
        loaded = patches.load(recipe)
        self.assertEqual([patch.files for patch in loaded],
                         [["sources/src/rodent.h"], ["sources/src/uci.cpp"], ["sources/src/search.cpp"],
                          ["personalities/deborah.txt", "personalities/spassky.txt", "personalities/strangler.txt"]])
        for patch in loaded:
            head = patch.text[:patch.text.index("diff --git ")]
            lines = head.split("\n")
            self.assertEqual(lines[0], f"SPDX-License-Identifier: {patch.meta['licence']}", patch.file)
            self.assertEqual(lines[1], COPYRIGHT, patch.file)
            self.assertIn(f"(modified {patch.meta['date']})", lines[2], patch.file)
            self.assertFalse([line for line in lines if line.startswith(("---", "+++", "@@"))], patch.file)
            self.assertIsNone(DRIVE.search(head), patch.file)
            self.assertEqual(patch.newline, "lf")

    def test_wordexp_header(self):
        text = (FOLDER / "compat" / "wordexp.h").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("/*\n * SPDX-License-Identifier: MIT\n"
                                        f" * {COPYRIGHT}\n * engine-sources: "))
        self.assertIn("#ifndef ENGINE_SOURCES_COMPAT_WORDEXP_H\n#define ENGINE_SOURCES_COMPAT_WORDEXP_H\n", text)
        self.assertNotIn("\r", text)
        self.assertIn("compat/wordexp.h", recipe_class().files)


class Recipe(unittest.TestCase):
    def test_build_order_and_flags(self):
        recipe = registry.load(ROOT, "rodent")
        with tempfile.TemporaryDirectory() as tmp:
            src = fake_tree(tmp)
            tools = FakeTools()
            used = recipe.build(tools, "x86_64", Sources(src, Path(tmp) / "nets", {}), Path(tmp) / "out" / "rodent4",
                                Path(tmp) / "obj", 2)
        call = tools.calls[0]
        names = ["attacks.cpp", "eval.cpp", "eval_pawn.cpp", "rodenthome.cpp", "search.cpp", "util.cpp"]
        self.assertEqual([path.name for path, _extra in call["files"]], names)
        self.assertEqual(used, [f"sources/src/{name}" for name in names])
        self.assertEqual(call["cwd"], src / "sources")
        self.assertIn(f"-I{(FOLDER / 'compat').as_posix()}", call["cflags"])
        self.assertNotIn("-I<compat>", call["cflags"])
        self.assertEqual(call["ldflags"], ["-pthread", "-static-libstdc++", "-pie"])
        self.assertTrue(call["cxx"])

    def test_check_tree(self):
        recipe = registry.load(ROOT, "rodent")
        for home, wordexp in ((False, True), (True, False)):
            with tempfile.TemporaryDirectory() as tmp, self.subTest(home=home, wordexp=wordexp):
                with self.assertRaises(EsError) as caught:
                    recipe.check_tree(fake_tree(tmp, home=home, wordexp=wordexp))
                self.assertEqual(caught.exception.code, "source.tree_mismatch")
        with tempfile.TemporaryDirectory() as tmp:
            recipe.check_tree(fake_tree(tmp))


@unittest.skipUnless((STORE / "src" / "LICENSE").is_file(),
                     "kein Quellbaum im eigenen Speicher (.cache/); erst es.py build")
class Store(unittest.TestCase):
    """Gegen den Quellbaum im eigenen Speicher (nur lesend)."""

    def test_licence_equals_upstream(self):
        self.assertEqual((STORE / "src" / "LICENSE").read_bytes(), (FOLDER / "licenses" / "GPL-3.0.txt").read_bytes())
        self.assertTrue(sha256_file(STORE / "src" / "sources" / "src" / "magicmoves.h").startswith("2373a66d"))
        registry.load(ROOT, "rodent").check_tree(STORE / "src")

    def test_datasets_in_numbers(self):
        """full 86 Dateien, 71.593.161 B; minimal 65 Dateien, 17.112.985 B; weg 21 Bücher. Gezählt im
        ungepatchten Speicher; die Daten nach patches/rodent-book-names.patch haben je 6 B weniger (deborah.txt)."""
        stamp = read_json(STORE / "source.json")
        if any(name.startswith("books/") for name in stamp.get("omitted") or []):
            self.skipTest("der Speicher hat den Datensatz minimal; die Zahlen von full brauchen den ganzen Baum")
        recipe = registry.load(ROOT, "rodent")
        files = recipe.data_files(STORE / "src")
        self.assertEqual((len(files), sum(path.stat().st_size for path in files.values())), (86, 71593161))
        pin = json.loads((FOLDER / "pin.json").read_text(encoding="utf-8"))
        books = [pattern for pattern in pin["datasets"]["minimal"]["exclude"] if pattern.startswith("books/")]
        gone = omit.chosen(filelist.walk(STORE / "src"), books)
        self.assertEqual(len(gone), 21)
        self.assertTrue(all(name.startswith("books/") for name in gone))
        self.assertEqual(sum((STORE / "src" / name).stat().st_size for name in gone), 54480176)
        rest = {name: path for name, path in files.items() if name not in gone}
        self.assertEqual((len(rest), sum(path.stat().st_size for path in rest.values())), (65, 17112985))


if __name__ == "__main__":
    unittest.main()
