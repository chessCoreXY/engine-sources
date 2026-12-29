# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: APK/AAB als Zip lesen (lib/<abi>/ bzw. <modul>/lib/<abi>/) und gegen den Baubeleg prüfen

"""Regeln:

- **Jedes** ``lib<binary>.so`` im Paket wird geprüft, in jedem Modul (AAB) und jeder ABI, auch doppelte Einträge.
  Ein Programm, das das Paket ausliefert, bleibt so nie ungeprüft. Doppelte Einträge derselben ABI sind ein Befund.
- ``--abi`` verlangt nur, dass das Programm für diese ABIs da ist (``apk.missing``); geprüft wird trotzdem alles.
- Ohne ``--abi`` gelten als verlangt die ABIs des Belegs, für die das Paket überhaupt Bibliotheken hat.
- Mit ``release`` braucht jede ABI, für die das Paket Bibliotheken hat, das Programm: ``apk.abi_without_engine``
  ist dann ein Befund statt eines Hinweises. Die eine Regel passt auf AAB, Universal-APK und split-per-abi.

Hat die Engine Laufzeitdaten (Abschnitt ``data`` im Beleg), prüft check_data sie im selben Paket: genau ein
Inhaltsverzeichnis ``<dataDir>.json`` unter ``assets/``, dessen ``version`` die des Belegs ist, und jede Datei daraus mit
Größe und sha256.
"""

import hashlib
import io
import re
import urllib.parse
import zipfile

from . import datatree, elf
from .errors import EsError
from .toolchain import ABIS, INTERP

LIB = re.compile(r"^(?:(?P<module>[^/]+)/)?lib/(?P<abi>[^/]+)/(?P<name>[^/]+\.so)$")
ASSETS = re.compile(r"^(?:(?P<module>[^/]+)/)?assets/(?P<path>.+)$")
INDEX_LIMIT = 16 << 20
EXCLUDE_HINT = ('abiFilters wirkt nicht auf jniLibs aus srcDir (gemessen mit Flutter 3.47.9); ausschließen mit '
                'packaging { jniLibs { excludes += "lib/<abi>/**" } } oder die ABI gar nicht bauen '
                '(flutter build … --target-platform)')


def _read(archive, info, head=1 << 20):
    """sha256 und Anfang einer Zip-Datei, ohne sie zu entpacken."""
    digest = hashlib.sha256()
    first = b""
    with archive.open(info) as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            if len(first) < head:
                first += block[:head - len(first)]
            digest.update(block)
    return digest.hexdigest(), first


def package_kind(path, names):
    if str(path).lower().endswith(".aab") or "BundleConfig.pb" in names:
        return "aab"
    return "apk"


# ---------------------------------------------------------------------------- BundleConfig.pb (nur das eine Feld)

def _varint(data, pos):
    result = shift = 0
    while True:
        if pos >= len(data):
            raise ValueError("varint abgeschnitten")
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
        if shift > 63:
            raise ValueError("varint zu lang")


def _fields(data):
    """(Nummer, Art, Wert) einer Protobuf-Nachricht; Wert: int (Art 0) oder Bytes."""
    pos = 0
    while pos < len(data):
        key, pos = _varint(data, pos)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, pos = _varint(data, pos)
        elif wire == 2:
            size, pos = _varint(data, pos)
            value, pos = data[pos:pos + size], pos + size
        elif wire == 1:
            value, pos = data[pos:pos + 8], pos + 8
        elif wire == 5:
            value, pos = data[pos:pos + 4], pos + 4
        else:
            raise ValueError(f"Protobuf-Art {wire}")
        if pos > len(data):
            raise ValueError("Protobuf abgeschnitten")
        yield number, wire, value


def uncompress_native_libraries(config):
    """BundleConfig → optimizations (2) → uncompress_native_libraries (2) → enabled (1) aus bundletools config.proto.

    True: Play liefert die .so unkomprimiert und Android packt sie nicht aus (so schreibt AGP es ohne
    useLegacyPackaging). False: die Nachricht ist da, enabled fehlt oder ist 0 (so mit useLegacyPackaging = true,
    gelesen an einem echten AAB). None: die Nachricht fehlt, also gilt die Vorgabe von bundletool (unbekannt)."""
    found = None
    for number, wire, value in _fields(config):
        if number == 2 and wire == 2:
            for inner, inner_wire, inner_value in _fields(value):
                if inner == 2 and inner_wire == 2:
                    found = False
                    for leaf, leaf_wire, leaf_value in _fields(inner_value):
                        if leaf == 1 and leaf_wire == 0:
                            found = bool(leaf_value)
    return found


# ---------------------------------------------------------------------------- Prüfung

def check_package(path, record, binary, abis=None, release=False):
    """Prüft ein APK/AAB. Liefert {"kind", "checked", "entries", "findings", "hints"}; findings/hints sind
    {"code", "abi", "message"}."""
    findings, hints, checked, entries = [], [], [], []

    def add(target, code, abi, message):
        target.append({"code": code, "abi": abi, "message": message})

    engine = f"lib{binary}.so"
    recorded = record.get("abis") or {}
    if not isinstance(recorded, dict):
        recorded = {}
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        kind = package_kind(path, {info.filename for info in infos})
        libs, engines = {}, {}
        for info in infos:
            match = LIB.match(info.filename)
            if not match or (kind == "apk") == bool(match["module"]):
                continue
            libs.setdefault(match["abi"], set()).add(match["name"])
            if match["name"] == engine:
                engines.setdefault(match["abi"], []).append(info)
        if not engines:
            add(findings, "apk.missing", None, f"kein {engine} im Paket (Beleg: {', '.join(recorded) or '–'})")
        required = list(abis) if abis else [abi for abi in recorded if abi in libs]
        for abi in required:
            if abi not in engines:
                where = "<modul>/lib" if kind == "aab" else "lib"
                add(findings, "apk.missing", abi, f"{engine} fehlt unter {where}/{abi}/")
        if not abis:
            for abi in recorded:
                if abi not in libs:
                    add(hints, "apk.abi_not_in_package", abi,
                        f"der Beleg nennt {abi}, das Paket hat dafür gar keine Bibliotheken (gewollt? ein Gerät mit "
                        f"nur {abi} bekäme die App ohne Engine)")
        for abi, names in sorted(libs.items()):
            if engine in names or abi in required:
                continue
            message = (f"das Paket hat Bibliotheken für {abi}, aber kein {engine}: ein Gerät mit {abi} hätte "
                       f"keine Engine; {EXCLUDE_HINT.replace('<abi>', abi)}")
            add(findings if release else hints, "apk.abi_without_engine", abi, message)
        for abi, items in sorted(engines.items()):
            if len(items) > 1:
                add(findings, "apk.duplicate", abi,
                    f"{len(items)} Einträge für {abi}: {', '.join(item.filename for item in items)}")
            if abi not in recorded:
                add(findings, "apk.unrecorded", abi, f"{engine} für {abi}, aber der Beleg nennt diese ABI nicht "
                                                     "(ein Programm ohne Beleg hätte kein passendes Quellpaket)")
            want = recorded.get(abi) or {}
            for info in items:
                entries.append(info.filename)
                digest, head = _read(archive, info)
                try:
                    found = elf.problems(elf.parse(head), ABIS.get(abi, {}).get("machine"), INTERP)
                except elf.ElfError as error:
                    found = [("elf_type", f"{error}")]
                for suffix, message in found:
                    add(findings, f"apk.{suffix}", abi, f"{info.filename}: {message}")
                if abi in recorded:
                    if info.file_size != want.get("size"):
                        add(findings, "apk.size", abi,
                            f"{info.filename}: {info.file_size} B, Beleg {want.get('size')} B")
                    if digest != want.get("sha256"):
                        add(findings, "apk.hash", abi, f"{info.filename}: sha256 {digest[:16]}…, Beleg "
                                                       f"{str(want.get('sha256'))[:16]}…")
                if kind == "apk" and info.compress_type == zipfile.ZIP_STORED:
                    add(hints, "apk.libs_not_extracted", abi,
                        f"{info.filename} liegt unkomprimiert im APK: fehlt useLegacyPackaging, packt Android es "
                        "nicht aus und die App kann es nicht starten (Heuristik)")
            checked.append(abi)
        if kind == "aab" and engines:
            try:
                config = archive.read("BundleConfig.pb") if "BundleConfig.pb" in archive.namelist() else None
                state = uncompress_native_libraries(config) if config is not None else None
            except ValueError:
                state = None
            if state is True:
                add(hints, "apk.libs_not_extracted", None,
                    "BundleConfig.pb: uncompress_native_libraries ist an: Play liefert die .so unkomprimiert, "
                    "Android packt sie nicht aus und die App kann sie nicht starten; useLegacyPackaging = true "
                    "fehlt (Heuristik)")
            elif state is None:
                add(hints, "apk.extract_unchecked", None,
                    "am AAB nicht prüfbar, ob Android die .so auspackt (BundleConfig.pb ohne die Angabe); "
                    "Gerätetest oder ein APK aus bundletool prüfen")
    return {"kind": kind, "checked": checked, "entries": entries, "findings": findings, "hints": hints}


# ---------------------------------------------------------------------------- Laufzeitdaten

def _assets(archive, kind):
    """{Pfad ab assets/ (mit Modul davor): [ZipInfo]}; Flutter schreibt Sonderzeichen als %XX, hier stehen sie wieder
    aus."""
    found = {}
    for info in archive.infolist():
        match = ASSETS.match(info.filename)
        if not match or info.is_dir() or (kind == "apk") == bool(match["module"]):
            continue
        name = f"{match['module'] or ''}:{urllib.parse.unquote(match['path'])}"
        found.setdefault(name, []).append(info)
    return found


def check_data(path, record, release=False):
    """Prüft die Laufzeitdaten im Paket gegen den Beleg. Liefert {"findings", "hints", "index", "files"}.

    release: Dateien im Datenordner, die das Verzeichnis nicht nennt, sind ein Befund statt eines Hinweises (es könnten
    gerade die Dateien sein, die ein Datensatz weglässt)."""
    findings, hints = [], []
    want = record.get("data") or {}
    directory = want.get("dataDir")
    result = {"findings": findings, "hints": hints, "index": None, "files": 0}

    def add(target, code, message):
        target.append({"code": code, "abi": None, "message": message})

    if not directory:
        return result
    with zipfile.ZipFile(path) as archive:
        kind = package_kind(path, set(archive.namelist()))
        assets = _assets(archive, kind)
        places = [name for name in assets if re.search(rf"[:/]{re.escape(directory)}\.json$", name)]
        if not places:
            add(findings, "apk.data_missing", f"kein Inhaltsverzeichnis {directory}.json unter assets/ (Laufzeitdaten "
                                              "nicht im Paket? es.py data, dann die Zeilen in pubspec.yaml)")
            return result
        if len(places) > 1 or len(assets[places[0]]) > 1:
            names = [info.filename for place in places for info in assets[place]]
            add(findings, "apk.data_duplicate", f"{len(names)} Verzeichnisse {directory}.json: {', '.join(names)}")
        place = places[0]
        info = assets[place][0]
        result["index"] = info.filename
        if info.file_size > INDEX_LIMIT:
            add(findings, "apk.data_index", f"{info.filename}: {info.file_size} B")
            return result
        try:
            index = datatree.parse_index(archive.read(info).decode("utf-8", "replace"), info.filename)
        except EsError as error:
            add(findings, "apk.data_index", error.message)
            return result
        if index["dataDir"] != directory or index["version"] != want.get("version"):
            add(findings, "apk.data_version", f"{info.filename}: {index['dataDir']} version {index['version'][:16]}…, "
                                              f"Beleg {directory} {str(want.get('version'))[:16]}…")
        base = place[:-len(".json")] + "/"
        missing, wrong = [], []
        listed = set()
        for item in index["files"]:
            listed.add(base + item["path"])
            items = assets.get(base + item["path"])
            if not items:
                missing.append(item["path"])
                continue
            for entry in items:
                digest, _head = _read(archive, entry)
                if entry.file_size != item["size"] or digest != item["sha256"]:
                    wrong.append(item["path"])
        result["files"] = len(index["files"]) - len(missing)
        if missing:
            folders = sorted({name.rpartition("/")[0] or "." for name in missing})
            add(findings, "apk.data_missing", f"{len(missing)} von {len(index['files'])} Datei(en) fehlen, z. B. "
                                              f"{', '.join(missing[:3])} (Ordner: {', '.join(folders[:8])}; jede "
                                              "Ordnerebene braucht ihre eigene Zeile in pubspec.yaml)")
        if wrong:
            add(findings, "apk.data_hash", f"{len(wrong)} Datei(en) anders als im Verzeichnis: {', '.join(wrong[:5])}")
        extra = sorted(name.partition(":")[2] for name in assets if name.startswith(base) and name not in listed)
        if extra:
            add(findings if release else hints, "apk.data_extra",
                f"{len(extra)} Datei(en) im Datenordner, die das Verzeichnis nicht nennt: {', '.join(extra[:3])}")
    return result


def bundled_programs(path):
    """Namen aller lib<name>.so im Paket (für den Hinweis auf Engines, die nicht geprüft wurden)."""
    with zipfile.ZipFile(path) as archive:
        names = {LIB.match(name) for name in archive.namelist()}
    return {match["name"] for match in names if match}


# ---------------------------------------------------------------------------- Laufzeitdateien

def check_runtime(path, pin, binary, release=False, wanted=None, shipped=None):
    """Laufzeitdateien aus ``runtime`` im Pin im selben Paket (nur Engines mit diesem Feld). Mit shipped (Namen aus
    ``--runtime-file``) gilt das Folgende nur für diese Dateien; eine andere Datei aus ``runtime``, die doch im Paket
    liegt, ist ``apk.runtime_unnamed`` (Befund): Lizenzseite und Quellangebot mit denselben Namen nennten sie nicht.
    Eine Bibliothek gilt dabei immer als genannt (``runtime.with_libraries``; das Programm lädt sie bei jedem Start).

    - jede Bibliothek genau einmal je ABI, in der ``lib<binary>.so`` liegt (``apk.runtime_missing``,
      ``apk.runtime_duplicate``), als ELF der ABI mit ``p_align`` ≥ 16384 (``apk.runtime_<…>``). Byte-gleich zu einer
      Wahl des Pins wird sie nicht verlangt: Gradle strippt sie im App-Bundle. Erkannt wird die Wahl an den Bytes, sonst
      nur ihre Fassung am Versionsnamen (``versionSymbol`` der Wahl in ``.gnu.version_d`` der Datei; übersteht strip;
      die Herkunft des Baus belegt das nicht); ``lines`` und ``choices`` nennen die Wahl, ``lines`` dazu, ob sie
      byte-gleich oder nur nach der Fassung erkannt ist. Nennen die Wahlen ``versionSymbol`` und passt keine, ist das
      ``apk.runtime_version`` (mit release ein Befund, sonst ein Hinweis: eine fremde Fassung, für die Lizenzseite und
      Quellangebot nicht gelten); ohne ``versionSymbol`` bleibt es beim Hinweis ``apk.runtime_unknown``. Mit wanted (``--runtime-choice``)
      muss die erkannte Wahl diese sein (``apk.runtime_choice``, Befund);
    - jedes Modell, das im Paket liegt, unkomprimiert (``apk.model_compressed``; am App-Bundle nur ein Hinweis
      ``apk.model_compression_unchecked``) und mit Größe und sha256 des Pins (``apk.model_hash``). Fehlt es, ist das ein
      Hinweis (``apk.model_absent``): Es kann aus einem Asset-Pack oder einem Download kommen.

    Liefert {"findings", "hints", "lines", "choices"} (Einträge wie bei check_package; choices: {"<abi>/<name>": id der
    erkannten Wahl oder None})."""
    from . import runtime                            # Schema und Wahlen der Laufzeitdateien
    shipped = runtime.with_libraries(pin, shipped)   # Bibliotheken gelten immer als genannt
    findings, hints, lines, choices = [], [], [], {}

    def add(target, code, abi, message):
        target.append({"code": code, "abi": abi, "message": message})

    engine = f"lib{binary}.so"
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        kind = package_kind(path, {info.filename for info in infos})
        libs = {}
        for info in infos:
            match = LIB.match(info.filename)
            if match and (kind == "apk") != bool(match["module"]):
                libs.setdefault((match["abi"], match["name"]), []).append(info)
        abis = sorted({abi for abi, name in libs if name == engine})
        for name in runtime.names(pin, "library"):
            if shipped is not None and name not in shipped:
                for (abi, other), items in sorted(libs.items()):
                    for info in items if other == name else []:
                        add(findings, "apk.runtime_unnamed", abi, f"{info.filename} liegt im Paket, --runtime-file "
                                                                  "nennt sie nicht (Lizenzseite und Quellangebot "
                                                                  "nennten sie nicht)")
                continue
            for abi in abis:
                items = libs.get((abi, name), [])
                if not items:
                    add(findings, "apk.runtime_missing", abi, f"{name} fehlt für {abi} (das Programm {engine} lädt sie "
                                                              "zur Laufzeit aus seinem Ordner)")
                if len(items) > 1:
                    add(findings, "apk.runtime_duplicate", abi,
                        f"{len(items)} Einträge {name} für {abi}: {', '.join(item.filename for item in items)}")
                for info in items:
                    data = archive.read(info)
                    digest = hashlib.sha256(data).hexdigest()
                    try:
                        found = elf.problems(elf.parse(data[:1 << 20]), ABIS.get(abi, {}).get("machine"), interp=None)
                    except elf.ElfError as error:
                        found = [("elf_type", f"{error}")]
                    for suffix, message in found:
                        add(findings, f"apk.runtime_{suffix}", abi, f"{info.filename}: {message}")
                    same = runtime.matches(pin, name, info.file_size, digest)
                    if same and same[1] == abi:
                        chosen = same[0]
                        lines.append(f"{info.filename}: Wahl {chosen} des Pins, byte-gleich")
                    else:
                        chosen = _by_version(runtime, pin, name, abi, info, data, lines, hints, findings, release, add)
                    choices[f"{abi}/{name}"] = chosen
                    if wanted and runtime.known_choice(pin, name, wanted) and chosen != wanted:
                        add(findings, "apk.runtime_choice", abi,
                            f"{info.filename}: verlangt ist die Wahl {wanted} (--runtime-choice), im Paket liegt "
                            f"{chosen or 'keine erkannte Wahl'}: Lizenzseite und Quellangebot passten nicht dazu")
        for name in runtime.names(pin, "model"):
            want = runtime.entry(pin, name)
            items = [info for info in infos if info.filename.rsplit("/", 1)[-1] == name and not LIB.match(info.filename)
                     and not info.is_dir()]
            if shipped is not None and name not in shipped:
                for info in items:
                    add(findings, "apk.runtime_unnamed", None, f"{info.filename} liegt im Paket, --runtime-file nennt "
                                                               "das Modell nicht (Lizenzseite und Quellangebot nennten "
                                                               "es nicht)")
                continue
            if not items:
                add(hints, "apk.model_absent", None, f"{name} liegt nicht im Paket (aus einem Asset-Pack, einem "
                                                     "Download oder vergessen?)")
            for info in items:
                if info.compress_type != zipfile.ZIP_STORED:
                    if kind == "apk":
                        add(findings, "apk.model_compressed", None,
                            f"{info.filename} liegt komprimiert im Paket: das Programm liest das Modell mit Versatz "
                            "aus der Datei (noCompress für die Endung setzen)")
                    else:
                        add(hints, "apk.model_compression_unchecked", None,
                            f"{info.filename}: am App-Bundle nicht prüfbar, ob Play die Datei unkomprimiert ausliefert; "
                            "ein APK aus bundletool prüfen")
                digest, _head = _read(archive, info, head=0)
                if info.file_size != want["size"] or digest != want["sha256"]:
                    add(findings, "apk.model_hash", None, f"{info.filename}: {info.file_size} B, sha256 {digest[:16]}…; "
                                                          f"Pin {want['size']} B, {want['sha256'][:16]}…")
                else:
                    lines.append(f"{info.filename}: Modell {name} wie im Pin"
                                 + (", unkomprimiert" if info.compress_type == zipfile.ZIP_STORED else ""))
    return {"findings": findings, "hints": hints, "lines": lines, "choices": choices}


def _by_version(runtime, pin, name, abi, info, data, lines, hints, findings, release, add):
    """Die Wahl einer Bibliothek, die keiner Wahl byte-gleich ist, an ihrem Versionsnamen (``versionSymbol``)."""
    symbols = runtime.version_symbols(pin, name)
    if not symbols:
        add(hints, "apk.runtime_unknown", abi,
            f"{info.filename} ({info.file_size} B) ist keiner Wahl des Pins byte-gleich (im App-Bundle strippt Gradle "
            "sie); ob die Fassung passt, zeigt der Gerätetest (der Pin nennt kein versionSymbol)")
        return None
    try:
        defined = elf.version_definitions(io.BytesIO(data))
    except elf.ElfError as error:
        defined = []
        add(hints, "apk.runtime_unknown", abi, f"{info.filename}: Versionsnamen nicht lesbar ({error})")
    found = runtime.by_version(pin, name, abi, defined)
    if len(found) == 1:
        # Der Versionsname sagt nur, welche Fassung die Bibliothek ist, nicht, aus welchem Bau sie stammt
        picked = runtime.choice(pin, name, found[0])
        lines.append(f"{info.filename}: Fassung {picked['version']} (Versionsname {picked['versionSymbol']}) passt "
                     f"zur Wahl {found[0]} des Pins; nicht byte-gleich (etwa gestrippt): erkannt ist nur die Fassung, "
                     "nicht die Herkunft des Baus")
        return found[0]
    add(findings if release else hints, "apk.runtime_version", abi,
        f"{info.filename} ({info.file_size} B): " + (f"mehrere Wahlen passen ({', '.join(found)})" if found else
                                                    "keine Wahl des Pins passt")
        + f"; Versionsnamen der Datei: {', '.join(defined) or '–'}, im Pin: {', '.join(symbols)}. Für eine andere "
          "Fassung gelten Lizenzseite und Quellangebot des Pins nicht (eigene Wahl im Pin anlegen)")
    return None
