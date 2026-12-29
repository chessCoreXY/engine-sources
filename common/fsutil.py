# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Dateien: sha256, Löschen, atomar schreiben, Schreibsperre unter --cache, Pfadsuche

import hashlib
import json
import os
import re
import shutil
import stat
from pathlib import Path

from .errors import ARGS, EsError


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _norm(path):
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def same_path(a, b):
    return _norm(a) == _norm(b)


def is_inside(path, root):
    """path ist root oder liegt darunter.

    Zuerst als Zeichenkette (Groß-/Kleinschreibung wie ``os.path.normcase``), dann über die Datei-Identität: Ist
    root vorhanden, gilt path auch dann als darunter, wenn ein vorhandener Ordner auf seinem Weg dasselbe Objekt ist
    wie root (``os.path.samefile``). Das fängt andere Schreibweisen auf Dateisystemen ohne Groß-/Kleinschreibung
    (macOS, Windows), Verknüpfungen und Junctions."""
    child, parent = _norm(path), _norm(root)
    try:
        if os.path.commonpath([child, parent]) == parent:
            return True
    except ValueError:              # anderes Laufwerk
        pass
    if not os.path.isdir(root):
        return False
    probe = Path(os.path.abspath(path))
    for candidate in (probe, *probe.parents):
        try:
            if candidate.exists() and os.path.samefile(candidate, root):
                return True
        except OSError:
            continue
    return False


def rmtree(path):
    """Löscht einen Ordner samt schreibgeschützter Dateien (Git-Packs) oder eine Datei."""
    path = Path(path)

    def writable(func, name, _exc):
        os.chmod(name, stat.S_IWRITE)
        func(name)

    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, onexc=writable)
    elif path.exists() or path.is_symlink():
        path.unlink()


class WriteGuard:
    """Unter einer Cache-Wurzel wird nie geschrieben. Jede Schreibstelle des Werkzeugs geht hier durch oder liegt unter
    einem Ordner, der hier geprüft wurde (Speicher, Arbeitsordner, Ausgabe; die CLI lehnt zudem einen Cache ab, der
    unter einem dieser Ordner liegt). Löschen und Ersetzen eines Ordners prüfen auch, dass kein Cache darunter liegt."""

    def __init__(self, cache_roots=()):
        self.roots = [Path(root) for root in cache_roots]

    def check(self, path):
        for root in self.roots:
            if is_inside(path, root):
                raise EsError("fs.write_in_cache",
                              f"Schreiben unter einem Cache ist verboten: {path} (Cache {root} ist nur lesend)", ARGS)
        return Path(path)

    def check_tree(self, path):
        """Wie check; dazu darf kein Cache unter path liegen (path wird als Ganzes gelöscht oder ersetzt)."""
        path = self.check(path)
        for root in self.roots:
            if is_inside(root, path):
                raise EsError("fs.write_in_cache",
                              f"Löschen oder Ersetzen verboten: unter {path} liegt der Cache {root} (nur lesend)", ARGS)
        return path

    def mkdir(self, path):
        path = self.check(path)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def write_bytes(self, path, data):
        """Schreibt atomar: erst <name>.part, dann umbenennen."""
        path = self.check(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(path.name + ".part")
        part.write_bytes(data)
        os.replace(part, path)
        return path

    def write_text(self, path, text):
        return self.write_bytes(path, text.encode("utf-8"))

    def write_json(self, path, data):
        return self.write_text(path, dumps(data))

    def copy(self, source, dest):
        dest = self.check(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        shutil.copyfile(source, part)
        os.replace(part, dest)
        return dest

    def replace(self, source, dest):
        self.check_tree(source)
        dest = self.check_tree(dest)
        os.replace(source, dest)
        return dest

    def rmtree(self, path):
        rmtree(self.check_tree(path))

    def unlink(self, path):
        self.check(path).unlink(missing_ok=True)


def dumps(data):
    """JSON wie in allen Belegen: sortiert, eingerückt, UTF-8, LF am Ende."""
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def path_variants(path):
    """Ein lokaler Pfad in den Schreibweisen, die in einem Programm auftauchen könnten (klein geschrieben)."""
    text = os.path.abspath(str(path)).rstrip("\\/")
    variants = {text, text.replace("\\", "/"), text.replace("/", "\\")}
    return {variant.lower().encode("utf-8") for variant in variants if len(variant) > 3}


def blob_ranges(data, blobs):
    """[(Anfang, Ende)] jedes Vorkommens jedes Blobs in data, sortiert, Überlappungen zusammengefasst.

    Jedes Blob wird ganz und im ganzen Programm gesucht, unabhängig von Reihenfolge und gleichen Anfängen (gemessen:
    drei Netze mit denselben ersten 4 KiB, im Programm in umgekehrter Reihenfolge)."""
    ranges = []
    for blob in blobs:
        blob = bytes(blob)
        if not blob:
            continue
        offset = data.find(blob)
        while offset >= 0:
            ranges.append((offset, offset + len(blob)))
            offset = data.find(blob, offset + len(blob))
    merged = []
    for begin, end in sorted(ranges):
        if merged and begin <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((begin, end))
    return merged


def find_paths(data, needles, exclude=()):
    """Sucht lokale Pfade in einem gestrippten Programm.

    data: Inhalt des Programms. needles: Pfade (str/Path). exclude: Bytes eingebetteter Daten (z. B. ein Netz),
    deren Bereich nicht durchsucht wird, weil Zufallsbytes sonst falsche Treffer gäben. Liefert die gefundenen
    Zeichenketten (klein geschrieben). Gesucht wird ohne Rücksicht auf Groß-/Kleinschreibung, dazu nach
    Laufwerkswurzeln (``x:\\`` bzw. ``x:/``) und ``\\src\\``.
    """
    pieces, start = [], 0
    for begin, end in blob_ranges(data, exclude):
        pieces.append(data[start:begin])
        start = end
    pieces.append(data[start:])
    rest = b"\0".join(pieces).lower()
    hits = set()
    drives = set()
    for needle in needles:
        for variant in path_variants(needle):
            if variant in rest:
                hits.add(variant.decode("utf-8", "replace"))
        text = os.path.abspath(str(needle))
        if re.match(r"^[A-Za-z]:", text):
            drives.add(text[0].lower())
    for drive in sorted(drives):
        if re.search(rb"(?<![a-z])" + drive.encode() + rb":[\\/][a-z0-9_.-]", rest):
            hits.add(f"{drive}:\\ bzw. {drive}:/")
    if b"\\src\\" in rest:
        hits.add("\\src\\")
    return sorted(hits)
