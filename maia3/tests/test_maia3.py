# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests des Maia-3-Pakets: Pin mit Laufzeitdateien und weiteren Quellen, Bau wie android_build.py

import ast
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from common import bundle, companions, elf, notice, pins, registry, runtime, smoke
from common import record as records
from common.errors import EsError
from common.fetch import Sources
from common.fsutil import sha256_file
from common.toolchain import make_var
from tests.helpers import ROOT

FOLDER = Path(__file__).resolve().parents[1]           # der Ordner der Engine
STORE = ROOT / ".cache" / FOLDER.name / "src"           # der Quellbaum im eigenen Speicher (nach es.py build)
# Referenz: der Bau von tools/android_build.py am Stand des Pins, als Beleg-Import unter records/ (BUILD.md); Größe und
# sha256 je ABI stehen nur dort
REFERENCE_FILE = FOLDER / "records" / "v0.1.0-imported.json"
REFERENCE = {abi: (item["size"], item["sha256"]) for abi, item in records.load_reference(REFERENCE_FILE,
                                                                                         FOLDER.name)[1].items()}


def need_store(case):
    if not (STORE / "src" / "sources.mk").is_file():
        case.skipTest("kein Quellbaum im eigenen Speicher (.cache/); erst es.py build")


def assigned_lists(path):
    """{Name: Liste} der Zuweisungen NAME = [...] auf oberster Ebene einer Python-Datei (ohne sie auszuführen)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and isinstance(node.value, ast.List):
            found[node.targets[0].id] = ast.literal_eval(node.value)
    return found


class Pin(unittest.TestCase):
    def setUp(self):
        self.recipe = registry.load(ROOT, FOLDER.name)
        self.pin = self.recipe.pin

    def test_schema_and_basics(self):
        self.assertEqual(pins.problems(self.pin, FOLDER), [])
        self.assertEqual((self.recipe.binary, self.recipe.abis), ("maia3", ["arm64-v8a", "x86_64"]))
        self.assertEqual(self.pin["licence"], "AGPL-3.0-only")
        self.assertEqual(self.pin["needed"], ["libc.so", "libdl.so", "libm.so"])
        self.assertEqual((pins.kind(self.pin), pins.ref_kind(self.pin)), ("git", "tag"))
        self.assertEqual(pins.omitted(self.pin), [], "nichts weggelassen: der ganze Baum am Commit ist öffentlich")
        self.assertFalse(set(pins.OMIT_KEYS) & set(self.pin["source"]))
        self.assertEqual(pins.label(self.pin), "v0.1.0")
        self.assertTrue(self.pin["source"]["url"].startswith("https://"), "kein lokaler Pfad (record)")

    def test_runtime(self):
        self.assertEqual(runtime.names(self.pin, "library"), ["libonnxruntime.so"])
        self.assertEqual(runtime.names(self.pin, "model"), ["maia3-5m.onnx", "maia3-79m.onnx"])
        self.assertEqual(runtime.choice_ids(self.pin), ["ort-1.28.2-sherpa"], "eine Wahl: die Fassung, deren Quellen "
                         "angeboten werden")
        self.assertEqual(runtime.open_choices(self.pin), [], "bei einer Wahl muss niemand wählen")
        lib = runtime.expected(self.pin, "libonnxruntime.so", "x86_64")
        self.assertEqual(lib["size"], 25581120)
        self.assertEqual(runtime.version_symbols(self.pin, "libonnxruntime.so"), ["VERS_1.28.2"])

    def test_version_symbols_of_local_files(self):
        """Die Laufzeitbibliotheken, die hier liegen (es.py runtime), definieren den versionSymbol ihrer Wahl."""
        found = sorted((FOLDER / "out" / "runtime" / "jniLibs").glob("*/libonnxruntime.so"))
        if not found:
            self.skipTest("keine Bibliothek unter maia3/out/runtime (erst es.py runtime)")
        for path in found:
            data = path.read_bytes()
            same = runtime.matches(self.pin, "libonnxruntime.so", len(data), hashlib.sha256(data).hexdigest())
            if not same:
                continue
            wanted = runtime.choice(self.pin, "libonnxruntime.so", same[0])["versionSymbol"]
            self.assertEqual(elf.version_definitions(io.BytesIO(data)).count(wanted), 1, path)

    def test_release_is_allowed(self):
        """Quellangebot vollständig: jede weitere Quelle mit https-Adresse, Größe und sha256, jeder Lizenztext belegt."""
        self.assertEqual(notice.release_problems(self.pin), [])
        self.assertEqual(notice.unconfirmed(self.pin), [])

    def test_one_model_shipped(self):
        """--runtime-file: Eine App mit nur dem 5M-Modell nennt auf der Lizenzseite weder das 79M-Modell noch seine
        Gewichte, ihren Checkpoint oder die umgewandelte Datei (die Gewichte nennen ihr Modell unter for)."""
        shipped = runtime.with_files(self.pin, ["libonnxruntime.so", "maia3-5m.onnx"])
        self.assertEqual(list(shipped["runtime"]), ["libonnxruntime.so", "maia3-5m.onnx"])
        components = [comp["id"] for comp in shipped["components"]]
        self.assertIn("maia3-5m-weights", components)
        self.assertNotIn("maia3-79m-weights", components)
        offered = [item["id"] for item in shipped["companionSources"]]
        self.assertEqual([name for name in offered if "79m" in name], [])
        self.assertIn("maia3-5m-checkpoint", offered)
        self.assertIn("onnxruntime-1.28.2-src", offered)
        self.assertEqual(runtime.notice_files(shipped, ["arm64-v8a", "x86_64"])[0],
                         ["lib/arm64-v8a/libonnxruntime.so", "lib/x86_64/libonnxruntime.so", "maia3-5m.onnx"])

    def test_companions(self):
        """Die umgewandelten Modelle stehen in companionSources und unter runtime: for nennt die Datei, und Größe und
        sha256 sind gleich (companions.problems). Die Notizen sind dauerhaft (sie stehen auf der Lizenzseite)."""
        items = {item["id"]: item for item in companions.entries(self.pin)}
        for size in ("5m", "79m"):
            item, model = items[f"maia3-{size}-onnx"], self.pin["runtime"][f"maia3-{size}.onnx"]
            self.assertIn(f"maia3-{size}.onnx", item["for"])
            self.assertEqual((item["size"], item["sha256"]), (model["size"], model["sha256"]))
        for item in items.values():
            for lang in ("de", "en"):
                self.assertIsNone(companions.PROVISIONAL.search(item["note"][lang]), (item["id"], lang))

    def test_components(self):
        comps = {comp["id"]: comp for comp in self.pin["components"]}
        self.assertEqual([key for key, comp in comps.items() if pins.is_program(comp)], ["maia3-onnx-uci"])
        self.assertEqual(comps["maia3-onnx-uci"]["licenceFileUpstream"], self.pin["copying"])
        for key in ("maia3-upstream", "maia3-5m-weights", "maia3-79m-weights"):
            self.assertEqual(comps[key]["spdx"], "AGPL-3.0-only", key)
        self.assertEqual(comps["onnxruntime-notices"]["embeddedIn"], "onnxruntime")
        self.assertNotIn("embeddedIn", comps["maia3-upstream"], "das Programm ist abgeleitet, nicht enthalten")
        for key in ("maia3-5m-weights", "maia3-79m-weights"):
            self.assertEqual(comps[key]["sameTermsAs"], "maia3-onnx-uci", key)
        names = [name for name, _path, _exe in bundle.licence_items(self.recipe)]
        self.assertEqual(names, ["LICENSES/onnxruntime-MIT.txt", "LICENSES/onnxruntime-ThirdPartyNotices.txt"])

    def test_licence_files(self):
        for comp in self.pin["components"]:
            if not comp.get("licenceFile"):
                continue
            path = FOLDER / comp["licenceFile"]
            self.assertEqual(sha256_file(path), comp["licenceFileSha256"], comp["id"])
            data = path.read_bytes()
            self.assertNotIn(b"\r", data, comp["id"])
            data.decode("utf-8")
        if (STORE / "LICENSE").is_file():
            self.assertEqual((STORE / "LICENSE").read_bytes(), (FOLDER / "licenses" / "AGPL-3.0.txt").read_bytes())
            self.assertEqual((STORE / "third_party" / "onnxruntime" / "LICENSE").read_bytes(),
                             (FOLDER / "licenses" / "onnxruntime-MIT.txt").read_bytes())

    def test_notice_texts(self):
        record = {"source": pins.record_source(self.pin),
                  "abis": {abi: {"path": f"lib/{abi}/libmaia3.so"} for abi in self.recipe.abis}}
        result = notice.build_notice(self.recipe, record, "https://example.org/x.tar.gz", release=True)
        texts = result["entries"][0]["texts"]
        self.assertEqual(texts["de"]["licence"], "Lizenz: GNU Affero General Public License, Version 3.")
        self.assertIn("nicht unter der AGPL", texts["de"]["separateProgram"])
        self.assertIn("maia3-5m.pt", texts["en"]["companions"])
        self.assertEqual(len(result["companionSources"]), 6)
        lines = {entry["id"]: entry["texts"]["de"].get("line") for entry in result["entries"]}
        self.assertEqual(lines["onnxruntime"], "ONNX Runtime (libonnxruntime.so): MIT.")
        self.assertEqual(lines["maia3-upstream"], "maia3 (UofT CSSLab): AGPL-3.0-only.")
        weights = next(entry for entry in result["entries"] if entry["id"] == "maia3-5m-weights")
        self.assertIn("(AGPL, Abschnitte 15 und 16)", weights["texts"]["de"]["sameTerms"])
        self.assertIn("https://example.org/x.tar.gz", weights["texts"]["en"]["sameTerms"])
        program = result["entries"][0]
        self.assertEqual(program["runtimeFiles"], ["lib/arm64-v8a/libonnxruntime.so", "lib/x86_64/libonnxruntime.so",
                                                   "maia3-5m.onnx", "maia3-79m.onnx"])

    def test_build_md(self):
        text = (FOLDER / "BUILD.md").read_text(encoding="utf-8")
        self.assertIn(bundle.MARKER, text)
        for value in (self.pin["source"]["commit"], self.pin["source"]["tree"], self.pin["source"]["ref"]):
            self.assertIn(value, text)


class Recipe(unittest.TestCase):
    def setUp(self):
        self.recipe = registry.load(ROOT, FOLDER.name)

    def test_smoke(self):
        expect = self.recipe.smoke
        self.assertEqual(smoke.recipe_problems(expect, self.recipe.pin), [])
        self.assertNotIn("--no-info", expect["args"], "der MultiPV-Dialog braucht die info-Zeilen")
        self.assertIn("{dir}/maia3-5m.onnx", expect["args"])
        self.assertEqual(expect["runtime"], ["libonnxruntime.so", "maia3-5m.onnx"])
        self.assertIs(expect["translated"], False, "die arm64-ORT läuft nicht unter der Übersetzung des Emulators")
        self.assertEqual(smoke.device_args(self.recipe, "/d"), ["--model-file", "/d/maia3-5m.onnx",
                                                                "--use-uci-history", "--seed", "1"])

    def test_handshake_of_the_program_fits(self):
        need_store(self)
        lines = (STORE / "test" / "golden" / "handshake.txt").read_text(encoding="utf-8").splitlines()
        result = smoke.evaluate_uci([*lines, "bestmove e2e4", "exit=0"], self.recipe.smoke["expect_id"])
        self.assertTrue(result["ok"], result)
        self.assertEqual(smoke.evaluate_lines(lines, self.recipe.smoke["expect_lines"]), [])
        self.assertGreaterEqual(smoke.option_spin_max(lines, "MultiPV"), self.recipe.smoke["multipv"])

    def test_flags_as_android_build(self):
        """Flags wie tools/android_build.py am Stand des Pins (Bedingung für Byte-Gleichheit), dazu -Werror wie dort."""
        need_store(self)
        found = assigned_lists(STORE / "tools" / "android_build.py")
        for abi in self.recipe.abis:
            flags = self.recipe.flags(abi)
            self.assertEqual(flags["cxx"], [*found["CXXFLAGS"], "-Werror"], abi)
            self.assertEqual((flags["ld"], flags["libs"]), (found["LDFLAGS"], found["LDLIBS"]), abi)

    def test_sources_and_check_tree(self):
        need_store(self)
        names = self.recipe.names(STORE)
        self.assertEqual(names, make_var((STORE / "src" / "sources.mk").read_text(encoding="utf-8"), "SRCS"))
        self.assertEqual(names[0], "main.cpp")
        self.recipe.check_tree(STORE)
        pin = json.loads(json.dumps(self.recipe.pin))
        pin["runtime"]["maia3-5m.onnx"]["sha256"] = "0" * 64
        self.recipe.pin = pin
        with self.assertRaises(EsError) as caught:
            self.recipe.check_tree(STORE)
        self.assertEqual(caught.exception.code, "source.tree_mismatch")

    def test_build_calls(self):
        """Aufrufe wie android_build.py: Arbeitsordner die Wurzel, Quellen als src/<datei>, Objekte vor -ldl."""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            (src / "src" / "io").mkdir(parents=True)
            (src / "src" / "sources.mk").write_text("# x\nSRCS = main.cpp \\\n  io/console.cpp\nORT_SRCS = main.cpp\n",
                                                    encoding="utf-8")
            tools = mock.Mock()
            tools.cc.return_value = Path("clang++")
            tools.target.return_value = "--target=x86_64-linux-android24"
            calls = []
            with mock.patch("common.proc.run", side_effect=lambda cmd, **options: calls.append((cmd, options))):
                used = self.recipe.build(tools, "x86_64", Sources(src, Path(tmp) / "nets", {}), Path(tmp) / "out",
                                         Path(tmp) / "obj", 2)
        self.assertEqual(used, ["src/main.cpp", "src/io/console.cpp"])
        compiles = sorted(cmd for cmd, _options in calls[:2])
        self.assertEqual([cmd[-3:-2] for cmd in compiles], [["src/io/console.cpp"], ["src/main.cpp"]])
        self.assertTrue(all(options["cwd"] == src for _cmd, options in calls))
        link = calls[2][0]
        objects = [Path(tmp) / "obj" / "main.o", Path(tmp) / "obj" / "io_console.o"]
        self.assertEqual(link, [Path("clang++"), "--target=x86_64-linux-android24", *self.recipe.flags("x86_64")["ld"],
                                *objects, "-ldl", "-o", Path(tmp) / "out"])


class Record(unittest.TestCase):
    def test_reference(self):
        """Der Referenz-Beleg ist ein Import mit es.py import-reference aus dem Baubeleg von
        tools/android_build.py: Form wie <stand>-imported.json der anderen Engines, Commit und Tree des Pins (der
        Baubeleg nannte sie, dirty false), dieselben Flags wie das Rezept und dazu strip wie es.py build (llvm-strip
        --strip-all); ohne Pfade des Bau-Rechners."""
        reference = json.loads(REFERENCE_FILE.read_text(encoding="utf-8"))
        recipe = registry.load(ROOT, FOLDER.name)
        self.assertEqual(REFERENCE_FILE.name, f"{pins.label(recipe.pin)}-imported.json")
        self.assertEqual(reference["imported"]["from"], "build_record.json")
        self.assertEqual(reference["imported"]["tool"], "tools/android_build.py")
        self.assertRegex(reference["imported"]["sha256"], "^[0-9a-f]{64}$")
        self.assertEqual((reference["recipe"], reference["toolchain"]["host"]),
                         ({"commit": None, "dirty": None, "files": None}, None))
        self.assertTrue(pins.same_source(reference, recipe.pin))
        self.assertEqual(reference["source"], pins.record_source(recipe.pin))
        self.assertEqual((reference["source"]["commit"], reference["source"]["tree"]),
                         (recipe.pin["source"]["commit"], recipe.pin["source"]["tree"]))
        self.assertEqual(records.problems(reference), [])
        self.assertEqual(sorted(reference["abis"]), recipe.abis)
        self.assertEqual({key: reference["toolchain"][key] for key in ("ndk", "clang", "api")}, recipe.pin["toolchain"])
        for abi, item in reference["abis"].items():
            flags = {key: " ".join(value) for key, value in recipe.flags(abi).items()}
            self.assertEqual(item["flags"], {**flags, "strip": "--strip-all"}, abi)
            self.assertEqual(sorted(item["elf"]["needed"]), recipe.pin["needed"], abi)
            self.assertEqual((item["elf"]["align"], item["path"]), (16384, f"lib/{abi}/libmaia3.so"), abi)

    def test_last_build_reproduces(self):
        """Wenn ein Bau vorliegt: byte-gleich zu android_build.py (Größe und sha256 je ABI)."""
        built = [FOLDER / "out" / "jniLibs" / abi / "libmaia3.so" for abi in REFERENCE]
        if not all(path.is_file() for path in built):
            self.skipTest("kein Bau unter maia3/out/jniLibs")
        for (abi, (size, digest)), path in zip(REFERENCE.items(), built):
            data = path.read_bytes()
            self.assertEqual((len(data), hashlib.sha256(data).hexdigest()), (size, digest), abi)


if __name__ == "__main__":
    unittest.main()
