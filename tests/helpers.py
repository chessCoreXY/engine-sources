# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Hilfen für die Tests: synthetische ELF-Köpfe, Repo-Gerüst mit Test-Cache, falsche Werkzeugkette

import contextlib
import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from common import cli
from common.toolchain import ABIS

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
REAL_PIN = json.loads((ROOT / "stockfish" / "pin.json").read_text(encoding="utf-8"))
# die Copyright-Zeile der eigenen Dateien, wie sie in LICENSE steht: Köpfe, Patches und eigene Dateien einer Engine
# nennen genau sie (test_headers); die Tests nennen den Rechteinhaber so nie selbst
COPYRIGHT = next(line for line in (ROOT / "LICENSE").read_text(encoding="utf-8").splitlines()
                 if line.startswith("Copyright (c) "))


def make_elf(machine=62, e_type=3, interp="/system/bin/linker64", aligns=(16384, 16384, 16384), cls=2, data=1,
             payload=b""):
    """Kleines ELF64 mit Programmköpfen (PT_INTERP zuerst, dann PT_LOAD je Ausrichtung)."""
    phnum = len(aligns) + (1 if interp else 0)
    interp_bytes = interp.encode() + b"\0" if interp else b""
    interp_offset = 64 + 56 * phnum
    head = b"\x7fELF" + bytes([cls, data, 1, 0]) + b"\0" * 8
    head += struct.pack("<HHIQQQIHHHHHH", e_type, machine, 1, 0, 64, 0, 0, 64, 56, phnum, 64, 0, 0)
    programs = b""
    if interp:
        programs += struct.pack("<IIQQQQQQ", 3, 4, interp_offset, interp_offset, interp_offset, len(interp_bytes),
                                len(interp_bytes), 1)
    for align in aligns:
        programs += struct.pack("<IIQQQQQQ", 1, 5, 0, 0, 0, 0, 0, align)
    return head + programs + interp_bytes + payload


class FakeToolchain:
    """Werkzeugkette ohne Compiler: compile_link schreibt ein passendes ELF, strip kopiert."""

    def __init__(self):
        self.ndk = Path("fake-ndk")
        self.ndk_version = REAL_PIN["toolchain"]["ndk"]
        self.api = REAL_PIN["toolchain"]["api"]
        self.sdk = None
        self.sdk_source = "test"
        self.host = "test-host"
        self.clang_version = REAL_PIN["toolchain"]["clang"]
        self.calls = []

    def compile_link(self, abi, out, sources, cflags, ldflags, *, cwd, jobs, objdir, cxx=True):
        self.calls.append({"abi": abi, "sources": [str(path) for path, _ in sources], "cwd": str(cwd)})
        # Übersetzer und Linker laufen im Netz-Ordner: alle Pfade müssen absolut sein
        for path in [out, objdir, cwd, *(source for source, _ in sources)]:
            if not Path(path).is_absolute():
                raise AssertionError(f"relativer Pfad beim Übersetzen: {path}")
        Path(out).write_bytes(make_elf(machine=ABIS[abi]["machine"], payload=b"fake program " + abi.encode()))

    def strip(self, source, dest):
        shutil.copyfile(source, dest)


def run_cli(argv, root):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main([str(arg) for arg in argv], root)
    return rc, out.getvalue(), err.getvalue()


def git(repo, *args):
    """Git für die Testdaten, unabhängig von der globalen Einstellung (Signieren, Hooks, Umlenkungen)."""
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=engine-sources-test",
                           "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
                           "-c", "tag.gpgsign=false", "-c", "core.hooksPath=", "-c", "init.defaultBranch=main",
                           *args],
                          check=True, capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL).stdout.strip()


def snapshot(folder):
    """Inhalt, Größe und mtime aller Dateien (auch .git/index)."""
    result = {}
    for path in sorted(Path(folder).rglob("*")):
        if path.is_file():
            stat = path.stat()
            result[path.relative_to(folder).as_posix()] = (stat.st_size, stat.st_mtime_ns,
                                                           hashlib.sha256(path.read_bytes()).hexdigest())
    return result


GPL_TEXT = (ROOT / "stockfish" / "licenses" / "GPL-3.0.txt").read_bytes()


class Sandbox:
    """Temp-Ordner mit
    - repo/: Kopie von es.py, common/, stockfish/ (Rezept, Lizenzen, BUILD.md) mit einem Test-Pin;
    - cache/stockfish/src: kleines Git-Repo mit Tag sf_19 (core.autocrlf=true gesetzt), cache/stockfish/nets/<netz>.
    """

    def __init__(self, tmp):
        self.tmp = Path(tmp)
        self.root = self.tmp / "repo"
        for name in ("es.py", "LICENSE", "README.md", ".gitignore", "REUSE.toml"):
            if (ROOT / name).is_file():
                self.root.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, self.root / name)
        shutil.copytree(ROOT / "common", self.root / "common", ignore=shutil.ignore_patterns("__pycache__"))
        (self.root / "stockfish").mkdir()
        for name in ("recipe.py", "BUILD.md"):
            shutil.copyfile(ROOT / "stockfish" / name, self.root / "stockfish" / name)
        shutil.copytree(ROOT / "stockfish" / "licenses", self.root / "stockfish" / "licenses")
        self.cache = self.tmp / "cache"
        self.net = b"".join(hashlib.sha256(bytes([index])).digest() for index in range(256)) * 8
        digest = hashlib.sha256(self.net).hexdigest()
        self.net_name = f"nn-{digest[:12]}.nnue"
        repo = self.cache / "stockfish" / "src"
        files = {
            "Copying.txt": GPL_TEXT,
            "AUTHORS": b"Test authors\n",
            "README.md": b"# test tree\n",
            "scripts/net.sh": b"#!/bin/sh\necho test\n",
            "src/Makefile": b"# test\nSRCS = main.cpp misc.cpp \\\n\tnnue/net.cpp\n\nOTHER = x\n",
            "src/evaluate.h": f'#define EvalFileDefaultName "{self.net_name}"\n'.encode(),
            "src/main.cpp": b"int main() { return 0; }\n",
            "src/misc.cpp": b"// misc\n",
            "src/nnue/net.cpp": b"// net\n",
            "src/incbin/UNLICENCE": b"public domain\n",
        }
        for name, content in files.items():
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        git(repo.parent, "init", "--quiet", "src")
        git(repo, "-c", "core.autocrlf=false", "add", "-A")
        git(repo, "update-index", "--chmod=+x", "scripts/net.sh")
        git(repo, "-c", "core.autocrlf=false", "commit", "--quiet", "-m", "test tree")
        git(repo, "tag", "sf_19")
        git(repo, "config", "core.autocrlf", "true")
        self.commit = git(repo, "rev-parse", "HEAD")
        self.tree = git(repo, "rev-parse", "HEAD^{tree}")
        self.time = int(git(repo, "show", "-s", "--format=%ct", "HEAD"))
        (self.cache / "stockfish" / "nets").mkdir(parents=True)
        (self.cache / "stockfish" / "nets" / self.net_name).write_bytes(self.net)
        pin = json.loads(json.dumps(REAL_PIN))
        pin["source"] = {"url": "file:///nicht-da", "ref": "sf_19", "commit": self.commit, "date": "2026-01-02",
                         "time": self.time, "tree": self.tree}
        pin["nets"] = {self.net_name: {"size": len(self.net), "sha256": digest, "licence": "CC0-1.0",
                                       "url": "http://127.0.0.1:9/nicht-da"}}
        self.write_pin(pin)

    @property
    def pin(self):
        return json.loads((self.root / "stockfish" / "pin.json").read_text(encoding="utf-8"))

    def write_pin(self, pin):
        (self.root / "stockfish" / "pin.json").write_text(json.dumps(pin, indent=2) + "\n", encoding="utf-8")

    def allow(self, text="emulator-5556\n"):
        path = self.root / ".local" / "allowed_devices"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(text.encode())
        return path


class SandboxCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.sb = Sandbox(self._tmp.name)

    def build(self, *extra, tools=None):
        from unittest import mock
        tools = tools or FakeToolchain()
        with mock.patch("common.toolchain.find_toolchain", return_value=tools):
            return run_cli(["build", "stockfish", "--cache", self.sb.cache, "--offline", *extra], self.sb.root)


def env_without(*names):
    return {key: value for key, value in os.environ.items() if key not in names}
