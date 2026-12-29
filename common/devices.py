# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Erlaubnisliste der Geräte (.local/allowed_devices), geprüft vor jedem adb-Aufruf

"""Reine Funktion ohne Seiteneffekt:

1. ``--device`` fehlt oder ist leer: Rückgabe 2, ``args.device_required``;
2. die Erlaubnisliste fehlt: Rückgabe 3, ``adb.allowlist_missing`` (ohne Liste ist kein Gerät erlaubt);
3. die Liste lässt sich nicht sicher lesen (kein UTF-8, NUL-Zeichen): Rückgabe 3, ``adb.allowlist_encoding``;
4. ``--device`` steht nicht in der Liste: Rückgabe 2, ``args.device_not_allowed``.

Die Liste hat je Zeile eine adb-Seriennummer; Leerzeilen und Zeilen mit ``#`` zählen nicht, Leerraum, CR und
U+FEFF am Rand werden entfernt, verglichen wird genau. Gelesen wird UTF-8 mit oder ohne BOM und UTF-16 mit BOM
(``echo … >`` in Windows PowerShell 5.1 schreibt UTF-16LE mit BOM, eingestellte Shells oft UTF-8 mit BOM).
``ANDROID_SERIAL`` wird nie gelesen.
"""

import codecs
from pathlib import Path

from .errors import ARGS, ENV, EsError

ALLOWLIST = Path(".local") / "allowed_devices"
ZWNBSP = chr(0xFEFF)                # BOM als Zeichen, z. B. am Anfang einer angehängten Zeile
HOW_TO_WRITE = ("je Zeile eine adb-Seriennummer, als ASCII bzw. UTF-8 ohne BOM; in PowerShell z. B. "
                "'Set-Content -Encoding ascii .local/allowed_devices emulator-5556', in einer POSIX-Shell "
                "'echo emulator-5556 > .local/allowed_devices' (statt emulator-5556 die Nummer aus 'adb devices')")
# UTF-8 zuerst; UTF-32 käme hier als UTF-16 mit NUL-Zeichen an und wird dann klar abgelehnt
BOMS = ((codecs.BOM_UTF8, "utf-8-sig", "UTF-8 mit BOM"),
        (codecs.BOM_UTF16_LE, "utf-16", "UTF-16LE mit BOM"),
        (codecs.BOM_UTF16_BE, "utf-16", "UTF-16BE mit BOM"))


def decode_allowlist(data, where=ALLOWLIST):
    """(Text, Kodierung) der Liste aus ihren Bytes; ``adb.allowlist_encoding``, wenn sie sich nicht sicher lesen
    lässt."""
    codec, encoding = "utf-8", "UTF-8"
    for bom, name, label in BOMS:
        if data.startswith(bom):
            codec, encoding = name, label
            break
    try:
        text = data.decode(codec)
    except UnicodeDecodeError as error:
        raise EsError("adb.allowlist_encoding",
                      f"Erlaubnisliste {where} ist kein {encoding} (Byte {error.start}): neu schreiben, "
                      f"{HOW_TO_WRITE}", ENV) from None
    if "\0" in text:
        raise EsError("adb.allowlist_encoding",
                      f"Erlaubnisliste {where} enthält NUL-Zeichen (UTF-16 ohne BOM?): neu schreiben, "
                      f"{HOW_TO_WRITE}", ENV)
    return text, encoding


def _clean(line):
    return line.strip().strip(ZWNBSP).strip()


def _entries(text):
    """[(Zeilennummer, Eintrag)] ohne Leerzeilen und Kommentare."""
    result = []
    for number, line in enumerate(text.splitlines(), 1):
        line = _clean(line)
        if line and not line.startswith("#"):
            result.append((number, line))
    return result


def parse_allowlist(text):
    return [entry for _number, entry in _entries(text)]


def line_problem(entry):
    """Was an einem Eintrag auffällt (eine adb-Seriennummer ist druckbares ASCII ohne Leerraum), sonst None."""
    if any(char.isspace() for char in entry):
        return "Leerraum im Eintrag (aus 'adb devices' kopiert? In die Zeile gehört nur die Seriennummer)"
    for char in entry:
        if not "!" <= char <= "~":
            return f"Zeichen U+{ord(char):04X} außerhalb von druckbarem ASCII (adb-Seriennummern sind ASCII)"
    return None


def _newline(text):
    kinds = [name for name, count in (("CRLF", text.count("\r\n")),
                                      ("LF", text.count("\n") - text.count("\r\n")),
                                      ("CR", text.count("\r") - text.count("\r\n"))) if count]
    return "/".join(kinds) or "ohne Zeilenende"


def _load(path):
    """([(Zeilennummer, Eintrag)], Kodierung, Text) der Liste an path; EsError bei unlesbarer Kodierung."""
    text, encoding = decode_allowlist(Path(path).read_bytes(), path)
    return _entries(text), encoding, text


def _problems(entries):
    return [(number, problem) for number, entry in entries if (problem := line_problem(entry))]


def inspect_allowlist(path):
    """Für doctor: Kodierung, Zeilenende, Zahl der Einträge und Auffälligkeiten je Zeile, ohne die Einträge selbst
    (Seriennummern gehören in keine Ausgabe, die weitergegeben werden könnte). EsError bei unlesbarer Kodierung."""
    entries, encoding, text = _load(path)
    return {"encoding": encoding, "newline": _newline(text), "entries": len(entries),
            "problems": _problems(entries)}


def read_allowlist(path):
    """Die Einträge der Liste an path (EsError bei unlesbarer Kodierung)."""
    return [entry for _number, entry in _load(path)[0]]


def known_entries(path):
    """Die Einträge, so gut es geht, für die Prüfung „keine Seriennummer im Beleg“ (nie ein Fehler; [] ohne
    Liste)."""
    path = Path(path)
    if not path.is_file():
        return []
    try:
        return read_allowlist(path)
    except EsError:
        return parse_allowlist(path.read_bytes().decode("utf-8", errors="replace"))


def _entries_text(count):
    return f"{count} Eintrag" if count == 1 else f"{count} Einträge"


def check_device(device, allowlist):
    """Gibt device zurück, wenn es ausdrücklich genannt ist und in der Liste steht; sonst EsError."""
    if device is None or not str(device).strip():
        raise EsError("args.device_required",
                      "--device fehlt: das Gerät muss ausdrücklich genannt werden (keine Vorgabe, kein erstes "
                      "Gerät, ANDROID_SERIAL zählt nicht)", ARGS)
    if allowlist is None or not Path(allowlist).is_file():
        raise EsError("adb.allowlist_missing",
                      f"Erlaubnisliste fehlt: {allowlist}. Anlegen (Ordner .local, dann die Datei): {HOW_TO_WRITE}. "
                      "Ohne Liste ist kein Gerät erlaubt.", ENV)
    entries, encoding, _text = _load(allowlist)
    if device not in [entry for _number, entry in entries]:
        odd = "; ".join(f"Zeile {number}: {problem}" for number, problem in _problems(entries))
        raise EsError("args.device_not_allowed",
                      f"Gerät {device!r} steht nicht in der Erlaubnisliste {allowlist} "
                      f"({_entries_text(len(entries))}, {encoding}{'; auffällig: ' + odd if odd else ''}; "
                      "prüfen mit 'es.py doctor')", ARGS)
    return device
