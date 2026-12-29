# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Baubeleg schreiben, lesen, prüfen; Stempel je ABI; Import aus einem versions.json (nur lesend)

import hashlib
import json
import re
from pathlib import Path

from . import datatree, elf, patches, pins, proc
from .errors import ARGS, FINDING, EsError
from .fsutil import read_json, same_path, sha256_file
from .toolchain import ABIS

FORMAT = 1
# Was zum Rezept gehört (neben common/ und dem Ordner der Engine) und damit in die Kennung ``recipe.files``; out/,
# records/ und tests/ der Engine nicht
RECIPE_TOP = ("es.py", "LICENSE", "REUSE.toml")
# Was zusätzlich ins Quellpaket geht, aber nicht in die Kennung: Doku ohne Einfluss auf Bau und Paket. Eine neue
# Engine bekommt eine Zeile im README; die Belege der anderen Engines bleiben dadurch gültig
BUNDLE_DOCS = ("README.md",)
# Unterordner einer Engine, die weder in die Kennung noch ins Quellpaket gehen
ENGINE_SKIPPED = ("out", "tests")


def stamp_file(work, engine, abi):
    return Path(work) / engine / abi / "stamp.json"


def read_stamp(path):
    try:
        stamp = read_json(path)
    except (OSError, ValueError):
        return None
    return stamp if isinstance(stamp, dict) else None


def stamp_ok(stamp, key, sha=None):
    """Der Stempel gehört zum aktuellen Pin und Rezept (und, mit sha, genau zu dieser Datei)."""
    return bool(stamp) and stamp.get("key") == key and (sha is None or stamp.get("sha256") == sha)


def data_stamp_file(work, engine):
    return Path(work) / engine / "data-stamp.json"


def data_key(recipe):
    """Woraus die Laufzeitdaten entstehen: Quelle, Patches, Auswahl im Pin (für den Stempel der Daten)."""
    pin = recipe.pin
    key = {"engine": recipe.name, "source": pins.stamp_source(pin), "patches": patches.fingerprint(pin),
           "data": {name: value for name, value in pin["data"].items() if name != "origin"}}
    return json.loads(json.dumps(key))


def recipe_paths(engine, docs=False):
    return [*RECIPE_TOP, *(BUNDLE_DOCS if docs else ()), "common", engine]


def skipped(path, engine, records=True):
    """path (relativ, mit /) gehört nicht zum Rezept: <engine>/out/, <engine>/tests/ und, mit records,
    <engine>/records/."""
    folders = (*ENGINE_SKIPPED, "records") if records else ENGINE_SKIPPED
    return any(path.startswith(f"{engine}/{folder}/") for folder in folders)


def _git(root):
    return ["git", "--no-optional-locks", "-C", str(root)]


def tracked_files(root, engine, docs=False):
    """Die Rezept-Dateien am HEAD von engine-sources (ohne <engine>/out/ und <engine>/tests/), als [(Pfad, Modus,
    Blob)]; mit docs auch README.md (fürs Quellpaket). None ohne eigenes Git."""
    root = Path(root)
    top = proc.run([*_git(root), "rev-parse", "--show-toplevel"], check=False, env=proc.git_env())
    if top.returncode != 0 or not top.stdout.strip() or not same_path(top.stdout.strip(), root):
        return None                                 # kein eigenes Git (z. B. ein Ordner in einem anderen Repo)
    listing = proc.run([*_git(root), "ls-tree", "-r", "-z", "--full-tree", "HEAD", "--", *recipe_paths(engine, docs)],
                       check=False, env=proc.git_env())
    if listing.returncode != 0:
        return None
    files = []
    for item in listing.stdout.split("\0"):
        if not item:
            continue
        meta, _, path = item.partition("\t")
        mode, _kind, blob = meta.split(" ")
        if not skipped(path, engine, records=False):
            files.append((path, mode, blob))
    return files


def recipe_state(root, engine):
    """Stand des Rezepts (es.py, LICENSE, REUSE.toml, common/, <engine>/ ohne out/, records/ und tests/).

    - ``commit``: HEAD von engine-sources, nur zur Auskunft;
    - ``dirty``: nicht committete Änderungen an diesen Dateien oder am README.md (auch neue Dateien): Was ins
      Quellpaket geht, muss committet sein;
    - ``files``: sha256 über Pfad, Modus und Blob-Id jeder dieser Dateien am HEAD. Das ist die Kennung, gegen die
      ``source-bundle --release`` prüft: Ein späterer Commit, der nur einen Beleg unter records/ hinzufügt, ändert
      sie nicht, ebenso wenig ein committetes README.md (etwa die Zeile einer neuen Engine) oder die Tests einer
      Engine.

    Liest Git nur (--no-optional-locks, ohne GIT_DIR und ähnliche Umlenkungen)."""
    files = tracked_files(root, engine)
    if files is None:
        return {"commit": None, "dirty": True, "files": None}
    git = _git(root)
    head = proc.run([*git, "rev-parse", "--verify", "--quiet", "HEAD"], check=False, env=proc.git_env())
    if head.returncode != 0:
        return {"commit": None, "dirty": True, "files": None}
    status = proc.run([*git, "status", "--porcelain=v1", "--untracked-files=all", "--", *recipe_paths(engine, True),
                       *(f":(exclude){engine}/{folder}" for folder in (*ENGINE_SKIPPED, "records"))],
                      check=False, env=proc.git_env())
    dirty = status.returncode != 0 or bool(status.stdout.strip())
    lines = "".join(f"{mode} {blob} {path}\n" for path, mode, blob in sorted(files)
                    if not skipped(path, engine))
    return {"commit": head.stdout.strip(), "dirty": dirty,
            "files": "sha256:" + hashlib.sha256(lines.encode("utf-8")).hexdigest()}


def _flags_text(flags):
    return {key: " ".join(value) if isinstance(value, list) else value for key, value in flags.items()}


def _single(values, what):
    values = {value for value in values if value}
    if len(values) > 1:
        raise EsError("record.stale", f"die Stempel nennen verschiedene Werte für {what}: {sorted(values)}", FINDING)
    return next(iter(values), None)


def data_section(recipe, folder, work):
    """Der Abschnitt ``data`` aus den gebauten Laufzeitdaten; record.stale, wenn sie nicht zu Pin, Stempel und
    Verzeichnis passen."""
    directory = datatree.data_dir(recipe.pin)
    path = datatree.index_path(folder, directory)
    try:
        index = datatree.read_index(path)
    except EsError as error:
        raise EsError("record.stale", f"{error.message}", FINDING) from None
    stamp = read_stamp(data_stamp_file(work, recipe.name))
    found = datatree.problems(folder, index)
    if index["engine"] != recipe.name or not stamp or stamp.get("key") != data_key(recipe) \
            or stamp.get("version") != index["version"] or found:
        raise EsError("record.stale", f"{path}: die Laufzeitdaten passen nicht zum aktuellen Pin und Rezept"
                      + (f" ({', '.join(found[:3])})" if found else "") + "; neu bauen", FINDING)
    return datatree.summary(index, path.read_bytes().decode("utf-8"))


def build_record(recipe, from_dir, work, state, data_dir=None):
    """Baubeleg aus den Programmen in from_dir und ihren Stempeln unter work.

    Jedes lib<binary>.so in from_dir muss zu einem Stempel des aktuellen Pins und Rezepts passen, sonst
    record.stale: so kommt kein alter Bau einer ABI still mit. data_dir: Ordner der Laufzeitdaten (nur, wenn der Pin
    welche nennt)."""
    pin = recipe.pin
    binary = recipe.binary
    from_dir = Path(from_dir)
    found = [abi for abi in ABIS if (from_dir / abi / f"lib{binary}.so").is_file()]
    if not found:
        raise EsError("record.stale", f"kein lib{binary}.so unter {from_dir}", FINDING)
    abis, stale, clang, host, reproduces = {}, [], [], [], []
    for abi in found:
        path = from_dir / abi / f"lib{binary}.so"
        digest = sha256_file(path)
        stamp = read_stamp(stamp_file(work, recipe.name, abi))
        if not stamp_ok(stamp, recipe.stamp_key(abi), digest):
            stale.append(abi)
            continue
        info = elf.read(path)
        abis[abi] = {"path": f"lib/{abi}/lib{binary}.so", "size": path.stat().st_size, "sha256": digest,
                     "elf": {**elf.summary(info), "needed": elf.needed(path)},
                     "flags": _flags_text(recipe.flags(abi))}
        built = stamp.get("built", {})
        clang.append(built.get("clang"))
        host.append(built.get("host"))
        reference = stamp.get("reference") or {}
        if reference.get("equal"):
            abis[abi]["reproduces"] = reference.get("name")
            reproduces.append(reference.get("name"))
        else:
            reproduces.append(None)
    if stale:
        raise EsError("record.stale",
                      f"{', '.join(stale)}: lib{binary}.so in {from_dir} passt zu keinem Stempel des aktuellen Pins "
                      "und Rezepts (alter Bau?); neu bauen oder die Datei entfernen", FINDING)
    record = {
        "format": FORMAT, "engine": recipe.name, "binary": binary, "licence": pin["licence"],
        "source": pins.record_source(pin),
        "nets": {name: {"size": meta["size"], "sha256": meta["sha256"], "licence": meta["licence"]}
                 for name, meta in pin.get("nets", {}).items()},
        "toolchain": {"ndk": pin["toolchain"]["ndk"], "clang": _single(clang, "clang"),
                      "api": pin["toolchain"]["api"], "host": _single(host, "host")},
        "recipe": state,
        "abis": abis,
    }
    for tool, want in (("cmake", pins.cmake_version(pin)), ("go", pins.go_version(pin))):
        if want:
            record["toolchain"][tool] = want
    if pin.get("patches"):
        record["patches"] = [{key: patch[key] for key in ("file", "sha256", "newline", "licence", "date")}
                             for patch in pin["patches"]]
        record["patchedTree"] = patches.patched_tree(work, recipe)
    if pin.get("modules"):
        record["modules"] = [{key: module[key] for key in ("path", "version", "h1", "goModH1", "sha256")}
                             for module in pin["modules"]]
    if pin.get("needed"):
        record["needed"] = list(pin["needed"])
    if pins.dataset(pin):
        record["dataset"] = pins.dataset(pin)
    if pin.get("data"):
        record["data"] = data_section(recipe, data_dir, work)
    if reproduces and len(set(reproduces)) == 1 and reproduces[0]:
        record["reproduces"] = reproduces[0]
    return record


def keep_smoke(record, old, pin=None, names=None):
    """Übernimmt Rauchtest-Ergebnisse eines alten Belegs für ABIs mit unveränderter Datei, und nur, wenn auch
    Datensatz und Laufzeitdaten (``data.version``) gleich sind: Ein Wechsel des Datensatzes lässt das Programm oft
    byte-gleich, getestet war es aber mit anderen Daten.

    Ebenso die Laufzeitdateien, wenn pin gegeben ist: names sind die Namen, die der Rauchtest des
    Rezepts heute mit aufs Gerät lädt (``smoke.runtime``; fehlt: keine). Ein Ergebnis wird nur übernommen, wenn es unter
    ``runtime`` genau diese Namen nennt und jede sha256 darin noch zum Pin passt (Modell: seine sha256; Bibliothek: die
    einer Wahl für diese ABI). Ein Ergebnis ohne ``runtime``, während das Rezept Laufzeitdateien nennt, oder mit anderen
    Namen fällt weg: Getestet war ein anderer Aufbau. Ohne pin wird das nicht
    geprüft."""
    from . import runtime
    smoke = {}
    old = old if isinstance(old, dict) else {}
    same_data = (old.get("data") or {}).get("version") == (record.get("data") or {}).get("version")
    if old.get("dataset") != record.get("dataset") or not same_data:
        return record
    wanted = set(names or ())
    for abi, result in (old.get("smoke") or {}).items():
        tested = result.get("runtime") if isinstance(result, dict) else None
        if pin is not None and (tested or wanted):
            if not isinstance(tested, dict) or set(tested) != wanted \
                    or not runtime.tested_as_pinned(pin, abi, tested):
                continue
        if abi in record["abis"] and (old.get("abis") or {}).get(abi, {}).get("sha256") == \
                record["abis"][abi]["sha256"]:
            smoke[abi] = result
    if smoke:
        record["smoke"] = smoke
    return record


def load_reference(path, engine):
    """(Name, {abi: {sha256, size}}) aus einem Baubeleg oder einem versions.json (Format mit "engines")."""
    path = Path(path)
    try:
        data = read_json(path)
    except (OSError, ValueError) as error:
        raise EsError("args.reference", f"Referenz nicht lesbar: {path}: {error}", ARGS) from None
    if not isinstance(data, dict):
        raise EsError("args.reference", f"{path.name}: kein JSON-Objekt", ARGS)
    if "engines" in data:
        data = (data.get("engines") or {}).get(engine)
        if not isinstance(data, dict):
            raise EsError("args.reference", f"{path.name} hat keinen Eintrag {engine!r}", ARGS)
    abis = data.get("abis")
    if not isinstance(abis, dict):
        raise EsError("args.reference", f"{path.name}: kein Abschnitt 'abis'", ARGS)
    return path.name, {abi: {"sha256": item.get("sha256"), "size": item.get("size")} for abi, item in abis.items()
                       if isinstance(item, dict)}


def _imported_source(pin, source):
    if pins.kind(pin) == "zip":
        same = source.get("sha256") == pin["source"]["sha256"]
        return {"kind": "zip", "url": source.get("url"), "ref": source.get("ref"), "sha256": source.get("sha256"),
                "tree": pin["source"]["tree"] if same else None, "date": pin["source"]["date"] if same else None}
    return {"url": source.get("url"), "ref": source.get("ref"), "commit": source.get("commit"),
            "date": source.get("date"),
            "tree": pin["source"]["tree"] if source.get("commit") == pin["source"]["commit"] else None}


def import_versions(path, recipe):
    """Beleg aus dem Eintrag der Engine in einem versions.json (nur lesend). Der Pfad der Handshake-Datei und
    alles andere, was auf eine App zeigt, bleibt weg."""
    path = Path(path)
    try:
        data = read_json(path)
    except (OSError, ValueError) as error:
        raise EsError("args.import", f"--import nicht lesbar: {path}: {error}", ARGS) from None
    entry = (data.get("engines") or {}).get(recipe.name) if isinstance(data, dict) else None
    if not isinstance(entry, dict):
        raise EsError("args.import", f"{path.name} hat keinen Eintrag {recipe.name!r}", ARGS)
    pin = recipe.pin
    source = entry.get("source", {})
    toolchain = data.get("toolchain", {})
    record = {
        "format": FORMAT, "engine": recipe.name, "binary": entry.get("binary"), "licence": pin["licence"],
        "source": _imported_source(pin, source),
        "nets": {name: {"size": meta.get("size"), "sha256": meta.get("sha256"),
                        "licence": pin.get("nets", {}).get(name, {}).get("licence")}
                 for name, meta in source.get("nets", {}).items()},
        "toolchain": {"ndk": toolchain.get("ndk"), "clang": toolchain.get("clang"), "api": toolchain.get("api"),
                      "host": None},
        "recipe": {"commit": None, "dirty": None, "files": None},
        "imported": {"from": path.name, "licence_there": entry.get("licence")},
        "abis": {},
    }
    for abi, item in entry.get("abis", {}).items():
        record["abis"][abi] = {"path": f"lib/{abi}/lib{entry.get('binary')}.so", "size": item.get("size"),
                               "sha256": item.get("sha256"),
                               "elf": {**{key: item.get("elf", {}).get(key) for key in ("type", "machine", "interp")},
                                       "align": None},
                               "flags": item.get("flags", {})}
    if isinstance(entry.get("patches"), dict):
        record["patches"] = [{"file": name, "sha256": digest} for name, digest in sorted(entry["patches"].items())]
    if isinstance(entry.get("data"), dict):
        record["data"] = {key: entry["data"].get(key) for key in ("files", "size")}
    smoke = {}
    for abi, item in entry.get("smoke", {}).items():
        smoke[abi] = {key: item.get(key) for key in ("device", "ok", "id", "bestmove", "exit", "seconds", "searches",
                                                      "skipped")
                      if key in item}
    if smoke:
        record["smoke"] = smoke
    if "handshake" in entry:
        record["handshake"] = {key: value for key, value in entry["handshake"].items() if key != "file"}
    return record


# ---------------------------------------------------------------------------- Baubeleg eines fremden Werkzeugs

HEX40 = re.compile(r"[0-9a-f]{40}")
HEX64 = re.compile(r"[0-9a-f]{64}")
STATE_KEYS = ("commit", "tree", "dirty", "changed_files")


def upstream_state(data):
    """Der Stand der Quellen in einem fremden Baubeleg: ``commit``, ``tree``, ``dirty``, wahlweise ``changed_files``;
    oben im Beleg oder im Objekt ``git`` (so schreibt es etwa ein Bauskript des Programms: ``"git": {"commit",
    "tree", "dirty", "changed_files"}``, ohne Git dazu ``"note"``). Liefert (Stand, Formfehler); steht ein Wert an
    beiden Orten, muss er gleich sein."""
    nested = data.get("git", {})
    if not isinstance(nested, dict):
        return dict.fromkeys(STATE_KEYS), ["git: Objekt {commit, tree, dirty} verlangt"]
    state, found = {}, []
    for key in STATE_KEYS:
        if key in data and key in nested and data[key] != nested[key]:
            found.append(f"{key}: oben und unter git verschieden")
        state[key] = data[key] if key in data else nested.get(key)
    note = nested.get("note")
    why = f" (git.note: {note[:200]})" if isinstance(note, str) and note.strip() else ""
    for key in ("commit", "tree"):
        if not HEX40.fullmatch(str(state[key])):
            found.append(f"{key}: 40 Stellen hex verlangt, oben oder unter git (Stand der Quellen, aus dem gebaut "
                         f"wurde){why}")
    if not isinstance(state["dirty"], bool):
        found.append("dirty: true oder false verlangt (nicht committete Änderungen im Baum beim Bau)")
    changed = state["changed_files"]
    if changed is not None and (not isinstance(changed, int) or isinstance(changed, bool) or changed < 0):
        found.append("changed_files: ganze Zahl ab 0 verlangt (geänderte versionierte Dateien beim Bau)")
    return state, found


def _upstream_fields(data, name, binary):
    """Prüft die Form eines fremden Baubelegs (Beispiel: tests/fixtures/upstream_build_record.json); liefert die
    Fehler (leer: gut)."""
    found = []
    if not isinstance(data, dict):
        return ["kein JSON-Objekt"]
    if data.get("format", 1) != 1:
        found.append(f"format {data.get('format')!r} (bekannt: 1)")
    if not isinstance(data.get("tool"), str) or not data["tool"].strip():
        found.append("tool fehlt (Name des Werkzeugs, das gebaut hat)")
    if not isinstance(data.get("ndk", data.get("ndk_revision")), str):
        found.append("ndk fehlt (Version des NDK, auch als ndk_revision)")
    found += upstream_state(data)[1]
    flags = data.get("flags")
    if not isinstance(flags, dict) or not all(isinstance(value, str) or (isinstance(value, list) and all(
            isinstance(part, str) for part in value)) for value in flags.values()):
        found.append("flags: Objekt {Name: Liste von Texten oder Text} verlangt")
    abis = data.get("abis")
    if not isinstance(abis, dict) or not abis:
        return found + ["abis: Objekt {ABI: {size, sha256, …}} verlangt"]
    for abi, item in abis.items():
        if abi not in ABIS:
            found.append(f"abis[{abi}]: unbekannte ABI (bekannt: {', '.join(ABIS)})")
        elif not isinstance(item, dict) or not isinstance(item.get("size"), int) or isinstance(item.get("size"), bool) \
                or item["size"] <= 0 or not HEX64.fullmatch(str(item.get("sha256"))):
            found.append(f"abis[{abi}]: size (größer 0) und sha256 verlangt")
        elif "path" in item and str(item["path"]).replace("\\", "/").rsplit("/", 1)[-1] != f"lib{binary}.so":
            found.append(f"abis[{abi}].path {item['path']!r}: verlangt ist lib{binary}.so")
    return [f"{name}: {problem}" for problem in found]


def _local_flags(flags):
    """Flags eines fremden Belegs, die einen absoluten Pfad enthalten, auch hinter einer Option (``-I/…``,
    ``--sysroot=C:/…``, ``-Wl,-rpath,/…``): Sie gehören nicht in einen Beleg im Repo."""
    found = []
    for value in flags.values():
        for token in value if isinstance(value, list) else str(value).split():
            pieces = re.split(r"[=,]", str(token))
            if any(ABSOLUTE.search(piece) or (piece.startswith("-") and ABSOLUTE.search(piece[2:]))
                   for piece in pieces):
                found.append(str(token))
    return found


def _upstream_elf(abi, item):
    """Die ELF-Angaben eines fremden Belegs in der Form des Baubelegs; was fehlt, ist None. Eine Maschine als Name
    (etwa ``aarch64``, der erste Teil des Tripels der ABI) wird zur Nummer, wie elf.parse sie liefert."""
    machine = item.get("machine")
    if machine == ABIS[abi]["triple"].split("-")[0]:
        machine = ABIS[abi]["machine"]
    aligns = item.get("p_align")
    align = item.get("align", min(aligns) if isinstance(aligns, list) and aligns else None)
    return {"type": item.get("type"), "machine": machine, "interp": item.get("interpreter", item.get("interp")),
            "align": align, "needed": item.get("needed")}


def import_upstream(path, recipe):
    """Referenz-Beleg (``<stand>-imported.json``, Format wie ``import_versions``) aus dem Baubeleg eines Werkzeugs des
    Programms selbst, etwa dessen eigenem Bauskript für Android (Beispiel:
    tests/fixtures/upstream_build_record.json). Nur lesend.

    - Form falsch oder nicht lesbar: ``args.import`` (2); der Stand (``commit``, ``tree``, ``dirty``) oben oder im
      Objekt ``git`` (``upstream_state``);
    - ``dirty`` true oder ``changed_files`` über 0 (gebaut aus einem Baum mit nicht committeten Änderungen):
      ``import.dirty`` (1);
    - ``commit`` nicht der Commit des Pins: ``import.commit``; ``tree`` nicht der Tree des Pins: ``import.tree``;
      ``ndk``, ``clang``/``compiler``, ``api`` (soweit genannt) anders als im Pin: ``import.toolchain``; ``program``
      nicht der Programmname: ``import.program``; ein absoluter Pfad in ``flags``: ``record.private`` (alle 1). Bei
      einem Befund wird nichts geschrieben.

    ``source.commit`` und ``source.tree`` kommen aus dem Beleg (was gebaut wurde), nicht aus dem Pin; ``url``, ``ref``
    und ``date`` nennt nur der Pin (wo der geprüfte Commit liegt). Die sha256 der gelesenen Datei steht unter
    ``imported``. Nur für Git-Quellen (ein Archiv hat keinen Commit)."""
    path = Path(path)
    pin = recipe.pin
    try:
        raw = path.read_bytes()
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError) as error:
        raise EsError("args.import", f"Baubeleg nicht lesbar: {path}: {error}", ARGS) from None
    if pins.kind(pin) != "git":
        raise EsError("args.import", f"{recipe.name}: import-reference nur für Git-Quellen (der Pin nennt "
                                     f"{pins.kind(pin)})", ARGS)
    bad = _upstream_fields(data, path.name, recipe.binary)
    if bad:
        raise EsError("args.import", "; ".join(bad[:6]) + (" …" if len(bad) > 6 else ""), ARGS)
    ndk = data.get("ndk", data.get("ndk_revision"))
    clang = data.get("clang", data.get("compiler"))
    tools = pin["toolchain"]
    state = upstream_state(data)[0]
    findings = []
    if state["dirty"] or (state["changed_files"] or 0) > 0:
        count = "" if state["changed_files"] is None else f", changed_files {state['changed_files']}"
        findings.append(("import.dirty", "gebaut aus einem Baum mit nicht committeten Änderungen (dirty "
                                         f"{str(state['dirty']).lower()}{count}): keine Referenz"))
    if state["commit"] != pin["source"]["commit"]:
        findings.append(("import.commit", f"gebaut am Commit {state['commit']}, der Pin nennt "
                                          f"{pin['source']['commit']}"))
    if state["tree"] != pin["source"]["tree"]:
        findings.append(("import.tree", f"Tree {state['tree']}, der Pin nennt {pin['source']['tree']}"))
    for key, got, want in (("ndk", ndk, tools["ndk"]), ("clang", clang, tools["clang"]), ("api", data.get("api"),
                                                                                         tools["api"])):
        if got is not None and got != want:
            findings.append(("import.toolchain", f"{key} {got!r}, der Pin nennt {want!r}"))
    if data.get("program", recipe.binary) != recipe.binary:
        findings.append(("import.program", f"program {data['program']!r}, der Pin nennt {recipe.binary!r}"))
    local = _local_flags(data["flags"])
    if local:
        findings.append(("record.private", f"lokale Pfade in flags: {', '.join(local[:3])}"))
    if findings:
        raise EsError(findings[0][0], f"{path.name}: " + "; ".join(message for _code, message in findings),
                      FINDING)
    source = pin["source"]
    record = {
        "format": FORMAT, "engine": recipe.name, "binary": recipe.binary, "licence": pin["licence"],
        "source": {"url": source["url"], "ref": source["ref"], "commit": state["commit"], "date": source["date"],
                   "tree": state["tree"]},
        "nets": {},
        "toolchain": {"ndk": ndk, "clang": clang, "api": data.get("api"), "host": None},
        "recipe": {"commit": None, "dirty": None, "files": None},
        "imported": {"from": path.name, "licence_there": None, "sha256": hashlib.sha256(raw).hexdigest(),
                     "tool": data["tool"]},
        "abis": {abi: {"path": f"lib/{abi}/lib{recipe.binary}.so", "size": item["size"], "sha256": item["sha256"],
                       "elf": _upstream_elf(abi, item), "flags": _flags_text(data["flags"])}
                 for abi, item in sorted(data["abis"].items())},
    }
    if pin.get("needed"):
        record["needed"] = list(pin["needed"])
    return record


ABSOLUTE = re.compile(r"^(?:[A-Za-z]:[\\/]|/|\\\\)")
APP_PATH = re.compile(r"(?:^|[\\/])(?:apps|packages|handshakes)[\\/]")
EMULATOR = re.compile(r"\bemulator-\d+\b")


def problems(record, serials=()):
    """Was nicht in einen Beleg gehört: absolute Pfade, App-Pfade, Seriennummern von Geräten.

    Seriennummern: jede Emulator-Kennung (``emulator-<port>``) und genau die bekannten Nummern (``--device`` und
    die Einträge der Erlaubnisliste). Ein Muster für beliebige Nummern gibt es nicht mehr: Es traf Gerätemodelle
    wie ``22081212UG``."""
    found = []
    serials = [serial for serial in serials if serial and len(serial) >= 4]

    def walk(value, where):
        if isinstance(value, dict):
            for key, item in value.items():
                if key != "interp":
                    walk(item, f"{where}.{key}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, f"{where}[{index}]")
        elif isinstance(value, str) and not value.startswith(("http://", "https://")):
            if ABSOLUTE.search(value):
                found.append(f"{where}: absoluter Pfad {value!r}")
            if APP_PATH.search(value):
                found.append(f"{where}: Pfad einer App {value!r}")
            if EMULATOR.search(value) or any(serial in value for serial in serials):
                found.append(f"{where}: enthält eine Seriennummer {value!r}")

    walk(record, "record")
    return found


def dumps(record):
    return json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
