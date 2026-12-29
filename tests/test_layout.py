# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests der Ablage: Vorgabe stockfish/out/, .gitignore, alter Bau einer zweiten ABI

import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import ROOT, FakeToolchain, SandboxCase, make_elf, run_cli


def files(folder):
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file())


class Layout(SandboxCase):
    def test_default_out_and_record(self):
        tools = FakeToolchain()
        rc, out, err = self.build(tools=tools)
        self.assertEqual(rc, 0, out + err)
        out_dir = self.sb.root / "stockfish" / "out"
        self.assertEqual(files(out_dir), ["jniLibs/arm64-v8a/libstockfish.so", "jniLibs/x86_64/libstockfish.so"])
        # Quellen in SRCS-Reihenfolge, Arbeitsordner = Netz-Ordner des Speichers (incbin)
        src = self.sb.root / ".cache" / "stockfish" / "src" / "src"
        self.assertEqual([Path(path).relative_to(src).as_posix() for path in tools.calls[0]["sources"]],
                         ["main.cpp", "misc.cpp", "nnue/net.cpp"])
        self.assertTrue(tools.calls[0]["cwd"].endswith("nets"))
        rc, out, err = run_cli(["record", "stockfish"], self.sb.root)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(files(out_dir), ["jniLibs/arm64-v8a/libstockfish.so", "jniLibs/x86_64/libstockfish.so",
                                          "record.json"])

    def test_unchanged_second_build(self):
        self.assertEqual(self.build()[0], 0)
        rc, out, err = self.build()
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(out.count("unverändert"), 2)

    def test_gitignore(self):
        lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        for wanted in ("/*/out/", ".local/", ".cache/", ".work/"):
            self.assertIn(wanted, lines)

    def test_stale_abi(self):
        rc, out, err = self.build("--abi", "x86_64")
        self.assertEqual(rc, 0, out + err)
        old = self.sb.root / "stockfish" / "out" / "jniLibs" / "arm64-v8a" / "libstockfish.so"
        old.parent.mkdir(parents=True)
        old.write_bytes(make_elf(machine=183, payload=b"alter Bau"))
        rc, out, err = self.build("--abi", "x86_64")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("build.stale_abi", out)
        rc, out, err = run_cli(["record", "stockfish"], self.sb.root)
        self.assertEqual(rc, 1, out + err)
        self.assertIn("record.stale", err)
        self.assertFalse((self.sb.root / "stockfish" / "out" / "record.json").exists())

    def test_reference_strict(self):
        self.assertEqual(self.build()[0], 0)
        reference = self.sb.tmp / "versions.json"
        reference.write_text('{"engines": {"stockfish": {"abis": {"x86_64": {"sha256": "00", "size": 1}}}}}')
        rc, out, err = self.build("--reference", reference)
        self.assertEqual(rc, 0, out + err)
        self.assertIn("build.not_reproducible", out)
        rc, out, err = self.build("--reference", reference, "--strict")
        self.assertEqual(rc, 1, out + err)

    def test_unknown_abi(self):
        with mock.patch("common.toolchain.find_toolchain", return_value=FakeToolchain()):
            rc, _out, err = run_cli(["build", "stockfish", "--abi", "armeabi-v7a"], self.sb.root)
        self.assertEqual(rc, 2)
        self.assertIn("args.abi", err)


if __name__ == "__main__":
    unittest.main()
