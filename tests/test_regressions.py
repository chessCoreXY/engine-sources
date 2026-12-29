# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests gegen Rückfälle (Sperren, Schreibsperre, Datensatzwechsel, Zip, Pfadsuche)

"""Je früherem Befund ein Test an den Spiel-Engines (tests/toys.py) oder an der Stockfish-Sandbox. Kein Netz, kein
Gerät, kein Compiler."""

import json
import shutil
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from unittest import mock

from common import archive, fetch, pins, record, smoke
from common.base import BaseRecipe
from common.errors import EsError
from common.fsutil import WriteGuard, blob_ranges, find_paths
from tests.helpers import SandboxCase, snapshot
from tests.toys import ToysCase, zip_bytes

PLAIN = "https://example.org/releases/app-1"


def kept_tree(src, without):
    """Git-Tree-Id des Baums src ohne die Dateien without (wie keptTree im Pin)."""
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "src"
        shutil.copytree(src, copy, ignore=shutil.ignore_patterns(".git"))
        for name in without:
            (copy / name).unlink()
        return fetch.tree_id(copy)


class CacheUnderTarget(SandboxCase):
    """Ein Cache unter Speicher, Arbeitsordner oder Ausgabe wurde beim Export gelöscht."""

    def test_cache_below_store_or_out_is_refused(self):
        store = self.sb.tmp / "st"
        inner = store / "stockfish" / "src" / "inner"
        inner.mkdir(parents=True)
        (inner / "bleibt.txt").write_bytes(b"x")
        before = snapshot(store)
        for extra in (["--store", store, "--cache", inner],
                      ["--out", self.sb.tmp / "o", "--cache", self.sb.tmp / "o" / "c"],
                      ["--data-out", self.sb.tmp / "d", "--cache", self.sb.tmp / "d" / "c"]):
            rc, out, err = self.build(*extra)
            self.assertEqual(rc, 2, out + err)
            self.assertIn("args.cache", err)
        self.assertEqual(snapshot(store), before)

    def test_guard_refuses_to_remove_a_cache(self):
        cache = self.sb.tmp / "a" / "c"
        cache.mkdir(parents=True)
        guard = WriteGuard([cache])
        for action in (lambda: guard.rmtree(self.sb.tmp / "a"), lambda: guard.replace(self.sb.tmp / "x",
                                                                                      self.sb.tmp / "a")):
            with self.assertRaises(EsError) as caught:
                action()
            self.assertEqual(caught.exception.code, "fs.write_in_cache")
        self.assertTrue(cache.is_dir())
        guard.rmtree(self.sb.tmp / "b")                     # anderswo geht es


class PinSchema(ToysCase):
    """Ein Pin, der nicht zum Schema passt, hält jeden Befehl auf; doctor zählt ihn."""

    def test_every_command_stops(self):
        self.ready("alpha", "beta")
        pin = self.toys.pin("alpha")
        del pin["licence"]
        self.toys.write_pin("alpha", pin)
        for argv in (["build", "alpha", "--offline"], ["record", "alpha"], ["notice", "alpha", "--source-url", PLAIN],
                     ["libs", "--out", self.toys.tmp / "l", "alpha"]):
            rc, out, err = self.cli(*argv)
            self.assertEqual(rc, 4, argv)
            self.assertIn("pin.invalid", err)
        with mock.patch("common.toolchain.find_adb", side_effect=EsError("adb.missing", "kein adb", 3)):
            rc, out, _err = self.cli("doctor", "alpha")
        self.assertNotEqual(rc, 0)
        self.assertIn("Befund pin.invalid: alpha: pin.json: licence fehlt", out)

    def test_permissive_program_without_text(self):
        """Freizügiges Programm ohne Lizenztext; notice --release gab 0."""
        self.ready("beta")
        pin = self.toys.pin("beta")
        for key in ("licenceFile", "licenceFileSha256", "project"):
            pin["components"][0].pop(key, None)
        pin["components"][1]["embeddedIn"] = "gibt-es-nicht"
        self.toys.write_pin("beta", pin)
        rc, _out, err = self.cli("notice", "beta", "--source-url", PLAIN, "--release")
        self.assertEqual(rc, 4)
        for part in ("licenceFile fehlt", "project", "embeddedIn 'gibt-es-nicht'"):
            self.assertIn(part, err)

    def test_net_names(self):
        """Netznamen werden Dateinamen."""
        pin = self.toys.pin("alpha")
        pin["nets"] = {"../../evil.nnue": {"url": "https://x/y", "size": 1, "sha256": "0" * 64, "licence": "CC0-1.0"}}
        self.assertIn("nets[../../evil.nnue]: Name aus Buchstaben", "\n".join(pins.problems(pin)))


class Smoke(unittest.TestCase):
    def test_keep_smoke_only_with_the_same_data(self):
        """Rodent bleibt beim Wechsel full→minimal byte-gleich; der Rauchtest galt den alten Daten."""
        old = {"dataset": "full", "data": {"version": "a" * 64}, "abis": {"x86_64": {"sha256": "1"}},
               "smoke": {"x86_64": {"ok": True}}}
        new = {"dataset": "minimal", "data": {"version": "b" * 64}, "abis": {"x86_64": {"sha256": "1"}}}
        self.assertNotIn("smoke", record.keep_smoke(dict(new), old))
        same = {"dataset": "full", "data": {"version": "a" * 64}, "abis": {"x86_64": {"sha256": "1"}}}
        self.assertEqual(record.keep_smoke(dict(same), old)["smoke"], {"x86_64": {"ok": True}})
        self.assertNotIn("smoke", record.keep_smoke(dict(same, abis={"x86_64": {"sha256": "2"}}), old))

    def test_recipe_fields(self):
        """expect_id leer bestand jede Engine; die Vorgabe hat keins mehr."""
        self.assertEqual(BaseRecipe.smoke, {})
        self.assertIn("smoke.expect_id fehlt oder ist leer", "\n".join(smoke.recipe_problems(BaseRecipe.smoke)))
        self.assertTrue(smoke.recipe_problems({"expect_id": " "}))
        self.assertTrue(smoke.recipe_problems({"expect_id": "x", "multipv": 1}))
        self.assertTrue(smoke.recipe_problems({"expect_id": "x", "farbe": 1}))
        self.assertEqual(smoke.recipe_problems({"expect_id": "x", "multipv": 3, "env": {"A": "{dataDir}"},
                                                "handshake_varies": ["option name UCI_Elo type spin"]}), [])

    def test_handshake_varies(self):
        """Eine Engine misst ihre Spielstärke beim Start; die Zeile geht nur bis zum Anfang ein."""
        def shake(elo):
            return f"id name Example\noption name UCI_Elo type spin default {elo} min 1000 max {elo}\nuciok\n"

        varies = ["option name UCI_Elo type spin"]
        self.assertEqual(smoke.masked_handshake(shake(2250), varies), smoke.masked_handshake(shake(2500), varies))
        self.assertNotEqual(shake(2250), shake(2500))
        self.assertEqual(smoke.masked_handshake(shake(2250), []), shake(2250))


class ApkRelease(ToysCase):
    def package(self, extra=()):
        self.ready("alpha")
        source = self.toys.root / "alpha" / "out" / "data"
        path = self.toys.tmp / "app.apk"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for abi in ("arm64-v8a", "x86_64"):
                archive.writestr(f"lib/{abi}/libalpha1.so", self.program("alpha", abi).read_bytes())
            for file in source.rglob("*"):
                if file.is_file():
                    archive.writestr(f"assets/flutter_assets/assets/engines/{file.relative_to(source).as_posix()}",
                                     file.read_bytes())
            for name in extra:
                archive.writestr(f"assets/flutter_assets/assets/engines/alphadata/{name}", b"fremd")
        return path

    def test_extra_data_is_a_finding_for_release(self):
        """Eine Datei im Datenordner, die das Verzeichnis nicht nennt."""
        path = self.package(["books/players/ohne-lizenz.bin"])
        out = self.good(self.cli("check-apk", "alpha", path))
        self.assertIn("Hinweis apk.data_extra", out)
        rc, out, _err = self.cli("check-apk", "alpha", path, "--release")
        self.assertEqual(rc, 1, out)
        self.assertIn("Befund apk.data_extra", out)

    def test_unconfirmed_and_imported(self):
        """check-apk --release kennt die Lizenz-Sperre und lehnt Importe ab."""
        path = self.package()
        self.good(self.cli("check-apk", "alpha", path, "--release"))
        imported = self.record("alpha")
        imported["imported"] = {"from": "versions.json"}
        given = self.toys.tmp / "imported.json"
        given.write_text(json.dumps(imported), encoding="utf-8")
        rc, out, _err = self.cli("check-apk", "alpha", path, "--record", given, "--release")
        self.assertEqual(rc, 1, out)
        self.assertIn("Befund apk.record_imported", out)
        pin = self.toys.pin("alpha")
        del pin["components"][1]["evidence"]
        self.toys.write_pin("alpha", pin)
        self.assertIn("Hinweis notice.unconfirmed", self.good(self.cli("check-apk", "alpha", path)))
        rc, out, _err = self.cli("check-apk", "alpha", path, "--release")
        self.assertEqual(rc, 1, out)
        self.assertIn("Befund notice.unconfirmed: Lizenz ohne Beleg im Pin: llvm-libcxx", out)

    def test_notice_release_refuses_an_import(self):
        """notice --release nahm einen importierten Beleg an."""
        self.ready("alpha")
        imported = self.record("alpha")
        imported["imported"] = {"from": "versions.json"}
        given = self.toys.tmp / "imported.json"
        given.write_text(json.dumps(imported), encoding="utf-8")
        rc, _out, err = self.cli("notice", "alpha", "--record", given, "--source-url", PLAIN, "--release")
        self.assertEqual(rc, 1)
        self.assertIn("record.imported", err)
        rc, _out, err = self.cli("source-bundle", "alpha", "--record", given, "--source-url", PLAIN, "--offline",
                                 "--label", "x", "--out", self.toys.tmp / "dist", "--release")
        self.assertEqual(rc, 1)
        self.assertIn("record.imported", err)


class DatasetSwitch(ToysCase):
    """Mehr weglassen geht offline aus dem eigenen Speicher; zurück braucht Cache oder Netz."""

    def test_switch_offline(self):
        pin = self.toys.pin("alpha")
        drop = ["books/players/B.bin", "books/players/a.bin"]
        pin["dataset"] = "voll"
        pin["datasets"] = {"voll": {"note": {"de": "alles", "en": "all"}},
                           "klein": {"note": {"de": "ohne Spieler", "en": "without players"},
                                     "exclude": ["books/players/*.bin"],
                                     "keptTree": kept_tree(self.toys.cache / "alpha" / "src", drop),
                                     "excludeNote": {"de": "Probe", "en": "test"}}}
        self.toys.write_pin("alpha", pin)
        self.ready("alpha")
        self.assertEqual(self.record("alpha")["data"]["files"], 5)
        pin["dataset"] = "klein"
        self.toys.write_pin("alpha", pin)
        out = self.good(self.cli("build", "alpha", "--offline", "--jobs", "1"))
        self.assertIn("anderer Datensatz: 2 weitere Datei(en) weggelassen, Rest geprüft", out)
        self.good(self.cli("record", "alpha"))
        self.assertEqual(self.record("alpha")["data"]["files"], 3)
        stamp = json.loads((self.toys.root / ".cache" / "alpha" / "source.json").read_text(encoding="utf-8"))
        self.assertEqual(stamp["omitted"], drop)
        self.good(self.cli("build", "alpha", "--offline", "--jobs", "1"))         # danach wie immer
        pin["dataset"] = "voll"
        self.toys.write_pin("alpha", pin)
        rc, _out, err = self.cli("build", "alpha", "--offline", "--jobs", "1")
        self.assertEqual(rc, 4)
        self.assertIn("source.offline_missing", err)
        self.good(self.build("alpha"))                                            # mit --cache

    def test_named_files_must_stay(self):
        """copying und authorsFile darf source.exclude nicht weglassen."""
        for name in ("AUTHORS", "COPYING"):
            with self.subTest(name=name):
                shutil.rmtree(self.toys.root / ".cache", ignore_errors=True)
                pin = self.toys.pin("alpha")
                pin["source"].update(exclude=[name], keptTree=kept_tree(self.toys.cache / "alpha" / "src", [name]),
                                     excludeNote={"de": "Probe", "en": "test"})
                self.toys.write_pin("alpha", pin)
                rc, _out, err = self.build("alpha")
                self.assertEqual(rc, 4)
                self.assertIn("source.exclude", err)
                self.assertIn(name, err)


class GoCopy(ToysCase):
    def test_go_needs_a_working_copy(self):
        """Ein Go-Rezept ohne copy_tree schriebe go.sum in den Speicher."""
        recipe = self.toys.root / "gamma" / "recipe.py"
        recipe.write_text(recipe.read_text(encoding="utf-8").replace("    copy_tree = True\n", ""), encoding="utf-8")
        before = snapshot(self.toys.cache)
        rc, _out, err = self.build("gamma")
        self.assertEqual(rc, 5)
        self.assertIn("build.copy_tree", err)
        self.assertFalse((self.toys.root / ".cache" / "gamma" / "src" / "go.sum").exists())
        self.assertEqual(snapshot(self.toys.cache), before)


class Foreign(ToysCase):
    def test_libs_keeps_a_replaced_file(self):
        """libs löschte jede früher gelieferte Datei, auch eine von Hand ersetzte."""
        self.ready("beta", "delta")
        out = self.toys.tmp / "jniLibs"
        self.good(self.cli("libs", "--out", out, "beta"))
        (out / "x86_64" / "libbeta1.so").write_bytes(b"von Hand")
        text = self.good(self.cli("libs", "--out", out, "delta"))
        self.assertIn("entfernt: arm64-v8a/libbeta1.so", text)
        self.assertEqual((out / "x86_64" / "libbeta1.so").read_bytes(), b"von Hand")
        self.assertIn("Hinweis libs.foreign", text)

    def test_data_out_refuses_a_foreign_folder(self):
        """build --data-out entfernte Fremdes ohne die Prüfung von data --into."""
        target = self.toys.tmp / "app" / "assets"
        (target / "alphadata").mkdir(parents=True)
        (target / "alphadata" / "fremd.txt").write_bytes(b"x")
        rc, _out, err = self.build("alpha", "--data-out", target)
        self.assertEqual(rc, 2)
        self.assertIn("data.not_ours", err)
        self.assertTrue((target / "alphadata" / "fremd.txt").is_file())


class Zip(unittest.TestCase):
    def members(self, names):
        data = zip_bytes([(name, b"x", 0o100644) for name in names])
        with zipfile.ZipFile(BytesIO(data)) as packed:
            return archive.members(packed, "r")

    def test_folders_differing_in_case(self):
        """r/A/x.txt und r/a/y.txt fielen unter Windows in einen Ordner."""
        with self.assertRaises(EsError) as caught:
            self.members(["r/A/x.txt", "r/a/y.txt"])
        self.assertEqual(caught.exception.code, "source.zip")
        self.assertIn("Ordner fallen zusammen", caught.exception.message)
        with self.assertRaises(EsError):
            self.members(["r/a", "r/A/y.txt"])                  # Datei und Ordner, nur anders geschrieben
        self.assertEqual(len(self.members(["r/A/x.txt", "r/A/y.txt", "r/b/z.txt"])), 3)

    def test_names(self):
        """Konsolen-Namen, Kurznamen, .git."""
        for name in ("r/CONOUT$", "r/conin$.txt", "r/PROGRA~1/x", "r/.git/config", "r/.GIT"):
            self.assertIsNotNone(archive.name_problem(name), name)
        for name in ("r/a~b.txt", "r/.github/x.yml", "r/con1/x"):
            self.assertIsNone(archive.name_problem(name), name)


class PathSearch(unittest.TestCase):
    def test_blobs_with_the_same_start_in_any_order(self):
        """Drei Netze mit gleichen ersten 4 KiB, im Programm umgekehrt; nur eins wurde übersprungen."""
        head = bytes(range(256)) * 16
        first, second = head + b"A" * 5000, head + b"B" * 7000
        data = b"x" * 100 + second + b"y" * 50 + first + b"z" * 10
        self.assertEqual(blob_ranges(data, [first, second]),
                         [(100, 100 + len(second)), (150 + len(second), 150 + len(second) + len(first))])
        leak = b"c:\\users\\jemand\\"
        noisy = b"x" * 100 + second[:6000] + leak + second[6000 + len(leak):] + b"y"
        self.assertEqual(blob_ranges(noisy, [second]), [], "nur ein ganzes Blob zählt")
        self.assertTrue(find_paths(b"x" + first + leak, ["C:/Users/jemand"], exclude=[first]))


if __name__ == "__main__":
    unittest.main()
