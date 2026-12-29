# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Dateien der Quelle weglassen, die weder gebaut noch weitergegeben werden (source.exclude im Pin)

"""Manche Quellen enthalten Dateien, die man nicht weitergeben will oder darf (etwa fremde Schriften) und die der Bau
nicht braucht. ``source.exclude`` im Pin nennt sie als Muster (fnmatch mit Groß-/Kleinschreibung, auf den ganzen Pfad;
``*`` trifft auch ``/``), ``source.keptTree`` die Prüfsumme dessen, was bleibt, ``source.excludeNote`` den Grund.

Die Reihenfolge ist fest: erst wird der ganze Baum gegen ``source.tree`` geprüft, dann wird weggelassen, dann wird der
Rest gegen ``source.keptTree`` geprüft. Im Speicher, beim Bau, in den Laufzeitdaten und im Quellpaket gibt es nur den
Rest. Ein Muster, das nichts trifft, ist ein Fehler (``source.exclude``): Sonst bliebe nach einem Versionswechsel still
etwas liegen.
"""

import fnmatch
from pathlib import Path

from . import filelist, pins
from .errors import SOURCE, EsError


def chosen(names, patterns):
    """Die Namen, auf die ein Muster passt (sortiert); EsError source.exclude, wenn ein Muster nichts trifft."""
    names = list(names)
    found = set()
    for pattern in patterns:
        hits = [name for name in names if fnmatch.fnmatchcase(name, pattern)]
        if not hits:
            raise EsError("source.exclude", f"source.exclude: das Muster {pattern!r} trifft keine Datei", SOURCE)
        found.update(hits)
    return sorted(found)


def remove(src, patterns, guard):
    """Entfernt die Dateien unter src (und Ordner, die dadurch leer werden) und liefert ihre Namen."""
    src = Path(src)
    names = chosen(filelist.walk(src), patterns)
    delete(src, names, guard)
    return names


def delete(src, names, guard):
    """Entfernt die genannten Dateien unter src und Ordner, die dadurch leer werden."""
    src = Path(src)
    for name in names:
        path = guard.check(src / name)
        guard.rmtree(path)
        for parent in path.parents:
            if parent == src or any(parent.iterdir()):
                break
            parent.rmdir()


def text(pin, stamp):
    """OMITTED im Quellpaket: was fehlt und warum (de und en)."""
    source = pin["source"]
    names = (stamp or {}).get("omitted") or []
    lines = ["Aus den Quellen weggelassen; für den Bau und das Programm nicht nötig. / Left out of the sources; not",
             "needed to build or run the program.", "",
             f"de: {source['excludeNote']['de']}", f"en: {source['excludeNote']['en']}", "",
             f"Quelle / source: {source['url']} {source['ref']} ({pins.identity(source)})",
             f"Baum vollständig / complete tree: {source['tree']}", f"Baum hier / tree here: {source['keptTree']}", "",
             f"{len(names)} Dateien / files:"]
    return "\n".join(lines + [f"  {name}" for name in names]) + "\n"
