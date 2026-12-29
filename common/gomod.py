# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Quellen von Go-Modulen: holen, gegen die go.sum-Prüfsummen des Pins prüfen, Modul-Cache füllen

"""Die Module eines Go-Programms stehen im Pin (``modules``: path, version, h1, goModH1, size, sha256). h1 und goModH1
sind genau die Werte einer ``go.sum``; dieses Modul rechnet sie selbst nach (nur Standardbibliothek):

- h1 eines Zips: sha256 über die Zeilen ``<sha256>  <name im Zip>\\n``, sortiert nach Namen, als Base64;
- h1 einer go.mod: dasselbe mit der einen Zeile für den Namen ``go.mod``.

Ablage im Speicher wie bei einem Modul-Proxy: ``<store>/<engine>/gomod/<pfad>/@v/<version>.mod|.zip``. Aus einem
``--cache`` werden drei Layouts gelesen: ``<cache>/<engine>/gomod``, ``<cache>/modcache/cache/download`` und
``<cache>/cache/download`` (so legt Go seinen Modul-Cache ab). Aus dem Netz kommen sie vom Proxy.

Go selbst lädt nie etwas: Der Bau bekommt einen Modul-Cache im Arbeitsordner, den dieses Modul füllt, und
``GOPROXY=off``.
"""

import base64
import hashlib
import zipfile
from pathlib import Path

from .archive import ERRORS
from .errors import SOURCE, EsError
from .fetch import download
from .fsutil import sha256_file

PROXY = "https://proxy.golang.org"
MOD_LIMIT = 1 << 20


def escape(path):
    """Modulpfad, wie ihn Proxy und Cache schreiben: ein Großbuchstabe wird '!' und der Kleinbuchstabe."""
    return "".join(f"!{char.lower()}" if "A" <= char <= "Z" else char for char in path)


def _hash1(entries):
    lines = "".join(f"{digest}  {name}\n" for name, digest in sorted(entries))
    return "h1:" + base64.b64encode(hashlib.sha256(lines.encode("utf-8")).digest()).decode("ascii")


def hash_zip(path):
    """h1 eines Modul-Zips (die Einträge sind die Dateien; Ordner zählen nicht)."""
    entries = []
    try:
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                digest = hashlib.sha256()
                with archive.open(info) as file:
                    for block in iter(lambda: file.read(1 << 20), b""):
                        digest.update(block)
                entries.append((info.filename, digest.hexdigest()))
    except ERRORS as error:
        raise EsError("source.module", f"{Path(path).name}: kein lesbares Zip: {error}", SOURCE) from None
    return _hash1(entries)


def hash_mod(data):
    return _hash1([("go.mod", hashlib.sha256(data).hexdigest())])


def sum_lines(modules):
    """Die Zeilen von go.sum für die Module des Pins, sortiert wie Go sie schreibt."""
    lines = []
    for module in sorted(modules, key=lambda item: (item["path"], item["version"])):
        lines.append(f"{module['path']} {module['version']} {module['h1']}\n")
        lines.append(f"{module['path']} {module['version']}/go.mod {module['goModH1']}\n")
    return "".join(lines)


def names(module):
    """(relativer Pfad der .mod, der .zip) in Speicher, Cache und Proxy."""
    base = f"{escape(module['path'])}/@v/{escape(module['version'])}"
    return f"{base}.mod", f"{base}.zip"


def check_zip(path, module):
    """None, wenn das Zip zum Pin passt, sonst was abweicht."""
    path = Path(path)
    if not path.is_file():
        return "fehlt"
    if path.stat().st_size != module["size"] or sha256_file(path) != module["sha256"]:
        return "Größe oder sha256 passt nicht zum Pin"
    got = hash_zip(path)
    return None if got == module["h1"] else f"{got} statt {module['h1']}"


def check_mod(path, module):
    path = Path(path)
    if not path.is_file():
        return "fehlt"
    if path.stat().st_size > MOD_LIMIT:
        return "zu groß"
    got = hash_mod(path.read_bytes())
    return None if got == module["goModH1"] else f"{got} statt {module['goModH1']}"


def _cache_folders(cache, engine):
    cache = Path(cache)
    return (cache / engine / "gomod", cache / "modcache" / "cache" / "download", cache / "cache" / "download")


def ensure_modules(engine, modules, base, caches, *, offline, guard, ui, opener=None):
    """Stellt .mod und .zip jedes Moduls unter <base>/gomod bereit und prüft sie; liefert diesen Ordner."""
    folder = Path(base) / "gomod"
    for module in modules:
        name = f"{module['path']} {module['version']}"
        mod, archive = names(module)
        if check_mod(folder / mod, module) is None and check_zip(folder / archive, module) is None:
            ui.say(f"   Modul: Speicher, {name} (go.sum-Prüfsummen nachgerechnet)")
            continue
        found = None
        for cache in caches:
            for candidate in _cache_folders(cache, engine):
                if not (candidate / archive).is_file():
                    continue
                bad = check_zip(candidate / archive, module) or check_mod(candidate / mod, module)
                if bad:
                    ui.hint("source.module", f"{candidate / archive}: {bad}, übersprungen")
                    continue
                found = candidate
                break
            if found:
                break
        if found:
            guard.copy(found / mod, folder / mod)
            guard.copy(found / archive, folder / archive)
            ui.say(f"   Modul: aus dem Cache kopiert, {name} (go.sum-Prüfsummen nachgerechnet)")
            continue
        if offline:
            raise EsError("source.offline_missing",
                          f"Modul {name} fehlt im Speicher oder passt nicht zum Pin, kein Cache hat es (offline)",
                          SOURCE)
        proxy = module.get("proxy", PROXY)
        ui.say(f"   lade Modul {name}")
        download(f"{proxy}/{archive}", folder / archive, sha256=module["sha256"], size=module["size"],
                 offline=False, guard=guard, opener=opener)
        download(f"{proxy}/{mod}", folder / mod, sha256=None, limit=MOD_LIMIT, offline=False, guard=guard,
                 opener=opener)
        for bad in (check_zip(folder / archive, module), check_mod(folder / mod, module)):
            if bad:
                guard.unlink(folder / archive)
                guard.unlink(folder / mod)
                raise EsError("source.module", f"{name} vom Proxy: {bad}", SOURCE)
    return folder


def fill_cache(folder, modules, modcache, guard):
    """Legt die Module so in einen Go-Modul-Cache, dass Go sie ohne Proxy findet (.mod, .zip, .ziphash)."""
    download_dir = Path(modcache) / "cache" / "download"
    for module in modules:
        mod, archive = names(module)
        for rel in (mod, archive):
            target = download_dir / rel
            if not target.is_file() or sha256_file(target) != sha256_file(Path(folder) / rel):
                guard.copy(Path(folder) / rel, target)
        guard.write_text(download_dir / f"{archive}hash", module["h1"])


def write_sum(tree, modules, guard):
    """Legt go.sum in den Arbeitsbaum. Hat der Quellbaum eine eigene, müssen ihre Zeilen zum Pin passen."""
    path = Path(tree) / "go.sum"
    wanted = sum_lines(modules)
    if path.is_file():
        lines = {line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}
        pinned = {" ".join(line.split()[:2]): line for line in wanted.splitlines()}
        for line in sorted(lines):
            key = " ".join(line.split()[:2])
            if key in pinned and pinned[key] != line:
                raise EsError("source.module", f"go.sum im Quellbaum nennt {line!r}, der Pin {pinned[key]!r}", SOURCE)
        wanted = "".join(f"{line}\n" for line in sorted(lines | set(wanted.splitlines())))
    guard.write_text(path, wanted)
    return wanted
