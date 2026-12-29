# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: kleine künstliche Engines für die Tests (Git-Stand mit Patches und Daten, Zip, Go, CMake)

"""Jede Spiel-Engine ist ein Ordner mit recipe.py und pin.json, wie ein echtes Paket, aber mit eigenen Mini-Quellen:

- ``alpha``: Git-Commit ohne Tag, zwei Patches (LF und CRLF), Laufzeitdaten, Umgebung, Zusatzsuchen, Copyleft;
- ``beta``: Zip-Archiv, C statt C++, freizügige Lizenz, kein MultiPV;
- ``gamma``: Go mit einem Modul, baut in einer Arbeitskopie, läuft nicht übersetzt;
- ``delta``: CMake.

Kein Netz, kein Gerät, kein Compiler (tests.helpers.FakeToolchain)."""

import hashlib
import io
import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from common import cli, filelist, gomod, hosttools
from common.toolchain import ABIS
from tests.helpers import COPYRIGHT, REAL_PIN, ROOT, FakeToolchain, git, make_elf, run_cli

GPL = (ROOT / "stockfish" / "licenses" / "GPL-3.0.txt").read_bytes()
MIT = b"MIT License\n\nCopyright (c) 2026 Beta authors\n\nPermission is hereby granted ...\n"
BSD = b"Copyright (c) 2026 Gamma authors. BSD 3-Clause.\n"
APACHE = {"id": "llvm-libcxx", "kind": "free", "name": "LLVM libc++/libc++abi", "version": "NDK test",
          "spdx": "Apache-2.0 WITH LLVM-exception", "upstreamUrl": "https://example.org/llvm", "voluntary": True}

ALPHA = '''
from common.base import BaseRecipe


class Recipe(BaseRecipe):
    smoke = {"expect_id": "Stockfish 99", "env": {"ALPHAHOME": "{dataDir}"},
             "searches": [{"position": "fen 6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1", "go": "movetime 300",
                           "bestmove": "d1d8", "repeat": 3}]}
    files = ("compat/extra.h",)

    def flags(self, abi):
        return {"cxx": ["-O2", "-I<compat>"], "ld": ["-pie"]}

    def build(self, tools, abi, sources, out, objdir, jobs):
        files = [(sources.src / "src" / name, []) for name in ("one.cpp", "two.cpp")]
        return self.compile_link(tools, abi, sources, out, objdir, jobs, files, cwd=sources.src,
                                 places={"compat": self.folder / "compat"})
'''
BETA = '''
from common.base import BaseRecipe


class Recipe(BaseRecipe):
    smoke = {"expect_id": "Stockfish 99"}

    def flags(self, abi):
        return {"c": ["-O2", "-std=c99"], "ld": ["-pie"]}

    def build(self, tools, abi, sources, out, objdir, jobs):
        return self.compile_link(tools, abi, sources, out, objdir, jobs, [(sources.src / "source" / "main.c", [])],
                                 cwd=sources.src, cxx=False)
'''
GAMMA = '''
from common import gomod, hosttools, toolchain
from common.base import BaseRecipe


class Recipe(BaseRecipe):
    smoke = {"expect_id": "Stockfish 99", "translated": False}
    helpers = (toolchain, hosttools, gomod)
    copy_tree = True

    def flags(self, abi):
        return {"build": ["-trimpath"], "env": {"GOARM64": "v8.0"} if abi == "arm64-v8a" else {"GOAMD64": "v2"}}

    def build(self, tools, abi, sources, out, objdir, jobs):
        flags = self.flags(abi)
        tools.go.build(tools, abi, tree=sources.src, work=sources.work / "go", out=out, package="./gamma",
                       args=flags["build"], env=flags["env"], jobs=jobs, modules=self.pin["modules"],
                       folder=sources.modules)
        return ["gamma/main.go"]
'''
DELTA = '''
import shutil

from common import hosttools, toolchain
from common.base import BaseRecipe, expand


class Recipe(BaseRecipe):
    smoke = {"expect_id": "Stockfish 99", "multipv": 3}
    helpers = (toolchain, hosttools)

    def flags(self, abi):
        return {"cmake": [f"-DANDROID_ABI={abi}", "-DCMAKE_BUILD_TYPE=Release",
                          "-DCMAKE_CXX_FLAGS=-ffile-prefix-map=<src>=delta"]}

    def build(self, tools, abi, sources, out, objdir, jobs):
        made = tools.cmake.build(tools, source=sources.src, tree=out.parent / "cmake", target="delta", jobs=jobs,
                                 options=expand(self.flags(abi)["cmake"], {"src": sources.src}))
        shutil.copyfile(made, out)
        return ["CMakeLists.txt"]
'''
PATCH_ONE = """Ein Patch mit LF

Vorspann mit --- Strichen und +++ Plus zählt nicht als Datei.

diff --git a/src/one.cpp b/src/one.cpp
--- a/src/one.cpp
+++ b/src/one.cpp
@@ -1,3 +1,3 @@
 // eins
-int one() { return 1; }
+int one() { return 11; }

"""
PATCH_TWO = """Ein Patch für Quellen mit CRLF

diff --git a/src/two.cpp b/src/two.cpp
--- a/src/two.cpp
+++ b/src/two.cpp
@@ -1,3 +1,4 @@
 // zwei
+// neu

 int two() { return 2; }
"""


def sha(data):
    return hashlib.sha256(data).hexdigest()


def component(name, spdx, kind, licence, data):
    return {"id": name, "kind": kind, "name": name.capitalize(), "display": f"{name.capitalize()} 1",
            "version": "1", "spdx": spdx, "copyright": f"Copyright (c) 2026 {name} authors",
            "licenceFile": f"licenses/{licence}", "licenceFileSha256": sha(data),
            "upstreamUrl": f"https://example.org/{name}", "protocol": "UCI",
            "project": {"de": f"dem Projekt {name}", "en": f"the {name} project"}, "evidence": "Test"}


def module_zip(path, version, files):
    """Ein Modul-Zip, wie ein Proxy es liefert (Namen '<pfad>@<version>/<datei>')."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(files.items()):
            archive.writestr(zipfile.ZipInfo(f"{path}@{version}/{name}", (1980, 1, 1, 0, 0, 0)), data)
    return buffer.getvalue()


def zip_bytes(entries):
    """Ein Zip aus [(Name, Inhalt, Modus)]; Ordner mit '/' am Ende."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data, mode in entries:
            info = zipfile.ZipInfo(name, (2024, 1, 2, 3, 4, 6))
            info.create_system = 3
            info.external_attr = mode << 16
            archive.writestr(info, data)
    return buffer.getvalue()


class FakeCMake:
    """Wie hosttools.CMake, ohne CMake: schreibt ein ELF als Ergebnis."""

    version = "3.22.1"
    cmake = Path("cmake")

    def __init__(self):
        self.calls = []

    def build(self, tools, *, source, tree, target, options, jobs, artifact=None):
        self.calls.append({"source": Path(source), "tree": Path(tree), "target": target, "options": options})
        abi = next(option.split("=", 1)[1] for option in options if option.startswith("-DANDROID_ABI="))
        made = Path(tree) / target
        made.parent.mkdir(parents=True, exist_ok=True)
        made.write_bytes(make_elf(machine=ABIS[abi]["machine"], payload=b"cmake"))
        return made


class ToyToolchain(FakeToolchain):
    """Werkzeugkette der Spiel-Engines: Der Inhalt der Quellen steckt im Programm, so sieht ein Test, was gebaut
    wurde. ``needed`` gibt es hier nicht (das ELF hat keine dynamischen Abschnitte)."""

    def compile_link(self, abi, out, sources, cflags, ldflags, *, cwd, jobs, objdir, cxx=True):
        super().compile_link(abi, out, sources, cflags, ldflags, cwd=cwd, jobs=jobs, objdir=objdir, cxx=cxx)
        self.calls[-1].update(cxx=cxx, cflags=list(cflags))
        content = b"".join(Path(path).read_bytes() for path, _extra in sources)
        Path(out).write_bytes(make_elf(machine=ABIS[abi]["machine"], payload=abi.encode() + content))

    def cc(self, cxx=True):
        return Path("clang++" if cxx else "clang")

    def target(self, abi):
        return f"--target={ABIS[abi]['triple']}24"


class Toys:
    """Temp-Ordner mit repo/ (es.py, common/, alpha … delta) und cache/ (Quellen der Spiel-Engines)."""

    def __init__(self, tmp):
        self.tmp = Path(tmp)
        self.root = self.tmp / "repo"
        self.root.mkdir(parents=True)
        for name in ("es.py", "LICENSE", "README.md", ".gitignore", "REUSE.toml"):
            shutil.copyfile(ROOT / name, self.root / name)
        shutil.copytree(ROOT / "common", self.root / "common", ignore=shutil.ignore_patterns("__pycache__"))
        self.cache = self.tmp / "cache"
        self.pins = {}
        self._alpha()
        self._beta()
        self._gamma()
        self._delta()

    # ------------------------------------------------ Bausteine

    def base_pin(self, name, licence):
        return {"engine": name, "binary": f"{name}1", "licence": licence, "copying": "COPYING",
                "toolchain": dict(REAL_PIN["toolchain"]), "abis": ["arm64-v8a", "x86_64"], "patches": [],
                "components": []}

    def write(self, name, recipe, pin, files=None):
        folder = self.root / name
        (folder / "licenses").mkdir(parents=True, exist_ok=True)
        head = f"# SPDX-License-Identifier: MIT\n# {COPYRIGHT}\n# engine-sources: Test\n"
        (folder / "recipe.py").write_text(head + recipe, encoding="utf-8", newline="\n")
        (folder / "BUILD.md").write_text(f"# {name}\n\n<!-- es:expected -->\n", encoding="utf-8", newline="\n")
        for rel, data in (files or {}).items():
            path = folder / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.write_pin(name, pin)

    def write_pin(self, name, pin):
        self.pins[name] = pin
        (self.root / name / "pin.json").write_text(json.dumps(pin, indent=2) + "\n", encoding="utf-8")

    def pin(self, name):
        return json.loads((self.root / name / "pin.json").read_text(encoding="utf-8"))

    def repo(self, name, files):
        """Git-Repo im Cache mit den Dateien; liefert den Abschnitt source (Commit ohne Tag)."""
        repo = self.cache / name / "src"
        for rel, data in files.items():
            path = repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        git(repo.parent, "init", "--quiet", "src")
        git(repo, "-c", "core.autocrlf=false", "add", "-A")
        git(repo, "-c", "core.autocrlf=false", "commit", "--quiet", "-m", "Test")
        return {"kind": "git", "url": repo.as_uri(), "ref": "HEAD", "refKind": "commit",
                "commit": git(repo, "rev-parse", "HEAD"), "tree": git(repo, "rev-parse", "HEAD^{tree}"),
                "date": "2026-01-02", "time": int(git(repo, "show", "-s", "--format=%ct", "HEAD"))}

    # ------------------------------------------------ die Engines

    def _alpha(self):
        pin = self.base_pin("alpha", "GPL-3.0-or-later")
        pin["source"] = self.repo("alpha", {
            "COPYING": GPL, "AUTHORS": b"Alpha\n",
            "src/one.cpp": b"// eins\nint one() { return 1; }\n\n",
            "src/two.cpp": b"// zwei\r\n\r\nint two() { return 2; }\r\n",
            "src/three.cpp": b"// drei\n",
            "books/#readme.txt": b"nicht mit\n", "books/main.bin": b"\x00\x01\x02book", "books/players/a.bin": b"a",
            "books/players/B.bin": b"bb", "personalities/tal.txt": b"attack\r\n", "personalities/basic.ini": b"x\n"})
        patches = {"patches/one.patch": PATCH_ONE.encode("utf-8"), "patches/two.patch": PATCH_TWO.encode("utf-8")}
        pin["patches"] = [
            {"file": "patches/one.patch", "sha256": sha(patches["patches/one.patch"]), "newline": "lf",
             "licence": "GPL-3.0-or-later", "note": {"de": "one liefert 11.", "en": "one returns 11."},
             "date": "2026-11-07"},
            {"file": "patches/two.patch", "sha256": sha(patches["patches/two.patch"]), "newline": "crlf",
             "licence": "GPL-3.0-or-later", "note": {"de": "zweite Zeile.", "en": "second line."},
             "date": "2026-11-08"}]
        pin["data"] = {"dir": "alphadata", "folders": [{"from": "personalities"}, {"from": "books"}],
                       "exclude": ["#*"], "origin": {"de": "aus dem Quellbaum", "en": "from the source tree"}}
        main = component("alpha", "GPL-3.0-or-later", "copyleft", "GPL-3.0.txt", GPL)
        main.update(modified=True, authorsFile="AUTHORS")
        pin["components"] = [main, dict(APACHE, embeddedIn="alpha", evidence="Test")]
        self.write("alpha", ALPHA, pin, {**patches, "licenses/GPL-3.0.txt": GPL, "compat/extra.h": b"// Ersatz\n"})

    def _beta(self):
        pin = self.base_pin("beta", "MIT")
        data = zip_bytes([("beta-v1/", b"", 0o40777), ("beta-v1/COPYING", MIT, 0o100666),
                          ("beta-v1/source/main.c", b"int main(void) { return 0; }\r\n", 0o100644),
                          ("beta-v1/source/make.sh", b"#!/bin/sh\n", 0o100777),
                          ("beta-v1/doc/switch cover.txt", b"Leerzeichen im Namen\n", 0o100666)])
        path = self.cache / "beta" / "beta-v1.zip"
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
        unpacked = self.tmp / "beta-tree"
        with zipfile.ZipFile(path) as archive:
            archive.extractall(unpacked)
        pin["source"] = {"kind": "zip", "url": "https://example.org/downloads/beta-v1.zip", "ref": "V1.0",
                         "size": len(data), "sha256": sha(data), "root": "beta-v1",
                         "tree": "sha256:" + filelist.folder_version(unpacked / "beta-v1"), "date": "2026-02-03",
                         "time": 1770076800}
        pin["components"] = [component("beta", "MIT", "permissive", "MIT.txt", MIT),
                             dict(APACHE, embeddedIn="beta", evidence="anderer Beleg"),
                             {"id": "beta-tb", "kind": "free", "name": "tb", "version": "1", "spdx": "MIT",
                              "licenceFile": "licenses/tb.txt", "licenceFileSha256": sha(b"MIT tb\n"),
                              "upstreamUrl": "https://example.org/tb", "embeddedIn": "beta", "evidence": "Test"}]
        self.write("beta", BETA, pin, {"licenses/MIT.txt": MIT, "licenses/tb.txt": b"MIT tb\n"})

    def _gamma(self):
        pin = self.base_pin("gamma", "BSD-3-Clause")
        pin["source"] = self.repo("gamma", {"COPYING": BSD, "go.mod": b"module example.invalid/gamma\n",
                                            "gamma/main.go": b"package main\nfunc main() {}\n"})
        path, version = "example.invalid/Board", "v1.0.0"
        data = module_zip(path, version, {"go.mod": b"module example.invalid/Board\n", "board.go": b"package board\n"})
        mod = b"module example.invalid/Board\n"
        folder = self.tmp / "gocache" / "modcache" / "cache" / "download" / "example.invalid" / "!board" / "@v"
        folder.mkdir(parents=True)
        (folder / f"{version}.zip").write_bytes(data)
        (folder / f"{version}.mod").write_bytes(mod)
        pin["toolchain"]["go"] = "1.27.3"
        pin["needed"] = ["libc.so", "libdl.so", "liblog.so"]
        pin["modules"] = [{"path": path, "version": version, "h1": gomod.hash_zip(folder / f"{version}.zip"),
                           "goModH1": gomod.hash_mod(mod), "size": len(data), "sha256": sha(data)}]
        pin["components"] = [component("gamma", "BSD-3-Clause", "permissive", "BSD.txt", BSD)]
        self.write("gamma", GAMMA, pin, {"licenses/BSD.txt": BSD})

    def _delta(self):
        pin = self.base_pin("delta", "GPL-3.0-or-later")
        pin["source"] = self.repo("delta", {"COPYING": GPL, "CMakeLists.txt": b"project(delta)\n"})
        pin["toolchain"]["cmake"] = "3.22.1"
        main = component("delta", "GPL-3.0-or-later", "copyleft", "GPL-3.0.txt", GPL)
        pin["components"] = [main, dict(APACHE, embeddedIn="delta", evidence="Test")]
        self.write("delta", DELTA, pin, {"licenses/GPL-3.0.txt": GPL})


class FakeGo:
    """Wie hosttools.Go, ohne Go: prüft, was build() bekommt, füllt den Modul-Cache echt und schreibt ein ELF."""

    version = "1.27.3"

    def __init__(self):
        self.calls = []
        self.exe = Path("go")
        self.environment = hosttools.Go("1.27.3", "goroot").environment

    def build(self, tools, abi, *, tree, work, out, package, args=(), env=None, jobs=2, modules=(), folder=None,
              guard=None):
        from common.fsutil import WriteGuard
        environment = self.environment(tools, abi, work, env)
        gomod.fill_cache(folder, modules, Path(work) / "mod", WriteGuard())
        gomod.write_sum(tree, modules, WriteGuard())
        (Path(tree) / "go.mod").write_bytes((Path(tree) / "go.mod").read_bytes() + b"\ngo 1.27.3\n")
        self.calls.append({"tree": Path(tree), "env": environment, "args": list(args), "package": package})
        Path(out).write_bytes(make_elf(machine=ABIS[abi]["machine"], payload=b"go " + abi.encode()))
        return out


class ToysCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.toys = Toys(self._tmp.name)
        self.tools = ToyToolchain()
        self.go, self.cmake = FakeGo(), FakeCMake()

    def checks(self, pin, **_options):
        toolchain = pin.get("toolchain") or {}
        return [(name, tool) for name, tool in (("cmake", self.cmake), ("go", self.go)) if toolchain.get(name)]

    def cli(self, *argv):
        with mock.patch("common.toolchain.find_toolchain", return_value=self.tools), \
                mock.patch("common.hosttools.checks", self.checks):
            return run_cli(argv, self.toys.root)

    def build(self, name, *extra):
        return self.cli("build", name, "--cache", self.toys.cache, "--cache", self.toys.tmp / "gocache", "--offline",
                        "--jobs", "1", *extra)

    def good(self, result):
        rc, out, err = result
        self.assertEqual(rc, 0, out + err)
        return out

    def ready(self, *names):
        """Baut und belegt die Engines."""
        for name in names:
            self.good(self.build(name))
            self.good(self.cli("record", name))

    def record(self, name):
        return json.loads((self.toys.root / name / "out" / "record.json").read_text(encoding="utf-8"))

    def program(self, name, abi):
        return self.toys.root / name / "out" / "jniLibs" / abi / f"lib{name}1.so"


__all__ = ["Toys", "ToysCase", "ToyToolchain", "FakeGo", "FakeCMake", "cli", "zip_bytes", "module_zip", "sha",
           "PATCH_ONE", "PATCH_TWO", "GPL", "MIT", "BSD"]
