# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Dateilisten: Pfad, Größe, sha256, und eine Prüfsumme über die ganze Liste

"""Eine Prüfsumme über einen Ordner, die auf jedem Rechner gleich ist.

Je Datei die Zeile ``pfad\\0größe\\0sha256\\n`` als UTF-8, sortiert nach Codepunkten des Pfads (mit ``/``, relativ);
darüber sha256 (hex). Zeiten, Rechte und leere Ordner zählen nicht. Dieselbe Regel gilt für die Laufzeitdaten (Feld
``version``), für den ausgepackten Baum eines Zip-Archivs (``tree`` im Pin) und für den gepatchten Baum.
"""

import hashlib
import os
from pathlib import Path

from .fsutil import sha256_bytes, sha256_file


def is_link(path):
    """Verknüpfung oder (Windows) Junction."""
    path = Path(path)
    return path.is_symlink() or path.is_junction()


def entry(path, rel):
    """{"path", "size", "sha256"} einer Datei (eine Verknüpfung zählt mit ihrem Ziel als Inhalt)."""
    path = Path(path)
    if is_link(path):
        body = os.readlink(path).replace("\\", "/").encode("utf-8")
        return {"path": rel, "size": len(body), "sha256": sha256_bytes(body)}
    return {"path": rel, "size": path.stat().st_size, "sha256": sha256_file(path)}


def entry_bytes(data, rel):
    return {"path": rel, "size": len(data), "sha256": sha256_bytes(data)}


def walk(folder):
    """Alle Dateien unter folder als relative Pfade mit /, sortiert nach Codepunkten (ohne Verknüpfungen zu folgen)."""
    root = Path(folder)
    found = []
    for base, dirs, names in os.walk(root, followlinks=False):
        links = [name for name in dirs if is_link(Path(base) / name)]
        for name in [*names, *links]:
            found.append((Path(base) / name).relative_to(root).as_posix())
    return sorted(found)


def scan(folder):
    """Einträge aller Dateien unter folder, sortiert."""
    return [entry(Path(folder) / rel, rel) for rel in walk(folder)]


def version(entries):
    """sha256 (hex) über die sortierte Liste der Einträge."""
    digest = hashlib.sha256()
    for item in sorted(entries, key=lambda item: item["path"]):
        digest.update(f"{item['path']}\0{item['size']}\0{item['sha256']}\n".encode("utf-8"))
    return digest.hexdigest()


def folder_version(folder):
    return version(scan(folder))
