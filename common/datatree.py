# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Laufzeitdaten einer Engine: Baum und Inhaltsverzeichnis schreiben, prüfen, in eine App kopieren

"""Manche Engines lesen beim Start eigene Dateien (Bücher, Persönlichkeiten). Vertrag mit der App:

- ``<engine>/out/data/<dataDir>/…`` ist der Baum, ``<engine>/out/data/<dataDir>.json`` das Inhaltsverzeichnis::

    {"format": 1, "engine": "<engine>", "dataDir": "<dataDir>", "version": "<sha256 hex>",
     "files": [{"path": "ordner/datei", "size": 1, "sha256": "…"}]}

- ``version`` ist die Listen-Prüfsumme aus filelist.py (je Datei ``pfad\\0größe\\0sha256\\n``); Pfade relativ zu
  ``<dataDir>``, mit ``/``, sortiert nach Codepunkten, nur ASCII, ohne ``..``; UTF-8, LF, jeder Lauf gleich.
- Die App packt beides als Assets ein und legt die Dateien daraus auf dem Gerät ab.

Erlaubt sind hier nur Zeichen, die auch als Asset-Name ohne Umschreiben gehen (Buchstaben, Ziffern, ``._+()@,=-``);
alles andere muss das Rezept weglassen (``data.exclude``), sonst ``data.path``.
"""

import fnmatch
import json
import re
from pathlib import Path

from . import archive, filelist, pins
from .errors import ARGS, FINDING, SOURCE, EsError
from .fsutil import read_json, sha256_bytes, sha256_file

FORMAT = 1
PATH = re.compile(r"[A-Za-z0-9._+()@,=/-]+")
VERSION = re.compile(r"[0-9a-f]{64}")


def path_problem(name):
    """Was an einem Datenpfad nicht erlaubt ist, sonst None."""
    if not isinstance(name, str) or not PATH.fullmatch(name):
        return "nur Buchstaben, Ziffern und ._+()@,=- (ASCII)"
    return archive.name_problem(name) or ("kein Dateiname" if name.endswith("/") else None)


def data_dir(pin):
    """Name des Datenordners, None ohne Laufzeitdaten."""
    return (pin.get("data") or {}).get("dir")


def collect(recipe, src):
    """{Pfad relativ zu <dataDir>: Path oder Bytes} aus dem Rezept (``data_files``), geprüft."""
    pins.require(pins.data_problems(recipe.pin), f"{recipe.name}: pin.json")
    files = recipe.data_files(Path(src))
    seen = {}
    for name in sorted(files):
        problem = path_problem(name)
        if problem:
            raise EsError("data.path", f"Datei {name!r}: {problem}; im Pin unter data.exclude ausschließen", SOURCE)
        if name.casefold() in seen:
            raise EsError("data.path", f"{seen[name.casefold()]!r} und {name!r} fallen auf manchen Dateisystemen "
                                       "zusammen", SOURCE)
        seen[name.casefold()] = name
    if not files:
        raise EsError("data.empty", f"{recipe.name}: der Pin nennt Laufzeitdaten, das Rezept findet keine", SOURCE)
    return files


def from_folders(pin, src):
    """Vorgabe für ``data_files``: die Ordner aus ``data.folders`` (``from`` → ``to``, Vorgabe gleicher Name), ohne
    Dateien, deren Name oder Pfad zu einem Muster aus ``data.exclude`` passt."""
    data = pin.get("data") or {}
    patterns = data.get("exclude", [])
    files = {}
    for item in data.get("folders") or []:
        base = Path(src) / item["from"]
        if not base.is_dir():
            raise EsError("data.missing", f"Ordner {item['from']} fehlt im Quellbaum", SOURCE)
        target = item.get("to", item["from"])
        for rel in filelist.walk(base):
            name = f"{target}/{rel}" if target else rel
            if any(fnmatch.fnmatchcase(rel.rsplit("/", 1)[-1], pattern) or fnmatch.fnmatchcase(name, pattern)
                   for pattern in patterns):
                continue
            if filelist.is_link(base / rel):
                raise EsError("data.path", f"{item['from']}/{rel} ist eine Verknüpfung", SOURCE)
            files[name] = base / rel
    return files


# ---------------------------------------------------------------------------- Inhaltsverzeichnis

def entry(name, source):
    return filelist.entry_bytes(source, name) if isinstance(source, bytes) else filelist.entry(source, name)


def build_index(engine, directory, files):
    """Inhaltsverzeichnis zu {Pfad: Path oder Bytes}."""
    entries = [entry(name, files[name]) for name in sorted(files)]
    return {"format": FORMAT, "engine": engine, "dataDir": directory, "version": filelist.version(entries),
            "files": entries}


def dumps(index):
    return json.dumps(index, indent=2, ensure_ascii=True) + "\n"


def parse_index(text, where="Inhaltsverzeichnis"):
    """Prüft ein Inhaltsverzeichnis (Form, Pfade, Reihenfolge, version); EsError data.index (1), wenn es nicht passt."""
    def bad(why):
        return EsError("data.index", f"{where}: {why}", FINDING)

    try:
        index = json.loads(text)
    except ValueError as error:
        raise bad(f"kein JSON ({error})") from None
    if not isinstance(index, dict) or index.get("format") != FORMAT or not isinstance(index.get("files"), list):
        raise bad(f"kein Format {FORMAT}")
    if not isinstance(index.get("dataDir"), str) or not pins.NAME.fullmatch(index["dataDir"]):
        raise bad("dataDir fehlt oder ist unzulässig")
    names = []
    for item in index["files"]:
        if not isinstance(item, dict) or not isinstance(item.get("size"), int) or item["size"] < 0 \
                or not VERSION.fullmatch(str(item.get("sha256"))):
            raise bad(f"Eintrag {item!r}")
        problem = path_problem(item.get("path"))
        if problem:
            raise bad(f"Pfad {item.get('path')!r}: {problem}")
        names.append(item["path"])
    if names != sorted(names) or len({name.casefold() for name in names}) != len(names):
        raise bad("Dateien nicht sortiert oder doppelt")
    got = filelist.version(index["files"])
    if index.get("version") != got:
        raise bad(f"version {index.get('version')} statt {got}")
    return index


def read_index(path):
    path = Path(path)
    if not path.is_file():
        raise EsError("data.missing", f"Laufzeitdaten fehlen: {path} (erst es.py build)", FINDING)
    return parse_index(path.read_bytes().decode("utf-8", "replace"), str(path))


def index_path(folder, directory):
    return Path(folder) / f"{directory}.json"


def problems(folder, index):
    """Abweichungen des Baums <folder>/<dataDir> vom Inhaltsverzeichnis."""
    base = Path(folder) / index["dataDir"]
    found = []
    wanted = {item["path"]: item for item in index["files"]}
    have = set(filelist.walk(base)) if base.is_dir() else set()
    for name, item in wanted.items():
        path = base / name
        if name not in have or filelist.is_link(path):
            found.append(f"fehlt: {name}")
        elif path.stat().st_size != item["size"] or sha256_file(path) != item["sha256"]:
            found.append(f"anders: {name}")
    return found + [f"zu viel: {name}" for name in sorted(have - wanted.keys())]


def summary(index, text):
    """Der Abschnitt ``data`` im Baubeleg."""
    return {"dataDir": index["dataDir"], "version": index["version"], "files": len(index["files"]),
            "size": sum(item["size"] for item in index["files"]), "index": sha256_bytes(text.encode("utf-8"))}


# ---------------------------------------------------------------------------- schreiben

def _remove_empty(base):
    for path in sorted((path for path in base.rglob("*") if path.is_dir() and not filelist.is_link(path)),
                       reverse=True):
        if not any(path.iterdir()):
            path.rmdir()


def _sync(base, index, source_of, guard):
    """Bringt base auf den Stand des Verzeichnisses; schreibt nur Geändertes, entfernt Fremdes nur in base."""
    if filelist.is_link(base):
        raise EsError("data.link", f"{base} ist eine Verknüpfung: dorthin wird nicht geschrieben", ARGS)
    guard.mkdir(base)
    wanted = {item["path"]: item for item in index["files"]}
    have = filelist.walk(base)
    links = [name for name in have if filelist.is_link(base / name)]
    if links:
        raise EsError("data.link", f"Verknüpfung in {base}: {links[0]}", ARGS)
    removed = [name for name in have if name not in wanted]
    for name in removed:
        guard.unlink(base / name)
    _remove_empty(base)
    written = 0
    for name, item in wanted.items():
        path = base / name
        if path.is_file() and path.stat().st_size == item["size"] and sha256_file(path) == item["sha256"]:
            continue
        source = source_of(name)
        if isinstance(source, bytes):
            guard.write_bytes(path, source)
        else:
            guard.copy(source, path)
        written += 1
    return written, len(removed)


def write(recipe, src, folder, guard):
    """Schreibt Baum und Inhaltsverzeichnis nach folder; liefert (Verzeichnis, geschrieben, entfernt). Fremdes wird wie
    bei copy_into nur entfernt, wenn der Ordner von hier stammt (``build --data-out``)."""
    directory = data_dir(recipe.pin)
    files = collect(recipe, src)
    index = build_index(recipe.name, directory, files)
    target, base = index_path(folder, directory), Path(folder) / directory
    _refuse_foreign(base, target, index)
    written, removed = _sync(base, index, files.__getitem__, guard)
    text = dumps(index)
    if not target.is_file() or target.read_bytes() != text.encode("utf-8"):
        guard.write_text(target, text)
    return index, written, removed


def _refuse_foreign(base, target, index):
    """data.not_ours (2), wenn base fremde Dateien enthält und daneben kein Verzeichnis dieser Engine liegt."""
    if base.is_dir() and not filelist.is_link(base) and not _ours(target, index):
        wanted = {item["path"] for item in index["files"]}
        strange = [name for name in filelist.walk(base) if name.removesuffix(".part") not in wanted]
        if strange:
            raise EsError("data.not_ours", f"{base} enthält fremde Dateien ({', '.join(strange[:3])}), und daneben liegt "
                                           f"kein {target.name} von hier: Ordner leeren oder einen anderen nehmen", ARGS)


def copy_into(folder, directory, into, guard):
    """Kopiert Baum und Inhaltsverzeichnis aus folder nach into (nur Geändertes). Fremdes wird nur unter
    <into>/<dataDir> entfernt, und auch das nur, wenn dieser Ordner von hier stammt (das Verzeichnis liegt daneben) oder
    nichts Fremdes enthält."""
    index = read_index(index_path(folder, directory))
    found = problems(folder, index)
    if found:
        raise EsError("data.stale", f"{Path(folder) / directory} passt nicht zu seinem Verzeichnis: "
                                    f"{', '.join(found[:5])} (erst es.py build)", FINDING)
    into = Path(into)
    target, base = index_path(into, directory), into / directory
    _refuse_foreign(base, target, index)
    written, removed = _sync(base, index, lambda name: Path(folder) / directory / name, guard)
    source = index_path(folder, directory)
    if not target.is_file() or target.read_bytes() != source.read_bytes():
        guard.copy(source, target)
    return index, written, removed


def _ours(path, index):
    try:
        data = read_json(path)
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("engine") == index["engine"] and data.get("dataDir") == index["dataDir"]


# ---------------------------------------------------------------------------- pubspec

def asset_folders(index):
    """Die Ordner mit Dateien, relativ zu <dataDir> ('' ist der Ordner selbst), sortiert."""
    return sorted({item["path"].rpartition("/")[0] for item in index["files"]})


def asset_lines(index, prefix):
    """Die Einträge für ``flutter: assets:`` (prefix: Ordner im App-Projekt, relativ, mit /): das Verzeichnis und jede
    Ordnerebene mit Dateien einzeln, denn Flutter nimmt Unterordner nicht mit."""
    base = f"{prefix.rstrip('/')}/" if prefix.strip("/") else ""
    lines = [f"{base}{index['dataDir']}.json"]
    lines += [f"{base}{index['dataDir']}/{folder + '/' if folder else ''}" for folder in asset_folders(index)]
    return lines


def find_pubspec(folder):
    """(Ordner der App, relativer Pfad von dort zu folder) über die nächste pubspec.yaml; None, wenn keine da ist."""
    folder = Path(folder).resolve()
    for parent in (folder, *folder.parents):
        if (parent / "pubspec.yaml").is_file():
            return parent, folder.relative_to(parent).as_posix()
    return None


def listed_assets(pubspec):
    """Die Zeilen ``- pfad`` einer pubspec.yaml (einfach gelesen, ohne YAML-Bibliothek)."""
    text = Path(pubspec).read_text(encoding="utf-8", errors="replace")
    return {match.group(1).strip("'\"") for match in re.finditer(r"^\s*-\s*([^\s#]+)\s*(?:#.*)?$", text, re.M)}
