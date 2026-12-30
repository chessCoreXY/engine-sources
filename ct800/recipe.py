# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Bau-Rezept für CT800 (UCI-Fassung, C; Dateiliste und Flags wie das Android-Skript des Autors)

"""CT800 V1.46 aus dem Zip des Autors (``pin.json``), unverändert, ohne Patches.

Gebaut wird ohne die Skripte des Zips: clang aus dem NDK direkt mit ``--target=<triple><api>``. Dateiliste und Flags
wie ``source/application-uci/make_ct800_android.sh`` (``-O2``, ``-flto``, ``-std=c99``, lld, ``--gc-sections``), ohne
``-Werror`` (neuere clang-Warnungen sollen den Bau nicht brechen), dazu ``-DNDEBUG`` und die CPU-Stufe: arm64-v8a
ist armv8-a mit NEON (das Ziel selbst, ohne Zusatz), x86_64 SSE4.1 mit POPCNT. Das Eröffnungsbuch (``bookdata.c``)
und die KPK-Tabelle (``kpk_table.c``) werden mitgelinkt; Laufzeitdaten gibt es keine. Arbeitsordner beim Übersetzen
und Linken ist ``source/application-uci``. Danach ``llvm-strip --strip-all`` (macht ``es.py build``).
"""

from common.base import BaseRecipe

# CPU-Stufe je ABI (CT800 hat keine eigene Architekturwahl)
CPU = {"arm64-v8a": [], "x86_64": ["-msse4.1", "-mpopcnt"]}
# Dateiliste aus make_ct800_android.sh, in dieser Reihenfolge (sie bestimmt die Bytes)
FILES = ("play.c", "kpk.c", "eval.c", "move_gen.c", "hashtables.c", "search.c", "util.c", "book.c", "kpk_table.c",
         "bookdata.c")
UCI = ("source", "application-uci")


class Recipe(BaseRecipe):
    # Der erste Zug ab der Grundstellung kommt aus dem eingebauten Buch; die Zusatzsuche (Matt in 1) prüft die Suche.
    # UCI_Elo: CT800 misst beim Start 250 ms lang seine Knoten pro Sekunde und leitet daraus Vorgabe und Maximum ab
    # (play.c); die Zeile hängt an Gerät und Last (gemessen am Emulator: 2250 bis 2550). In die sha256 des Handschlags
    # im Beleg geht sie darum nur bis „spin“ ein.
    smoke = {"expect_id": "CT800", "handshake_varies": ["option name UCI_Elo type spin"],
             "searches":[{"position": "fen 6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1", "go": "movetime 300",
                           "bestmove": "d1d8"}]}

    def flags(self, abi):
        c = ["-Wall", "-Wextra", "-Wstrict-prototypes", "-Wshadow", "-O2", "-flto", "-std=c99", "-fno-strict-aliasing",
             "-fno-strict-overflow", "-fno-common", "-ffunction-sections", "-fdata-sections", "-DNDEBUG", *CPU[abi],
             "-fPIE"]
        return {"c": c, "ld": [*c, "-fuse-ld=lld", "-pie", "-Wl,--gc-sections"]}

    def build(self, tools, abi, sources, out, objdir, jobs):
        uci = sources.src.joinpath(*UCI)
        return self.compile_link(tools, abi, sources, out, objdir, jobs, [(uci / name, []) for name in FILES],
                                 cwd=uci, cxx=False)
