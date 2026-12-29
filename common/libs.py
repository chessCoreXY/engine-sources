# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: sammelt die Programme mehrerer Engines in einen Lieferordner, geprüft gegen ihre Belege

"""``es.py libs --out <ordner> <engine>…``: ein Ordner ``<ordner>/<abi>/lib<binary>.so`` für alle genannten Engines, den
eine App als einen ``srcDir`` aufnimmt.

Neben dem Ordner (nicht darin, sonst käme sie ins App-Paket) liegt die Liste ``<ordner>.json``: was dieser Befehl dort
abgelegt hat. Beim nächsten Lauf entfernt er genau das, was er früher abgelegt hat und jetzt nicht mehr liefert; andere
Dateien im Ordner fasst er nicht an.
"""

from pathlib import Path

from . import filelist, pins
from .errors import ARGS, FINDING, EsError
from .fsutil import read_json, sha256_file

FORMAT = 1


def list_path(out):
    out = Path(out)
    return out.with_name(out.name + ".json")


def read_list(path):
    """Die Dateien des letzten Laufs ({relativer Pfad: sha256}); {} ohne lesbare Liste."""
    try:
        data = read_json(path)
    except (OSError, ValueError):
        return {}
    files = data.get("files") if isinstance(data, dict) and data.get("format") == FORMAT else None
    if not isinstance(files, list):
        return {}
    return {item["path"]: item.get("sha256") for item in files
            if isinstance(item, dict) and pins.relative(item.get("path"))}


def plan(items, abis=None):
    """[(Engine, ABI, Quelle, relativer Pfad, sha256)] aus [(Rezept, Beleg, jniLibs-Ordner)], alles geprüft.

    abis: nur diese (und jede Engine muss sie haben); ohne Angabe die ABIs der Belege."""
    files, owner = [], {}
    for recipe, record, folder in items:
        if not pins.same_source(record, recipe.pin):
            raise EsError("record.stale", f"{recipe.name}: der Beleg gehört nicht zum Pin dieses Rezepts", FINDING)
        recorded = record.get("abis") or {}
        for abi in abis or sorted(recorded):
            item = recorded.get(abi)
            if not isinstance(item, dict):
                raise EsError("libs.abi_missing", f"{recipe.name}: der Beleg nennt {abi} nicht", FINDING)
            rel = f"{abi}/lib{recipe.binary}.so"
            source = Path(folder) / rel
            if not source.is_file():
                raise EsError("libs.abi_missing", f"{recipe.name}: {source} fehlt (erst es.py build)", FINDING)
            if source.stat().st_size != item.get("size") or sha256_file(source) != item.get("sha256"):
                raise EsError("record.stale", f"{recipe.name}: {source} passt nicht zum Beleg (erst es.py record)",
                              FINDING)
            if rel in owner:
                raise EsError("libs.duplicate", f"{rel}: von {owner[rel]} und {recipe.name}", ARGS)
            owner[rel] = recipe.name
            files.append((recipe.name, abi, source, rel, item["sha256"]))
    return files


def uneven(files):
    """{Engine: fehlende ABIs}, wenn nicht alle Engines dieselben ABIs liefern."""
    every = sorted({abi for _name, abi, *_rest in files})
    result = {}
    for name in dict.fromkeys(item[0] for item in files):
        missing = [abi for abi in every if not any(item[0] == name and item[1] == abi for item in files)]
        if missing:
            result[name] = missing
    return result


def collect(files, out, guard):
    """Legt die Dateien ab; liefert (kopiert, unverändert, entfernt, fremde .so im Ordner)."""
    out = Path(out)
    if filelist.is_link(out):
        raise EsError("libs.link", f"{out} ist eine Verknüpfung", ARGS)
    before = read_list(list_path(out))
    current = {rel: sha for *_rest, rel, sha in files}
    copied, same, removed = [], [], []
    # zuerst die Liste um das Neue erweitern: bricht der Lauf ab, weiß der nächste trotzdem, was von hier ist
    _write_list(out, guard, {**before, **current}, [])
    for _name, _abi, source, rel, sha in files:
        target = out / rel
        if target.is_file() and not filelist.is_link(target) and sha256_file(target) == sha:
            same.append(rel)
            continue
        guard.copy(source, target)
        copied.append(rel)
    for rel in sorted(before.keys() - current.keys()):
        # nur, was noch genau so da liegt, wie es geliefert wurde; eine von Hand ersetzte Datei bleibt (dann fremd)
        if (out / rel).is_file() and not filelist.is_link(out / rel) and sha256_file(out / rel) == before[rel]:
            guard.unlink(out / rel)
            removed.append(rel)
            folder = (out / rel).parent
            if folder != out and not any(folder.iterdir()):
                folder.rmdir()
    _write_list(out, guard, current, sorted({item[0] for item in files}))
    strange = [rel for rel in filelist.walk(out) if rel.endswith(".so") and rel not in current]
    return copied, same, removed, strange


def _write_list(out, guard, files, engines):
    guard.write_json(list_path(out), {"format": FORMAT, "engines": engines,
                                      "files": [{"path": rel, "sha256": sha} for rel, sha in sorted(files.items())]})
