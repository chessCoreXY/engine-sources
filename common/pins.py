# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: was im Pin steht: Quellart, Kennung der Quelle, Patches, Module, Daten, NEEDED; Prüfung des Schemas

"""Das Schema von ``pin.json`` (Beispiele: die ``pin.json`` der Engines in diesem Repo).

Quellarten (``source.kind``): ``git`` (Vorgabe; ``refKind`` ``tag`` oder ``commit``) und ``zip`` (ein Archiv mit fester
sha256 und einem Wurzelordner). Datensätze (``dataset`` und ``datasets``): wahlweise Auswahlen, die Weglassen,
gepatchten Baum, Herkunft der Daten und Lizenzeinträge gemeinsam umschalten; ``with_dataset`` setzt die gewählte beim
Laden ein.
Alles, was hier steht, sind reine Funktionen über dem geladenen Pin.
"""

import copy
import re
import urllib.parse
from pathlib import Path, PurePosixPath

from . import companions, elf, runtime
from .errors import SOURCE, EsError
from .toolchain import ABIS

KINDS = ("git", "zip")
REF_KINDS = ("tag", "commit")
NEWLINES = ("lf", "crlf")
COMPONENT_KINDS = ("copyleft", "permissive", "free")
PROGRAM_KINDS = ("copyleft", "permissive")
HEX40 = re.compile(r"[0-9a-f]{40}")
HEX64 = re.compile(r"[0-9a-f]{64}")
TREE64 = re.compile(r"sha256:[0-9a-f]{64}")
H1 = re.compile(r"h1:[A-Za-z0-9+/]{43}=")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
# Felder eines Datensatzes; die ersten drei ersetzen die gleichnamigen Felder in ``source``
OMIT_KEYS = ("exclude", "keptTree", "excludeNote")
DATASET_KEYS = ("note", *OMIT_KEYS, "patchedTree", "origin", "withoutComponents")


def kind(pin):
    return pin["source"].get("kind", "git")


def ref_kind(pin):
    return pin["source"].get("refKind", "tag")


def archive_name(pin):
    """Dateiname des Archivs (Quellart zip) in Cache und Speicher."""
    source = pin["source"]
    return source.get("archive") or source["url"].rsplit("/", 1)[-1]


def identity(source):
    """Was den Stand der Quellen eindeutig macht: der Commit, bei einem Archiv seine sha256."""
    source = source or {}
    if source.get("kind", "git") == "zip":
        return f"sha256:{source.get('sha256')}"
    return source.get("commit")


def short_id(pin):
    """Acht Stellen der Kennung, für Meldungen und Dateinamen."""
    return identity(pin["source"]).removeprefix("sha256:")[:8]


def same_source(record, pin):
    """Der Beleg gehört zum Stand des Pins."""
    source = (record or {}).get("source") if isinstance(record, dict) else None
    if not isinstance(source, dict) or identity(source) != identity(pin["source"]):
        return False
    return "imported" in record or source.get("keptTree") == pin["source"].get("keptTree")


def omitted(pin):
    """Muster der Dateien, die aus der Quelle weggelassen werden (omit.py)."""
    return pin["source"].get("exclude") or []


def built_tree(pin):
    """Prüfsumme des Baums im Speicher: der ganze, nach dem Weglassen der Rest."""
    return pin["source"]["keptTree"] if omitted(pin) else pin["source"]["tree"]


def _omitted(pin):
    return {key: pin["source"][key] for key in ("exclude", "keptTree")} if omitted(pin) else {}


def stamp_source(pin):
    """Die Quelle im Stempel-Schlüssel."""
    source = pin["source"]
    if kind(pin) == "zip":
        return {**{key: source[key] for key in ("kind", "url", "ref", "sha256", "root", "tree")}, **_omitted(pin)}
    return {**{key: source[key] for key in ("url", "ref", "commit", "tree")}, **_omitted(pin)}


def record_source(pin):
    """Die Quelle im Baubeleg."""
    source = pin["source"]
    if kind(pin) == "zip":
        return {**stamp_source(pin), "archive": archive_name(pin), "size": source["size"], "date": source["date"]}
    return {**{key: source[key] for key in ("url", "ref", "commit", "date", "tree")}, **_omitted(pin)}


def label(pin):
    """Der Stand für Dateinamen: Tag bzw. Version; bei einem Commit ohne Tag sein Datum."""
    source = pin["source"]
    text = source["date"] if kind(pin) == "git" and ref_kind(pin) == "commit" else source["ref"]
    return re.sub(r"[^A-Za-z0-9._+-]+", "-", text)


def needed_allowed(pin):
    """(erlaubte NEEDED-Bibliotheken, ob der Pin sie ausdrücklich nennt)."""
    if pin.get("needed"):
        return tuple(pin["needed"]), True
    return elf.BIONIC, False


def go_version(pin):
    return (pin.get("toolchain") or {}).get("go")


def cmake_version(pin):
    return (pin.get("toolchain") or {}).get("cmake")


def is_program(comp):
    """Die Komponente ist ein eigenes Programm (nicht ein Teil oder Daten darin)."""
    return comp.get("kind") in PROGRAM_KINDS and not comp.get("embeddedIn")


def main_components(pin):
    return [comp for comp in pin.get("components") or [] if isinstance(comp, dict) and is_program(comp)]


def invalid_host(host):
    """Der Host liegt unter der Domain ``.invalid`` (RFC 2606: gibt es nie; Platzhalter bis zur Veröffentlichung)."""
    host = (host or "").lower().rstrip(".")
    return host == "invalid" or host.endswith(".invalid")


def placeholder(url):
    """Der Host der URL liegt unter ``.invalid``. Eine URL, die ``urlsplit`` nicht zerlegen kann (etwa
    ``https://[kaputt``), wirft ValueError: Wer einen Wert von außen prüft, macht daraus einen Aufruf-Fehler
    (``notice.check_release_values``: ``args.source_url``)."""
    return invalid_host(urllib.parse.urlsplit(url).hostname)


URL_START = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
# scp-Form von Git: [name@]host:pfad, ohne '//' nach dem Doppelpunkt (etwa git@example.invalid:repo.git)
SCP = re.compile(r"(?:[^@\s/:]+@)?(?P<host>[^@\s/:\[\]]+):(?!//)\S*")
WORD_EDGE = "()<>{}\"'`,;"


def url_hosts(text):
    """[(Wort, Host)] der Adressen in einem Text, je Wort: mit ``<schema>://`` (jedes Schema, auch ftp, ssh, git) über
    ``urlsplit`` (lässt sie sich nicht zerlegen, der Host von Hand: zwischen ``://`` und dem nächsten ``/``), sonst in
    der scp-Form von Git (``[name@]host:pfad``). Wirft nie."""
    found = []
    for word in str(text).split():
        word = word.strip(WORD_EDGE)
        start = URL_START.search(word)
        if start:
            url = word[start.start():]
            try:
                host = urllib.parse.urlsplit(url).hostname or ""
            except ValueError:
                host = url.split("://", 1)[1].split("/", 1)[0].rsplit("@", 1)[-1].strip("[]").split(":", 1)[0]
            found.append((url, host))
            continue
        match = SCP.fullmatch(word)
        if match:
            found.append((word, match["host"]))
    return found


def placeholder_urls(value, where="pin"):
    """[(Ort, Adresse)] aller Adressen im Pin (oder einem Teil davon), deren Host unter ``.invalid`` liegt: jedes
    Schema mit ``://`` und die scp-Form von Git, als ganzer Wert oder als Wort in einem Text (``url_hosts``). Früher
    nur Werte, die mit http(s):// beginnen; ftp://, ssh://, git:// und ``git@host.invalid:repo.git`` gingen so durch
    ``--release``."""
    found = []
    if isinstance(value, dict):
        for key, item in value.items():
            found += placeholder_urls(item, f"{where}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found += placeholder_urls(item, f"{where}[{index}]")
    elif isinstance(value, str):
        found += [(where, url) for url, host in url_hosts(value) if invalid_host(host)]
    return found


def relative(name):
    """name ist ein sicherer relativer Pfad mit / (kein '..', kein Laufwerk, kein '\\')."""
    if not isinstance(name, str) or not name or "\\" in name or ":" in name or "\0" in name:
        return False
    parts = name.split("/")
    return not PurePosixPath(name).is_absolute() and not {"", ".", ".."}.intersection(parts)


def dataset(pin):
    """Name des gewählten Datensatzes, oder None, wenn der Pin keine Datensätze kennt."""
    return pin.get("dataset") if isinstance(pin.get("dataset"), str) else None


def with_dataset(pin, engine=None):
    """Der Pin mit dem gewählten Datensatz (``dataset``) aus ``datasets`` eingesetzt; der Pin auf der Platte bleibt.

    - ``exclude``, ``keptTree``, ``excludeNote`` ersetzen die Felder in ``source`` (fehlen sie, gilt ``source``);
    - ``patchedTree`` und ``origin`` (dann ``data.origin``) ersetzen ihre Felder;
    - ``withoutComponents``: diese ids fallen aus ``components`` heraus.

    Ohne ``dataset`` und ``datasets`` kommt der Pin unverändert zurück. Ein unbekannter Name, ein Datensatz, der kein
    Objekt ist, oder eine unbekannte id in ``withoutComponents`` ist ``pin.invalid`` (4)."""
    if "dataset" not in pin and "datasets" not in pin:
        return pin
    where = f"{engine}: pin.json" if engine else "pin.json"
    sets, name = pin.get("datasets"), pin.get("dataset")
    if not isinstance(sets, dict) or not sets or not all(isinstance(item, dict) for item in sets.values()):
        raise EsError("pin.invalid", f"{where}: datasets: Objekt {{name: {{…}}}} verlangt (zusammen mit dataset)",
                      SOURCE)
    if not isinstance(name, str) or name not in sets:
        raise EsError("pin.invalid", f"{where}: dataset {name!r} gibt es nicht (vorhanden: "
                                     f"{', '.join(sorted(sets))})", SOURCE)
    chosen = sets[name]
    pin = copy.deepcopy(pin)
    if not isinstance(pin.get("source"), dict):
        return pin                                  # das meldet source_problems
    pin["source"].update({key: copy.deepcopy(chosen[key]) for key in OMIT_KEYS if key in chosen})
    if "patchedTree" in chosen:
        pin["patchedTree"] = chosen["patchedTree"]
    if "origin" in chosen and isinstance(pin.get("data"), dict):
        pin["data"]["origin"] = copy.deepcopy(chosen["origin"])
    drop = chosen.get("withoutComponents") or []
    ids = {comp.get("id") for comp in pin.get("components") or [] if isinstance(comp, dict)}
    if not isinstance(drop, list):
        drop = [drop]
    unknown = [item for item in drop if not isinstance(item, str) or item not in ids]
    if unknown:
        raise EsError("pin.invalid", f"{where}: datasets[{name}].withoutComponents: {unknown[0]!r} gibt es in "
                                     "components nicht", SOURCE)
    pin["components"] = [comp for comp in pin.get("components") or []
                         if not (isinstance(comp, dict) and comp.get("id") in drop)]
    return pin


# ---------------------------------------------------------------------------- Prüfung

def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _both(value):
    return isinstance(value, dict) and _text(value.get("de")) and _text(value.get("en"))


def source_problems(pin):
    source = pin.get("source")
    if not isinstance(source, dict):
        return ["source fehlt"]
    found = []
    what = source.get("kind", "git")
    if what not in KINDS:
        return [f"source.kind {what!r} (erlaubt: {', '.join(KINDS)})"]
    for key in ("url", "ref"):
        if not _text(source.get(key)):
            found.append(f"source.{key} fehlt")
    if not isinstance(source.get("date"), str) or not DAY.fullmatch(source["date"]):
        found.append("source.date fehlt oder ist kein JJJJ-MM-TT")
    if not isinstance(source.get("time"), int):
        found.append("source.time fehlt (Sekunden seit 1970: die Zeit des Quellpakets)")
    if what == "git":
        if source.get("refKind", "tag") not in REF_KINDS:
            found.append(f"source.refKind {source.get('refKind')!r} (erlaubt: {', '.join(REF_KINDS)})")
        for key in ("commit", "tree"):
            if not HEX40.fullmatch(str(source.get(key))):
                found.append(f"source.{key}: 40 Stellen hex verlangt")
    else:
        if not HEX64.fullmatch(str(source.get("sha256"))):
            found.append("source.sha256: 64 Stellen hex verlangt")
        if not TREE64.fullmatch(str(source.get("tree"))):
            found.append("source.tree: 'sha256:' und 64 Stellen hex verlangt")
        if not isinstance(source.get("size"), int):
            found.append("source.size fehlt")
        if not isinstance(source.get("root"), str) or (source["root"] and not relative(source["root"])):
            found.append("source.root fehlt (Wurzelordner im Archiv; leer: ohne)")
        if _text(source.get("url")) and not NAME.fullmatch(archive_name(pin)):
            found.append(f"Archivname {archive_name(pin)!r}: source.archive setzen")
    return found + _omit_problems(source, HEX40 if what == "git" else TREE64)


def _omit_problems(source, form, where="source"):
    if not any(key in source for key in OMIT_KEYS):
        return []
    found = []
    exclude = source.get("exclude")
    if not isinstance(exclude, list) or not exclude or not all(_text(item) for item in exclude):
        found.append(f"{where}.exclude: Liste von Mustern verlangt")
    if not form.fullmatch(str(source.get("keptTree"))):
        found.append(f"{where}.keptTree: Prüfsumme des Rests verlangt, in derselben Form wie source.tree")
    if not _both(source.get("excludeNote")):
        found.append(f"{where}.excludeNote: de und en verlangt (warum weggelassen)")
    return found


def dataset_problems(pin):
    """Datensätze: ``dataset`` und ``datasets`` zusammen; je Datensatz ``note`` und nur bekannte Felder."""
    if "dataset" not in pin and "datasets" not in pin:
        return []
    sets = pin.get("datasets")
    if not isinstance(sets, dict) or not sets:
        return ["datasets: Objekt {name: {…}} verlangt (zusammen mit dataset)"]
    found = []
    if not isinstance(pin.get("dataset"), str) or pin["dataset"] not in sets:
        found.append(f"dataset {pin.get('dataset')!r}: einer aus datasets verlangt ({', '.join(sorted(sets))})")
    form = TREE64 if isinstance(pin.get("source"), dict) and pin["source"].get("kind") == "zip" else HEX40
    for name, chosen in sets.items():
        where = f"datasets[{name}]"
        if not NAME.fullmatch(str(name)) or not isinstance(chosen, dict):
            found.append(f"{where}: Name aus Buchstaben, Ziffern und ._+- und ein Objekt verlangt")
            continue
        unknown = sorted(set(chosen) - set(DATASET_KEYS))
        if unknown:
            found.append(f"{where}: unbekanntes Feld {unknown[0]!r} (erlaubt: {', '.join(DATASET_KEYS)})")
        if not _both(chosen.get("note")):
            found.append(f"{where}.note: de und en verlangt (was der Datensatz enthält)")
        found += _omit_problems(chosen, form, where)
        if "patchedTree" in chosen and not TREE64.fullmatch(str(chosen["patchedTree"])):
            found.append(f"{where}.patchedTree: 'sha256:' und 64 Stellen hex verlangt")
        if "exclude" in chosen and pin.get("patchedTree") and "patchedTree" not in chosen:
            found.append(f"{where}.patchedTree fehlt (ein anderes exclude ändert den gepatchten Baum)")
        if "origin" in chosen and (not _both(chosen["origin"]) or not isinstance(pin.get("data"), dict)):
            found.append(f"{where}.origin: de und en verlangt, und nur mit data im Pin")
        drop = chosen.get("withoutComponents", [])
        if not isinstance(drop, list) or not all(_text(item) for item in drop):
            found.append(f"{where}.withoutComponents: Liste von ids verlangt")
    return found


def patch_problems(pin, folder=None):
    found = []
    patches = pin.get("patches") or []
    for index, patch in enumerate(patches):
        where = f"patches[{index}]"
        if not isinstance(patch, dict):
            found.append(f"{where}: Objekt mit file, sha256, newline, licence, note, date verlangt")
            continue
        if not relative(patch.get("file")):
            found.append(f"{where}.file fehlt oder ist kein relativer Pfad")
        elif folder is not None and not (Path(folder) / patch["file"]).is_file():
            found.append(f"{where}: {patch['file']} fehlt")
        if not HEX64.fullmatch(str(patch.get("sha256"))):
            found.append(f"{where}.sha256: 64 Stellen hex verlangt")
        if patch.get("newline") not in NEWLINES:
            found.append(f"{where}.newline: {' oder '.join(NEWLINES)} verlangt")
        if not _text(patch.get("licence")):
            found.append(f"{where}.licence fehlt")
        if not _both(patch.get("note")):
            found.append(f"{where}.note: de und en verlangt")
        if not DAY.fullmatch(str(patch.get("date"))):
            found.append(f"{where}.date: JJJJ-MM-TT verlangt")
    if pin.get("patchedTree") is not None and not TREE64.fullmatch(str(pin["patchedTree"])):
        found.append("patchedTree: 'sha256:' und 64 Stellen hex verlangt")
    return found


def module_problems(pin):
    found = []
    for index, module in enumerate(pin.get("modules") or []):
        where = f"modules[{index}]"
        if not isinstance(module, dict) or not _text(module.get("path")) or not _text(module.get("version")):
            found.append(f"{where}: path und version verlangt")
            continue
        if not relative(module["path"]) or not NAME.fullmatch(module["version"]):
            found.append(f"{where}: path oder version unzulässig")
        for key in ("h1", "goModH1"):
            if not H1.fullmatch(str(module.get(key))):
                found.append(f"{where}.{key}: Form h1:…= wie in go.sum verlangt")
        if not HEX64.fullmatch(str(module.get("sha256"))) or not isinstance(module.get("size"), int):
            found.append(f"{where}: sha256 und size der Zip-Datei verlangt")
    if pin.get("modules") and not go_version(pin):
        found.append("modules ohne toolchain.go")
    return found


def data_problems(pin):
    data = pin.get("data")
    if data is None:
        return []
    if not isinstance(data, dict):
        return ["data: Objekt verlangt"]
    found = []
    if not isinstance(data.get("dir"), str) or not NAME.fullmatch(data["dir"]):
        found.append("data.dir fehlt oder ist unzulässig (Buchstaben, Ziffern und ._+-)")
    folders = data.get("folders")
    if folders is not None and (not isinstance(folders, list) or not all(
            isinstance(item, dict) and relative(item.get("from")) and
            (item.get("to", "") == "" or relative(item["to"])) for item in folders)):
        found.append("data.folders: Liste aus {\"from\": ordner, \"to\": ordner} verlangt")
    exclude = data.get("exclude", [])
    if not isinstance(exclude, list) or not all(_text(item) for item in exclude):
        found.append("data.exclude: Liste von Mustern verlangt")
    if not _both(data.get("origin")):
        found.append("data.origin: de und en verlangt (woher die Daten kommen)")
    return found


def _also_under_problems(comp, where, folder=None):
    """``alsoUnder`` {spdx, licenceFile, licenceFileSha256}: ein freizügiges Programm steht als Ganzes vorsorglich
    auch unter dieser Lizenz (etwa weil ein Teil darin vielleicht unter der GPL steht). Nur an einem Programm mit
    ``kind`` ``permissive``; der Lizenztext liegt unter ``licenses/``."""
    if "alsoUnder" not in comp:
        return []
    also = comp["alsoUnder"]
    if not is_program(comp) or comp.get("kind") != "permissive":
        return [f"{where}.alsoUnder: nur an einem Programm mit kind permissive"]
    if not isinstance(also, dict) or not _text(also.get("spdx")) or not _text(also.get("licenceFile")) \
            or not HEX64.fullmatch(str(also.get("licenceFileSha256"))):
        return [f"{where}.alsoUnder: spdx, licenceFile und licenceFileSha256 (64 Hex-Zeichen) verlangt"]
    if folder is not None and not (Path(folder) / also["licenceFile"]).is_file():
        return [f"{where}.alsoUnder: {also['licenceFile']} fehlt"]
    return []


def component_problems(pin, folder=None):
    found, ids = [], set()
    for index, comp in enumerate(pin.get("components") or []):
        if not isinstance(comp, dict) or not _text(comp.get("id")):
            found.append(f"components[{index}]: id fehlt")
            continue
        where = f"components[{comp['id']}]"
        if comp["id"] in ids:
            found.append(f"{where}: doppelt")
        ids.add(comp["id"])
        for key in ("name", "spdx"):
            if not _text(comp.get(key)):
                found.append(f"{where}.{key} fehlt")
        if comp.get("kind") not in COMPONENT_KINDS:
            found.append(f"{where}.kind {comp.get('kind')!r} (erlaubt: {', '.join(COMPONENT_KINDS)})")
        if comp.get("licenceFile") and folder is not None and not (Path(folder) / comp["licenceFile"]).is_file():
            found.append(f"{where}: {comp['licenceFile']} fehlt")
        if is_program(comp) and comp.get("kind") == "permissive" and not comp.get("licenceFile"):
            found.append(f"{where}.licenceFile fehlt (MIT und BSD verlangen den Text samt Copyright-Zeile)")
        if is_program(comp) and not _both(comp.get("project")):
            found.append(f"{where}.project: de und en verlangt (für „nicht verbunden mit“)")
        if pin.get("patches") and is_program(comp) and not comp.get("modified"):
            found.append(f"{where}.modified muss true sein (der Pin nennt Patches)")
        for key in ("licenceName", "displayName"):
            if key in comp and not _both(comp[key]):
                found.append(f"{where}.{key}: de und en verlangt")
        if str(comp.get("spdx", "")).startswith("LicenseRef-") and "licenceName" not in comp:
            found.append(f"{where}.licenceName fehlt (eine eigene Kennung LicenseRef-… braucht ihren Namen, de und "
                         "en, für die Lizenzseite)")
        found += _also_under_problems(comp, where, folder)
        targets = comp.get("for", [])               # gilt nur für diese Wahlen oder Dateien
        if "for" in comp and (not isinstance(targets, list) or not targets or not all(
                target in runtime.choice_ids(pin) or target in runtime.entries(pin) for target in targets)):
            found.append(f"{where}.for: Liste von ids der Wahlen oder Namen der Dateien unter runtime verlangt")
    programs = {comp["id"]: comp for comp in main_components(pin) if _text(comp.get("id"))}
    for comp in pin.get("components") or []:
        if isinstance(comp, dict) and comp.get("embeddedIn") and comp["embeddedIn"] not in ids:
            found.append(f"components[{comp.get('id')}].embeddedIn {comp['embeddedIn']!r} gibt es nicht")
        same = comp.get("sameTermsAs") if isinstance(comp, dict) else None
        if same is not None and (is_program(comp) or same not in programs
                                 or programs[same].get("spdx") != comp.get("spdx")):
            found.append(f"components[{comp.get('id')}].sameTermsAs: id eines Programms im Pin mit derselben spdx "
                         "verlangt (und nur an einem Teil)")
    if not main_components(pin):
        found.append("components: kein Programm (kind copyleft oder permissive)")
    return found


def problems(pin, folder=None):
    """Alles, was am Pin nicht zum Schema passt (leer: gut)."""
    found = []
    for key in ("engine", "binary", "licence", "copying"):
        if not _text(pin.get(key)):
            found.append(f"{key} fehlt")
    if _text(pin.get("binary")) and not re.fullmatch(r"[a-z0-9][a-z0-9_.-]*", pin["binary"]):
        found.append(f"binary {pin['binary']!r}: nur Kleinbuchstaben, Ziffern und _.- (wird lib<binary>.so)")
    if folder is not None and pin.get("engine") != Path(folder).name:
        found.append(f"engine {pin.get('engine')!r} ist nicht der Ordnername {Path(folder).name!r}")
    tools = pin.get("toolchain")
    if not isinstance(tools, dict) or not _text(tools.get("ndk")) or not _text(tools.get("clang")) \
            or not isinstance(tools.get("api"), int):
        found.append("toolchain: ndk, clang und api verlangt")
    abis = pin.get("abis")
    if not isinstance(abis, list) or not abis or any(abi not in ABIS for abi in abis):
        found.append(f"abis: Liste aus {', '.join(ABIS)} verlangt")
    needed = pin.get("needed")
    if needed is not None and (not isinstance(needed, list) or not all(
            isinstance(name, str) and re.fullmatch(r"lib[A-Za-z0-9_+.-]+\.so", name) for name in needed)):
        found.append("needed: Liste aus lib<name>.so verlangt")
    for net, meta in (pin.get("nets") or {}).items():
        if not NAME.fullmatch(net):
            found.append(f"nets[{net}]: Name aus Buchstaben, Ziffern und ._+- verlangt (er wird ein Dateiname)")
        if not isinstance(meta, dict) or not HEX64.fullmatch(str(meta.get("sha256"))) \
                or not isinstance(meta.get("size"), int) or not _text(meta.get("url")) \
                or not _text(meta.get("licence")):
            found.append(f"nets[{net}]: url, size, sha256 und licence verlangt")
    return (found + source_problems(pin) + patch_problems(pin, folder) + module_problems(pin) + data_problems(pin)
            + dataset_problems(pin) + component_problems(pin, folder)
            + runtime.problems(pin) + companions.problems(pin))     # Laufzeitdateien, weitere Quellen


def require(found, what):
    if found:
        raise EsError("pin.invalid", f"{what}: " + "; ".join(found[:6]) + (" …" if len(found) > 6 else ""), SOURCE)
