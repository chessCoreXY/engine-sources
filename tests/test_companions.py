# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests: AGPL-Namen, weitere Quellen im Quellangebot, Namen der Lizenztexte

import json
import unittest
from pathlib import Path

from common import bundle, companions, notice, pins, registry
from common.errors import EsError
from tests.helpers import REAL_PIN, ROOT, SandboxCase, run_cli
from tests.test_notice import URL, fake_record

SHA = "a" * 64
COMPANIONS = [
    {"id": "lib-src", "name": "Library 1.0, source archive", "url": "https://example.org/lib-1.0.tar.gz",
     "upstreamUrl": "https://example.org/lib", "sha256": SHA, "size": 123, "for": ["stockfish"],
     "note": {"de": "Quellen der Bibliothek", "en": "sources of the library"}},
    {"id": "weights", "name": "weights.pt", "url": "https://example.org/weights.pt",
     "note": {"de": "Ausgangsdatei, sha256 offen", "en": "source file, sha256 open"}},
]


class Schema(unittest.TestCase):
    def pin(self, items):
        pin = json.loads(json.dumps(REAL_PIN))
        pin["companionSources"] = items
        return pin

    def test_good_and_absent(self):
        self.assertEqual(companions.problems(self.pin(COMPANIONS)), [])
        self.assertEqual(pins.problems(self.pin(COMPANIONS)), [])
        self.assertEqual(companions.problems(REAL_PIN), [])
        self.assertEqual(companions.entries(REAL_PIN), [])
        self.assertEqual(companions.release_problems(REAL_PIN), [], "ohne den Schlüssel keine Sperre")
        self.assertEqual(notice.release_problems(REAL_PIN), [])
        pin = json.loads(json.dumps(REAL_PIN))
        pin["source"]["url"] = "https://example.invalid/engine.git"
        self.assertEqual(companions.release_problems(pin), [])
        self.assertEqual([code for code, _ in notice.release_problems(pin)], ["bundle.placeholder_url"],
                         "Platzhalter sperren jeden Pin, nicht nur Pins mit companionSources")

    def test_bad(self):
        base = COMPANIONS[0]
        cases = {"Liste verlangt": {"x": 1}, "id (Buchstaben": [dict(base, id="a b")],
                 ".name fehlt": [dict(base, name={"de": "nur deutsch"})],
                 "doppelt": [base, dict(base)], "unbekanntes Feld 'mirror'": [dict(base, mirror="x")],
                 ".url: http": [dict(base, url="ftp://example.org/x")], ".sha256: 64": [dict(base, sha256="abc")],
                 ".size: ganze Zahl": [dict(base, size="1")], ".note: de und en": [dict(base, note={"de": "x"})],
                 ".for: Liste von ids": [dict(base, **{"for": ["gibt-es-nicht"]})]}
        for text, value in cases.items():
            with self.subTest(text):
                found = companions.problems(self.pin(value))
                self.assertTrue(any(text in problem for problem in found), found)

    def test_release_problems(self):
        pin = self.pin(COMPANIONS)
        self.assertEqual([code for code, _message in companions.release_problems(pin)], ["bundle.companion_missing"])
        self.assertIn("weights", companions.release_problems(pin)[0][1])
        pin["companionSources"][1]["sha256"] = SHA
        found = companions.release_problems(pin)
        self.assertEqual([code for code, _message in found], ["bundle.companion_missing", "bundle.companion_note"],
                         "size fehlt; und sobald alle sha256 da sind, zählt der Arbeitsvermerk in note")
        self.assertIn("size: weights", found[0][1])
        self.assertIn("weights (de: 'offen')", found[1][1])
        pin["companionSources"][1].update(size=5, note={"de": "Ausgangsdatei", "en": "source file"})
        self.assertEqual(companions.release_problems(pin), [])
        pin["source"]["url"] = "https://example.invalid/engine.git"
        self.assertEqual(companions.release_problems(pin), [])
        found = notice.release_problems(pin)
        self.assertEqual([code for code, _message in found], ["bundle.placeholder_url"])
        self.assertIn("source.url https://example.invalid/engine.git", found[0][1])
        self.assertEqual(pins.placeholder_urls({"a": ["https://x.invalid/y", "https://invalid.org/"]}),
                         [("pin.a[0]", "https://x.invalid/y")])

    def test_release_values(self):
        """--release lehnt auch --source-url und --contact unter .invalid ab (die Werte für Proben)."""
        for url, contact in (("https://example.invalid/x.tar.gz", None), ("https://example.org/x.tar.gz",
                                                                          "Name, mail@example.invalid"),
                             ("https://example.org/x.tar.gz", "https://support.invalid/kontakt")):
            with self.subTest(url=url, contact=contact):
                with self.assertRaises(EsError) as caught:
                    notice.check_release_values(url, contact)
                self.assertEqual((caught.exception.code, caught.exception.rc), ("args.placeholder", 2))
        notice.check_release_values("https://example.org/invalid/x.tar.gz", "Name, mail@example.org")

    def test_placeholders_in_every_form(self):
        """Nicht nur http(s). Jedes Schema mit :// (über urlsplit) und die scp-Form von Git, als
        ganzer Wert und als Wort in einem Text; Groß und klein egal."""
        bad = ["https://x.invalid/a", "http://x.invalid", "ftp://mirror.example.invalid/a.tar.gz",
               "ssh://git@host.invalid/r.git", "git://host.invalid/r.git", "git+ssh://host.invalid:22/r.git",
               "git@host.invalid:r.git", "host.invalid:org/r.git", "user@sub.host.INVALID:/abs/r.git",
               "https://EXAMPLE.Invalid./x", "https://invalid/x", "siehe https://x.invalid/y.", "(git@x.invalid:r.git)",
               "https://[kaputt.invalid/x"]
        good = ["https://example.org/x", "git@example.org:r.git", "ftp://invalid.example.org/a",
                "https://x.invalidate.org", "Zeit: 10", "notes_engine.md 1: LICENSE", "com.example:artefakt:1.0",
                "mail@example.invalid", "x.invalid", "https://[::1]/x", "C:/Pfad/x.invalid"]
        for value in bad:
            with self.subTest(value=value):
                self.assertEqual(len(pins.placeholder_urls({"v": value})), 1)
        for value in good:
            with self.subTest(value=value):
                self.assertEqual(pins.placeholder_urls({"v": value}), [])
        text = "ftp://y.invalid/f siehe ssh://z.invalid/r"
        found = pins.placeholder_urls({"a": {"b": ["git@x.invalid:r.git", text]}})
        self.assertEqual(found, [("pin.a.b[0]", "git@x.invalid:r.git"), ("pin.a.b[1]", "ftp://y.invalid/f"),
                                 ("pin.a.b[1]", "ssh://z.invalid/r")])
        pin = json.loads(json.dumps(REAL_PIN))
        pin["components"][0]["upstreamUrl"] = "git@example.invalid:engine.git"
        self.assertEqual([code for code, _ in notice.release_problems(pin)], ["bundle.placeholder_url"])

    def test_release_values_not_a_url(self):
        """Eine --source-url, die urlsplit nicht zerlegen kann, ist args.source_url (2), kein
        Fehler im Werkzeug; ein Kontakt mit so einem Wort bricht nicht ab."""
        for url in ("https://[bad/s.tgz", "https://[::1/x"):
            with self.subTest(url=url), self.assertRaises(EsError) as caught:
                notice.check_release_values(url, None)
            self.assertEqual((caught.exception.code, caught.exception.rc), ("args.source_url", 2))
        notice.check_release_values("https://example.org/x.tar.gz", "Name, https://[kaputt")
        with self.assertRaises(EsError) as caught:
            notice.check_release_values("git@example.invalid:x.git", None)
        self.assertEqual(caught.exception.code, "args.placeholder")
        pin = json.loads(json.dumps(REAL_PIN))
        pin["companionSources"] = [dict(COMPANIONS[0], url="https://[kaputt/x.tar.gz")]
        self.assertTrue(any("lib-src" in text and "url" in text for text in companions.problems(pin)),
                        companions.problems(pin))


class NoticeText(unittest.TestCase):
    def setUp(self):
        self.recipe = registry.load(ROOT, "stockfish")

    def test_without_key_unchanged(self):
        result = notice.build_notice(self.recipe, fake_record(self.recipe.pin), URL)
        self.assertNotIn("companionSources", result)
        self.assertNotIn("companions", result["entries"][0]["texts"]["de"])
        self.assertNotIn("Weitere Quellen", notice.render_text(result))

    def test_with_key(self):
        self.recipe.pin = dict(self.recipe.pin, companionSources=COMPANIONS)
        result = notice.build_notice(self.recipe, fake_record(self.recipe.pin), URL)
        self.assertEqual([item["id"] for item in result["companionSources"]], ["lib-src", "weights"])
        texts = result["entries"][0]["texts"]
        self.assertEqual(texts["en"]["companions"], "The complete source offer also includes: Library 1.0, source archive "
                                                    "(https://example.org/lib-1.0.tar.gz); weights.pt "
                                                    "(https://example.org/weights.pt).")
        keys = list(texts["de"])
        self.assertEqual(keys[keys.index("source") + 1], "companions", "der Satz steht hinter dem Quelltext-Satz")
        text = notice.render_text(result)
        self.assertIn("- Library 1.0, source archive: https://example.org/lib-1.0.tar.gz (sha256 " + SHA + ", 123 B)",
                      text)
        self.assertIn("- weights.pt: https://example.org/weights.pt (sha256 fehlt, Angebot noch nicht vollständig)",
                      text)
        self.assertIn("(sha256 missing, offer not complete yet)", text)
        with self.assertRaises(EsError) as caught:
            notice.build_notice(self.recipe, fake_record(self.recipe.pin), URL, release=True)
        self.assertEqual((caught.exception.code, caught.exception.rc), ("bundle.companion_missing", 1))
        merged = notice.merge([self.recipe], [result])
        self.assertEqual(list(merged["companionSources"]), ["stockfish"])
        self.assertIn("(stockfish):", notice.render_text(merged))


class Release(SandboxCase):
    def setUp(self):
        super().setUp()
        pin = self.sb.pin
        pin["companionSources"] = COMPANIONS
        self.sb.write_pin(pin)
        self.assertEqual(self.build()[0], 0)
        self.assertEqual(run_cli(["record", "stockfish"], self.sb.root)[0], 0)

    def test_commands(self):
        rc, out, err = run_cli(["notice", "stockfish", "--source-url", URL, "--release"], self.sb.root)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("bundle.companion_missing", err)
        rc, out, err = run_cli(["source-bundle", "stockfish", "--offline", "--release", "--source-url", URL,
                                "--out", self.sb.tmp / "dist"], self.sb.root)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("bundle.companion_missing", err, "vor bundle.recipe_dirty: der Pin allein sperrt")
        rc, out, err = run_cli(["source-bundle", "stockfish", "--offline", "--source-url", URL, "--label", "t-1",
                                "--out", self.sb.tmp / "dist"], self.sb.root)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("Hinweis bundle.companion_missing", out)
        import tarfile
        archive = next((self.sb.tmp / "dist").glob("*.tar.gz"))
        with tarfile.open(archive) as tar:
            member = next(item for item in tar.getmembers() if item.name.endswith("/NOTICE"))
            text = tar.extractfile(member).read().decode("utf-8")
        self.assertIn("Weitere Quellen zum Quellangebot", text)
        self.assertIn("weights.pt: https://example.org/weights.pt (sha256 fehlt", text)


class Agpl(unittest.TestCase):
    def test_names_and_sentences(self):
        """Die AGPL hat Namen, Kurzform und Gewährleistungs-Verweis wie die GPL."""
        for spdx in ("AGPL-3.0-only", "AGPL-3.0-or-later"):
            info = notice.LICENCES[spdx]
            self.assertEqual(info["short"], "AGPL")
            self.assertEqual(info["warranty"]["de"], "AGPL, Abschnitte 15 und 16")
            self.assertTrue(info["de"].startswith("GNU Affero General Public License, Version 3"))
        recipe = registry.load(ROOT, "stockfish")
        pin = json.loads(json.dumps(recipe.pin))
        pin["components"][0]["spdx"] = "AGPL-3.0-only"
        recipe.pin = pin
        texts = notice.build_notice(recipe, fake_record(pin), URL)["entries"][0]["texts"]
        self.assertEqual(texts["de"]["licence"], "Lizenz: GNU Affero General Public License, Version 3.")
        self.assertIn("(AGPL, Abschnitte 15 und 16)", texts["de"]["warranty"])
        self.assertIn("Die App selbst steht nicht unter der AGPL.", texts["de"]["separateProgram"])
        self.assertIn("under the AGPL you may use, study, change and share", texts["en"]["rights"])


class LicenceNameClash(unittest.TestCase):
    class Fake:
        def __init__(self, components):
            self.folder = Path("x")
            self.pin = {"components": components}

    def test_fallback_taken_is_an_error(self):
        """Zwei Teile mit MIT-Texten ergeben verschiedene Namen; ist auch der Ausweichname vergeben, kommt ein Fehler
        mit Code statt eines doppelten Eintrags im Paket (vorher ValueError, Rückgabe 70)."""
        comps = [{"id": "prog", "kind": "permissive", "licenceFile": "licenses/MIT-prog.txt"},
                 {"id": "rt", "kind": "free", "embeddedIn": "prog", "licenceFile": "licenses/MIT-rt.txt"},
                 {"id": "c", "kind": "free", "embeddedIn": "prog", "licenceFile": "licenses/MIT.txt"}]
        names = [name for name, _path, _exe in bundle.licence_items(self.Fake(comps))]
        self.assertEqual(names, ["LICENSES/MIT-rt.txt", "LICENSES/MIT.c.txt"])
        clash = [comps[0], {"id": "d", "kind": "free", "embeddedIn": "prog", "licenceFile": "licenses/MIT.c.txt"},
                 comps[2]]
        with self.assertRaises(EsError) as caught:
            bundle.licence_items(self.Fake(clash))
        self.assertEqual((caught.exception.code, caught.exception.rc), ("bundle.licence_name", 4))


if __name__ == "__main__":
    unittest.main()
