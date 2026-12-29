# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests der ausgelieferten Wahl (runtime.with_choice, --runtime-choice), der Versionsnamen in check-apk,
# von runtime.json, der JSON-Ausgabe von check-apk mit mehreren Engines und des Netzwegs von runtime.find

import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from common import apk, companions, notice, pins, runtime
from common.errors import EsError
from common.fsutil import WriteGuard
from tests.helpers import REAL_PIN, SandboxCase, git, make_elf, run_cli
from tests.test_elf import elf_with_versions
from tests.test_runtime import AAR, ARM, MODEL, RUNTIME, X86, X86_2, package, place, plain, sha
from tests.toys import ToysCase

URL = "https://example.org/releases/app-1/stockfish.tar.gz"
NOTES = {"rt-1.txt": b"Notices of the first choice\n", "rt-2.txt": b"Notices of the second choice\n"}


def copy(value):
    return json.loads(json.dumps(value))


def choice_pin(base=None):
    """Ein Pin (Vorlage: der echte Stockfish-Pin) mit einer Bibliothek in zwei Wahlen, je einem Lizenztext und einer
    Quelle je Wahl und einem Modell, dessen Ausgangsdatei als weitere Quelle angeboten wird."""
    pin = copy(base or REAL_PIN)
    pin["runtime"] = copy(RUNTIME)
    program = pin["components"][0]["id"]
    pin["components"] += [
        {"id": "rt-notes-1", "kind": "free", "name": "RT 1 notices", "spdx": "MIT", "embeddedIn": program,
         "licenceFile": "licenses/rt-1.txt", "licenceFileSha256": sha(NOTES["rt-1.txt"]), "for": ["rt-plain"],
         "evidence": "Test"},
        {"id": "rt-notes-2", "kind": "free", "name": "RT 2 notices", "spdx": "MIT", "embeddedIn": program,
         "licenceFile": "licenses/rt-2.txt", "licenceFileSha256": sha(NOTES["rt-2.txt"]), "for": ["rt-aar"]}]
    pin["companionSources"] = [
        {"id": "rt-src-1", "name": "RT 1 sources", "url": "https://example.org/rt-1.tar.gz", "sha256": "1" * 64,
         "size": 10, "for": ["rt-plain"], "note": {"de": "Quellen der ersten Wahl", "en": "sources of the first choice"}},
        {"id": "rt-src-2", "name": {"de": "RT 2, Quellen", "en": "RT 2 sources"}, "url": "https://example.org/rt-2.tar.gz",
         "sha256": "2" * 64, "size": 20, "for": ["rt-aar"],
         "note": {"de": "Quellen der zweiten Wahl", "en": "sources of the second choice"}},
        {"id": "model-file", "name": "model.bin", "url": "https://example.org/model.bin", **plain(MODEL),
         "for": ["model.bin"], "note": {"de": "die Datei selbst", "en": "the file itself"}}]
    return pin


class WithChoice(unittest.TestCase):
    def test_filter(self):
        pin = choice_pin()
        self.assertEqual(pins.problems(pin), [])
        self.assertIs(runtime.with_choice(pin, None), pin)
        self.assertEqual(runtime.open_choices(pin), ["librt.so"])
        chosen = runtime.with_choice(pin, "rt-aar")
        self.assertEqual([item["id"] for item in chosen["runtime"]["librt.so"]["choices"]], ["rt-aar"])
        self.assertEqual(runtime.open_choices(chosen), [])
        self.assertNotIn("rt-notes-1", [comp["id"] for comp in chosen["components"]])
        self.assertEqual([item["id"] for item in chosen["companionSources"]], ["rt-src-2", "model-file"])
        self.assertEqual(len(pin["runtime"]["librt.so"]["choices"]), 2, "der Pin selbst bleibt")
        self.assertEqual(notice.unconfirmed(runtime.with_choice(pin, "rt-plain")), [])
        self.assertEqual(notice.unconfirmed(chosen), ["rt-notes-2"])
        with self.assertRaises(EsError) as caught:
            runtime.with_choice(pin, "gibt-es-nicht")
        self.assertEqual((caught.exception.code, caught.exception.rc), ("runtime.choice", 2))

    def test_schema(self):
        pin = choice_pin()
        pin["companionSources"][2]["sha256"] = "0" * 64
        self.assertTrue(any("gleich denen von runtime[model.bin]" in text for text in companions.problems(pin)))
        pin = choice_pin()
        pin["companionSources"][0]["for"] = ["librt.so"]
        self.assertTrue(any("eine Bibliothek mit Wahlen" in text for text in companions.problems(pin)))
        pin = choice_pin()
        pin["components"][-1]["for"] = ["gibt-es-nicht"]
        self.assertTrue(any("for: Liste von ids der Wahlen" in text for text in pins.problems(pin)))
        for targets in (["model.bin"], ["librt.so"], ["rt-aar", "model.bin"]):      # auch Namen unter runtime
            pin["components"][-1]["for"] = targets
            self.assertEqual(pins.problems(pin), [], targets)
        pin = choice_pin()
        pin["runtime"]["librt.so"]["choices"][0]["versionSymbol"] = "VERS 1"
        self.assertTrue(any("versionSymbol" in text for text in pins.problems(pin)))
        pin = choice_pin()
        del pin["runtime"]["librt.so"]["choices"][0]["abis"]["arm64-v8a"]
        self.assertTrue(any("keine Datei für arm64-v8a" in text for text in pins.problems(pin)))
        pin = choice_pin()
        pin["components"][-1]["sameTermsAs"] = "gibt-es-nicht"
        self.assertTrue(any("sameTermsAs" in text for text in pins.problems(pin)))


class WithFiles(unittest.TestCase):
    """runtime.with_files für die ausgelieferten Laufzeitdateien (--runtime-file)."""

    def ids(self, pin, key):
        return [item["id"] for item in pin.get(key) or []]

    def test_filter(self):
        pin = choice_pin()
        self.assertIs(runtime.with_files(pin, None), pin)
        library = runtime.with_files(pin, ["librt.so"])
        self.assertEqual(list(library["runtime"]), ["librt.so"])
        self.assertEqual(self.ids(library, "companionSources"), ["rt-src-1", "rt-src-2"], "ohne die Quelle des Modells")
        self.assertIn("rt-notes-2", self.ids(library, "components"))
        model = runtime.with_files(pin, ["model.bin"])
        self.assertEqual(list(model["runtime"]), ["librt.so", "model.bin"], "die Bibliothek gilt immer als ausgeliefert")
        self.assertEqual(self.ids(model, "companionSources"), self.ids(pin, "companionSources"))
        self.assertIn("rt-notes-1", self.ids(model, "components"), "ihre Lizenztexte fallen nie still weg")
        everything = runtime.with_files(pin, ["librt.so", "model.bin"])
        self.assertEqual(everything["companionSources"], pin["companionSources"])
        self.assertEqual(model, everything)
        self.assertIsNone(runtime.with_libraries(pin, None))
        self.assertEqual(runtime.with_libraries(pin, ["model.bin"]), ["model.bin", "librt.so"])
        self.assertEqual(list(pin["runtime"]), ["librt.so", "model.bin"], "der Pin selbst bleibt")
        both = runtime.with_files(runtime.with_choice(pin, "rt-aar"), ["librt.so"])
        self.assertEqual(self.ids(both, "companionSources"), ["rt-src-2"])
        with self.assertRaises(EsError) as caught:
            runtime.with_files(pin, ["gibt-es-nicht.so"])
        self.assertEqual((caught.exception.code, caught.exception.rc), ("runtime.unknown", 2))

    def test_parts_of_a_model(self):
        """Ein Teil mit for auf ein Modell (etwa seine Gewichte) fällt mit dem Modell, und mit ihm eine weitere Quelle,
        die nur ihn nennt (sein Checkpoint); eine Quelle für einen Teil ohne for bleibt."""
        pin = choice_pin()
        program = pin["components"][0]["id"]
        pin["components"].append({"id": "weights", "kind": "free", "name": "Weights", "spdx": "MIT",
                                  "embeddedIn": program, "for": ["model.bin"], "evidence": "Test"})
        pin["companionSources"] += [
            {"id": "checkpoint", "name": "Checkpoint", "url": "https://example.org/c.pt", "sha256": "3" * 64,
             "size": 3, "for": ["weights"], "note": {"de": "Ausgangsdatei", "en": "source file"}},
            {"id": "program-src", "name": "Original", "url": "https://example.org/o.tar.gz", "sha256": "4" * 64,
             "size": 4, "for": [program], "note": {"de": "Original", "en": "original"}}]
        self.assertEqual(pins.problems(pin), [])
        library = runtime.with_files(pin, ["librt.so"])
        self.assertNotIn("weights", self.ids(library, "components"))
        self.assertEqual(self.ids(library, "companionSources"), ["rt-src-1", "rt-src-2", "program-src"])
        model = runtime.with_files(pin, ["model.bin"])
        self.assertIn("weights", self.ids(model, "components"))
        self.assertEqual(self.ids(model, "companionSources"),
                         ["rt-src-1", "rt-src-2", "model-file", "checkpoint", "program-src"])
        self.assertEqual(self.ids(runtime.with_choice(pin, "rt-aar"), "components")[-1], "weights",
                         "for mit einem Modell wirkt nicht auf die Wahl")


class NoticeAndBundle(SandboxCase):
    def setUp(self):
        super().setUp()
        self.sb.write_pin(choice_pin(self.sb.pin))
        for name, data in NOTES.items():
            (self.sb.root / "stockfish" / "licenses" / name).write_bytes(data)
        self.assertEqual(self.build()[0], 0)
        self.assertEqual(run_cli(["record", "stockfish"], self.sb.root)[0], 0)

    def notice(self, *extra):
        return run_cli(["notice", "stockfish", "--source-url", URL, *extra], self.sb.root)

    def test_notice_for_a_choice(self):
        rc, out, err = self.notice("--runtime-choice", "rt-aar")
        self.assertEqual(rc, 0, out + err)
        result = json.loads(out)
        self.assertEqual([item["id"] for item in result["companionSources"]], ["rt-src-2", "model-file"])
        self.assertNotIn("rt-notes-1", [entry["id"] for entry in result["entries"]])
        program = result["entries"][0]
        self.assertEqual(program["runtimeFiles"], ["lib/arm64-v8a/librt.so", "lib/x86_64/librt.so", "model.bin"])
        self.assertEqual(program["runtimeChoice"], {"librt.so": {"choice": "rt-aar", "version": "2"}})
        self.assertIn("RT 2 sources (https://example.org/rt-2.tar.gz)", program["texts"]["en"]["companions"])
        self.assertIn("RT 2, Quellen (https://example.org/rt-2.tar.gz)", program["texts"]["de"]["companions"])
        self.assertEqual(program["runtimeFilesScope"], "possible")
        rc, out, err = self.notice("--runtime-choice", "rt-aar", "--format", "text")
        self.assertIn("; mögliche Laufzeitdateien: lib/arm64-v8a/librt.so, lib/x86_64/librt.so, model.bin (librt.so 2)",
                      out)
        self.assertIn("; possible runtime files: lib/arm64-v8a/librt.so", out)
        rc, out, err = self.notice()
        self.assertEqual(rc, 0, out + err)
        result = json.loads(out)
        self.assertEqual(len(result["companionSources"]), 3, "ohne Wahl: alles, nur eine Probe")
        self.assertNotIn("runtimeChoice", result["entries"][0])

    def test_notice_with_runtime_files(self):
        """--runtime-file nennt die ausgelieferten Laufzeitdateien: nur sie auf der Lizenzseite (runtimeFilesScope
        shipped, Text „Laufzeitdateien“), ohne die Quellen und Lizenztexte der übrigen."""
        rc, out, err = self.notice("--runtime-choice", "rt-aar", "--runtime-file", "librt.so")
        self.assertEqual(rc, 0, out + err)
        result = json.loads(out)
        program = result["entries"][0]
        self.assertEqual((program["runtimeFiles"], program["runtimeFilesScope"]),
                         (["lib/arm64-v8a/librt.so", "lib/x86_64/librt.so"], "shipped"))
        self.assertEqual([item["id"] for item in result["companionSources"]], ["rt-src-2"])
        rc, out, err = self.notice("--runtime-file", "stockfish=model.bin", "--format", "text")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("; Laufzeitdateien: lib/arm64-v8a/librt.so, lib/x86_64/librt.so, model.bin\n", out)
        self.assertIn("; runtime files: lib/arm64-v8a/librt.so, lib/x86_64/librt.so, model.bin\n", out)
        self.assertNotIn("mögliche", out)
        self.assertIn("RT 1 notices", out, "nur das Modell genannt: die Lizenztexte der Bibliothek bleiben")
        self.assertIn("RT 1 sources", out)
        for value in ("gibt-es-nicht.so", "stockfish=gibt-es-nicht.so"):
            rc, out, err = self.notice("--runtime-file", value)
            self.assertEqual(rc, 2, out + err)
            self.assertIn("runtime.unknown", err)

    def test_bundle_with_runtime_files(self):
        out_dir = self.sb.tmp / "dist"
        rc, out, err = run_cli(["source-bundle", "stockfish", "--offline", "--source-url", URL, "--label", "app-1",
                                "--out", out_dir, "--runtime-choice", "rt-plain", "--runtime-file", "librt.so"],
                               self.sb.root)
        self.assertEqual(rc, 0, out + err)
        with tarfile.open(next(out_dir.glob("*.tar.gz"))) as tar:
            text = tar.extractfile(next(m for m in tar.getmembers() if m.name.endswith("/NOTICE"))).read()
        text = text.decode("utf-8")
        self.assertIn("; Laufzeitdateien: lib/arm64-v8a/librt.so, lib/x86_64/librt.so (librt.so 1)", text)
        self.assertNotIn("model.bin", text)

    def test_abi_in_notice_and_bundle(self):
        """--abi nennt nur die ausgelieferte ABI, auch bei den Laufzeitbibliotheken; source-bundle schreibt
        dieselbe Liste ins NOTICE und prüft die ABI, bevor es etwas holt oder schreibt."""
        rc, out, err = self.notice("--runtime-choice", "rt-aar", "--abi", "x86_64")
        self.assertEqual(rc, 0, out + err)
        result = json.loads(out)
        program = result["entries"][0]
        self.assertEqual(program["runtimeFiles"], ["lib/x86_64/librt.so", "model.bin"])
        self.assertEqual(program["paths"], result["binaries"])
        self.assertEqual([path.split("/")[1] for path in program["paths"]], ["x86_64"])
        out_dir = self.sb.tmp / "dist"
        rc, out, err = run_cli(["source-bundle", "stockfish", "--offline", "--source-url", URL, "--label", "app-1",
                                "--out", out_dir, "--runtime-choice", "rt-plain", "--abi", "x86_64"], self.sb.root)
        self.assertEqual(rc, 0, out + err)
        with tarfile.open(next(out_dir.glob("*.tar.gz"))) as tar:
            text = tar.extractfile(next(m for m in tar.getmembers() if m.name.endswith("/NOTICE"))).read()
        text = text.decode("utf-8")
        self.assertIn(f"Dateien im App-Paket: {program['paths'][0]}; mögliche Laufzeitdateien: lib/x86_64/librt.so, "
                      "model.bin (librt.so 1)\n", text)
        self.assertNotIn("arm64-v8a", text)
        other = self.sb.tmp / "dist-2"
        rc, out, err = run_cli(["source-bundle", "stockfish", "--offline", "--source-url", URL, "--label", "app-1",
                                "--out", other, "--abi", "armeabi-v7a"], self.sb.root)
        self.assertEqual(rc, 2, out + err)
        self.assertIn("args.abi", err)
        self.assertFalse(other.exists())

    def test_notice_hints_like_source_bundle(self):
        """Ohne --release nennt notice dieselben Hinweise wie source-bundle (auf stderr; source-bundle auf
        stdout), hier eine weitere Quelle ohne sha256 und einen Lizenztext ohne Beleg der Wahl."""
        pin = self.sb.pin
        del pin["companionSources"][1]["sha256"]
        self.sb.write_pin(pin)
        rc, out, err = self.notice("--runtime-choice", "rt-aar")
        self.assertEqual(rc, 0, out + err)
        json.loads(out)
        hints = [line for line in err.splitlines() if line.startswith("   Hinweis ")]
        self.assertEqual([line.split()[1] for line in hints],
                         ["bundle.companion_missing:", "notice.unconfirmed:", "notice.recipe_dirty:"],
                         "ohne Git gilt das Rezept als nicht committet")
        self.assertIn("rt-src-2", hints[0])
        self.assertIn("rt-notes-2", hints[1])
        rc, out, err = run_cli(["source-bundle", "stockfish", "--offline", "--source-url", URL, "--label", "app-1",
                                "--out", self.sb.tmp / "dist", "--runtime-choice", "rt-aar"], self.sb.root)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual([line for line in out.splitlines()
                          if line.startswith(("   Hinweis bundle.companion", "   Hinweis notice."))], hints[:2])
        self.assertEqual([line.replace("bundle.recipe_dirty", "notice.recipe_dirty") for line in out.splitlines()
                          if line.startswith("   Hinweis bundle.recipe_dirty")], hints[2:])

    def test_release_needs_the_choice(self):
        for extra, code, want in (([], "runtime.choice_required", 2), (["--runtime-choice", "x"], "runtime.choice", 2),
                                  (["--runtime-choice", "rt-aar"], "notice.unconfirmed", 1),
                                  (["--runtime-choice", "rt-plain"], "notice.recipe_dirty", 1)):
            with self.subTest(extra=extra):
                rc, out, err = self.notice(*extra, "--release")
                self.assertEqual(rc, want, out + err)
                self.assertIn(code, err)

    def test_release_succeeds_with_complete_offer(self):
        """Mit vollständigen companionSources, committetem Rezept und der Wahl geht --release durch: notice und
        source-bundle; das Paket hat nur den Lizenztext der Wahl."""
        git(self.sb.root.parent, "init", "--quiet", self.sb.root.name)
        git(self.sb.root, "add", "-A")
        git(self.sb.root, "commit", "--quiet", "-m", "Rezept")
        self.assertEqual(run_cli(["record", "stockfish"], self.sb.root)[0], 0)
        rc, out, err = self.notice("--runtime-choice", "rt-plain", "--release", "--contact", "Name, mail@example.org")
        self.assertEqual(rc, 0, out + err)
        out_dir = self.sb.tmp / "dist"
        rc, out, err = run_cli(["source-bundle", "stockfish", "--offline", "--release", "--source-url", URL,
                                "--label", "app-1", "--out", out_dir, "--runtime-choice", "rt-plain"], self.sb.root)
        self.assertEqual(rc, 0, out + err)
        with tarfile.open(next(out_dir.glob("*.tar.gz"))) as tar:
            names = {member.name.split("/", 1)[1] for member in tar.getmembers() if "/" in member.name}
            text = tar.extractfile(next(m for m in tar.getmembers() if m.name.endswith("/NOTICE"))).read()
        self.assertIn("LICENSES/rt-1.txt", names)
        self.assertNotIn("LICENSES/rt-2.txt", names)
        self.assertIn(b"RT 1 sources", text)
        self.assertNotIn(b"RT 2", text)
        rc, out, err = run_cli(["source-bundle", "stockfish", "--offline", "--release", "--source-url", URL,
                                "--label", "app-1", "--out", out_dir], self.sb.root)
        self.assertEqual(rc, 2, out + err)
        self.assertIn("runtime.choice_required", err)


class ReleaseNotes(unittest.TestCase):
    def test_provisional_note_blocks_once_complete(self):
        """Ein Arbeitsvermerk in note stünde auf der Lizenzseite: Sobald alle sha256 da sind, sperrt er --release."""
        pin = choice_pin()
        self.assertEqual(companions.release_problems(pin), [])
        pin["companionSources"][0]["note"] = {"de": "Spiegel noch nicht da", "en": "mirror not yet there"}
        found = companions.release_problems(pin)
        self.assertEqual([code for code, _message in found], ["bundle.companion_note"])
        self.assertIn("rt-src-1", found[0][1])
        del pin["companionSources"][1]["sha256"]
        self.assertEqual([code for code, _ in companions.release_problems(pin)], ["bundle.companion_missing"],
                         "solange eine sha256 fehlt, nur das")
        pin = choice_pin()
        pin["companionSources"][0]["note"] = {"de": "freie Quellen", "en": "open source code"}
        self.assertEqual(companions.release_problems(pin), [], "open source ist kein Vermerk")

    def test_size_and_https(self):
        pin = choice_pin()
        del pin["companionSources"][0]["size"]
        pin["companionSources"][1]["url"] = "http://example.org/rt-2.tar.gz"
        found = dict(companions.release_problems(pin))
        self.assertIn("size: rt-src-1", found["bundle.companion_missing"])
        self.assertIn("rt-src-2", found["bundle.companion_https"])


class SameTerms(unittest.TestCase):
    def test_sentence_and_merge(self):
        from common import registry
        from tests.helpers import ROOT
        from tests.test_notice import fake_record
        recipe = registry.load(ROOT, "stockfish")
        pin = copy(recipe.pin)
        program = pin["components"][0]
        pin["components"].append({"id": "weights", "kind": "free", "name": "Weights", "spdx": program["spdx"],
                                  "sameTermsAs": program["id"], "evidence": "Test"})
        self.assertEqual(pins.problems(pin), [])
        recipe.pin = pin
        result = notice.build_notice(recipe, fake_record(pin), URL)
        entry = result["entries"][-1]
        self.assertEqual(entry["sameTermsAs"], program["id"])
        self.assertIn(f"dieselben Bedingungen wie für {program['name']}", entry["texts"]["de"]["sameTerms"])
        self.assertIn("(GPL, sections 15 and 16)", entry["texts"]["en"]["sameTerms"])
        self.assertIn(URL, entry["texts"]["en"]["sameTerms"])
        self.assertIn("  " + entry["texts"]["de"]["sameTerms"], notice.render_text(result))
        merged = notice.merge([recipe], [result])
        self.assertEqual(merged["entries"][-1]["texts"]["de"]["sameTerms"], entry["texts"]["de"]["sameTerms"])
        pin["components"][-1]["spdx"] = "MIT"
        self.assertTrue(any("sameTermsAs" in text for text in pins.problems(pin)))


V1 = {abi: elf_with_versions(["VERS_1"], machine, payload=abi.encode() + b" one")
      for abi, machine in (("x86_64", 62), ("arm64-v8a", 183))}
V2 = {abi: elf_with_versions(["VERS_2"], machine, payload=abi.encode() + b" two")
      for abi, machine in (("x86_64", 62), ("arm64-v8a", 183))}
VERSIONED = {"librt.so": {"kind": "library", "choices": [
    {"id": "v-one", "version": "1", "from": "Test", "versionSymbol": "VERS_1",
     "abis": {abi: plain(data) for abi, data in V1.items()}},
    {"id": "v-two", "version": "2", "from": "Test", "versionSymbol": "VERS_2",
     "abis": {abi: plain(data) for abi, data in V2.items()}}]}}


class CheckApkVersions(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.pin = {"runtime": copy(VERSIONED), "abis": ["arm64-v8a", "x86_64"]}

    def check(self, library, **options):
        app = package(self.tmp / "app.apk", {"lib/x86_64/libprog.so": make_elf(machine=62),
                                              "lib/x86_64/librt.so": library})
        return apk.check_runtime(app, self.pin, "prog", **options)

    def codes(self, result, key):
        return [item["code"] for item in result[key]]

    def test_stripped_file_is_recognised_by_its_version(self):
        stripped = elf_with_versions(["VERS_1"], 62, payload=b"gestrippt")
        result = self.check(stripped)
        self.assertEqual((result["findings"], result["hints"]), ([], []))
        self.assertEqual(result["choices"], {"x86_64/librt.so": "v-one"})
        self.assertIn("Fassung 1 (Versionsname VERS_1) passt zur Wahl v-one des Pins", result["lines"][0])
        self.assertIn("erkannt ist nur die Fassung, nicht die Herkunft des Baus", result["lines"][0])
        self.assertEqual(self.check(V2["x86_64"])["choices"], {"x86_64/librt.so": "v-two"}, "byte-gleich")

    def test_foreign_version(self):
        foreign = elf_with_versions(["VERS_9"], 62)
        self.assertEqual(self.codes(self.check(foreign), "hints"), ["apk.runtime_version"])
        result = self.check(foreign, release=True)
        self.assertEqual(self.codes(result, "findings"), ["apk.runtime_version"])
        self.assertIn("VERS_9", result["findings"][0]["message"])
        self.assertEqual(result["choices"], {"x86_64/librt.so": None})

    def test_without_version_symbols_only_a_hint(self):
        for item in self.pin["runtime"]["librt.so"]["choices"]:
            del item["versionSymbol"]
        result = self.check(elf_with_versions(["VERS_9"], 62), release=True)
        self.assertEqual((self.codes(result, "findings"), self.codes(result, "hints")), ([], ["apk.runtime_unknown"]))

    def test_wanted_choice(self):
        self.assertEqual(self.codes(self.check(V1["x86_64"], wanted="v-one"), "findings"), [])
        result = self.check(V1["x86_64"], wanted="v-two")
        self.assertEqual(self.codes(result, "findings"), ["apk.runtime_choice"])

    def test_unreadable_versions_are_a_hint(self):
        """Versatz von PT_DYNAMIC über 2^63 (oder hinter dem Ende): kein Abbruch mit Traceback,
        sondern ein Hinweis (Versionsnamen nicht lesbar) und keine erkannte Wahl."""
        from tests.test_elf import P_OFFSET, patched
        for offset in (1 << 63, (1 << 64) - 1, 1 << 40):
            with self.subTest(offset=offset):
                result = self.check(patched(elf_with_versions(["VERS_1"], 62, payload=b"x"), P_OFFSET, offset),
                                    release=True)
                self.assertIn("apk.runtime_unknown", self.codes(result, "hints"))
                self.assertIn("Versionsnamen nicht lesbar", " ".join(item["message"] for item in result["hints"]))
                self.assertEqual(result["choices"], {"x86_64/librt.so": None})

    def test_unnamed_runtime_files(self):
        """--runtime-file: ein nicht genanntes Modell, das doch im Paket liegt, ist apk.runtime_unnamed. Eine Bibliothek
        gilt immer als genannt: ungenannt im Paket ist sie kein Befund, fehlt sie, ist das
        apk.runtime_missing (das Programm lädt sie bei jedem Start)."""
        self.pin["runtime"]["model.bin"] = {"kind": "model", **plain(MODEL)}
        app = package(self.tmp / "app.apk", {"lib/x86_64/libprog.so": make_elf(machine=62),
                                              "lib/x86_64/librt.so": V1["x86_64"], "assets/model.bin": MODEL},
                      stored=("assets/model.bin",))

        def codes(shipped):
            return self.codes(apk.check_runtime(app, self.pin, "prog", shipped=shipped), "findings")

        self.assertEqual(codes(None), [])
        self.assertEqual(codes(["librt.so", "model.bin"]), [])
        self.assertEqual(codes(["librt.so"]), ["apk.runtime_unnamed"])
        self.assertEqual(codes(["model.bin"]), [])
        bare = package(self.tmp / "bare.apk", {"lib/x86_64/libprog.so": make_elf(machine=62)})
        self.assertEqual(self.codes(apk.check_runtime(bare, self.pin, "prog", shipped=["model.bin"]), "findings"),
                         ["apk.runtime_missing"])
        self.assertEqual(self.codes(apk.check_runtime(bare, self.pin, "prog"), "findings"), ["apk.runtime_missing"])


class CheckApkJson(ToysCase):
    """check-apk --json mit zwei Engines, eine mit runtime: Jeder Eintrag nennt seine Engine, keine Listen; die
    erkannte Wahl und die Zeilen stehen im Ergebnis."""

    def test_entries_name_their_engine(self):
        self.ready("alpha", "beta")
        pin = self.toys.pin("beta")
        pin["runtime"] = copy(RUNTIME)
        self.toys.write_pin("beta", pin)
        files = {f"lib/{abi}/lib{name}1.so": self.program(name, abi).read_bytes()
                 for name in ("alpha", "beta") for abi in ("arm64-v8a", "x86_64")}
        files.update({"lib/x86_64/librt.so": X86, "lib/arm64-v8a/librt.so": ARM})
        app = package(self.toys.tmp / "app.apk", files)
        rc, out, err = self.cli("check-apk", "alpha", "beta", app, "--json")
        self.assertEqual(rc, 1, out + err)                  # alpha: Laufzeitdaten fehlen im Paket
        result = json.loads(out)
        items = result["hints"] + result["findings"]
        self.assertTrue(items)
        for item in items:
            self.assertIn(item.get("engine"), ("alpha", "beta"), item)
            self.assertFalse([key for key, value in item.items() if isinstance(value, list)], item)
        self.assertIn("apk.data_missing", [item["code"] for item in result["findings"] if item["engine"] == "alpha"])
        runtime_result = result["result"]["engines"]["beta"]["runtime"]
        self.assertEqual(runtime_result["choices"], {"arm64-v8a/librt.so": "rt-plain", "x86_64/librt.so": "rt-plain"})
        self.assertEqual(len(runtime_result["lines"]), 2)
        self.assertNotIn("runtime", result["result"]["engines"]["alpha"])
        rc, out, err = self.cli("check-apk", "alpha", "beta", app, "--json", "--runtime-choice", "rt-aar")
        result = json.loads(out)
        self.assertEqual({item["engine"] for item in result["findings"] if item["code"] == "apk.runtime_choice"},
                         {"beta"})
        rc, out, err = self.cli("check-apk", "alpha", "beta", app, "--runtime-choice", "alpha=rt-aar")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("runtime.choice", err)
        rc, out, err = self.cli("check-apk", "alpha", "beta", app, "--json", "--runtime-file", "model.bin")
        unnamed = [item for item in json.loads(out)["findings"] if item["code"] == "apk.runtime_unnamed"]
        self.assertEqual(unnamed, [], "librt.so im Paket, genannt nur das Modell: die Bibliothek gilt immer als genannt")
        rc, out, err = self.cli("check-apk", "alpha", "beta", app, "--json", "--runtime-file", "beta=librt.so")
        self.assertNotIn("apk.runtime_unnamed", [item["code"] for item in json.loads(out)["findings"]])
        rc, out, err = self.cli("check-apk", "alpha", "beta", app, "--runtime-file", "alpha=librt.so")
        self.assertEqual(rc, 2, out + err)
        self.assertIn("runtime.unknown", err)


class RuntimeCommand(SandboxCase):
    def setUp(self):
        super().setUp()
        pin = self.sb.pin
        pin["runtime"] = copy(RUNTIME)
        self.sb.write_pin(pin)
        place(self.sb.cache)
        self.out = self.sb.root / "stockfish" / "out" / "runtime"

    def runtime(self, *extra):
        return run_cli(["runtime", "stockfish", "--cache", self.sb.cache, "--offline", *extra], self.sb.root)

    def listed(self):
        return json.loads((self.out / "runtime.json").read_text(encoding="utf-8"))["files"]

    def test_choice_required_and_list(self):
        rc, out, err = self.runtime()
        self.assertEqual(rc, 2, out + err)
        self.assertIn("runtime.choice_required", err)
        self.assertFalse(self.out.exists())
        self.assertEqual(self.runtime("--name", "model.bin")[0], 0, "nur ein Modell: keine Wahl nötig")
        rc, out, err = self.runtime("--choice", "rt-plain")
        self.assertEqual(rc, 0, out + err)
        files = self.listed()
        self.assertEqual(files["jniLibs/x86_64/librt.so"], {"name": "librt.so", "abi": "x86_64", "choice": "rt-plain",
                                                            **plain(X86)})
        self.assertEqual(files["models/model.bin"]["choice"], None)
        self.assertNotIn("runtime.mixed_choices", out)
        rc, out, err = self.runtime("--choice", "rt-aar", "--abi", "x86_64")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("Hinweis runtime.mixed_choices", out)
        files = self.listed()
        self.assertEqual((files["jniLibs/x86_64/librt.so"]["choice"], files["jniLibs/arm64-v8a/librt.so"]["choice"]),
                         ("rt-aar", "rt-plain"))
        self.assertEqual(files["jniLibs/x86_64/librt.so"]["sha256"], sha(X86_2))


class Opener:
    """Statt urlopen: liefert data und merkt sich die URLs."""

    def __init__(self, data):
        self.data, self.urls = data, []

    def __call__(self, request, timeout):
        self.urls.append(request.full_url)
        return io.BytesIO(self.data)


class FindOverTheNet(unittest.TestCase):
    """Der Netzweg von runtime.find (gut, falsche Größe, falsche sha256); die Datei landet im Speicher, nie im
    Cache."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)
        self.store, self.cache, self.work = tmp / "store", tmp / "cache", tmp / "work"
        self.cache.mkdir()
        self.pin = {"runtime": copy(RUNTIME)}
        self.pin["runtime"]["model.bin"]["url"] = "https://example.org/model.bin"
        self.pin["runtime"]["librt.so"]["choices"][1]["archive"]["url"] = "https://example.org/rt.aar"

    def find(self, name, abi=None, data=b"", **options):
        opener = Opener(data)
        found = runtime.find("engine", self.pin, name, abi, store=self.store, caches=[self.cache], work=self.work,
                             guard=WriteGuard([self.cache]), offline=False, opener=opener, **options)
        return found, opener

    def test_good(self):
        found, opener = self.find("model.bin", data=MODEL)
        self.assertEqual((found["origin"], opener.urls), ("Speicher", ["https://example.org/model.bin"]))
        self.assertEqual((self.store / "engine" / "runtime" / "model.bin").read_bytes(), MODEL)
        found, opener = self.find("librt.so", "x86_64", data=AAR, wanted="rt-aar")
        self.assertEqual(found["path"].read_bytes(), X86_2)
        self.assertTrue((self.store / "engine" / "runtime" / "rt.aar").is_file())
        self.assertEqual(list(self.cache.rglob("*")), [], "nie in den Cache")
        found, opener = self.find("model.bin", data=b"")
        self.assertEqual(opener.urls, [], "liegt schon im Speicher")

    def test_wrong_size_and_hash(self):
        for data, code in ((MODEL + b"x", "net.size"), (MODEL[:-1] + b"y", "net.hash")):
            with self.subTest(code=code):
                with self.assertRaises(EsError) as caught:
                    self.find("model.bin", data=data)
                self.assertEqual((caught.exception.code, caught.exception.rc), (code, 4))
                self.assertEqual([path for path in self.store.rglob("*") if path.is_file()], [])
        with self.assertRaises(EsError) as caught:
            self.find("librt.so", "x86_64", wanted="rt-plain")
        self.assertEqual(caught.exception.code, "runtime.missing", "ohne url im Pin kein Netz")
        self.assertEqual(list(self.cache.rglob("*")), [])


class ExtractInMemory(unittest.TestCase):
    def test_nothing_written_on_mismatch(self):
        """Ein Mitglied mit falscher sha256 wird im Speicher gemessen und nie geschrieben."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            pin = {"runtime": copy(RUNTIME)}
            bad = package(tmp / "bad.aar", {"jni/x86_64/librt.so": X86})       # gleiche Größe, andere sha256 als im Pin
            pin["runtime"]["librt.so"]["choices"][1]["archive"].update(plain(bad.read_bytes()))
            pin["runtime"]["librt.so"]["choices"][1]["abis"]["x86_64"].update(size=len(X86))
            (tmp / "cache" / "engine" / "runtime").mkdir(parents=True)
            (tmp / "cache" / "engine" / "runtime" / "rt.aar").write_bytes(bad.read_bytes())
            guard = WriteGuard([tmp / "cache"])
            with mock.patch.object(guard, "write_bytes", wraps=guard.write_bytes) as written:
                with self.assertRaises(EsError) as caught:
                    runtime.find("engine", pin, "librt.so", "x86_64", store=tmp / "store", caches=[tmp / "cache"],
                                 work=tmp / "work", guard=guard, wanted="rt-aar")
            self.assertEqual(caught.exception.code, "runtime.hash")
            self.assertEqual(written.call_count, 0)
            self.assertFalse((tmp / "work").exists())


if __name__ == "__main__":
    unittest.main()
