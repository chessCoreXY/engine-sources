# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Quellpaket je App-Version: deterministisches tar.gz mit SHA256SUMS

"""Inhalt, oben ein Ordner ``<engine>-<ref>-<commit8>-<label>/``:

- ``COPYING`` (Lizenzdatei des Upstream-Baums), ``NOTICE`` (Ausgabe von notice, beide Sprachen), ``BUILD.md``,
  ``record.json`` (der Baubeleg), ``SHA256SUMS`` über alle anderen Dateien;
- ``LICENSES/MIT.txt`` (das Rezept) und je Lizenzdatei eines Teils ``LICENSES/<name der Datei>`` (wie unter
  ``<engine>/licenses/``; jede Datei einmal);
- ``store/<engine>/src/`` (der Baum am Commit), ``store/<engine>/nets/``, ``store/<engine>/source.json``; bei der
  Quellart zip dazu das Archiv selbst, bei Go ``store/<engine>/gomod/`` (die Module);
- mit Patches ``CHANGES`` (welche Patches, wann, warum, welche Dateien); mit Laufzeitdaten ``DATA`` (Herkunft) und
  ``DATA.json`` (das Inhaltsverzeichnis); mit ``source.exclude`` ``OMITTED`` (was fehlt und warum; das Archiv der
  Quellart zip liegt dann nicht bei);
- ``engine-sources/``: ``es.py``, ``common/``, ``<engine>/`` (ohne ``out/`` und ``tests/``, mit den Patches),
  ``LICENSE``, ``REUSE.toml``, ``README.md``.

Alle Einträge sortiert, mtime = Commit-Zeit des Pins, uid/gid 0, ohne Nutzernamen; der gzip-Kopf hat dieselbe Zeit
und keinen Dateinamen.
"""

import gzip
import io
import tarfile
from pathlib import Path, PurePosixPath

from . import datatree, gomod, omit, patches, pins
from .errors import SOURCE, EsError
from .fsutil import dumps, sha256_bytes, sha256_file
from .record import BUNDLE_DOCS, RECIPE_TOP, skipped

MARKER = "<!-- es:expected -->"
SKIP_PARTS = {"out", "__pycache__", ".work", ".cache", ".local"}


def bundle_name(recipe, label):
    return f"{recipe.name}-{pins.label(recipe.pin)}-{pins.short_id(recipe.pin)}-{label}"


def expected_section(record):
    """Tabelle der erwarteten Programme aus dem Beleg (ersetzt MARKER in BUILD.md)."""
    rows = ["| ABI | file in the app package | bytes | sha256 |", "|---|---|---|---|"]
    for abi, item in sorted(record.get("abis", {}).items()):
        rows.append(f"| {abi} | `{item['path']}` | {item['size']} | `{item['sha256']}` |")
    lines = rows + [""]
    data = record.get("data") or {}
    if data.get("version"):
        lines += [f"Run-time data `{data['dataDir']}`: {data['files']} files, {data['size']} B, version "
                  f"`{data['version']}` (index: `DATA.json`).", ""]
    if record.get("reproduces"):
        lines.append(f"This record reproduces `{record['reproduces']}` byte for byte.")
    return "\n".join(lines)


def worktree_files(root, engine):
    """Die Rezept-Dateien im Arbeitsbaum und README.md (ohne <engine>/out/ und <engine>/tests/, __pycache__, .pyc,
    .part), relativ zu root mit /."""
    root = Path(root)
    files = [name for name in (*RECIPE_TOP, *BUNDLE_DOCS) if (root / name).is_file()]
    for folder in ("common", engine):
        for path in sorted((root / folder).rglob("*")):
            rel = path.relative_to(root)
            if path.is_file() and not SKIP_PARTS.intersection(rel.parts) and path.suffix != ".pyc" \
                    and not path.name.endswith(".part") and not skipped(rel.as_posix(), engine, records=False):
                files.append(rel.as_posix())
    return files


def source_stamp_bytes(stamp):
    """source.json fürs Paket: nur, was vom Pin abhängt (nicht, woher der Speicher kam), damit derselbe Pin auf jedem
    Rechner dasselbe Paket ergibt."""
    return dumps({key: value for key, value in (stamp or {}).items() if key != "from"}).encode("utf-8")


def licence_items(recipe):
    """Lizenztexte der Teile (nicht des Programms, das ist COPYING): ``LICENSES/<name der Datei>`` wie unter
    ``<engine>/licenses/``, etwa ``LICENSES/MIT-Fathom.txt``. Nennen zwei Teile dieselbe Datei, steht sie einmal da;
    ist der Name schon vergeben (``MIT.txt`` ist das Rezept), kommt die id dazu: ``LICENSES/<stamm>.<id>.txt``. Ist
    auch dieser vergeben, bricht das Paket mit ``bundle.licence_name`` (4) ab statt mit einem doppelten Eintrag
    (gleiche Lizenz bei mehreren Bestandteilen). Nach den Teilen kommt der Text von ``alsoUnder`` eines
    Programms dazu, wenn ihn kein Teil schon nennt."""
    items, used, done = [], {"LICENSES/MIT.txt"}, set()
    components = recipe.pin.get("components", [])
    named = [comp for comp in components if comp.get("licenceFile") and not pins.is_program(comp)]
    named += [{"id": comp["id"], **comp["alsoUnder"]} for comp in components
              if pins.is_program(comp) and isinstance(comp.get("alsoUnder"), dict)]
    for comp in named:
        path = recipe.folder / comp["licenceFile"]
        if comp["licenceFile"] in done:
            continue
        done.add(comp["licenceFile"])
        name = f"LICENSES/{path.name}"
        if name in used:
            name = f"LICENSES/{path.stem}.{comp['id']}{path.suffix}"
        if name in used:
            raise EsError("bundle.licence_name", f"{comp['id']}: {comp['licenceFile']} ergäbe {name} im Quellpaket, "
                                                 "und den Namen gibt es schon: die Datei unter licenses/ anders nennen",
                          SOURCE)
        used.add(name)
        items.append((name, path, False))
    return items


def data_text(pin):
    """DATA im Quellpaket: woher die Laufzeitdaten kommen."""
    data = pin["data"]
    lines = [f"{data['dir']}: Laufzeitdaten / runtime data", "", f"de: {data['origin']['de']}",
             f"en: {data['origin']['en']}", "",
             "Liste / list: DATA.json (path, size, sha256)"]
    return "\n".join(lines) + "\n"


def collect(root, recipe, record, sources, notice_text, recipe_files=None, changed=(), index=None):
    """Liste (Pfad im Paket ohne den obersten Ordner, Quelle: Path oder bytes, ausführbar).

    changed: (Pfad, sha256 vorher, nachher) der Arbeitskopie (mit Patches); index: Inhaltsverzeichnis der
    Laufzeitdaten.

    recipe_files: die Pfade der Rezept-Dateien (relativ zu root); ohne Angabe der Arbeitsbaum. Für --release ist
    das die Liste der Dateien im Git (``record.tracked_files``): ignorierte und nicht committete Dateien kommen so
    nie ins Paket."""
    pin = recipe.pin
    items = []
    executable = set((sources.stamp or {}).get("executable", []))
    items.append(("COPYING", sources.pristine / pin["copying"], False))
    items.append(("NOTICE", notice_text.encode("utf-8"), False))
    build = (recipe.folder / "BUILD.md").read_text(encoding="utf-8").replace(MARKER, expected_section(record))
    items.append(("BUILD.md", build.encode("utf-8"), False))
    items.append(("record.json", _record_bytes(record), False))
    items.append(("LICENSES/MIT.txt", Path(root) / "LICENSE", False))
    items += licence_items(recipe)
    if pin.get("patches"):
        items.append(("CHANGES", patches.changes_text(pin, changed).encode("utf-8"), False))
    if pins.omitted(pin):
        items.append(("OMITTED", omit.text(pin, sources.stamp).encode("utf-8"), False))
    if index is not None:
        items.append(("DATA", data_text(pin).encode("utf-8"), False))
        items.append(("DATA.json", datatree.dumps(index).encode("utf-8"), False))
    store = f"store/{recipe.name}"
    for path in sorted(sources.pristine.rglob("*")):
        if path.is_file():
            rel = path.relative_to(sources.pristine).as_posix()
            items.append((f"{store}/src/{rel}", path, rel in executable))
    for net in sorted(pin.get("nets", {})):
        items.append((f"{store}/nets/{net}", sources.nets / net, False))
    if sources.archive:
        items.append((f"{store}/{sources.archive.name}", sources.archive, False))
    for module in pin.get("modules") or []:
        for rel in gomod.names(module):
            items.append((f"{store}/gomod/{rel}", sources.modules / rel, False))
    items.append((f"{store}/source.json", source_stamp_bytes(sources.stamp), False))
    for rel in (worktree_files(root, recipe.name) if recipe_files is None else recipe_files):
        items.append((f"engine-sources/{rel}", Path(root) / rel, False))
    seen = set()
    for name, _source, _exe in items:
        if name in seen:
            raise ValueError(f"doppelt im Paket: {name}")
        seen.add(name)
    return items


def _record_bytes(record):
    return dumps(record).encode("utf-8")


def _digest(source):
    return sha256_bytes(source) if isinstance(source, bytes) else sha256_file(source)


def sums_text(items):
    return "".join(f"{_digest(source)}  {name}\n" for name, source, _exe in sorted(items, key=lambda item: item[0]))


def write_targz(path, top, items, mtime, guard):
    """Deterministisches tar.gz: Einträge sortiert (Ordner mit), feste Zeit, uid/gid 0, keine Namen."""
    entries = {}
    for name, source, exe in items:
        entries[f"{top}/{name}"] = (source, exe)
        for parent in PurePosixPath(f"{top}/{name}").parents:
            if str(parent) != ".":
                entries.setdefault(str(parent), None)
    path = guard.check(Path(path))
    part = path.with_name(path.name + ".part")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(part, "wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=mtime, compresslevel=9) as gz:
            with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
                for name in sorted(entries):
                    value = entries[name]
                    info = tarfile.TarInfo(name)
                    info.mtime = mtime
                    info.uid = info.gid = 0
                    info.uname = info.gname = ""
                    if value is None:
                        info.type = tarfile.DIRTYPE
                        info.mode = 0o755
                        tar.addfile(info)
                        continue
                    source, exe = value
                    info.mode = 0o755 if exe else 0o644
                    if isinstance(source, bytes):
                        info.size = len(source)
                        tar.addfile(info, io.BytesIO(source))
                    else:
                        info.size = Path(source).stat().st_size
                        with open(source, "rb") as file:
                            tar.addfile(info, file)
    part.replace(path)
    return path


def make_bundle(root, recipe, record, sources, notice_text, out_dir, label, guard, recipe_files=None, changed=(),
                index=None):
    """Schreibt <name>.tar.gz und <name>.tar.gz.sha256 nach out_dir; liefert (Pfad, sha256, Zahl der Dateien).

    Die gzip-Bytes hängen an der zlib des Python-Baus (z. B. zlib 1.3.1 gegen zlib-ng): Byte-gleich über Rechner
    hinweg sind SHA256SUMS und das innere tar, nicht unbedingt das .tar.gz. Darum wird ein Paket einmal erzeugt
    und seine sha256 festgehalten."""
    name = bundle_name(recipe, label)
    items = collect(root, recipe, record, sources, notice_text, recipe_files, changed, index)
    items.append(("SHA256SUMS", sums_text(items).encode("utf-8"), False))
    mtime = int(recipe.pin["source"]["time"])
    archive = write_targz(Path(out_dir) / f"{name}.tar.gz", name, items, mtime, guard)
    digest = sha256_file(archive)
    guard.write_text(Path(out_dir) / f"{name}.tar.gz.sha256", f"{digest}  {archive.name}\n")
    return archive, digest, len(items)
