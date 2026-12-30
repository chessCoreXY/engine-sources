# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Bau-Rezept für maia3-onnx-uci (Quellliste aus src/sources.mk, Aufrufe wie tools/android_build.py)

"""maia3-onnx-uci am Pin (``pin.json``), unverändert, ohne Patches: ein UCI-Programm für die Maia-3-Modelle, das
ONNX Runtime zur Laufzeit lädt (nicht gelinkt) und das Modell als Datei liest.

Gebaut wird wie mit ``tools/android_build.py`` des Programms am Stand des Pins: clang++ aus dem NDK direkt mit
``--target=<triple><api>``, die Dateien in der Reihenfolge von ``SRCS`` aus ``src/sources.mk`` (dieselbe Liste wie für
CMake und ``test/posix.mk``), Flags wie dort, mit ``-Werror`` (Vorgabe dort). Arbeitsordner beim Übersetzen und Linken
ist die Wurzel des Quellbaums, die Quellen heißen ``src/<datei>``: So bleibt ``-I`` relativ, und kein Pfad kommt ins
Programm. Danach ``llvm-strip --strip-all`` (macht ``es.py build``).

Das Rezept ruft den Übersetzer selbst auf statt über ``compile_link``: Dort stehen die Flags des Linkers vor den
Objekten, und mit ``-ldl`` vor den Objekten legt lld die dynamischen Symbole in anderer Reihenfolge ab (gemessen:
gleiche Größe, einige hundert Bytes anders in ``.dynsym``, ``.dynstr``, ``.gnu.version`` und ``.text``). Hier steht ``libs``
(``-ldl``) wie in ``android_build.py`` hinter den Objekten; das Ergebnis ist byte-gleich zu dessen Bau (BUILD.md).

Laufzeitdateien (``runtime`` im Pin): ``libonnxruntime.so`` neben dem Programm und ein Modell. Der Rauchtest lädt beide
mit hoch und startet das Programm mit ``--model-file``.
"""

import concurrent.futures
import json
from pathlib import Path

from common import proc
from common.base import BaseRecipe
from common.errors import BUILD, SOURCE, EsError
from common.toolchain import make_var

# tools/android_build.py: CXXFLAGS, dazu -Werror (Vorgabe dort); LDFLAGS; LDLIBS (hinter den Objekten).
# -D_FORTIFY_SOURCE=2 setzt auch die CMake-Toolchain des NDK.
CXX = ["-std=c++17", "-stdlib=libc++", "-O2", "-DNDEBUG", "-D_FORTIFY_SOURCE=2", "-Wall", "-Wextra", "-Wpedantic",
       "-fPIE", "-fno-exceptions", "-fno-rtti", "-ffp-contract=off", "-ffunction-sections", "-fdata-sections", "-Isrc",
       "-Ithird_party/onnxruntime", "-Werror"]
LD = ["-static-libstdc++", "-pie", "-Wl,-z,max-page-size=16384", "-Wl,-z,now", "-Wl,-z,relro", "-Wl,--gc-sections"]
LIBS = ["-ldl"]
SOURCES_MK = ("src", "sources.mk")
MODELS_JSON = ("models", "models.json")


def object_name(name):
    """Objekt zu ``src/<name>`` wie in android_build.py: ``io/console.cpp`` → ``io_console.o``."""
    return name[:-len(".cpp")].replace("/", "_") + ".o"


class Recipe(BaseRecipe):
    # Maia gibt je go eine Tiefe mit multipv 1…n aus (ohne --no-info). {dir} ist der Ordner auf dem Gerät, in dem
    # Programm, ORT und Modell liegen; die ORT findet das Programm neben sich. translated: False, denn die arm64-ORT aus
    # sherpa_onnx stürzt unter der arm64-Übersetzung eines x86_64-Emulators ab (beim Programm gemessen); die arm64-ABI
    # wird dort übersprungen (smoke.translated_skipped) und braucht ein echtes arm64-Gerät.
    smoke = {"expect_id": "Maia3", "multipv": 3, "translated": False,
             "expect_lines": ["id author CSSLab (unofficial port)", "option name Temperature"],
             "args": ["--model-file", "{dir}/maia3-5m.onnx", "--use-uci-history", "--seed", "1"],
             "runtime": ["libonnxruntime.so", "maia3-5m.onnx"]}

    def flags(self, abi):
        return {"cxx": list(CXX), "ld": list(LD), "libs": list(LIBS)}

    def names(self, src_root):
        """Die Quellen in der Reihenfolge von SRCS in src/sources.mk (relativ zu src/)."""
        text = Path(src_root).joinpath(*SOURCES_MK).read_text(encoding="utf-8")
        names = make_var(text, "SRCS")
        bad = [name for name in names if not name.endswith(".cpp") or name.startswith("/") or ".." in name.split("/")]
        if bad:
            raise EsError("source.tree_mismatch", f"src/sources.mk: unerwarteter Eintrag in SRCS: {bad[0]}", SOURCE)
        return names

    def check_tree(self, src_root):
        """Jede Quelle aus SRCS ist da, und die Modelle im Pin (``runtime``) sind genau die in models/models.json des
        Quellbaums (Datei, Größe, sha256): So passt der Pin zum Stand des Programms."""
        missing = [name for name in self.names(src_root) if not (Path(src_root) / "src" / name).is_file()]
        if missing:
            raise EsError("source.tree_mismatch", f"src/sources.mk nennt fehlende Dateien: {', '.join(missing)}",
                          SOURCE)
        path = Path(src_root).joinpath(*MODELS_JSON)
        try:
            models = json.loads(path.read_text(encoding="utf-8"))["models"].values()
            pinned = {item.get("file"): item for item in models}
        except (OSError, ValueError, KeyError, AttributeError) as error:
            raise EsError("source.tree_mismatch", f"models/models.json nicht lesbar: {error}", SOURCE) from None
        for name, meta in (self.pin.get("runtime") or {}).items():
            if meta.get("kind") != "model":
                continue
            there = pinned.get(name)
            if not there or (there.get("size"), there.get("sha256")) != (meta["size"], meta["sha256"]):
                raise EsError("source.tree_mismatch", f"{name}: Größe und sha256 im Pin ≠ models/models.json im "
                                                      "Quellbaum", SOURCE)

    def build(self, tools, abi, sources, out, objdir, jobs):
        """Übersetzt und linkt nach out (ungestrippt), Aufrufe wie android_build.py; Arbeitsordner: die Wurzel des
        Quellbaums."""
        flags = self.flags(abi)
        names = self.names(sources.src)
        objdir = Path(objdir)
        objdir.mkdir(parents=True, exist_ok=True)
        compiler = tools.cc(True)

        def one(name):
            obj = objdir / object_name(name)
            proc.run([compiler, tools.target(abi), *flags["cxx"], "-c", f"src/{name}", "-o", obj], cwd=sources.src,
                     timeout=3600, code="build.failed", rc=BUILD)
            return obj

        with concurrent.futures.ThreadPoolExecutor(max(1, jobs)) as pool:
            objects = list(pool.map(one, names))
        proc.run([compiler, tools.target(abi), *flags["ld"], *objects, *flags["libs"], "-o", out], cwd=sources.src,
                 timeout=3600, code="build.failed", rc=BUILD)
        return [f"src/{name}" for name in names]
