# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests für mehrere Engines: libs, check-apk, notice, source-bundle (Patches, Zip, Module, Daten)

import hashlib
import json
import os
import tarfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from common import notice, registry
from tests.helpers import COPYRIGHT, run_cli
from tests.toys import BSD, GPL, MIT, PATCH_ONE, ToysCase

URL = "https://example.org/download/app-1/{bundle}.tar.gz"
PLAIN = "https://example.org/releases/app-1"


class Libs(ToysCase):
    def libs(self, *argv):
        return self.cli("libs", "--out", self.toys.tmp / "dist" / "jniLibs", *argv)

    def files(self):
        out = self.toys.tmp / "dist" / "jniLibs"
        return sorted(path.relative_to(out).as_posix() for path in out.rglob("*") if path.is_file())

    def test_collect_and_remove(self):
        self.ready("alpha", "beta", "delta")
        out = self.good(self.libs("alpha", "beta"))
        self.assertIn("4 Programme (4 kopiert, 0 unverändert, 0 entfernt)", out)
        self.assertIn(f"engineLibs={(self.toys.tmp / 'dist' / 'jniLibs').as_posix()}", out)
        self.assertEqual(self.files(), ["arm64-v8a/libalpha1.so", "arm64-v8a/libbeta1.so", "x86_64/libalpha1.so",
                                        "x86_64/libbeta1.so"])
        for abi in ("arm64-v8a", "x86_64"):
            self.assertEqual((self.toys.tmp / "dist" / "jniLibs" / abi / "libbeta1.so").read_bytes(),
                             self.program("beta", abi).read_bytes())
        listing = json.loads((self.toys.tmp / "dist" / "jniLibs.json").read_text(encoding="utf-8"))
        self.assertEqual(listing["engines"], ["alpha", "beta"])
        self.assertIn("0 kopiert, 4 unverändert", self.good(self.libs("alpha", "beta")))
        # eine entfernte Engine verschwindet, Fremdes bleibt und wird gemeldet
        foreign = self.toys.tmp / "dist" / "jniLibs" / "x86_64" / "libfremd.so"
        foreign.write_bytes(b"fremd")
        out = self.good(self.libs("beta", "delta"))
        self.assertIn("entfernt: x86_64/libalpha1.so", out)
        self.assertIn("Hinweis libs.foreign", out)
        self.assertEqual(self.files(), ["arm64-v8a/libbeta1.so", "arm64-v8a/libdelta1.so", "x86_64/libbeta1.so",
                                        "x86_64/libdelta1.so", "x86_64/libfremd.so"])

    def test_checked_against_the_records(self):
        self.ready("alpha", "beta")
        program = self.program("beta", "x86_64")
        program.write_bytes(program.read_bytes() + b"x")
        rc, _out, err = self.libs("alpha", "beta")
        self.assertEqual(rc, 1)
        self.assertIn("record.stale", err)
        self.assertFalse((self.toys.tmp / "dist").exists(), "vor jedem Schreiben geprüft")
        rc, _out, err = self.libs("delta")
        self.assertEqual(rc, 2)
        self.assertIn("args.record", err)

    def test_abis(self):
        self.ready("alpha")
        self.good(self.build("beta", "--abi", "x86_64"))
        self.good(self.cli("record", "beta"))
        out = self.good(self.libs("alpha", "beta"))
        self.assertIn("libs.uneven: beta fehlt für arm64-v8a", out)
        rc, _out, err = self.libs("alpha", "beta", "--abi", "arm64-v8a")
        self.assertEqual(rc, 1)
        self.assertIn("libs.abi_missing", err)
        self.good(self.libs("alpha", "beta", "--abi", "x86_64"))
        self.assertEqual(self.files(), ["x86_64/libalpha1.so", "x86_64/libbeta1.so"])

    def test_bad_calls(self):
        self.ready("alpha", "beta")
        rc, _out, err = self.cli("libs", "--out", self.toys.root / "alpha" / "out" / "jniLibs", "alpha")
        self.assertEqual(rc, 2)
        self.assertIn("args.out", err)
        pin = self.toys.pin("beta")
        pin["binary"] = "alpha1"
        self.toys.write_pin("beta", pin)
        self.good(self.build("beta"))
        self.good(self.cli("record", "beta"))
        rc, _out, err = self.libs("alpha", "beta")
        self.assertEqual(rc, 2)
        self.assertIn("libs.duplicate", err)
        rc, _out, err = self.libs("alle", "beta")
        self.assertEqual(rc, 2)
        self.assertIn("args.engines", err)


class CheckApkMany(ToysCase):
    def setUp(self):
        super().setUp()
        self.ready("beta", "delta")
        self.path = self.toys.tmp / "app.apk"

    def package(self, names, extra=()):
        with zipfile.ZipFile(self.path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name in names:
                for abi in ("arm64-v8a", "x86_64"):
                    archive.writestr(f"lib/{abi}/lib{name}1.so", self.program(name, abi).read_bytes())
            for name in extra:
                archive.writestr(name, b"x")
        return self.path

    def test_several_engines(self):
        path = self.package(["beta", "delta"])
        out = self.good(self.cli("check-apk", "beta", "delta", path, "--release"))
        self.assertIn("beta: APK app.apk: geprüft arm64-v8a, x86_64", out)
        self.assertIn("delta: APK app.apk: geprüft arm64-v8a, x86_64", out)
        self.assertNotIn("engine_unchecked", out)
        result = json.loads(self.good(self.cli("check-apk", "beta", "delta", path, "--json")))["result"]
        self.assertEqual(list(result["engines"]), ["beta", "delta"])
        out = self.good(self.cli("check-apk", "beta", path))
        self.assertIn("apk.engine_unchecked: libdelta1.so", out)

    def test_findings_name_the_engine(self):
        path = self.package(["beta"], ["lib/armeabi-v7a/libflutter.so"])
        rc, out, _err = self.cli("check-apk", "beta", "delta", path, "--json")
        self.assertEqual(rc, 1)
        findings = json.loads(out)["findings"]
        self.assertEqual({(item["code"], item["engine"]) for item in findings},
                         {("apk.missing", "delta")})
        rc, out, _err = self.cli("check-apk", "beta", "delta", path, "--release")
        self.assertEqual(rc, 1)
        self.assertIn("Befund apk.abi_without_engine: beta:", out)

    def test_records_per_engine(self):
        path = self.package(["beta", "delta"])
        record = self.toys.root / "delta" / "out" / "record.json"
        moved = self.toys.tmp / "delta-record.json"
        record.rename(moved)
        self.good(self.cli("check-apk", "beta", "delta", path, "--record", f"delta={moved}"))
        rc, _out, err = self.cli("check-apk", "beta", "delta", path, "--record", moved)
        self.assertEqual(rc, 2)
        self.assertIn("args.record", err)
        rc, _out, err = self.cli("check-apk", "beta", "delta", path)
        self.assertEqual(rc, 2)
        self.good(self.cli("check-apk", "delta", path, "--record", moved))

    def test_all(self):
        self.ready("alpha", "gamma")
        path = self.package(["alpha", "beta", "gamma", "delta"])
        rc, out, _err = self.cli("check-apk", "alle", path)
        self.assertEqual(rc, 1)                                         # alpha hat Daten, die hier fehlen
        self.assertEqual(out.count("Befund"), 2)                        # der Befund selbst und die Zusammenfassung
        self.assertIn("apk.data_missing: alpha:", out)


class NoticeMany(ToysCase):
    def setUp(self):
        super().setUp()
        self.ready("alpha", "beta", "gamma", "delta")

    def notice(self, *argv):
        return json.loads(self.good(self.cli("notice", *argv)))

    def test_one_engine_keeps_its_form(self):
        result = self.notice("alpha", "--source-url", PLAIN)
        self.assertEqual((result["format"], result["engine"], result["sourceUrl"]), (1, "alpha", PLAIN))
        self.assertEqual(result["entries"][0]["licenceText"].encode("utf-8"), GPL)

    def test_modified_from_the_patches(self):
        entry = self.notice("alpha", "--source-url", PLAIN)["entries"][0]
        self.assertTrue(entry["modified"])
        self.assertEqual([item["file"] for item in entry["patches"]], ["patches/one.patch", "patches/two.patch"])
        self.assertIn("geändert: one liefert 11; zweite Zeile (Stand 2026-11-08)", entry["texts"]["de"]["modified"])
        self.assertIn("Changed from the sources at 1: one returns 11; second line (as of 2026-11-08)",
                      entry["texts"]["en"]["modified"])

    def test_permissive_program(self):
        result = self.notice("beta", "--source-url", PLAIN, "--contact", "mail@example.invalid")
        entry = result["entries"][0]
        self.assertEqual((entry["kind"], entry["spdx"]), ("permissive", "MIT"))
        self.assertEqual(entry["licenceText"].encode("utf-8"), MIT)
        self.assertEqual(entry["paths"], ["lib/arm64-v8a/libbeta1.so", "lib/x86_64/libbeta1.so"])
        for lang, words in (("de", "Gewährleistung"), ("en", "warranty")):
            self.assertIn(words, entry["texts"][lang]["warranty"])
            self.assertNotIn("rights", entry["texts"][lang], "der Satz zu den Rechten gehört zur GPL")
        self.assertEqual(result["storeText"]["de"], f"Enthält Beta (MIT). Quelltext: {PLAIN}")
        text = notice.render_text(result)
        for part in ("Beta 1 – als eigenes Programm", "Copyright (c) 2026 beta authors", "libbeta1.so", "== English"):
            self.assertIn(part, text)

    def test_merged(self):
        result = self.notice("alle", "--source-url", URL, "--label", "app-1", "--contact", "mail@example.invalid")
        self.assertEqual((result["format"], result["engines"]), (2, ["alpha", "beta", "delta", "gamma"]))
        self.assertEqual(len(set(result["sourceUrls"].values())), 4)
        self.assertTrue(result["sourceUrls"]["beta"].endswith("-app-1.tar.gz"))
        self.assertEqual(len(result["binaries"]), 8)
        ids = [entry["id"] for entry in result["entries"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids.count("llvm-libcxx"), 1, "gleiche Teile einmal")
        shared = next(entry for entry in result["entries"] if entry["id"] == "llvm-libcxx")
        self.assertEqual(shared["embeddedIn"], ["alpha", "beta", "delta"])
        self.assertIn("enthalten in Alpha, Beta, Delta", shared["texts"]["de"]["line"])
        self.assertIn("included in Alpha, Beta, Delta", shared["texts"]["en"]["line"])
        # Lizenztexte einmal, auch wenn zwei Programme unter der GPL stehen
        self.assertEqual(sorted(text.encode("utf-8") for text in result["licenceTexts"].values()),
                         sorted([GPL, MIT, BSD, b"MIT tb\n"]))
        for entry in result["entries"]:
            if "licenceTextId" in entry:
                self.assertIn(entry["licenceTextId"], result["licenceTexts"])
            self.assertNotIn("licenceText", entry)
        for lang in ("de", "en"):
            self.assertEqual(result["storeText"][lang].count("GPL-3.0-or-later"), 2)
            self.assertEqual(result["storeText"][lang].count("https://"), 4)
            self.assertIn("Alpha, Beta, Delta, Gamma", result["termsClause"][lang])
        text = notice.render_text(result)
        self.assertEqual(text.count("als eigenes Programm mitgeliefert"), 4)
        self.assertEqual(text.count("Store-Text: "), 1)
        self.assertEqual(text.count("AGB-Satz: "), 1)

    def test_same_url_one_sentence(self):
        result = self.notice("alpha", "delta", "--source-url", PLAIN)
        self.assertEqual(result["storeText"]["en"],
                         f"Contains Alpha (GPL-3.0-or-later), Delta (GPL-3.0-or-later). Source code: {PLAIN}")

    def test_urls_per_engine(self):
        result = self.notice("alpha", "beta", "--source-url", "alpha=https://a.invalid/x?y=1",
                             "--source-url", "https://b.invalid/{engine}")
        self.assertEqual(result["sourceUrls"], {"alpha": "https://a.invalid/x?y=1", "beta": "https://b.invalid/beta"})
        rc, _out, err = self.cli("notice", "alpha", "beta", "--source-url", "alpha=https://a.invalid")
        self.assertEqual(rc, 2)
        self.assertIn("args.source_url", err)
        rc, _out, err = self.cli("notice", "alpha", "--source-url", URL)
        self.assertEqual(rc, 2)
        self.assertIn("args.label", err)
        rc, _out, err = self.cli("notice", "alpha", "--source-url", "https://a.invalid", "--source-url", "https://b")
        self.assertEqual(rc, 2)
        self.assertIn("args.option", err)

    def test_different_parts_with_the_same_id_stay(self):
        pin = self.toys.pin("delta")
        pin["components"][1]["version"] = "NDK anders"
        self.toys.write_pin("delta", pin)
        ids = [entry["id"] for entry in self.notice("alpha", "delta", "--source-url", PLAIN)["entries"]]
        self.assertEqual(ids, ["alpha", "llvm-libcxx", "delta", "delta/llvm-libcxx"])

    def test_release_rules_for_each(self):
        pin = self.toys.pin("beta")
        del pin["components"][2]["evidence"]
        self.toys.write_pin("beta", pin)
        rc, _out, err = self.cli("notice", "alpha", "beta", "--source-url", PLAIN, "--release")
        self.assertEqual(rc, 1)
        self.assertIn("notice.unconfirmed", err)
        rc, _out, err = self.cli("notice", "alpha", "--source-url", "https://x/<datei>", "--release")
        self.assertEqual(rc, 2)

    def test_version_2_of_gpl_has_texts(self):
        for spdx in ("GPL-2.0-or-later", "BSD-2-Clause", "BSD-3-Clause", "MIT", "Apache-2.0"):
            for lang in notice.LANGS:
                self.assertNotEqual(notice.licence_name(spdx, lang), spdx)


class BundleMany(ToysCase):
    def bundle(self, *argv):
        return self.cli("source-bundle", *argv, "--offline", "--label", "app-1", "--out", self.toys.tmp / "dist")

    def members(self, name):
        path = next((self.toys.tmp / "dist").glob(f"{name}-*.tar.gz"))
        with tarfile.open(path) as tar:
            return {member.name.split("/", 1)[1]: tar.extractfile(member).read() for member in tar.getmembers()
                    if member.isfile()}

    def test_one_call_one_package_each(self):
        self.ready("alpha", "beta", "gamma")
        out = self.good(self.bundle("alpha", "beta", "gamma", "--source-url", URL))
        self.assertEqual(out.count("Quellpaket: "), 3)
        alpha, beta, gamma = (self.members(name) for name in ("alpha", "beta", "gamma"))
        # Patches: die Dateien, das Verzeichnis der Änderungen, unveränderte Quellen
        self.assertEqual(alpha["engine-sources/alpha/patches/one.patch"].decode(), PATCH_ONE)
        self.assertEqual(alpha["store/alpha/src/src/one.cpp"], b"// eins\nint one() { return 1; }\n\n")
        changes = alpha["CHANGES"].decode("utf-8")
        for part in ("patches/one.patch  (2026-11-07, GPL-3.0-or-later)", "de: one liefert 11.", "en: one returns 11.",
                     "  src/one.cpp\n", "  src/two.cpp\n", hashlib.sha256(PATCH_ONE.encode()).hexdigest()):
            self.assertIn(part, changes)
        self.assertNotIn("src/three.cpp", changes)
        self.assertIn(b"alpha/compat/extra.h", b"\n".join(name.encode() for name in alpha))
        # Datenherkunft
        self.assertIn("de: aus dem Quellbaum", alpha["DATA"].decode("utf-8"))
        self.assertEqual(json.loads(alpha["DATA.json"])["version"], self.record("alpha")["data"]["version"])
        self.assertIn(self.record("alpha")["data"]["version"], alpha["BUILD.md"].decode("utf-8"))
        self.assertIn("Änderungen liegen vollständig im Quellpaket".encode("utf-8"), alpha["NOTICE"])
        # Zip-Quelle: Archiv und Baum
        self.assertEqual(beta["store/beta/beta-v1.zip"], (self.toys.cache / "beta" / "beta-v1.zip").read_bytes())
        self.assertIn("store/beta/src/source/main.c", beta)
        self.assertEqual(beta["COPYING"], MIT)
        self.assertEqual(beta["LICENSES/tb.txt"], b"MIT tb\n")
        self.assertIn(COPYRIGHT.encode("utf-8"), beta["LICENSES/MIT.txt"], "der Text des Rezepts (LICENSE)")
        self.assertNotIn("CHANGES", beta)
        # Go-Module
        self.assertIn("store/gamma/gomod/example.invalid/!board/@v/v1.0.0.zip", gamma)
        self.assertIn("store/gamma/gomod/example.invalid/!board/@v/v1.0.0.mod", gamma)
        for files in (alpha, beta, gamma):
            self.assertEqual(len(files["SHA256SUMS"].decode().splitlines()), len(files) - 1)

    def test_rebuild_from_each_package(self):
        self.ready("alpha", "beta", "gamma")
        self.good(self.bundle("alpha", "beta", "gamma"))
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        for name in ("alpha", "beta", "gamma"):
            unpacked = self.toys.tmp / f"unpacked-{name}"
            with tarfile.open(next((self.toys.tmp / "dist").glob(f"{name}-*.tar.gz"))) as tar:
                tar.extractall(unpacked, filter="data")
            top = next(unpacked.iterdir())
            os.chdir(top)
            with mock.patch("common.toolchain.find_toolchain", return_value=self.tools), \
                    mock.patch("common.hosttools.checks", self.checks):
                out = self.good(run_cli(["build", name, "--store", "store", "--offline", "--out", "out/jniLibs",
                                         "--work", "work", "--reference", "record.json", "--strict"],
                                        Path("engine-sources")))
            self.assertIn("SHA256SUMS:", out)
            self.assertEqual(out.count("Referenz record.json: gleich"), 2, name)
            os.chdir(here)

    def test_stale_record(self):
        self.ready("alpha")
        path = self.toys.root / "alpha" / "out" / "record.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        for change in ({"patchedTree": "sha256:" + "0" * 64}, {"data": {"version": "0" * 64}}):
            path.write_text(json.dumps({**record, **change}), encoding="utf-8")
            rc, _out, err = self.bundle("alpha")
            self.assertEqual(rc, 1)
            self.assertIn("record.stale", err)
        self.assertEqual(list((self.toys.tmp / "dist").glob("*.tar.gz")), [])

    def test_deterministic(self):
        self.ready("alpha")
        self.good(self.bundle("alpha"))
        path = next((self.toys.tmp / "dist").glob("alpha-*.tar.gz"))
        first = path.read_bytes()
        self.good(self.bundle("alpha"))
        self.assertEqual(path.read_bytes(), first)


class Registry(ToysCase):
    def test_a_folder_is_all_it_takes(self):
        self.assertEqual(registry.engines(self.toys.root), ["alpha", "beta", "delta", "gamma"])
        import shutil
        shutil.rmtree(self.toys.root / "gamma")
        self.assertEqual(registry.engines(self.toys.root), ["alpha", "beta", "delta"])
        self.ready("beta", "delta")
        shutil.rmtree(self.toys.root / "alpha")
        result = json.loads(self.good(self.cli("notice", "alle", "--source-url", PLAIN)))
        self.assertEqual(result["engines"], ["beta", "delta"])


if __name__ == "__main__":
    unittest.main()
