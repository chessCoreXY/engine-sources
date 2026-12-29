# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Laufzeitdateien (runtime im Pin): Schema, Suche in Speicher und Cache, Prüfung, Bereitstellen

"""Dateien, die ein Programm erst zur Laufzeit braucht und die nicht aus seinem Quellbaum entstehen,
etwa eine Bibliothek, die es per ``dlopen`` lädt, oder ein Modell, das es liest. Der Pin nennt sie unter
``runtime`` mit Größe und sha256; gebaut wird nichts davon.

Arten (``kind``):

- ``library``: eine ``.so`` je ABI, die neben dem Programm im jniLibs-Ordner liegt. Sie hat eine oder mehrere Wahlen
  (``choices``), je mit ``id``, ``version``, ``from`` (Herkunft, Text) und ``abis`` {ABI: {size, sha256}} für jede
  ABI des Pins. Kommt die Datei aus einem Archiv (Zip, AAR), nennt die Wahl ``archive`` {file, size, sha256, url} und je
  ABI das Mitglied (``member``). Wahlweise ``versionSymbol`` (ein Versionsname, den die Bibliothek in
  ``.gnu.version_d`` definiert, etwa ``VERS_1.2.3``: so erkennt ``check-apk`` die Wahl auch an einer gestrippten
  Datei), ``minApi`` (kleinste API-Stufe der Bibliothek, die das Programm verlangt; nur Auskunft) und ``note`` {de,
  en}. Hat eine Bibliothek mehr als eine Wahl, muss sagen, wer sie ausliefert, welche: ``es.py runtime --choice``,
  ``--runtime-choice`` bei ``notice``, ``source-bundle`` und ``check-apk`` (``with_choice``; ``--release`` verlangt
  es). ``smoke`` nimmt ohne Angabe die erste.
- ``model``: eine Datei für alle ABIs mit ``size``, ``sha256``, wahlweise ``from``, ``url``, ``note``.

Aufbau in Speicher (``.cache/``) und Cache, je ``<ordner>/<engine>/runtime/``:

- ``<name>`` für ein Modell;
- ``<wahl>/<abi>/<name>`` für eine Bibliothek;
- ``<archiv>`` für eine Wahl aus einem Archiv; das Mitglied wird nach ``<arbeitsordner>/<engine>/runtime/<wahl>/<abi>/``
  ausgepackt und geprüft.

Jede Datei wird vor dem Gebrauch an Größe und sha256 gemessen (ein Mitglied eines Archivs im Speicher, bevor es
geschrieben wird). Aus dem Netz (nur ohne ``--offline`` und nur mit ``url`` im Pin) kommt sie in den Speicher, nie in
einen Cache.

**Wahl und Lizenzseite** (``with_choice``): Einträge in ``components`` und ``companionSources`` können mit ``for`` die
ids von Wahlen nennen; nennt ``for`` eine andere Wahl derselben Bibliothek und nicht die ausgelieferte, zählt der
Eintrag für diese Auslieferung nicht (etwa die Lizenztexte oder Quellen einer anderen Fassung). Ebenso für die
ausgelieferten Dateien (``with_files``, ``--runtime-file``): ``for`` darf auch Namen unter ``runtime`` nennen, und
ein Eintrag, der nur nicht ausgelieferte Dateien nennt, zählt nicht (etwa die Gewichte eines anderen Modells).

``es.py runtime`` legt Bibliotheken nach ``<ziel>/jniLibs/<abi>/`` und Modelle nach ``<ziel>/models/``, dazu
``<ziel>/runtime.json`` (Wahl, ABI, Größe, sha256 je Datei); ``smoke`` lädt die im Rezept genannten Dateien mit aufs
Gerät. Ohne ``runtime`` im Pin ändert sich nichts. Entfernen: diese Datei und die Zeilen, die sie aufrufen (``pins.problems``, ``cli``, ``smoke``,
``apk``, ``notice``, ``record.keep_smoke``)."""

import copy
import re
import zipfile
from pathlib import Path

from .errors import ARGS, SOURCE, EsError
from .fsutil import sha256_bytes, sha256_file
from .toolchain import ABIS

KEY = "runtime"
KINDS = ("library", "model")
LIBRARY_KEYS = ("kind", "choices", "minApi", "note")
MODEL_KEYS = ("kind", "size", "sha256", "from", "url", "note")
CHOICE_KEYS = ("id", "version", "from", "archive", "abis", "versionSymbol")
ARCHIVE_KEYS = ("file", "size", "sha256", "url")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
HEX64 = re.compile(r"[0-9a-f]{64}")
SYMBOL = re.compile(r"[A-Za-z0-9_.@+-]+")
FOLDER = "runtime"


def entries(pin):
    """{Name: Eintrag} (leer ohne den Schlüssel)."""
    value = pin.get(KEY)
    return value if isinstance(value, dict) else {}


def names(pin, kind=None):
    return [name for name, meta in entries(pin).items() if kind is None or meta.get("kind") == kind]


# ---------------------------------------------------------------------------- Schema

def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _file(meta):
    """size und sha256 einer Datei."""
    return isinstance(meta, dict) and _int(meta.get("size")) and HEX64.fullmatch(str(meta.get("sha256"))) is not None


def _note(value):
    return isinstance(value, dict) and _text(value.get("de")) and _text(value.get("en"))


def _choice_problems(where, choice, ids, pinned=()):
    found = []
    if not isinstance(choice, dict) or not NAME.fullmatch(str(choice.get("id", ""))):
        return [f"{where}: Objekt mit id (Buchstaben, Ziffern, ._+-) verlangt"]
    where = f"{where}[{choice['id']}]"
    if choice["id"] in ids:
        found.append(f"{where}: id doppelt")
    ids.add(choice["id"])
    unknown = sorted(set(choice) - set(CHOICE_KEYS))
    if unknown:
        found.append(f"{where}: unbekanntes Feld {unknown[0]!r} (erlaubt: {', '.join(CHOICE_KEYS)})")
    for key in ("version", "from"):
        if not _text(choice.get(key)):
            found.append(f"{where}.{key} fehlt")
    if "versionSymbol" in choice and not SYMBOL.fullmatch(str(choice["versionSymbol"])):
        found.append(f"{where}.versionSymbol: Versionsname wie VERS_1.2.3 verlangt")
    archive = choice.get("archive")
    if archive is not None and (not _file(archive) or not NAME.fullmatch(str(archive.get("file", "")))
                                or set(archive) - set(ARCHIVE_KEYS)
                                or ("url" in archive and not str(archive["url"]).startswith("https://"))):
        found.append(f"{where}.archive: {{file, size, sha256[, url mit https]}} verlangt")
    abis = choice.get("abis")
    if not isinstance(abis, dict) or not abis or any(abi not in ABIS for abi in abis):
        found.append(f"{where}.abis: {{ABI: {{size, sha256}}}} mit ABIs aus {', '.join(ABIS)} verlangt")
        return found
    missing = [abi for abi in pinned if abi not in abis]
    if missing:
        found.append(f"{where}.abis: keine Datei für {', '.join(missing)} (jede Wahl deckt alle ABIs des Pins ab)")
    for abi, meta in abis.items():
        member = meta.get("member") if isinstance(meta, dict) else None
        if not _file(meta) or set(meta) - {"size", "sha256", "member"}:
            found.append(f"{where}.abis[{abi}]: size und sha256 verlangt")
        elif (member is None) != (archive is None) or (member is not None and not _relative(member)):
            found.append(f"{where}.abis[{abi}].member: genau mit archive verlangt (Pfad im Archiv)")
    return found


def _relative(name):
    parts = str(name).split("/")
    return bool(name) and "\\" not in name and not str(name).startswith("/") and not {"", ".", ".."} & set(parts)


def problems(pin):
    """Was an ``runtime`` nicht zum Schema passt (leer: gut oder nicht da)."""
    if KEY not in pin:
        return []
    value = pin[KEY]
    if not isinstance(value, dict):
        return [f"{KEY}: Objekt {{Name: Eintrag}} verlangt"]
    found, ids = [], set()
    pinned = [abi for abi in pin.get("abis") or [] if abi in ABIS] if isinstance(pin.get("abis"), list) else []
    for name, meta in value.items():
        where = f"{KEY}[{name}]"
        if not NAME.fullmatch(name):
            found.append(f"{where}: Name aus Buchstaben, Ziffern und ._+- verlangt (er wird ein Dateiname)")
        if not isinstance(meta, dict) or meta.get("kind") not in KINDS:
            found.append(f"{where}.kind: {' oder '.join(KINDS)} verlangt")
            continue
        allowed = LIBRARY_KEYS if meta["kind"] == "library" else MODEL_KEYS
        unknown = sorted(set(meta) - set(allowed))
        if unknown:
            found.append(f"{where}: unbekanntes Feld {unknown[0]!r} (erlaubt: {', '.join(allowed)})")
        if "note" in meta and not _note(meta["note"]):
            found.append(f"{where}.note: de und en verlangt")
        if meta["kind"] == "model":
            if not _file(meta):
                found.append(f"{where}: size und sha256 verlangt")
            if "url" in meta and not str(meta["url"]).startswith("https://"):
                found.append(f"{where}.url: https-URL verlangt")
            continue
        if not name.endswith(".so"):
            found.append(f"{where}: eine Bibliothek heißt <name>.so")
        if "minApi" in meta and not _int(meta["minApi"]):
            found.append(f"{where}.minApi: ganze Zahl verlangt")
        choices = meta.get("choices")
        if not isinstance(choices, list) or not choices:
            found.append(f"{where}.choices: Liste mit mindestens einer Wahl verlangt")
            continue
        for index, choice in enumerate(choices):
            found += _choice_problems(f"{where}.choices[{index}]", choice, ids, pinned)
    return found


# ---------------------------------------------------------------------------- Wahl und Erwartung

def entry(pin, name):
    meta = entries(pin).get(name)
    if meta is None:
        raise EsError("runtime.unknown", f"{name!r} steht nicht unter runtime im Pin (vorhanden: "
                                         f"{', '.join(entries(pin)) or '–'})", ARGS)
    return meta


def choice(pin, name, wanted=None):
    """Die Wahl einer Bibliothek: die genannte (id), sonst die erste des Pins."""
    choices = entry(pin, name).get("choices") or []
    if wanted is None:
        return choices[0]
    for item in choices:
        if item["id"] == wanted:
            return item
    raise EsError("runtime.choice", f"{name}: keine Wahl {wanted!r} (vorhanden: "
                                    f"{', '.join(item['id'] for item in choices)})", ARGS)


def known_choice(pin, name, wanted):
    """Ob die id eine Wahl dieser Bibliothek ist (für --runtime-choice bei mehreren Bibliotheken)."""
    return any(item["id"] == wanted for item in entry(pin, name).get("choices") or [])


def choice_ids(pin):
    """Die ids aller Wahlen aller Bibliotheken."""
    return [item.get("id") for meta in entries(pin).values() if isinstance(meta, dict)
            for item in (meta.get("choices") or []) if isinstance(item, dict)]


def open_choices(pin):
    """Bibliotheken mit mehr als einer Wahl: Wer sie ausliefert, muss sagen, welche."""
    return [name for name, meta in entries(pin).items()
            if isinstance(meta, dict) and meta.get("kind") == "library" and len(meta.get("choices") or []) > 1]


def with_choice(pin, wanted):
    """Der Pin, wie er für eine ausgelieferte Wahl gilt: Die Bibliothek mit der Wahl ``wanted`` behält nur sie; Einträge
    in ``components`` und ``companionSources``, deren ``for`` eine andere Wahl dieser Bibliothek nennt und ``wanted``
    nicht, fallen weg. Ohne wanted kommt der Pin unverändert zurück; der Pin auf der Platte bleibt (wie
    ``pins.with_dataset``). Eine unbekannte Wahl ist ``runtime.choice`` (2)."""
    if not wanted:
        return pin
    if wanted not in choice_ids(pin):
        raise EsError("runtime.choice", f"keine Bibliothek unter runtime im Pin hat die Wahl {wanted!r} (vorhanden: "
                                        f"{', '.join(choice_ids(pin)) or '–'})", ARGS)
    pin = copy.deepcopy(pin)
    dropped = set()
    for meta in entries(pin).values():
        choices = meta.get("choices") or []
        if any(item["id"] == wanted for item in choices):
            dropped.update(item["id"] for item in choices if item["id"] != wanted)
            meta["choices"] = [item for item in choices if item["id"] == wanted]

    def counts(item):
        targets = set(item.get("for") or []) if isinstance(item, dict) else set()
        return wanted in targets or not targets & dropped

    for key in ("components", "companionSources"):
        if isinstance(pin.get(key), list):
            pin[key] = [item for item in pin[key] if counts(item)]
    return pin


def _targets(pin, names):
    """Was ``for`` für diese Laufzeitdateien nennen kann: die Namen und die ids der Wahlen ihrer Bibliotheken."""
    found = set(names)
    for name in names:
        meta = entries(pin).get(name)
        if isinstance(meta, dict) and meta.get("kind") == "library":
            found.update(item.get("id") for item in meta.get("choices") or [] if isinstance(item, dict))
    return found


def with_files(pin, shipped):
    """Der Pin, wie er für die ausgelieferten Laufzeitdateien gilt (``--runtime-file``): Unter
    ``runtime`` bleiben nur die genannten Namen (shipped). Wie bei ``with_choice`` fällt ein Eintrag weg, dessen
    ``for`` etwas Weggelassenes nennt (den Namen einer übrigen Datei oder die id einer Wahl ihrer Bibliothek) und nichts
    Ausgeliefertes: zuerst in ``components``, dann in ``companionSources``; dort zählen auch die eben weggefallenen
    Komponenten als weggelassen und die gebliebenen mit ``for`` als ausgeliefert (etwa die Gewichte eines Modells und
    ihr Checkpoint). Eine Bibliothek unter runtime gilt immer als ausgeliefert, auch ungenannt: Das Programm lädt sie bei
    jedem Start, ihre Lizenztexte und Quellen dürfen nicht wegfallen; ``--runtime-file`` wählt
    also nur unter den Modellen. Ohne shipped (None) kommt der Pin unverändert zurück; der Pin auf der Platte bleibt.
    Ein Name, der nicht unter runtime steht, ist ``runtime.unknown`` (2)."""
    if shipped is None:
        return pin
    for name in shipped:
        entry(pin, name)
    pin = copy.deepcopy(pin)
    shipped = with_libraries(pin, shipped)
    kept = {name: meta for name, meta in entries(pin).items() if name in shipped}
    dropped, keep = _targets(pin, set(entries(pin)) - set(kept)), _targets(pin, kept)
    pin[KEY] = kept

    def targets(item):
        return set(item.get("for") or []) if isinstance(item, dict) else set()

    def counts(item):
        return bool(targets(item) & keep) or not targets(item) & dropped

    if isinstance(pin.get("components"), list):
        dropped |= {item.get("id") for item in pin["components"] if not counts(item)}
        pin["components"] = [item for item in pin["components"] if counts(item)]
        keep |= {item.get("id") for item in pin["components"] if targets(item)}
    if isinstance(pin.get("companionSources"), list):
        pin["companionSources"] = [item for item in pin["companionSources"] if counts(item)]
    return pin


def with_libraries(pin, shipped):
    """Die ausgelieferten Laufzeitdateien samt allen Bibliotheken unter runtime (sie gelten immer als ausgeliefert,
    siehe ``with_files``), in der Reihenfolge von shipped, die Bibliotheken dahinter. None bleibt None."""
    if shipped is None:
        return None
    return list(shipped) + [name for name in names(pin, "library") if name not in shipped]


def by_version(pin, name, abi, symbols):
    """Die Wahlen einer Bibliothek für diese ABI, deren ``versionSymbol`` unter den Versionsnamen der Datei steht."""
    return [item["id"] for item in entry(pin, name).get("choices") or []
            if item.get("versionSymbol") in symbols and abi in (item.get("abis") or {})]


def version_symbols(pin, name):
    """Die ``versionSymbol`` der Wahlen einer Bibliothek (leer: der Pin nennt keine)."""
    return [item["versionSymbol"] for item in entry(pin, name).get("choices") or [] if item.get("versionSymbol")]


def tested_as_pinned(pin, abi, tested):
    """Ob die Laufzeitdateien eines Rauchtests (``runtime`` im Ergebnis, {Name: {sha256, …}}) noch zum Pin passen: ein
    Modell mit seiner sha256, eine Bibliothek mit der sha256 einer Wahl für diese ABI (record.keep_smoke)."""
    for name, info in (tested or {}).items():
        meta = entries(pin).get(name)
        digest = info.get("sha256") if isinstance(info, dict) else None
        if not isinstance(meta, dict) or not digest:
            return False
        if meta.get("kind") == "model":
            if meta.get("sha256") != digest:
                return False
        elif not any(((item.get("abis") or {}).get(abi) or {}).get("sha256") == digest
                     for item in meta.get("choices") or []):
            return False
    return True


def notice_files(pin, abis):
    """Die Laufzeitdateien für die Lizenzseite: ([``lib/<abi>/<name>`` je Bibliothek und ABI des Belegs, der Name je
    Modell], {Bibliothek: {choice, version}} für jede Bibliothek mit genau einer Wahl, etwa nach ``with_choice``)."""
    files, chosen = [], {}
    for name, meta in entries(pin).items():
        if meta.get("kind") == "library":
            files += [f"lib/{abi}/{name}" for abi in abis]
            choices = meta.get("choices") or []
            if len(choices) == 1:
                chosen[name] = {"choice": choices[0]["id"], "version": choices[0]["version"]}
        else:
            files.append(name)
    return files, chosen


def expected(pin, name, abi=None, wanted=None):
    """Was die Datei sein muss: {size, sha256} und bei einer Bibliothek dazu ``choice``, ``abi`` und, aus einem
    Archiv, ``member`` und ``archive``."""
    meta = entry(pin, name)
    if meta["kind"] == "model":
        return {"size": meta["size"], "sha256": meta["sha256"], "url": meta.get("url")}
    picked = choice(pin, name, wanted)
    want = (picked.get("abis") or {}).get(abi)
    if want is None:
        raise EsError("runtime.abi", f"{name}: die Wahl {picked['id']} hat keine Datei für {abi}", ARGS)
    return {"size": want["size"], "sha256": want["sha256"], "choice": picked["id"], "abi": abi,
            "member": want.get("member"), "archive": picked.get("archive")}


def matches(pin, name, size, sha256):
    """Die Wahl einer Bibliothek (id und ABI), deren Datei genau diese Größe und sha256 hat, sonst None."""
    for item in entry(pin, name).get("choices") or []:
        for abi, want in (item.get("abis") or {}).items():
            if (want.get("size"), want.get("sha256")) == (size, sha256):
                return item["id"], abi
    return None


# ---------------------------------------------------------------------------- Suche

def _valid(path, size, sha256):
    return path.is_file() and path.stat().st_size == size and sha256_file(path) == sha256


def _extract(archive, member, dest, want, guard):
    """Ein Mitglied eines Zips (auch AAR) nach dest; Größe und sha256 werden im Speicher geprüft, bevor etwas
    geschrieben wird."""
    try:
        with zipfile.ZipFile(archive) as packed:
            info = packed.getinfo(member)
            if info.file_size != want["size"]:
                raise EsError("runtime.hash", f"{archive.name}: {member} hat {info.file_size} B, der Pin verlangt "
                                              f"{want['size']} B", SOURCE)
            data = packed.read(info)
    except KeyError:
        raise EsError("runtime.missing", f"{archive.name}: kein Mitglied {member}", SOURCE) from None
    except (zipfile.BadZipFile, OSError) as error:
        raise EsError("runtime.hash", f"{archive.name}: kein lesbares Zip ({error})", SOURCE) from None
    if len(data) != want["size"] or sha256_bytes(data) != want["sha256"]:
        raise EsError("runtime.hash", f"{archive.name}: {member} passt nicht zur sha256 im Pin", SOURCE)
    guard.write_bytes(dest, data)
    return dest


def layout(engine, name, want):
    """Wo die Datei unter einem Speicher oder Cache liegt (relativ, mit /), für Meldungen und Doku."""
    if "choice" not in want:
        return f"{engine}/{FOLDER}/{name}"
    places = [f"{engine}/{FOLDER}/{want['choice']}/{want['abi']}/{name}"]
    if want.get("archive"):
        places.append(f"{engine}/{FOLDER}/{want['archive']['file']}")
    return " oder ".join(places)


def find(engine, pin, name, abi=None, *, store, caches=(), work=None, guard=None, wanted=None, offline=True,
         ui=None, opener=None):
    """Die geprüfte Datei: {path, size, sha256, choice, origin}. Reihenfolge: Speicher, jeder Cache, dann (ohne
    offline und mit url im Pin) das Netz in den Speicher (opener: wie bei ``fetch.download``, für Tests). Mitglieder
    eines Archivs kommen ausgepackt unter ``work``."""
    want = expected(pin, name, abi, wanted)
    bases = [("Speicher", Path(store))] + [("Cache", Path(cache)) for cache in caches]
    result = {"size": want["size"], "sha256": want["sha256"], "choice": want.get("choice")}
    for origin, base in bases:
        folder = base / engine / FOLDER
        direct = folder / want["choice"] / want["abi"] / name if "choice" in want else folder / name
        if direct.is_file():
            if _valid(direct, want["size"], want["sha256"]):
                return dict(result, path=direct, origin=origin)
            if ui is not None:
                ui.hint("runtime.hash", f"{direct}: Größe oder sha256 passt nicht zum Pin, übersprungen")
        packed = want.get("archive")
        if packed and (folder / packed["file"]).is_file():
            archive = folder / packed["file"]
            if not _valid(archive, packed["size"], packed["sha256"]):
                if ui is not None:
                    ui.hint("runtime.hash", f"{archive}: Größe oder sha256 passt nicht zum Pin, übersprungen")
                continue
            if work is None or guard is None:
                raise EsError("runtime.missing", f"{name}: liegt nur im Archiv {archive.name}, und es gibt keinen "
                                                 "Arbeitsordner zum Auspacken", SOURCE)
            dest = Path(work) / engine / FOLDER / want["choice"] / want["abi"] / name
            if not _valid(dest, want["size"], want["sha256"]):
                _extract(archive, want["member"], dest, want, guard)
            return dict(result, path=dest, origin=f"{origin}, aus {archive.name}")
    url = (want.get("archive") or {}).get("url") if "choice" in want else want.get("url")
    where = layout(engine, name, want)
    if offline or not url:
        why = "offline" if offline else "keine url im Pin"
        raise EsError("runtime.offline_missing" if offline else "runtime.missing",
                      f"{name}{f' ({abi})' if abi else ''}: nicht im Speicher und in keinem Cache unter {where} "
                      f"({why})", SOURCE)
    from .fetch import download                      # erst hier: fetch braucht pins, pins braucht dieses Modul
    if "choice" in want:
        target = Path(store) / engine / FOLDER / want["archive"]["file"]
        download(url, target, sha256=want["archive"]["sha256"], size=want["archive"]["size"], offline=False,
                 guard=guard, opener=opener)
    else:
        target = Path(store) / engine / FOLDER / name
        download(url, target, sha256=want["sha256"], size=want["size"], offline=False, guard=guard, opener=opener)
    return find(engine, pin, name, abi, store=store, caches=(), work=work, guard=guard, wanted=wanted, offline=True,
                ui=ui)
