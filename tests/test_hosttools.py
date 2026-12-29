# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests der Werkzeuge neben clang: CMake, Ninja, Go, Module (go.sum), saubere Umgebung, NEEDED

import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from common import gomod, hosttools, pins
from common.errors import EsError
from common.fsutil import WriteGuard
from tests.helpers import REAL_PIN, run_cli
from tests.toys import ToysCase, ToyToolchain, module_zip, sha

PIN = {"toolchain": dict(REAL_PIN["toolchain"], cmake="3.22.1", go="1.27.3")}


class Ui:
    def __init__(self):
        self.lines = []

    def say(self, text):
        self.lines.append(text)

    def hint(self, code, message, **_extra):
        self.lines.append(f"{code}: {message}")


class Find(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def fake_go(self, folder, version="1.27.3", platform="win32"):
        root = Path(folder)
        (root / "bin").mkdir(parents=True)
        (root / "bin" / ("go.exe" if platform == "win32" else "go")).write_bytes(b"")
        (root / "VERSION").write_text(f"go{version}\ntime 2026-01-01T00:00:00Z\n", encoding="utf-8")
        return root

    def code(self, function, *args, **options):
        with self.assertRaises(EsError) as caught:
            function(*args, **options)
        self.assertEqual(caught.exception.rc, 3)
        return caught.exception.code

    def test_cmake(self):
        self.assertEqual(self.code(hosttools.find_cmake, PIN, environ={}, platform="linux-x", sdk=self.tmp),
                         "cmake.missing")
        folder = self.tmp / "cmake" / "3.22.1" / "bin"
        folder.mkdir(parents=True)
        (folder / "cmake.exe").write_bytes(b"")
        self.assertEqual(self.code(hosttools.find_cmake, PIN, sdk=self.tmp, environ={}, platform="win32"),
                         "ninja.missing")
        (folder / "ninja.exe").write_bytes(b"")
        found = hosttools.find_cmake(PIN, sdk=self.tmp, environ={}, platform="win32")
        self.assertEqual((found.version, found.ninja), ("3.22.1", folder / "ninja.exe"))

    def test_go_order_and_version(self):
        environ = {"PATH": str(self.tmp / "leer")}
        find = lambda **options: hosttools.find_go(PIN, environ=environ, platform="win32", **options)     # noqa: E731
        self.assertEqual(self.code(find), "go.missing")
        self.fake_go(self.tmp / "store" / "_go" / "go1.27.3" / "go")
        self.assertEqual(find(store=self.tmp / "store").root, self.tmp / "store" / "_go" / "go1.27.3" / "go")
        self.fake_go(self.tmp / "alt", version="1.20")
        self.assertEqual(self.code(find, go=self.tmp / "alt", store=self.tmp / "store"), "go.version")
        self.fake_go(self.tmp / "neu" / "go")
        for given in (self.tmp / "neu", self.tmp / "neu" / "go", self.tmp / "neu" / "go" / "bin" / "go.exe"):
            self.assertEqual(find(go=given).root, self.tmp / "neu" / "go", given)
        environ["GOROOT"] = str(self.tmp / "alt")
        self.assertEqual(self.code(find), "go.version")
        environ["GOROOT"] = str(self.tmp / "neu" / "go")
        self.assertEqual(find().root, self.tmp / "neu" / "go")
        self.assertIsNone(hosttools.go_version_of(self.tmp))

    def test_clean_env(self):
        env = hosttools.clean_env({"PATH": "p", "CC": "gcc", "cflags": "-O0", "CMAKE_GENERATOR": "x", "GOFLAGS": "-x",
                                   "CGO_CFLAGS": "-g", "GIT_DIR": "y", "SYSTEMROOT": "w", "INCLUDE": "i"})
        self.assertEqual(env, {"PATH": "p", "SYSTEMROOT": "w", "GIT_TERMINAL_PROMPT": "0"})

    def test_go_environment(self):
        go = hosttools.Go("1.27.3", self.tmp / "go")
        with mock.patch.dict("os.environ", {"GOPROXY": "https://proxy.golang.org", "GOFLAGS": "-tags=x"}):
            env = go.environment(ToyToolchain(), "arm64-v8a", self.tmp / "work",
                                 {"GOARM64": "v8.0", "GOPROXY": "direct", "GOMODCACHE": "C:/anders"})
        self.assertEqual((env["GOOS"], env["GOARCH"], env["GOARM64"], env["GOFLAGS"]),
                         ("android", "arm64", "v8.0", "-mod=mod"))
        self.assertEqual((env["GOPROXY"], env["GOSUMDB"], env["GOTOOLCHAIN"], env["GOENV"]),
                         ("off", "off", "local", "off"))
        self.assertEqual(env["CC"], "clang --target=aarch64-linux-android24")
        for key in ("GOMODCACHE", "GOCACHE", "GOPATH", "GOTMPDIR", "HOME", "APPDATA"):
            self.assertTrue(env[key].startswith(str(self.tmp / "work")), key)
        self.assertTrue((self.tmp / "work" / "mod").is_dir())

    def test_go_build_call(self):
        go = hosttools.Go("1.27.3", self.tmp / "go")
        tree = self.tmp / "tree"
        tree.mkdir()
        calls = []

        def run(cmd, **options):
            calls.append((cmd, options))
            (self.tmp / "out").write_bytes(b"x")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch("subprocess.run", side_effect=run):
            go.build(ToyToolchain(), "x86_64", tree=tree, work=self.tmp / "w", out=self.tmp / "out",
                     package="./main", args=["-trimpath"], jobs=2)
        cmd, options = calls[0]
        self.assertEqual(cmd[1:], ["build", "-buildvcs=false", "-p", "2", "-trimpath", "-o", str(self.tmp / "out"),
                                   "./main"])
        self.assertEqual(options["cwd"], tree)
        self.assertEqual(options["env"]["GOMAXPROCS"], "2")
        (self.tmp / "out").unlink()
        with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")), \
                self.assertRaises(EsError) as caught:
            go.build(ToyToolchain(), "x86_64", tree=tree, work=self.tmp / "w", out=self.tmp / "out", package="./main")
        self.assertEqual(caught.exception.code, "build.failed")

    def test_cmake_call(self):
        tools = ToyToolchain()
        cmake = hosttools.CMake("3.22.1", "cmake", "ninja")
        tree = self.tmp / "tree"
        (tree / "alt").mkdir(parents=True)
        calls = []

        def run(cmd, **options):
            calls.append(cmd)
            self.assertFalse((tree / "alt").exists(), "frisch konfiguriert")
            if "--build" in cmd:
                tree.mkdir(exist_ok=True)
                (tree / "prog").write_bytes(b"x")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch("subprocess.run", side_effect=run):
            made = cmake.build(tools, source=self.tmp / "src", tree=tree, target="prog", options=["-DX=on"], jobs=2)
        self.assertEqual(made, tree / "prog")
        self.assertEqual(calls[0][:7], ["cmake", "-S", str(self.tmp / "src"), "-B", str(tree), "-G", "Ninja"])
        self.assertEqual(calls[0][-1], "-DX=on")
        self.assertTrue(any(part.startswith("-DCMAKE_TOOLCHAIN_FILE=") for part in calls[0]))
        self.assertEqual(calls[1][-4:], ["--target", "prog", "-j", "2"])


class Modules(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.mod = b"module example.invalid/m\n"
        self.data = module_zip("example.invalid/m", "v1.2.3", {"go.mod": self.mod, "a.go": b"package m\n"})
        path = self.tmp / "m.zip"
        path.write_bytes(self.data)
        self.module = {"path": "example.invalid/m", "version": "v1.2.3", "h1": gomod.hash_zip(path),
                       "goModH1": gomod.hash_mod(self.mod), "size": len(self.data), "sha256": sha(self.data)}

    def test_known_hash(self):
        """h1 einer go.mod nach der Regel von Go: sha256 über '<sha256>  go.mod\\n'."""
        import base64
        import hashlib
        line = f"{hashlib.sha256(self.mod).hexdigest()}  go.mod\n".encode()
        self.assertEqual(gomod.hash_mod(self.mod),
                         "h1:" + base64.b64encode(hashlib.sha256(line).digest()).decode())
        self.assertEqual(gomod.escape("example.invalid/BigName"), "example.invalid/!big!name")

    def test_network(self):
        served = {"https://proxy.golang.org/example.invalid/m/@v/v1.2.3.zip": self.data,
                  "https://proxy.golang.org/example.invalid/m/@v/v1.2.3.mod": self.mod}
        opener = lambda request, timeout: io.BytesIO(served[request.full_url])                   # noqa: E731
        base = self.tmp / "store"
        folder = gomod.ensure_modules("x", [self.module], base, [], offline=False, guard=WriteGuard(), ui=Ui(),
                                      opener=opener)
        self.assertEqual(folder, base / "gomod")
        again = Ui()
        gomod.ensure_modules("x", [self.module], base, [], offline=True, guard=WriteGuard(), ui=again)
        self.assertIn("go.sum-Prüfsummen nachgerechnet", again.lines[0])
        served["https://proxy.golang.org/example.invalid/m/@v/v1.2.3.mod"] = b"module falsch\n"
        with self.assertRaises(EsError) as caught:
            gomod.ensure_modules("x", [self.module], self.tmp / "s2", [], offline=False, guard=WriteGuard(), ui=Ui(),
                                 opener=opener)
        self.assertEqual((caught.exception.code, caught.exception.rc), ("source.module", 4))
        self.assertFalse((self.tmp / "s2" / "gomod" / "example.invalid" / "m" / "@v" / "v1.2.3.zip").exists())

    def test_wrong_sum(self):
        folder = self.tmp / "cache" / "x" / "gomod" / "example.invalid" / "m" / "@v"
        folder.mkdir(parents=True)
        (folder / "v1.2.3.zip").write_bytes(self.data)
        (folder / "v1.2.3.mod").write_bytes(self.mod)
        module = dict(self.module, h1="h1:" + "A" * 43 + "=")
        ui = Ui()
        with self.assertRaises(EsError) as caught:
            gomod.ensure_modules("x", [module], self.tmp / "store", [self.tmp / "cache"], offline=True,
                                 guard=WriteGuard(), ui=ui)
        self.assertEqual(caught.exception.code, "source.offline_missing")
        self.assertIn("source.module", ui.lines[0])
        folder = gomod.ensure_modules("x", [self.module], self.tmp / "store", [self.tmp / "cache"], offline=True,
                                      guard=WriteGuard([self.tmp / "cache"]), ui=ui)
        gomod.fill_cache(folder, [self.module], self.tmp / "mod", WriteGuard())
        made = self.tmp / "mod" / "cache" / "download" / "example.invalid" / "m" / "@v"
        self.assertEqual(sorted(path.name for path in made.iterdir()), ["v1.2.3.mod", "v1.2.3.zip", "v1.2.3.ziphash"])
        self.assertEqual((made / "v1.2.3.ziphash").read_text(encoding="utf-8"), self.module["h1"])

    def test_go_sum(self):
        tree = self.tmp / "tree"
        tree.mkdir()
        text = gomod.write_sum(tree, [self.module], WriteGuard())
        self.assertEqual(text, f"example.invalid/m v1.2.3 {self.module['h1']}\n"
                               f"example.invalid/m v1.2.3/go.mod {self.module['goModH1']}\n")
        (tree / "go.sum").write_text("example.invalid/andere v1.0.0 h1:x=\n", encoding="utf-8")
        self.assertIn("andere", gomod.write_sum(tree, [self.module], WriteGuard()))
        (tree / "go.sum").write_text("example.invalid/m v1.2.3 h1:falsch=\n", encoding="utf-8")
        with self.assertRaises(EsError) as caught:
            gomod.write_sum(tree, [self.module], WriteGuard())
        self.assertEqual(caught.exception.code, "source.module")


class GoEngine(ToysCase):
    def test_offline_build_with_module_from_cache(self):
        out = self.good(self.build("gamma"))
        self.assertIn("Modul: aus dem Cache kopiert, example.invalid/Board v1.0.0", out)
        call = self.go.calls[0]
        self.assertEqual(call["env"]["GOPROXY"], "off")
        self.assertIn("example.invalid/Board v1.0.0 h1:", (call["tree"] / "go.sum").read_text(encoding="utf-8"))
        self.assertIn("Modul: Speicher", self.good(self.cli("build", "gamma", "--offline")))
        self.good(self.cli("record", "gamma"))
        record = self.record("gamma")
        self.assertEqual(record["modules"][0]["path"], "example.invalid/Board")
        self.assertEqual(record["toolchain"]["go"], "1.27.3")
        self.assertEqual(record["needed"], ["libc.so", "libdl.so", "liblog.so"])

    def test_module_missing_offline(self):
        rc, _out, err = self.cli("build", "gamma", "--cache", self.toys.cache, "--offline")
        self.assertEqual(rc, 4)
        self.assertIn("source.offline_missing", err)

    def test_missing_tool_stops_the_build(self):
        error = EsError("go.missing", "Go fehlt", 3)
        with mock.patch("common.toolchain.find_toolchain", return_value=self.tools), \
                mock.patch("common.hosttools.checks", return_value=[("go", error)]):
            rc, _out, err = run_cli(["build", "gamma", "--offline"], self.toys.root)
        self.assertEqual(rc, 3)
        self.assertIn("go.missing", err)

    def test_doctor_names_what_is_missing(self):
        def run(cmd, **_options):
            return subprocess.CompletedProcess(cmd, 0, "git version 2.99\n", "")

        with mock.patch("common.toolchain.find_toolchain", return_value=self.tools), \
                mock.patch("common.toolchain.find_adb", return_value="adb"), \
                mock.patch("shutil.which", return_value=None), mock.patch("subprocess.run", side_effect=run), \
                mock.patch.dict("os.environ", {"GOROOT": ""}):
            rc, out, err = run_cli(["doctor", "--sdk", self.toys.tmp / "leer"], self.toys.root)
        self.assertEqual(rc, 3, out + err)
        self.assertIn("Befund cmake.missing: delta:", out)
        self.assertIn("Befund go.missing: gamma:", out)
        self.assertNotIn("missing: alpha", out)
        self.assertNotIn("pin.invalid", out)


class Needed(ToysCase):
    def build_with(self, needed, name="gamma"):
        with mock.patch("common.elf.needed", return_value=needed):
            return self.build(name)

    def test_list_in_the_pin_is_binding(self):
        self.good(self.build_with(["liblog.so", "libc.so"]))
        rc, _out, err = self.build_with(["libm.so"])
        self.assertEqual(rc, 5)
        self.assertIn("build.needed", err)

    def test_default_is_a_hint(self):
        out = self.good(self.build_with(["liblog.so"], "beta"))
        self.assertIn("Hinweis build.needed", out)
        self.assertEqual(pins.needed_allowed({}), (("libc.so", "libm.so", "libdl.so"), False))


if __name__ == "__main__":
    unittest.main()
