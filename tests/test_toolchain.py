# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests der Werkzeugkette an einem falschen SDK (clang als Mock)

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from common import toolchain
from common.errors import EsError
from tests.helpers import REAL_PIN

VERSION = REAL_PIN["toolchain"]["ndk"]


def fake_ndk(folder, revision=VERSION):
    ndk = Path(folder)
    ndk.mkdir(parents=True)
    (ndk / "source.properties").write_text(f"Pkg.Desc = Android NDK\nPkg.Revision = {revision}\n", encoding="utf-8")
    bin_dir = ndk / "toolchains" / "llvm" / "prebuilt" / "windows-x86_64" / "bin"
    bin_dir.mkdir(parents=True)
    for name in ("clang", "clang++", "llvm-strip"):
        (bin_dir / f"{name}.exe").write_bytes(b"")
    return ndk


class ToolchainTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_found_and_clang_version(self):
        sdk = self.tmp / "sdk"
        fake_ndk(sdk / "ndk" / VERSION)
        tools = toolchain.find_toolchain(REAL_PIN, sdk=sdk, environ={}, platform="win32")
        self.assertEqual(tools.ndk_version, VERSION)
        self.assertEqual(tools.target("arm64-v8a"), "--target=aarch64-linux-android24")
        answer = REAL_PIN["toolchain"]["clang"] + "\nTarget: x86_64-pc-windows-msvc\n"
        with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, answer, "")) as run:
            self.assertEqual(tools.clang_version, REAL_PIN["toolchain"]["clang"])
        self.assertTrue(str(run.call_args[0][0][0]).endswith("clang.exe"))

    def test_wrong_version(self):
        sdk = self.tmp / "sdk"
        fake_ndk(sdk / "ndk" / VERSION, revision="28.2.13676358")
        with self.assertRaises(EsError) as caught:
            toolchain.find_toolchain(REAL_PIN, sdk=sdk, environ={}, platform="win32")
        self.assertEqual((caught.exception.code, caught.exception.rc), ("ndk.version", 3))

    def test_missing(self):
        with self.assertRaises(EsError) as caught:
            toolchain.find_toolchain(REAL_PIN, sdk=self.tmp / "leer", environ={}, platform="win32")
        self.assertEqual((caught.exception.code, caught.exception.rc), ("ndk.missing", 3))

    def test_order(self):
        environ = {"ANDROID_HOME": "B", "ANDROID_SDK_ROOT": "C", "LOCALAPPDATA": "D"}
        self.assertEqual([source for source, _ in toolchain.sdk_candidates("A", environ, "win32")],
                         ["--sdk", "ANDROID_HOME", "ANDROID_SDK_ROOT", "LOCALAPPDATA"])
        self.assertEqual(toolchain.find_sdk(None, environ, "win32"), ("ANDROID_HOME", Path("B")))
        self.assertEqual(toolchain.find_sdk(None, {"ANDROID_SDK_ROOT": "C", "LOCALAPPDATA": "D"}, "win32")[0],
                         "ANDROID_SDK_ROOT")
        self.assertEqual(toolchain.find_sdk(None, {"LOCALAPPDATA": "D"}, "win32"),
                         ("LOCALAPPDATA", Path("D") / "Android" / "Sdk"))
        # --ndk geht vor allem
        ndk = fake_ndk(self.tmp / "eigenes-ndk")
        tools = toolchain.find_toolchain(REAL_PIN, sdk=self.tmp / "leer", ndk=ndk, environ=environ, platform="win32")
        self.assertEqual(tools.ndk, ndk)

    def test_adb_location(self):
        sdk = self.tmp / "sdk"
        (sdk / "platform-tools").mkdir(parents=True)
        with self.assertRaises(EsError) as caught:
            toolchain.find_adb(sdk, environ={}, platform="win32")
        self.assertEqual((caught.exception.code, caught.exception.rc), ("adb.missing", 3))
        (sdk / "platform-tools" / "adb.exe").write_bytes(b"")
        self.assertEqual(toolchain.find_adb(sdk, environ={}, platform="win32"), sdk / "platform-tools" / "adb.exe")

    def test_hosts(self):
        """Linux und macOS: Host-Ordner der Werkzeugkette und Programme ohne .exe; SDK unter HOME."""
        for platform, host in (("linux", "linux-x86_64"), ("darwin", "darwin-x86_64"), ("win32", "windows-x86_64")):
            tools = toolchain.Toolchain(self.tmp / "ndk", VERSION, 24, platform=platform)
            self.assertEqual(tools.host, host)
            suffix = ".exe" if platform == "win32" else ""
            self.assertEqual(tools.cc(), self.tmp / "ndk" / "toolchains" / "llvm" / "prebuilt" / host / "bin" /
                             f"clang++{suffix}")
        self.assertEqual(toolchain.find_sdk(None, {}, "linux")[1], Path.home() / "Android" / "Sdk")
        self.assertEqual(toolchain.find_sdk(None, {}, "darwin")[1], Path.home() / "Library" / "Android" / "sdk")

    def test_object_names_must_not_clash(self):
        tools = toolchain.Toolchain(self.tmp / "ndk", VERSION, 24, platform="linux")
        src = self.tmp / "src"
        sources = [(src / "a" / "b.cpp", []), (src / "a_b.cpp", [])]
        with mock.patch("subprocess.run") as run, self.assertRaises(EsError) as caught:
            tools.compile_link("x86_64", self.tmp / "out", sources, [], [], cwd=self.tmp, jobs=1,
                               objdir=self.tmp / "obj")
        self.assertEqual((caught.exception.code, caught.exception.rc), ("build.failed", 5))
        self.assertIn("a_b.cpp.o", caught.exception.message)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
