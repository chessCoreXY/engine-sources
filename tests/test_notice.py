# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests von notice: vier Einträge, Texte de/en, --source-url Pflicht, --release ohne Beleg, --abi,
# Hinweise ohne --release, alsoUnder

import copy
import json
import unittest

from common import bundle, notice, pins, registry
from common.errors import EsError
from common.fsutil import sha256_file
from tests.helpers import REAL_PIN, ROOT, SandboxCase, run_cli

URL = "https://example.org/releases/app-1.0/stockfish-sf_19-edb0d9db-app-1.0.tar.gz"


def fake_record(pin):
    return {"source": {"commit": pin["source"]["commit"]},
            "abis": {"x86_64": {"path": "lib/x86_64/libstockfish.so"},
                     "arm64-v8a": {"path": "lib/arm64-v8a/libstockfish.so"}}}


class Notice(unittest.TestCase):
    def setUp(self):
        self.recipe = registry.load(ROOT, "stockfish")
        self.result = notice.build_notice(self.recipe, fake_record(self.recipe.pin), URL, release=True)

    def test_entries(self):
        entries = {entry["id"]: entry for entry in self.result["entries"]}
        self.assertEqual(list(entries), ["stockfish", "stockfish-net", "llvm-libcxx", "incbin"])
        self.assertEqual({key: entry["spdx"] for key, entry in entries.items()},
                         {"stockfish": "GPL-3.0-or-later", "stockfish-net": "CC0-1.0",
                          "llvm-libcxx": "Apache-2.0 WITH LLVM-exception", "incbin": "Unlicense"})
        main = entries["stockfish"]
        self.assertEqual(main["paths"], ["lib/arm64-v8a/libstockfish.so", "lib/x86_64/libstockfish.so"])
        self.assertEqual(main["sourceUrl"], URL)
        self.assertFalse(main["modified"])
        self.assertEqual(main["copyright"], "Copyright (C) 2004-2026 The Stockfish developers (see AUTHORS file)")
        self.assertIn("GNU GENERAL PUBLIC LICENSE", main["licenceText"])
        self.assertIn("CC0 1.0 Universal", entries["stockfish-net"]["licenceText"])
        self.assertIn("ODbL", entries["stockfish-net"]["attribution"]["de"])
        self.assertTrue(all(entry["confirmed"] for entry in entries.values()))

    def test_texts_in_both_languages(self):
        main = self.result["entries"][0]
        for lang in ("de", "en"):
            texts = main["texts"][lang]
            for key in ("warranty", "separateProgram", "source", "rights", "notAffiliated", "storeText"):
                self.assertTrue(texts.get(key), (lang, key))
            self.assertIn(URL, texts["source"])
            self.assertTrue(self.result["termsClause"][lang])
            self.assertIn(URL, self.result["storeText"][lang])
        self.assertEqual(self.result["storeText"]["de"], f"Enthält Stockfish (GPL-3.0-or-later). Quelltext: {URL}")
        self.assertIn("Nicht verbunden mit dem Stockfish-Projekt.", main["texts"]["de"]["notAffiliated"])
        text = notice.render_text(self.result)
        self.assertIn("== Deutsch ==", text)
        self.assertIn("== English ==", text)
        self.assertNotIn("GNU GENERAL PUBLIC LICENSE", text)        # der volle Text liegt als Datei daneben

    def test_source_url_required(self):
        rc, _out, err = run_cli(["notice", "stockfish"], ROOT)
        self.assertEqual(rc, 2)
        self.assertIn("--source-url", err)
        with self.assertRaises(EsError) as caught:
            notice.build_notice(self.recipe, fake_record(self.recipe.pin), "")
        self.assertEqual(caught.exception.rc, 2)


class AlsoUnder(unittest.TestCase):
    """Pin-Feld ``alsoUnder``: ein freizügiges Programm, das als Ganzes vorsorglich
    auch unter der GPL steht, bekommt den Satz „Ihre Rechte“ der Copyleft-Vorlage und den GPL-Text; ohne das Feld
    bleibt alles, wie es war. Gebaut aus dem Pin von Stockfish, als wäre das Programm MIT."""

    def recipe(self, also=True):
        recipe = registry.load(ROOT, "stockfish")
        recipe.pin = copy.deepcopy(recipe.pin)
        program = recipe.pin["components"][0]
        cc0 = recipe.folder / "licenses" / "CC0-1.0.txt"
        program.update(kind="permissive", spdx="MIT", licenceFile="licenses/CC0-1.0.txt",
                       licenceFileSha256=sha256_file(cc0))
        if also:
            gpl = recipe.folder / "licenses" / "GPL-3.0.txt"
            program["alsoUnder"] = {"spdx": "GPL-3.0-or-later", "licenceFile": "licenses/GPL-3.0.txt",
                                    "licenceFileSha256": sha256_file(gpl)}
        return recipe

    def notice(self, recipe):
        return notice.build_notice(recipe, fake_record(recipe.pin), URL)

    def test_entry_and_rights(self):
        copyleft = notice.build_notice(registry.load(ROOT, "stockfish"), fake_record(REAL_PIN), URL)
        plain = self.notice(self.recipe(also=False))["entries"][0]
        self.assertNotIn("alsoUnder", plain)
        self.assertNotIn("rights", plain["texts"]["de"], "freizügig ohne alsoUnder: kein Satz „Ihre Rechte“")
        recipe = self.recipe()
        self.assertEqual(pins.problems(recipe.pin, recipe.folder), [])
        result = self.notice(recipe)
        main = result["entries"][0]
        self.assertEqual(main["alsoUnder"]["spdx"], "GPL-3.0-or-later")
        self.assertIn("GNU General Public License, Version 3 oder", main["alsoUnder"]["licenceName"]["de"])
        self.assertIn("GNU GENERAL PUBLIC LICENSE", main["alsoUnder"]["licenceText"])
        self.assertIn("CC0 1.0 Universal", main["licenceText"], "der eigene Text des Programms bleibt")
        for lang in ("de", "en"):
            self.assertEqual(main["texts"][lang]["rights"], copyleft["entries"][0]["texts"][lang]["rights"], lang)
            self.assertEqual({key: text for key, text in main["texts"][lang].items()
                              if key not in ("rights", "licence")},
                             {key: text for key, text in plain["texts"][lang].items() if key != "licence"},
                             "sonst wie ohne alsoUnder")
            self.assertTrue(main["texts"][lang]["licence"].startswith(plain["texts"][lang]["licence"] + " "), lang)
        self.assertIn("Vorsorglich gilt für das Programm als Ganzes auch die GNU General Public License",
                      main["texts"]["de"]["licence"])
        self.assertIn("is also available under the GNU General Public License", main["texts"]["en"]["licence"])
        self.assertIn("Ihre Rechte: Sie dürfen das Stockfish-Programm nach der GPL nutzen",
                      main["texts"]["de"]["rights"])
        text = notice.render_text(result)
        self.assertIn(main["texts"]["en"]["rights"], text)
        self.assertIn("Feld licenceText der Einträge und alsoUnder.licenceText;", text)
        self.assertNotIn("alsoUnder", notice.render_text(self.notice(self.recipe(also=False))))
        self.assertNotIn("alsoUnder", json.dumps(copyleft))

    def test_merge_and_bundle(self):
        recipe = self.recipe()
        merged = notice.merge([recipe], [self.notice(recipe)])
        also = merged["entries"][0]["alsoUnder"]
        self.assertNotIn("licenceText", also)
        self.assertIn("GNU GENERAL PUBLIC LICENSE", merged["licenceTexts"][also["licenceTextId"]])
        self.assertTrue(also["licenceTextId"].startswith("GPL-3.0-or-later-"))
        self.assertNotIn("alsoUnder.licenceText", notice.render_text(merged), "Format 2: in licenceTexts")
        names = [name for name, _path, _exe in bundle.licence_items(recipe)]
        self.assertEqual(names, ["LICENSES/CC0-1.0.txt", "LICENSES/GPL-3.0.txt"], "der GPL-Text kommt ins Paket")
        self.assertEqual([name for name, _path, _exe in bundle.licence_items(self.recipe(also=False))],
                         ["LICENSES/CC0-1.0.txt"])

    def test_schema_and_checksum(self):
        recipe = self.recipe()
        program = recipe.pin["components"][0]
        for change, want in (({"kind": "copyleft"}, "nur an einem Programm mit kind permissive"),
                             ({"alsoUnder": "GPL-3.0-or-later"}, "spdx, licenceFile und licenceFileSha256"),
                             ({"alsoUnder": {**program["alsoUnder"], "licenceFileSha256": "ab"}}, "licenceFileSha256"),
                             ({"alsoUnder": {**program["alsoUnder"], "licenceFile": "licenses/fehlt.txt"}},
                              "licenses/fehlt.txt fehlt")):
            with self.subTest(change=change):
                broken = copy.deepcopy(recipe.pin)
                broken["components"][0].update(change)
                found = [item for item in pins.problems(broken, recipe.folder) if "alsoUnder" in item]
                self.assertEqual(len(found), 1, found)
                self.assertIn(want, found[0])
        part = copy.deepcopy(recipe.pin)
        part["components"][1]["alsoUnder"] = program["alsoUnder"]
        self.assertTrue([item for item in pins.problems(part, recipe.folder) if "alsoUnder" in item], "nicht am Teil")
        program["alsoUnder"]["licenceFileSha256"] = "0" * 64
        with self.assertRaises(EsError) as caught:
            self.notice(recipe)
        self.assertEqual(caught.exception.code, "notice.licence_file")


class NoticeRelease(SandboxCase):
    def test_unconfirmed(self):
        pin = self.sb.pin
        del pin["components"][1]["evidence"]
        self.sb.write_pin(pin)
        record = self.sb.tmp / "record.json"
        record.write_text(json.dumps(fake_record(pin)), encoding="utf-8")
        rc, out, err = run_cli(["notice", "stockfish", "--record", record, "--source-url", URL], self.sb.root)
        self.assertEqual(rc, 0, out + err)
        self.assertFalse(json.loads(out)["entries"][1]["confirmed"])
        rc, out, err = run_cli(["notice", "stockfish", "--record", record, "--source-url", URL, "--release"],
                               self.sb.root)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("notice.unconfirmed", err)

    def record_file(self, pin=None):
        record = self.sb.tmp / "record.json"
        record.write_text(json.dumps(fake_record(pin or self.sb.pin)), encoding="utf-8")
        return record

    def notice(self, *extra):
        return run_cli(["notice", "stockfish", "--record", self.record_file(), "--source-url", URL, *extra],
                       self.sb.root)

    def test_text_lang_out_contact_store(self):
        rc, out, err = self.notice("--format", "text", "--lang", "en", "--contact", "mail@example.invalid",
                                   "--app-store", "")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("== English ==", out)
        self.assertNotIn("== Deutsch ==", out)
        self.assertIn("If this link no longer works: mail@example.invalid", out)
        self.assertIn("The terms of this app do not restrict these rights.", out)
        self.assertIn("Authors: see the list AUTHORS in the source package (store/stockfish/src/AUTHORS) and at "
                      "https://github.com/official-stockfish/Stockfish/blob/", out)
        target = self.sb.tmp / "notice.txt"
        rc, out, err = self.notice("--format", "text", "--out", target)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(out, "")
        data = target.read_bytes()
        self.assertNotIn(b"\r\n", data)
        self.assertIn("Gewährleistung".encode("utf-8"), data)
        self.assertIn("Die Nutzungsbedingungen dieser App und von Google Play".encode("utf-8"), data)

    def test_modified(self):
        pin = self.sb.pin
        pin["components"][0]["modified"] = True
        self.sb.write_pin(pin)
        rc, out, err = self.notice()
        self.assertEqual(rc, 1, out + err)
        self.assertIn("notice.modified_unlabelled", err)
        pin["components"][0].update(changes={"de": "Patch A", "en": "patch A"}, changedDate="2026-12-01")
        self.sb.write_pin(pin)
        rc, out, err = self.notice()
        self.assertEqual(rc, 0, out + err)
        texts = json.loads(out)["entries"][0]["texts"]
        self.assertIn("geändert: Patch A (Stand 2026-12-01)", texts["de"]["modified"])
        self.assertIn("Changed from the sources", texts["en"]["modified"])
        pin["components"][0]["modified"] = False
        pin["patches"] = ["patches/a.patch"]
        self.sb.write_pin(pin)
        rc, out, err = self.notice()
        self.assertEqual(rc, 4, out + err)                  # jeder Befehl prüft den Pin zuerst
        self.assertIn("pin.invalid", err)
        self.assertIn("modified muss true sein", err)
        with self.assertRaises(EsError) as caught:          # notice selbst prüft es weiterhin
            notice.build_notice(registry.load(self.sb.root, "stockfish"), fake_record(pin), URL)
        self.assertEqual(caught.exception.code, "notice.modified_mismatch")

    def test_release_refuses_placeholders(self):
        """Einbinde-Probe 3: --release nahm eine URL mit <besitzer> stillschweigend an."""
        placeholder = "https://github.com/<besitzer>/<repo>/releases/download/<tag>/<datei>"
        record = self.record_file()
        rc, out, err = run_cli(["notice", "stockfish", "--record", record, "--source-url", placeholder], self.sb.root)
        self.assertEqual(rc, 0, out + err)                  # ohne --release: lokale Probe
        for argv in (["--source-url", placeholder], ["--source-url", URL, "--contact", "<kontakt>"],
                     ["--source-url", "https://example.org/a>b"], ["--source-url", URL, "--contact", "Name <a@b>"]):
            rc, out, err = run_cli(["notice", "stockfish", "--record", record, *argv, "--release"], self.sb.root)
            self.assertEqual(rc, 2, argv)
            self.assertIn("args.placeholder", err)
            self.assertEqual(out, "")
        rc, out, err = self.notice("--contact", "Name, mail@example.org", "--release")
        self.assertNotIn("args.placeholder", err)           # der Kontakt ist gut ...
        self.assertEqual(rc, 1, out + err)                  # ... aber ohne Git gilt das Rezept als nicht committet
        self.assertIn("notice.recipe_dirty", err)
        with self.assertRaises(EsError) as caught:
            notice.build_notice(registry.load(self.sb.root, "stockfish"), fake_record(self.sb.pin), placeholder,
                                release=True)
        self.assertEqual((caught.exception.code, caught.exception.rc), ("args.placeholder", 2))

    def test_release_with_a_broken_url(self):
        """notice --release mit --source-url 'https://[bad/s.tgz' endete mit internal.error."""
        rc, out, err = run_cli(["notice", "stockfish", "--record", self.record_file(), "--source-url",
                                "https://[bad/s.tgz", "--release"], self.sb.root)
        self.assertEqual(rc, 2, out + err)
        self.assertIn("args.source_url", err)
        self.assertNotIn("internal.error", err)

    def test_abi_names_only_the_shipped_files(self):
        """notice nannte unter „Dateien im App-Paket“ und in binaries immer jede ABI des Belegs, auch wenn die
        App nur eine ausliefert; --abi (mehrfach) nennt nur diese, eine ABI ohne Beleg ist args.abi (2)."""
        rc, out, err = self.notice("--abi", "x86_64")
        self.assertEqual(rc, 0, out + err)
        result = json.loads(out)
        self.assertEqual(result["binaries"], ["lib/x86_64/libstockfish.so"])
        self.assertEqual(result["entries"][0]["paths"], ["lib/x86_64/libstockfish.so"])
        rc, out, err = self.notice("--abi", "x86_64", "--format", "text")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("Dateien im App-Paket: lib/x86_64/libstockfish.so\n", out)
        self.assertNotIn("arm64-v8a", out)
        rc, out, err = self.notice("--format", "text")
        self.assertIn("Dateien im App-Paket: lib/arm64-v8a/libstockfish.so, lib/x86_64/libstockfish.so\n", out)
        self.assertEqual(self.notice("--abi", "x86_64", "--abi", "arm64-v8a")[1], self.notice()[1],
                         "alle ABIs genannt: wie ohne --abi")
        for abi in ("armeabi-v7a", "x86"):
            rc, out, err = self.notice("--abi", "x86_64", "--abi", abi)
            self.assertEqual(rc, 2, out + err)
            self.assertIn("args.abi", err)
            self.assertIn(f"--abi {abi}: nicht im Beleg (arm64-v8a, x86_64)", err)
            self.assertEqual(out, "")

    def test_hints_without_release(self):
        """notice ohne --release gab keine Hinweise. Sie kommen jetzt wie bei source-bundle, auf stderr; das Dokument
        auf stdout bleibt, wie es war."""
        rc, out, err = self.notice()
        self.assertEqual(rc, 0, out + err)
        self.assertEqual([line.split()[1] for line in err.splitlines()], ["notice.recipe_dirty:"],
                         "ohne Git gilt das Rezept als nicht committet (wie bei --release); sonst kein Grund")
        pin = self.sb.pin
        del pin["components"][1]["evidence"]
        pin["nets"][self.sb.net_name]["url"] = "https://example.invalid/net.nnue"
        self.sb.write_pin(pin)
        record = self.record_file()
        want = notice.build_notice(registry.load(self.sb.root, "stockfish"), fake_record(pin), URL)
        for extra, document in (([], json.dumps(want, indent=2, ensure_ascii=False) + "\n"),
                                (["--format", "text"], notice.render_text(want))):
            rc, out, err = run_cli(["notice", "stockfish", "--record", record, "--source-url", URL, *extra],
                                   self.sb.root)
            self.assertEqual(rc, 0, out + err)
            self.assertEqual(out, document, "die Hinweise stehen nicht im Dokument")
            self.assertIn("   Hinweis bundle.placeholder_url: stockfish: URL unter .invalid (Platzhalter bis zur "
                          f"Veröffentlichung): nets.{self.sb.net_name}.url https://example.invalid/net.nnue (nur eine "
                          "Probe; --release verweigert das)\n", err)
            self.assertIn("   Hinweis notice.unconfirmed: stockfish: Lizenz ohne Beleg im Pin: stockfish-net (nur eine "
                          "Probe; --release verweigert das)\n", err)
            self.assertLess(err.index("bundle.placeholder_url"), err.index("notice.unconfirmed"), "wie source-bundle")
        target = self.sb.tmp / "notice.json"
        rc, out, err = self.notice("--out", target)
        self.assertEqual((rc, out), (0, ""), err)
        self.assertIn("notice.unconfirmed", err)
        self.assertNotIn(b"Hinweis notice.unconfirmed", target.read_bytes())
        rc, out, err = self.notice("--release")
        self.assertEqual(rc, 1, out + err)
        self.assertNotIn("Hinweis", out + err, "mit --release ein Fehler, kein Hinweis")

    def test_licence_file_checked(self):
        licence = self.sb.root / "stockfish" / "licenses" / "CC0-1.0.txt"
        licence.write_bytes(licence.read_bytes() + b"\n")
        rc, out, err = self.notice()
        self.assertEqual(rc, 1, out + err)
        self.assertIn("notice.licence_file", err)
        pin = self.sb.pin
        del pin["components"][1]["licenceFileSha256"]
        self.sb.write_pin(pin)
        self.assertEqual(self.notice()[0], 0)
        rc, out, err = self.notice("--release")
        self.assertEqual(rc, 1, out + err)
        self.assertIn("licenceFileSha256 fehlt", err)


if __name__ == "__main__":
    unittest.main()
