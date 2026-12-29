# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests von check-apk mit synthetischen Zips (APK- und AAB-Layout)

import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from common.apk import check_package, uncompress_native_libraries
from tests.helpers import make_elf, run_cli, ROOT, REAL_PIN

X86 = make_elf(machine=62, payload=b"x86_64 program")
ARM = make_elf(machine=183, payload=b"arm64 program")
# BundleConfig.pb: optimizations (2) { uncompress_native_libraries (2) { enabled (1) } }
CONFIG_ON = bytes([0x12, 0x04, 0x12, 0x02, 0x08, 0x01])
CONFIG_LEGACY = bytes([0x12, 0x06, 0x0a, 0x00, 0x12, 0x02, 0x10, 0x02])   # wie ein echtes AAB mit useLegacyPackaging


def entry(data, abi):
    return {"path": f"lib/{abi}/libstockfish.so", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


RECORD = {"source": {"commit": REAL_PIN["source"]["commit"]},
          "abis": {"x86_64": entry(X86, "x86_64"), "arm64-v8a": entry(ARM, "arm64-v8a")}}


class CheckApk(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def package(self, files, name="app.apk", stored=False):
        path = self.tmp / name
        with zipfile.ZipFile(path, "w") as archive:
            items = files.items() if isinstance(files, dict) else files
            for member, data in items:
                archive.writestr(member, data, zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED)
        return path

    def codes(self, result, key="findings"):
        return sorted(((item["code"], item["abi"]) for item in result[key]),
                      key=lambda item: (item[0], item[1] or ""))

    def test_good_apk(self):
        path = self.package({"lib/x86_64/libstockfish.so": X86, "lib/arm64-v8a/libstockfish.so": ARM,
                             "lib/x86_64/libflutter.so": b"x", "classes.dex": b"dex"})
        result = check_package(path, RECORD, "stockfish", ["arm64-v8a", "x86_64"])
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["checked"], ["arm64-v8a", "x86_64"])
        self.assertEqual(result["hints"], [])
        self.assertEqual(check_package(path, RECORD, "stockfish", release=True)["findings"], [])

    def test_missing_hash_machine_align(self):
        path = self.package({"lib/x86_64/libstockfish.so": ARM})          # arm64-Datei im x86_64-Ordner
        result = check_package(path, RECORD, "stockfish", ["x86_64", "arm64-v8a"])
        codes = self.codes(result)
        self.assertIn(("apk.elf_machine", "x86_64"), codes)
        self.assertIn(("apk.hash", "x86_64"), codes)
        self.assertIn(("apk.missing", "arm64-v8a"), codes)
        aligned = make_elf(machine=62, aligns=(16384, 4096))
        record = {"abis": {"x86_64": entry(aligned, "x86_64")}}
        result = check_package(self.package({"lib/x86_64/libstockfish.so": aligned}, "b.apk"), record, "stockfish")
        self.assertEqual(self.codes(result), [("apk.align", "x86_64")])

    def test_elf_type_and_interp(self):
        exe = make_elf(machine=62, e_type=2, interp="/system/bin/linker")
        record = {"abis": {"x86_64": entry(exe, "x86_64")}}
        result = check_package(self.package({"lib/x86_64/libstockfish.so": exe}), record, "stockfish")
        self.assertEqual(self.codes(result), [("apk.elf_interp", "x86_64"), ("apk.elf_type", "x86_64")])
        broken = b"kein ELF"
        record = {"abis": {"x86_64": entry(broken, "x86_64")}}
        result = check_package(self.package({"lib/x86_64/libstockfish.so": broken}, "c.apk"), record, "stockfish")
        self.assertEqual(self.codes(result), [("apk.elf_type", "x86_64")])

    def test_unrecorded(self):
        record = {"abis": {"x86_64": RECORD["abis"]["x86_64"]}}
        path = self.package({"lib/x86_64/libstockfish.so": X86, "lib/arm64-v8a/libstockfish.so": ARM})
        result = check_package(path, record, "stockfish")
        self.assertEqual(self.codes(result), [("apk.unrecorded", "arm64-v8a")])

    def test_abi_subset_still_checks_every_program(self):
        """--abi x86_64 lässt ein falsches arm64-Programm nicht durch."""
        wrong = make_elf(machine=183, payload=b"anderes arm64-Programm")
        path = self.package({"lib/x86_64/libstockfish.so": X86, "lib/arm64-v8a/libstockfish.so": wrong})
        result = check_package(path, RECORD, "stockfish", ["x86_64"])
        self.assertEqual(self.codes(result), [("apk.hash", "arm64-v8a"), ("apk.size", "arm64-v8a")])
        self.assertEqual(result["checked"], ["arm64-v8a", "x86_64"])

    def test_duplicates_and_other_modules(self):
        wrong = make_elf(machine=62, payload=b"anderes x86_64-Programm")
        path = self.package({"base/lib/x86_64/libstockfish.so": X86, "base/lib/arm64-v8a/libstockfish.so": ARM,
                             "feature/lib/x86_64/libstockfish.so": wrong, "BundleConfig.pb": CONFIG_LEGACY},
                            "app.aab")
        result = check_package(path, RECORD, "stockfish", ["arm64-v8a", "x86_64"])
        self.assertEqual(self.codes(result), [("apk.duplicate", "x86_64"), ("apk.hash", "x86_64"),
                                              ("apk.size", "x86_64")])
        self.assertEqual(len(result["entries"]), 3)
        with self.assertWarns(UserWarning):             # zipfile warnt bei doppelten Namen
            twice = self.package([("lib/x86_64/libstockfish.so", X86), ("lib/x86_64/libstockfish.so", X86)],
                                 "twice.apk")
        result = check_package(twice, RECORD, "stockfish")
        self.assertEqual(self.codes(result), [("apk.duplicate", "x86_64")])

    def test_aab_layout(self):
        path = self.package({"base/lib/x86_64/libstockfish.so": X86, "base/lib/arm64-v8a/libstockfish.so": ARM,
                             "BundleConfig.pb": CONFIG_LEGACY, "base/manifest/AndroidManifest.xml": b""},
                            "app.aab", stored=True)
        result = check_package(path, RECORD, "stockfish", ["arm64-v8a", "x86_64"])
        self.assertEqual(result["kind"], "aab")
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["hints"], [])            # unkomprimiert im AAB ist normal; BundleConfig passt

    def test_aab_extraction_hints(self):
        self.assertIs(uncompress_native_libraries(CONFIG_ON), True)
        self.assertIs(uncompress_native_libraries(CONFIG_LEGACY), False)
        self.assertIsNone(uncompress_native_libraries(b""))
        for config, code in ((CONFIG_ON, "apk.libs_not_extracted"), (b"", "apk.extract_unchecked"),
                             (b"\x12\xff", "apk.extract_unchecked")):
            path = self.package({"base/lib/x86_64/libstockfish.so": X86, "BundleConfig.pb": config}, "a.aab")
            result = check_package(path, RECORD, "stockfish", ["x86_64"])
            self.assertEqual(result["findings"], [])
            self.assertEqual([item["code"] for item in result["hints"]], [code])

    def test_default_abis(self):
        path = self.package({"lib/x86_64/libstockfish.so": X86})
        result = check_package(path, RECORD, "stockfish")
        self.assertEqual(result["checked"], ["x86_64"])
        self.assertEqual(self.codes(result, "hints"), [("apk.abi_not_in_package", "arm64-v8a")])
        result = check_package(path, RECORD, "stockfish", ["arm64-v8a"])
        self.assertEqual(self.codes(result), [("apk.missing", "arm64-v8a")])
        empty = self.package({"classes.dex": b""}, "leer.apk")
        self.assertEqual(self.codes(check_package(empty, RECORD, "stockfish")), [("apk.missing", None)])
        flutter_only = self.package({"lib/x86_64/libflutter.so": b"x"}, "nur-flutter.apk")
        self.assertEqual(self.codes(check_package(flutter_only, RECORD, "stockfish")),
                         [("apk.missing", None), ("apk.missing", "x86_64")])

    def test_hints(self):
        path = self.package({"lib/x86_64/libstockfish.so": X86, "lib/armeabi-v7a/libflutter.so": b"x"},
                            stored=True)
        result = check_package(path, RECORD, "stockfish", ["x86_64"])
        self.assertEqual(result["findings"], [])
        self.assertEqual(self.codes(result, "hints"), [("apk.abi_without_engine", "armeabi-v7a"),
                                                       ("apk.libs_not_extracted", "x86_64")])
        message = next(item["message"] for item in result["hints"] if item["code"] == "apk.abi_without_engine")
        self.assertIn('excludes += "lib/armeabi-v7a/**"', message)
        self.assertIn("abiFilters", message)

    def test_release_rule(self):
        """--release: jede ABI mit Bibliotheken braucht das Programm (AAB, Universal-APK, split-per-abi)."""
        universal = self.package({"lib/x86_64/libstockfish.so": X86, "lib/arm64-v8a/libstockfish.so": ARM,
                                  "lib/armeabi-v7a/libflutter.so": b"x"})
        result = check_package(universal, RECORD, "stockfish", ["arm64-v8a", "x86_64"], release=True)
        self.assertEqual(self.codes(result), [("apk.abi_without_engine", "armeabi-v7a")])
        split = self.package({"lib/arm64-v8a/libstockfish.so": ARM, "lib/arm64-v8a/libflutter.so": b"x"},
                             "app-arm64-v8a-release.apk")
        self.assertEqual(check_package(split, RECORD, "stockfish", ["arm64-v8a"], release=True)["findings"], [])
        v7a = self.package({"lib/armeabi-v7a/libflutter.so": b"x"}, "app-armeabi-v7a-release.apk")
        self.assertEqual(self.codes(check_package(v7a, RECORD, "stockfish", release=True)),
                         [("apk.abi_without_engine", "armeabi-v7a"), ("apk.missing", None)])

    def test_command_rc(self):
        record = self.tmp / "record.json"
        record.write_text(json.dumps(RECORD), encoding="utf-8")
        good = self.package({"lib/x86_64/libstockfish.so": X86})
        bad = self.package({"lib/x86_64/libstockfish.so": ARM}, "bad.apk")
        self.assertEqual(run_cli(["check-apk", "stockfish", good, "--record", record], ROOT)[0], 0)
        rc, out, _err = run_cli(["check-apk", "stockfish", bad, "--record", record, "--json"], ROOT)
        self.assertEqual(rc, 1)
        self.assertIn("apk.hash", [item["code"] for item in json.loads(out)["findings"]])
        v7a = self.package({"lib/x86_64/libstockfish.so": X86, "lib/armeabi-v7a/libflutter.so": b"x"}, "v7a.apk")
        self.assertEqual(run_cli(["check-apk", "stockfish", v7a, "--record", record], ROOT)[0], 0)
        rc, out, _err = run_cli(["check-apk", "stockfish", v7a, "--record", record, "--release"], ROOT)
        self.assertEqual(rc, 1, out)
        self.assertIn("apk.abi_without_engine", out)

    def test_command_errors(self):
        record = self.tmp / "record.json"
        record.write_text(json.dumps(RECORD), encoding="utf-8")
        broken = self.tmp / "kaputt.apk"
        broken.write_bytes(b"PK\x03\x04 kein Zip")
        rc, _out, err = run_cli(["check-apk", "stockfish", broken, "--record", record], ROOT)
        self.assertEqual(rc, 2)
        self.assertIn("args.package", err)
        not_object = self.tmp / "liste.json"
        not_object.write_text("[1, 2]", encoding="utf-8")
        good = self.package({"lib/x86_64/libstockfish.so": X86})
        rc, _out, err = run_cli(["check-apk", "stockfish", good, "--record", not_object], ROOT)
        self.assertEqual(rc, 2)
        self.assertIn("args.record", err)
        other_pin = self.tmp / "other.json"
        other_pin.write_text(json.dumps(dict(RECORD, source={"commit": "0" * 40})), encoding="utf-8")
        rc, out, _err = run_cli(["check-apk", "stockfish", good, "--record", other_pin], ROOT)
        self.assertEqual(rc, 0)
        self.assertIn("apk.record_not_pin", out)


if __name__ == "__main__":
    unittest.main()
