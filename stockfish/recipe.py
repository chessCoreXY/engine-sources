# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Bau-Rezept für Stockfish (Flags je ABI, Quellliste aus src/Makefile, Netz, Erwartung im Rauchtest)

"""Stockfish am Pin (``pin.json``), unverändert, ohne Patches.

Gebaut wird ohne ``make``: clang++ aus dem NDK direkt mit ``--target=<triple><api>``. Das Makefile liefert nur die
Quellliste (``SRCS``); seine NDK-Stufe (``…-android29-clang++``) gilt hier nicht. Flags je ABI wie ``src/Makefile`` mit
``COMP=ndk`` (``ARCH=armv8`` bzw. ``x86-64-sse41-popcnt``) und ``-flto=full``, ohne PGO. ``GIT_SHA`` und
``GIT_DATE`` kommen fest aus dem Pin (nur für ``misc.cpp``). Das Netz wird per incbin eingebettet; incbin liest
relativ zum Arbeitsordner, darum ist der Arbeitsordner beim Übersetzen und Linken der Netz-Ordner des Speichers.
Danach ``llvm-strip --strip-all`` (macht ``es.py build``).
"""

import hashlib
import json
import re
from pathlib import Path

from common import toolchain
from common.errors import SOURCE, EsError
from common.toolchain import make_var

STAMP_VERSION = 1           # erhöhen, wenn sich am Bau etwas ändert, das weder in stamp_key() noch im Code steht
# Der Code, der aus den Flags den Bau macht: dieses Rezept und der Übersetzer-Aufruf in common/toolchain.py
CODE = (Path(__file__), Path(toolchain.__file__))


def code_digest():
    """sha256 über das Rezept und common/toolchain.py: ändert sich der Code des Baus, passt kein alter Stempel."""
    digest = hashlib.sha256()
    for path in CODE:
        digest.update(path.name.encode("utf-8") + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()

# src/Makefile, COMP=ndk: arm64-v8a = armv8 (NEON, ohne dotprod), x86_64 = x86-64-sse41-popcnt
ARCH = {
    "arm64-v8a": ("armv8", ["-DUSE_POPCNT", "-DUSE_NEON=8"]),
    "x86_64": ("x86-64-sse41-popcnt", ["-msse", "-msse3", "-mpopcnt", "-DUSE_POPCNT", "-DUSE_SSE41", "-msse4.1",
                                       "-DUSE_SSSE3", "-mssse3", "-DUSE_SSE2", "-msse2"]),
}
NET = re.compile(r'#define\s+EvalFileDefaultName\w*\s+"(nn-([0-9a-f]{12})\.nnue)"')


def net_names(text):
    """[(Name, Präfix)] der Netze aus src/evaluate.h (Name = nn-<erste 12 Stellen der sha256>.nnue)."""
    return NET.findall(text)


class Recipe:
    name = "stockfish"
    smoke = {"expect_id": "Stockfish", "multipv": 3}

    def __init__(self, folder):
        self.folder = Path(folder)
        self.pin = json.loads((self.folder / "pin.json").read_text(encoding="utf-8"))

    @property
    def binary(self):
        return self.pin["binary"]

    @property
    def abis(self):
        return list(self.pin["abis"])

    def defines(self):
        source = self.pin["source"]
        return [f"-DGIT_SHA={source['commit'][:8]}", f"-DGIT_DATE={source['date'].replace('-', '')}"]

    def flags(self, abi):
        arch, arch_flags = ARCH[abi]
        cxx = ["-Wall", "-Wcast-qual", "-fno-exceptions", "-std=c++17", "-stdlib=libc++", "-DNDEBUG", "-O3",
               "-funroll-loops", "-DIS_64BIT", *arch_flags, f"-DARCH={arch}", "-flto=full", "-fPIE",
               "-Xclang", "-mllvm", "-Xclang", "-inline-threshold=500"]
        # LDFLAGS = -static-libstdc++ + CXXFLAGS (LTO) + -pie
        return {"cxx": cxx, "ld": ["-static-libstdc++", *cxx, "-pie"]}

    def sources(self, src_root):
        """[(Datei, Zusatzflags)] in der Reihenfolge von SRCS; GIT_SHA/GIT_DATE nur für misc.cpp."""
        srcdir = Path(src_root) / "src"
        names = make_var((srcdir / "Makefile").read_text(encoding="utf-8"), "SRCS")
        return [(srcdir / name, self.defines() if Path(name).name == "misc.cpp" else []) for name in names]

    def check_tree(self, src_root):
        """Die Netze in src/evaluate.h sind genau die Netze des Pins."""
        names = net_names((Path(src_root) / "src" / "evaluate.h").read_text(encoding="utf-8"))
        nets = self.pin.get("nets", {})
        if not names:
            raise EsError("source.tree_mismatch", "kein EvalFileDefaultName in src/evaluate.h", SOURCE)
        if {name for name, _prefix in names} != set(nets):
            raise EsError("source.tree_mismatch",
                          f"Netze in evaluate.h {[name for name, _ in names]} ≠ Pin {sorted(nets)}", SOURCE)
        for name, prefix in names:
            if not nets[name]["sha256"].startswith(prefix):
                raise EsError("source.tree_mismatch", f"{name}: sha256 im Pin beginnt nicht mit {prefix}", SOURCE)

    def stamp_key(self, abi):
        """Alles, was das Programm bestimmt (für Stempel und record.stale)."""
        pin = self.pin
        return {"stamp": STAMP_VERSION, "engine": self.name, "abi": abi,
                "source": {key: pin["source"][key] for key in ("url", "ref", "commit", "tree")},
                "nets": {name: meta["sha256"] for name, meta in pin.get("nets", {}).items()},
                "flags": self.flags(abi), "defines": self.defines(),
                "ndk": pin["toolchain"]["ndk"], "api": pin["toolchain"]["api"], "code": code_digest()}

    def build(self, tools, abi, sources, out, objdir, jobs):
        """Übersetzt und linkt nach out (ungestrippt). Arbeitsordner: der Netz-Ordner (incbin)."""
        flags = self.flags(abi)
        tools.compile_link(abi, out, self.sources(sources.src), flags["cxx"], flags["ld"], cwd=sources.nets,
                           jobs=jobs, objdir=objdir)
        return [path.relative_to(sources.src).as_posix() for path, _extra in self.sources(sources.src)]
