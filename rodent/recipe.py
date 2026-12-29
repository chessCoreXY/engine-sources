# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Bau-Rezept für Rodent IV (Flags je ABI, Quellliste, Ersatz-Header, Datensatz, Rauchtest)

"""Rodent IV am Pin (``pin.json``), mit vier eigenen Patches (``patches/``; der vierte ändert nur Laufzeitdaten) und
einem eigenen Ersatz-Header (``compat/wordexp.h``).

Gebaut wird wie Stockfish ohne ``make``: clang++ aus dem NDK direkt mit ``--target=<triple><api>``, jede Datei
``sources/src/*.cpp`` einzeln (nach Namen sortiert, wie ``src/*.cpp`` im Makefile), dann gelinkt; Arbeitsordner ist
``sources/``. Flags wie ``sources/Makefile`` (``-O3 -std=c++14 -DNDEBUG -fno-rtti -finline-functions -w``), dazu
``-pthread``, ``-fPIE``/``-pie`` und libc++ statisch; ohne ``-DBOOKPATH`` und ohne ``-DANDROID``. Der Android-Zweig
von Rodent sucht seine Daten fest unter ``/sdcard/Rodent4/``; der Linux-Zweig liest ``RODENT4HOME``, braucht aber
``<wordexp.h>``, das Bionic nicht hat. ``compat/wordexp.h`` ersetzt es. Danach ``llvm-strip --strip-all`` (macht
``es.py build``).

Laufzeitdaten: ``personalities/`` und ``books/`` werden der Ordner ``rodent4`` (``data`` im Pin); die App setzt
``RODENT4HOME`` auf diesen Ordner (Umgebung beim Start). Welche Bücher dabei sind, wählt ``dataset`` im Pin:
``full`` (alle 47) oder ``minimal`` (ohne die 21 Bücher ohne genannte Lizenz). Der gewählte
Datensatz wirkt auf Quelle (``source.exclude``), Daten und Lizenzeinträge, also auch auf das Quellpaket; eingesetzt
wird er beim Laden des Pins (``common/pins.py``, ``with_dataset``).
"""

from pathlib import Path

from common.base import BaseRecipe
from common.errors import SOURCE, EsError

# Zusatzflags je ABI: arm64-v8a ist mit dem Ziel schon armv8-a mit NEON (ohne dotprod); x86_64 SSE4.1 und POPCNT
CPU = {"arm64-v8a": [], "x86_64": ["-msse4.1", "-mpopcnt"]}


class Recipe(BaseRecipe):
    # Der erste Zug kommt aus dem Buch; erst die Zusatzsuche (Matt in 1, in keinem Buch) startet den Such-Thread.
    # Ohne patches/rodent-think-thread.patch: Absturz oder ein unmöglicher Zug. MultiPV nicht: Mit Buch spielt Rodent
    # in der Grundstellung einen Buchzug ohne Suche.
    smoke = {"expect_id": "Rodent IV", "expect_lines": ["option name Personality type combo"],
             "env": {"RODENT4HOME": "{dataDir}"},
             "searches": [{"position": "fen 6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1", "go": "movetime 300",
                           "bestmove": "d1d8", "repeat": 3}]}
    files = ("compat/wordexp.h",)

    def flags(self, abi):
        cxx = ["-O3", "-std=c++14", "-DNDEBUG", "-fno-rtti", "-finline-functions", "-w", "-pthread", *CPU[abi],
               "-fPIE", "-I<compat>"]
        return {"cxx": cxx, "ld": ["-pthread", "-static-libstdc++", "-pie"]}

    def sources(self, src_root):
        """[(Datei, Zusatzflags)]: sources/src/*.cpp nach Namen sortiert (die Reihenfolge bestimmt die Bytes)."""
        folder = Path(src_root) / "sources" / "src"
        return [(path, []) for path in sorted(folder.glob("*.cpp"), key=lambda path: path.name)]

    def check_tree(self, src_root):
        """Der Linux-Zweig liest RODENT4HOME (darauf baut ``env`` im Rauchtest und in der App) und braucht wordexp."""
        home = (Path(src_root) / "sources" / "src" / "rodenthome.cpp").read_text(encoding="utf-8", errors="replace")
        util = (Path(src_root) / "sources" / "src" / "util.cpp").read_text(encoding="utf-8", errors="replace")
        if "RODENT4HOME" not in home:
            raise EsError("source.tree_mismatch", "sources/src/rodenthome.cpp liest RODENT4HOME nicht mehr", SOURCE)
        if "<wordexp.h>" not in util:
            raise EsError("source.tree_mismatch", "sources/src/util.cpp bindet <wordexp.h> nicht mehr ein: "
                                                  "compat/wordexp.h prüfen", SOURCE)

    def build(self, tools, abi, sources, out, objdir, jobs):
        return self.compile_link(tools, abi, sources, out, objdir, jobs, self.sources(sources.src),
                                 cwd=sources.src / "sources", places={"compat": self.folder / "compat"})
