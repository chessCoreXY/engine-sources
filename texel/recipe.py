# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Bau-Rezept für Texel (CMake und Ninja aus dem SDK, Optionen wie build.sh des Autors)

"""Texel am Pin (``pin.json``), unverändert, ohne Patches; die Schrift ``app/bookgui/ChessCases.ttf`` ist weggelassen
(``source.exclude``), der Bau braucht sie nicht.

Gebaut wird mit Texels eigenem CMake (Ziel ``texel``), Generator Ninja, Toolchain-Datei des NDK (das setzt
``tools.cmake``). Optionen wie ``build.sh`` des Autors, Fassung „Android 64-bit with NEON“: Release, ``USE_CTZ``,
``USE_PREFETCH``, auf arm64-v8a ``USE_NEON`` (nicht ``USE_NEON_DOT``); x86_64 wie „win64_ssse3“, mit POPCNT. libc++
statisch (``ANDROID_STL=c++_static``). Texels CMake lässt die asserts an (es nimmt ``NDEBUG`` heraus), darum stehen
Quellpfade (``__FILE__``) im Programm; ``-ffile-prefix-map`` macht aus dem Quellordner ``texel``. Das Netz
``nndata.tbin.compr`` liegt im Baum und wird per incbin eingebettet. Danach ``llvm-strip --strip-all`` (macht
``es.py build``).

Zwei Zusätze zum Bau des Autors, beide nur für den Nachbau: ``-ffile-prefix-map`` (oben) und
``-Wl,--build-id=none``. Die Toolchain-Datei des NDK setzt ``-Wl,--build-id=sha1``; diese Build-ID ist ein Hash über das
ungestrippte Programm samt Debug-Daten (``-g``) und hängt darum am Bauordner (gemessen: zwei Bauten aus verschiedenen
Ordnern unterschieden sich nur in diesen 20 Bytes). Ohne sie ist es wie bei Stockfish und CT800: kein Build-ID-Vermerk.
"""

import shutil

from common import hosttools, toolchain
from common.base import BaseRecipe, expand

# build.sh des Autors: Zusatzoptionen je ABI
OPTIONS = {"arm64-v8a": ["-DUSE_NEON=on"], "x86_64": ["-DUSE_SSSE3=on", "-DUSE_POPCNT=on"]}
# Quellpfade im Programm (asserts): der Quellordner heißt dort texel. In Anführungszeichen, weil CMake den Wert von
# CMAKE_<LANG>_FLAGS unverändert in die Befehlszeile setzt: Ein Ordner mit Leerzeichen bräche sonst den Bau (gemessen).
PREFIX = '"-ffile-prefix-map=<src>=texel"'
NET = "nndata.tbin.compr"


class Recipe(BaseRecipe):
    smoke = {"expect_id": "Texel", "multipv": 3}
    helpers = (toolchain, hosttools)

    def flags(self, abi):
        api = self.pin["toolchain"]["api"]
        return {"cmake": [f"-DANDROID_ABI={abi}", f"-DANDROID_PLATFORM=android-{api}", "-DANDROID_STL=c++_static",
                          "-DCMAKE_BUILD_TYPE=Release", "-DUSE_CTZ=on", "-DUSE_PREFETCH=on", *OPTIONS[abi],
                          f"-DCMAKE_C_FLAGS={PREFIX}", f"-DCMAKE_CXX_FLAGS={PREFIX}",
                          "-DCMAKE_EXE_LINKER_FLAGS=-Wl,--build-id=none"]}

    def embedded(self, sources):
        """Das Netz wird eingebettet; die Suche nach lokalen Pfaden überspringt seine Bytes."""
        return [sources.src / NET]

    def build(self, tools, abi, sources, out, objdir, jobs):
        made = tools.cmake.build(tools, source=sources.src, tree=out.parent / "cmake", target="texel", jobs=jobs,
                                 options=expand(self.flags(abi)["cmake"], {"src": sources.src}))
        shutil.copyfile(made, out)
        return []
