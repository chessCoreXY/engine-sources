# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Bau-Rezept für Fairy-Stockfish (Quellliste aus src/Makefile, Flags je ABI, festes Datum, Rauchtest)

"""Fairy-Stockfish am Pin (``pin.json``), unverändert, ohne Patches, ohne Netz.

Gebaut wird wie Stockfish ohne ``make``: clang++ aus dem NDK direkt mit ``--target=<triple><api>``. Das Makefile
liefert nur die Quellliste (``SRCS`` in ``src/Makefile``); seine NDK-Stufe (``aarch64-linux-android21-clang++``) gilt
hier nicht. Flags je ABI wie ``src/Makefile`` mit ``COMP=ndk`` und dem Standardbau ``largeboards=no``, ``nnue=no``
(``-DNNUE_EMBEDDING_OFF``), ``all=no`` (``ARCH=armv8`` bzw. ``x86-64-sse41-popcnt``), mit ``-flto``, ohne PGO; gelinkt
mit ``-Wl,-z,max-page-size=16384`` (16-KB-Seiten). Arbeitsordner ist ``src/``.

Festes Datum: ``engine_info`` in ``src/misc.cpp`` setzt ``id name Fairy-Stockfish <TTMMJJ>`` aus ``__DATE__``. Ohne
festen Wert hinge das Programm am Bautag. Nur für ``misc.cpp`` (die einzige Quelle mit ``__DATE__``) setzt das Rezept
``__DATE__`` auf den Tag der Commit-Zeit des Pins (``source.time``, UTC), in der Form von clang (``"Nov  5 2026"``,
wie mit ``SOURCE_DATE_EPOCH``). Das steht nur hier, nicht im gemeinsamen Code.

Das Rezept ruft den Übersetzer selbst auf statt über ``compile_link``: Dort stehen die Flags des Linkers vor den
Objekten. Hier stehen sie dahinter, wie im Makefile (``-lm -latomic`` nach den Objekten); so ist das Programm
byte-gleich zu einem früheren Bau derselben Quellen (BUILD.md). Danach ``llvm-strip --strip-all`` (macht ``es.py
build``).
"""

import concurrent.futures
import re
import time
from pathlib import Path

from common import proc
from common.base import BaseRecipe
from common.errors import BUILD, SOURCE, EsError
from common.toolchain import make_var

# src/Makefile 2.2/3.x mit COMP=ndk: arm64-v8a = armv8 (popcnt, neon), x86_64 = x86-64-sse41-popcnt
ARCH = {
    "arm64-v8a": ["-DUSE_POPCNT", "-DUSE_NEON"],
    "x86_64": ["-msse", "-msse3", "-mpopcnt", "-DUSE_POPCNT", "-DUSE_SSE41", "-msse4.1", "-DUSE_SSSE3", "-mssse3",
               "-DUSE_SSE2", "-msse2"],
}
# Standardbau aus src/Makefile 2.1; check_tree prüft, dass die Quellen diese Vorgaben haben
SWITCHES = {"largeboards": "no", "all": "no", "nnue": "no"}
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
DATED = "misc.cpp"                      # die einzige Quelle mit __DATE__ (check_tree)
STAMPS = re.compile(r"__(?:DATE|TIME|TIMESTAMP)__")


def object_name(name):
    """Objekt zu ``src/<name>``: ``syzygy/tbprobe.cpp`` → ``syzygy_tbprobe.cpp.o``."""
    return name.replace("/", "_") + ".o"


class Recipe(BaseRecipe):
    # Handschlag mit UCI_Variant und VariantPath (darüber wählt man Varianten); Zusatzsuche Matt in 1 in der
    # Vorgabe-Variante chess
    smoke = {"expect_id": "Fairy-Stockfish", "expect_lines": ["option name UCI_Variant", "option name VariantPath"],
             "multipv": 3,
             "searches": [{"position": "fen 6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1", "go": "movetime 300",
                           "bestmove": "d1d8"}]}

    def date(self):
        """``__DATE__`` am Tag der Commit-Zeit des Pins (UTC), wie clang es schreibt: ``Nov  5 2026``."""
        when = time.gmtime(self.pin["source"]["time"])
        return f"{MONTHS[when.tm_mon - 1]} {when.tm_mday:2d} {when.tm_year:4d}"

    def flags(self, abi):
        cxx = ["-Wall", "-Wcast-qual", "-fno-exceptions", "-std=c++17", "-Wno-profile-instr-out-of-date",
               "-DNNUE_EMBEDDING_OFF", "-stdlib=libc++", "-fPIE", "-DUSE_PTHREADS", "-DNDEBUG", "-O3",
               "-fno-strict-aliasing", "-DIS_64BIT", *ARCH[abi], "-flto"]
        # LDFLAGS = -static-libstdc++ -pie -lm -latomic + 16-KB-Seiten + CXXFLAGS (LTO); hinter den Objekten
        ld = ["-static-libstdc++", "-pie", "-lm", "-latomic", "-Wl,-z,max-page-size=16384", *cxx]
        return {"cxx": cxx, "ld": ld, DATED: ["-Wno-builtin-macro-redefined", f'-D__DATE__="{self.date()}"']}

    def names(self, src_root):
        """Die Quellen in der Reihenfolge von SRCS in src/Makefile (relativ zu src/)."""
        text = (Path(src_root) / "src" / "Makefile").read_text(encoding="utf-8")
        names = make_var(text, "SRCS")
        bad = [name for name in names if not name.endswith(".cpp") or name.startswith("/") or ".." in name.split("/")]
        if not names or bad:
            raise EsError("source.tree_mismatch", f"src/Makefile: SRCS leer oder unerwartet ({bad[:1]})", SOURCE)
        return names

    def check_tree(self, src_root):
        """SRCS nicht leer und vorhanden; Vorgaben des Makefiles wie SWITCHES, nnue=no schaltet NNUE_EMBEDDING_OFF,
        und das schaltet jedes INCBIN ab; kein Netz im Baum; __DATE__ (und __TIME__, __TIMESTAMP__) nur in DATED."""
        root = Path(src_root)
        src = root / "src"
        names = self.names(root)
        missing = [name for name in names if not (src / name).is_file()]
        if missing:
            raise EsError("source.tree_mismatch", f"src/Makefile nennt fehlende Dateien: {', '.join(missing)}", SOURCE)
        makefile = (src / "Makefile").read_text(encoding="utf-8").replace("\r\n", "\n")
        for name, value in SWITCHES.items():
            found = re.search(rf"^{name}\s*=\s*(\S+)\s*$", makefile, re.M)
            if not found or found.group(1) != value:
                raise EsError("source.tree_mismatch", f"src/Makefile: Vorgabe {name} ist nicht {value}", SOURCE)
        if not re.search(r"^ifeq \(\$\(nnue\),no\)\n\s*CXXFLAGS \+= -DNNUE_EMBEDDING_OFF$", makefile, re.M):
            raise EsError("source.tree_mismatch", "src/Makefile: nnue=no setzt -DNNUE_EMBEDDING_OFF nicht mehr", SOURCE)
        for path in sorted(src.rglob("*")):
            if path.suffix not in (".cpp", ".h") or path.name == "incbin.h":
                continue
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            rel = path.relative_to(root).as_posix()
            for number, line in enumerate(lines):
                if re.match(r"\s*INCBIN\(", line) and "!defined(NNUE_EMBEDDING_OFF)" not in lines[number - 1]:
                    raise EsError("source.tree_mismatch", f"{rel}:{number + 1}: INCBIN ohne NNUE_EMBEDDING_OFF", SOURCE)
            if path.name != DATED and STAMPS.search("\n".join(lines)):
                raise EsError("source.tree_mismatch", f"{rel}: Datum oder Zeit des Baus auch hier", SOURCE)
        nets = sorted(path.relative_to(root).as_posix() for path in root.rglob("*.nnue"))
        if nets:
            raise EsError("source.tree_mismatch", f"Netz im Baum: {', '.join(nets)}", SOURCE)

    def build(self, tools, abi, sources, out, objdir, jobs):
        """Übersetzt und linkt nach out (ungestrippt): je Quelle aus SRCS ein Objekt (Arbeitsordner src/), dann
        clang++ -o out <Objekte in SRCS-Reihenfolge> <ld>."""
        flags = self.flags(abi)
        names = self.names(sources.src)
        src = Path(sources.src) / "src"
        objdir = Path(objdir)
        objdir.mkdir(parents=True, exist_ok=True)
        compiler = tools.cc(True)

        def one(name):
            obj = objdir / object_name(name)
            extra = flags[DATED] if name == DATED else []
            proc.run([compiler, tools.target(abi), *flags["cxx"], *extra, "-c", src / name, "-o", obj], cwd=src,
                     timeout=3600, code="build.failed", rc=BUILD)
            return obj

        with concurrent.futures.ThreadPoolExecutor(max(1, jobs)) as pool:
            objects = list(pool.map(one, names))
        proc.run([compiler, tools.target(abi), "-o", out, *objects, *flags["ld"]], cwd=src, timeout=7200,
                 code="build.failed", rc=BUILD)
        return [f"src/{name}" for name in names]
