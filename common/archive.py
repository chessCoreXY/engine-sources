# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Zip-Archive sicher auspacken (keine Pfade nach außen, keine Links, Grenzen für Zahl und Größe)

"""Ein Quellarchiv wird nur ausgepackt, wenn jeder Eintrag eine gewöhnliche Datei oder ein Ordner mit einem sicheren
relativen Pfad ist. Alles andere bricht mit ``source.zip`` (4) ab, bevor eine Datei geschrieben ist. Zeiten und Rechte
des Archivs werden nicht übernommen; welche Dateien dort ausführbar sind, kommt als Liste zurück."""

import re
import stat
import zipfile
import zlib
from pathlib import Path

from . import pins
from .errors import SOURCE, EsError

MAX_FILES = 50_000
MAX_BYTES = 2 << 30
# unter Windows reservierte Namen (auch mit Endung): CON, NUL, COM1, CONIN$, CONOUT$ …
RESERVED = re.compile(r"(?i)(?:con|prn|aux|nul|com[0-9]|lpt[0-9]|conin\$|conout\$)(?:\..*)?")
BAD_CHARS = re.compile(r'[\x00-\x1f\x7f<>:"|?*\\]')
# Kurznamen wie PROGRA~1 (können unter Windows auf einen anderen Ordner fallen)
SHORT_NAME = re.compile(r"~[0-9]")
ERRORS = (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError)


def name_problem(name):
    """Was an einem Pfad im Archiv nicht sicher ist, sonst None."""
    text = name[:-1] if name.endswith("/") else name
    if not text or not text.isascii():
        return "leer oder nicht ASCII"
    if BAD_CHARS.search(text):
        return "unzulässiges Zeichen"
    if not pins.relative(text):
        return "kein relativer Pfad ohne '..'"
    for part in text.split("/"):
        if part.endswith((" ", ".")) or RESERVED.fullmatch(part) or SHORT_NAME.search(part):
            return f"{part!r} geht nicht auf jedem Dateisystem"
        if part.casefold() == ".git":
            return "ein Ordner .git gehört nicht in einen Quellbaum"
    return None


def members(archive, root):
    """[(ZipInfo, Pfad relativ zu root, ausführbar)] der Dateien; prüft alle Einträge."""
    found, seen, total, dirs = [], {}, 0, []
    prefix = f"{root}/" if root else ""
    for info in archive.infolist():
        name = info.filename
        problem = name_problem(name)
        if problem:
            raise EsError("source.zip", f"Eintrag {name!r}: {problem}", SOURCE)
        mode = info.external_attr >> 16
        if info.create_system == 3 and stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise EsError("source.zip", f"Eintrag {name!r} ist keine gewöhnliche Datei (Verknüpfung?)", SOURCE)
        if info.flag_bits & 0x1:
            raise EsError("source.zip", f"Eintrag {name!r} ist verschlüsselt", SOURCE)
        if info.is_dir():
            if stat.S_IFMT(mode) == stat.S_IFREG or info.file_size:
                raise EsError("source.zip", f"Eintrag {name!r}: Ordner mit Inhalt", SOURCE)
            if f"{name}" != prefix and not name.startswith(prefix):
                raise EsError("source.zip", f"Eintrag {name!r} liegt nicht unter {root!r}", SOURCE)
            if name != prefix:
                dirs.append(name[len(prefix):].rstrip("/"))
            continue
        if not name.startswith(prefix) or name == prefix:
            raise EsError("source.zip", f"Eintrag {name!r} liegt nicht unter {root!r}", SOURCE)
        rel = name[len(prefix):]
        fold = rel.casefold()
        if fold in seen:
            raise EsError("source.zip", f"Einträge fallen zusammen: {seen[fold]!r} und {rel!r}", SOURCE)
        seen[fold] = rel
        total += info.file_size
        if len(seen) > MAX_FILES or total > MAX_BYTES:
            raise EsError("source.zip", f"Archiv zu groß (mehr als {MAX_FILES} Dateien oder {MAX_BYTES} B)", SOURCE)
        found.append((info, rel, bool(info.create_system == 3 and mode & 0o111)))
    # Ordner: jede Schreibweise nur einmal (A/ und a/ fielen unter Windows und macOS zusammen, unter Linux nicht: Der
    # ausgepackte Baum hinge sonst am Dateisystem); kein Name zugleich Datei und Ordner
    folders = {}
    for folder in sorted({*dirs, *(parent for rel in seen.values() for parent in _parents(rel))}):
        other = folders.setdefault(folder.casefold(), folder)
        if other != folder:
            raise EsError("source.zip", f"Ordner fallen zusammen: {other!r} und {folder!r}", SOURCE)
    for fold, rel in seen.items():
        if fold in folders:
            raise EsError("source.zip", f"{rel!r} ist zugleich Datei und Ordner", SOURCE)
    if not found:
        raise EsError("source.zip", f"keine Datei unter {root!r}", SOURCE)
    return found


def _parents(rel):
    parts = rel.split("/")[:-1]
    return {"/".join(parts[:index]) for index in range(1, len(parts) + 1)}


def extract(path, root, dest, guard):
    """Packt die Dateien unter root nach dest aus (über <dest>.part) und liefert die ausführbaren Pfade, sortiert."""
    dest = Path(dest)
    part = dest.with_name(dest.name + ".part")
    try:
        with zipfile.ZipFile(path) as archive:
            items = members(archive, root)
            guard.rmtree(part)
            guard.mkdir(part)
            for info, rel, _exe in items:
                target = part / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, open(target, "xb") as file:
                    left = info.file_size
                    while True:
                        block = source.read(1 << 20)
                        if not block:
                            break
                        left -= len(block)
                        if left < 0:
                            raise EsError("source.zip", f"{rel}: mehr Bytes als angegeben", SOURCE)
                        file.write(block)
    except ERRORS as error:
        guard.rmtree(part)
        raise EsError("source.zip", f"{Path(path).name}: kein lesbares Zip: {type(error).__name__}: {error}",
                      SOURCE) from None
    except OSError as error:                        # z. B. FileExistsError: zwei Einträge auf derselben Datei
        guard.rmtree(part)
        raise EsError("source.zip", f"{Path(path).name}: Auspacken gescheitert: {type(error).__name__}: {error}",
                      SOURCE) from None
    except EsError:
        guard.rmtree(part)
        raise
    guard.rmtree(dest)
    guard.replace(part, dest)
    return sorted(rel for _info, rel, exe in items if exe)
