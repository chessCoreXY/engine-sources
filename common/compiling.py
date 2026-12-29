# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Bau-Code der Rezepte: Platzhalter in Flags einsetzen, Dateien übersetzen und linken

"""Was aus den Flags eines Rezepts die Aufrufe des Übersetzers macht. Dieses Modul geht bei jedem Rezept auf
``BaseRecipe`` in den Stempel-Schlüssel ein (``BaseRecipe.code_files``): Ändert sich hier etwas, passt kein alter
Stempel mehr. Darum steht hier nur Bau-Code; Vorgaben für Rauchtest, Daten und Datensätze stehen in base.py und gehen
nicht ein."""

import re
from pathlib import Path

from .errors import BUILD, EsError

PLACE = re.compile(r"<[a-z][a-z0-9-]*>")


def expand(words, places):
    """Setzt Platzhalter ``<name>`` in Flags ein (places: {name: Pfad}); ein unbekannter bricht den Bau ab.

    So stehen in den Flags des Belegs nie lokale Pfade. Pfade werden mit / geschrieben."""
    result = []
    for word in words:
        for name, value in places.items():
            text = value.as_posix() if isinstance(value, Path) else str(value)
            word = word.replace(f"<{name}>", text)
        left = PLACE.search(word)
        if left:
            raise EsError("build.failed", f"unbekannter Platzhalter {left.group()} in {word!r}", BUILD)
        result.append(word)
    return result


def compile_link(recipe, tools, abi, sources, out, objdir, jobs, files, *, cwd, cxx=True, places=None):
    """Übersetzt files [(Pfad, Zusatzflags)] und linkt out mit den Flags der ABI (``cxx`` bzw. ``c``, und ``ld``).

    places: Werte für Platzhalter in den Flags; ``<src>`` und ``<engine>`` gibt es immer. Liefert die Quelldateien
    relativ zu sources.src."""
    flags = recipe.flags(abi)
    places = {"src": sources.src, "engine": recipe.folder, **(places or {})}
    files = [(Path(path), expand(extra, places)) for path, extra in files]
    missing = [str(path) for path, _extra in files if not path.is_file()]
    if missing:
        raise EsError("build.failed", f"Quelldatei fehlt: {missing[0]}", BUILD)
    tools.compile_link(abi, out, files, expand(flags["cxx" if cxx else "c"], places),
                       expand(flags["ld"], places), cwd=cwd, jobs=jobs, objdir=objdir, cxx=cxx)
    return [path.relative_to(sources.src).as_posix() for path, _extra in files]
