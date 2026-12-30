# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Bau-Rezept für Patricia (Flags je ABI, zwei Quelldateien, eingebettete Netze, Rauchtest)

"""Patricia am Pin (``pin.json``), mit drei eigenen Patches (``patches/``; die Quellen haben CRLF).

Gebaut wird wie Stockfish ohne ``make``: clang++ aus dem NDK direkt mit ``--target=<triple><api>``. Die Quellen sind
``SOURCES`` aus ``engine/Makefile``: ``src/patricia.cpp`` und ``src/fathom/src/tbprobe.c``; clang++ übersetzt die
C-Datei dort als C++, hier steht das ausdrücklich da (``-x c++``). Flags wie das Ziel ``aarch64`` im Makefile
(``-O3 -std=c++20 -ffast-math -pthread``, libc++ statisch), ohne ``-mcpu=native``/``-march=native``, dazu
``-DNDEBUG`` und ``-fPIE``/``-pie``; SIMD-Code hat Patricia nur für AVX2/AVX-512, sonst vektorisiert der Compiler
selbst. Die drei Netze bettet incbin ein (``INCBIN(…, "nets/…")`` in ``engine/src/nnue.h``), relativ zum
Arbeitsordner; der ist darum ``engine/`` (wie ``make -C engine``). Danach ``llvm-strip --strip-all`` (macht ``es.py
build``).
"""

import re
from pathlib import Path

from common.base import BaseRecipe
from common.errors import SOURCE, EsError

# Zusatzflags je ABI: arm64-v8a ist mit dem Ziel schon armv8-a mit NEON (ohne dotprod); x86_64 SSE4.1 und POPCNT
CPU = {"arm64-v8a": [], "x86_64": ["-msse4.1", "-mpopcnt"]}
# Die eingebetteten Netze (engine/nets/); check_tree vergleicht sie mit den INCBIN-Zeilen in engine/src/nnue.h
NETS = ("feanor.nnue", "finarfin.nnue", "fingolfin.nnue")
INCBIN = re.compile(r'^\s*INCBIN\(\s*\w+\s*,\s*"nets/([^"]+)"\s*\)', re.M)


class Recipe(BaseRecipe):
    # Zusatzsuchen: zuerst „go nodes 100000“ ohne Zeitangabe ab der Grundstellung, direkt nach uci und isready (frischer
    # Zustand). Die Suche endet an der Knotengrenze: Tiefe 12 braucht 130 416 Knoten; ohne
    # patches/patricia-go-nodes.patch schliefe das Programm dort viele Stunden und käme nicht zurück. Am 14.12.2026 im
    # Emulator gemessen (x86_64, arm64-v8a übersetzt, je zwei frische Prozesse): dieselben info-Zeilen ohne time und
    # nps, bestmove e2e4. Dann dreimal Matt in 1 nacheinander (jede Suche startet einen neuen Such-Thread); dort endet
    # die Suche nach 2672 Knoten an der Tiefengrenze 127, mit „go nodes“ prüfte sie den Patch nicht. MultiPV: die Engine
    # meldet „option name MultiPV … max 255“
    smoke = {"expect_id": "Patricia", "multipv": 3,
             "searches": [{"position": "startpos", "go": "nodes 100000", "bestmove": "e2e4"},
                          {"position": "fen 6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1", "go": "movetime 300",
                           "bestmove": "d1d8", "repeat": 3}]}

    def flags(self, abi):
        cxx = ["-O3", "-std=c++20", "-ffast-math", "-pthread", "-DNDEBUG", *CPU[abi], "-fPIE"]
        return {"cxx": cxx, "ld": ["-pthread", "-static-libstdc++", "-pie"]}

    def sources(self, src_root):
        """[(Datei, Zusatzflags)] in der Reihenfolge von SOURCES im Makefile."""
        folder = Path(src_root) / "engine" / "src"
        return [(folder / "patricia.cpp", []), (folder / "fathom" / "src" / "tbprobe.c", ["-x", "c++"])]

    def check_tree(self, src_root):
        """Die Netze in den INCBIN-Zeilen sind genau NETS und liegen in engine/nets/."""
        text = (Path(src_root) / "engine" / "src" / "nnue.h").read_text(encoding="utf-8", errors="replace")
        names = INCBIN.findall(text)
        if sorted(names) != sorted(NETS):
            raise EsError("source.tree_mismatch", f"Netze in engine/src/nnue.h {names} ≠ Rezept {list(NETS)}", SOURCE)
        missing = [name for name in NETS if not (Path(src_root) / "engine" / "nets" / name).is_file()]
        if missing:
            raise EsError("source.tree_mismatch", f"engine/nets/ ohne {', '.join(missing)}", SOURCE)

    def embedded(self, sources):
        """Die eingebetteten Netze: Die Suche nach lokalen Pfaden überspringt ihren Inhalt."""
        return [sources.src / "engine" / "nets" / name for name in NETS]

    def build(self, tools, abi, sources, out, objdir, jobs):
        return self.compile_link(tools, abi, sources, out, objdir, jobs, self.sources(sources.src),
                                 cwd=sources.src / "engine")
