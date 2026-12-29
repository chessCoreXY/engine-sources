# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Befehle (argparse), Rückgabecodes, Ausgabe als Text oder --json

"""Aufruf: ``python -I -B es.py <befehl> <engine> [optionen]``.

Stufe 1: doctor, build, record, import-reference, smoke, check-apk, data, libs, runtime. Stufe 2: source-bundle, notice.
check-apk, libs, source-bundle und notice nehmen mehrere Engines (``alle`` heißt: jede im Repo).

Ausgabe immer UTF-8 mit LF, auch wenn stdout eine Datei oder Pipe ist (unter Windows nähme Python sonst die
ANSI-Codepage, und ``-I`` schaltet PYTHONUTF8/PYTHONIOENCODING ab).
"""

import argparse
import json
import os
import platform
import re
import shutil
import sys
import time
import traceback
import zipfile
import zlib
from pathlib import Path

from . import (__version__, apk, bundle, datatree, elf, fetch, hosttools, libs, notice, patches, pins, proc,
               registry, runtime, smoke, toolchain)
from . import record as records
from .adb import Adb
from .devices import ALLOWLIST, check_device, inspect_allowlist, known_entries
from .errors import ARGS, BUILD, ENV, FINDING, INTERNAL, OK, SOURCE, EsError
from .fsutil import WriteGuard, find_paths, is_inside, read_json, same_path, sha256_file

DEFAULT_ROOT = Path(__file__).resolve().parents[1]
ALL = ("alle", "all")
ZIP_ERRORS = (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError)


def fmt_bytes(number):
    return f"{number:,}".replace(",", ".") + " B"


def utf8_streams():
    """stdout und stderr auf UTF-8 mit LF umstellen (nur echte Ströme; in Tests umgelenkte bleiben, wie sie sind)."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            stream.flush()
            reconfigure(encoding="utf-8", errors="backslashreplace", newline="\n")
        except (ValueError, OSError):
            pass


class Output:
    """Text auf stdout (Fehler auf stderr) oder, mit --json, ein JSON-Dokument am Ende. to_stderr: der Befehl schreibt
    sein Ergebnis selbst auf stdout (das Dokument von notice); Meldungen und Hinweise gehen dann auf stderr."""

    def __init__(self, command, json_mode=False, to_stderr=False):
        self.command = command
        self.json = json_mode
        self.to_stderr = to_stderr
        self.log, self.hints, self.findings = [], [], []
        self.result = {}
        self.err = None

    def say(self, text):
        if self.json:
            self.log.append(text)
        else:
            print(text, file=sys.stderr if self.to_stderr else None, flush=True)

    def hint(self, code, message, **extra):
        self.hints.append({"code": code, "message": message, **extra})
        self.say(f"   Hinweis {code}: {message}")

    def finding(self, code, message, **extra):
        self.findings.append({"code": code, "message": message, **extra})
        self.say(f"   Befund {code}: {message}")

    def error(self, error):
        self.err = {"code": error.code, "message": error.message, "rc": error.rc}
        if not self.json:
            print(f"Fehler {error.code}: {error.message}", file=sys.stderr, flush=True)

    def finish(self, rc):
        if self.json:
            print(json.dumps({"command": self.command, "rc": rc, "result": self.result, "hints": self.hints,
                              "findings": self.findings, "error": self.err, "log": self.log},
                             indent=2, ensure_ascii=False, sort_keys=True), flush=True)


URL_HELP = ("wo das Quellpaket dieser App-Version liegt; {engine} und {bundle} (Name des Pakets ohne .tar.gz) werden "
            "ersetzt; bei mehreren Engines auch <engine>=<url>, mehrfach")
CHOICE_HELP = ("die Wahl einer Bibliothek aus runtime im Pin, die die App ausliefert: Lizenzseite, Quellangebot und Prüfung "
               "gelten dann nur für sie; Pflicht für --release, wenn eine Bibliothek mehr als eine Wahl hat; bei mehreren "
               "Engines <engine>=<id>, mehrfach")
FILE_HELP = ("eine Laufzeitdatei aus runtime im Pin (Bibliothek oder Modell), die die App ausliefert, mehrfach: dann "
             "gilt jede nicht genannte als nicht ausgeliefert (Lizenzseite, Quellangebot, Prüfung); ohne den Schalter "
             "nennt die Lizenzseite alle als mögliche Laufzeitdateien; bei mehreren Engines auch <engine>=<name>")
ABI_HELP = ("eine ABI, die die App ausliefert (mehrfach): die Lizenzseite (bei source-bundle das NOTICE im Paket) "
            "nennt nur ihre Programme und Laufzeitbibliotheken; Vorgabe alle des Belegs; jede Engine muss sie im Beleg "
            "haben")
# Befehle, die ihr Ergebnis selbst auf stdout schreiben: ihre Meldungen und Hinweise gehen auf stderr
DOCUMENT_ON_STDOUT = ("notice",)


def build_parser():
    out = argparse.ArgumentParser(add_help=False)
    out.add_argument("--json", action="store_true", help="Ergebnis als JSON auf stdout")
    tools = argparse.ArgumentParser(add_help=False)
    tools.add_argument("--sdk", help="Android-SDK (sonst ANDROID_HOME, ANDROID_SDK_ROOT, %%LOCALAPPDATA%%/Android/Sdk)")
    tools.add_argument("--ndk", help="NDK-Ordner (sonst <sdk>/ndk/<Version aus dem Pin>)")
    tools.add_argument("--go", help="Go-Ordner (GOROOT) für Engines in Go (sonst .cache/_go, GOROOT, PATH)")
    sources = argparse.ArgumentParser(add_help=False)
    sources.add_argument("--cache", action="append", default=[], metavar="ORDNER",
                         help="Cache im Layout <cache>/<engine>/src, nets/, gomod/ oder <archiv>.zip (mehrfach, nur "
                              "lesend)")
    sources.add_argument("--store", help="eigener Speicher (Vorgabe .cache/)")
    sources.add_argument("--work", help="Arbeitsordner (Vorgabe .work/)")
    sources.add_argument("--offline", action="store_true", help="nichts aus dem Netz laden")
    texts = argparse.ArgumentParser(add_help=False)
    texts.add_argument("--contact", help="Kontakt, falls der Link zum Quellpaket bricht (empfohlen)")
    choice = argparse.ArgumentParser(add_help=False)
    choice.add_argument("--runtime-choice", action="append", default=[], metavar="[ENGINE=]ID", help=CHOICE_HELP)
    choice.add_argument("--runtime-file", action="append", default=[], metavar="[ENGINE=]NAME", help=FILE_HELP)

    parser = argparse.ArgumentParser(prog="es.py", description="engine-sources: Engines bauen, belegen, prüfen")
    sub = parser.add_subparsers(dest="command", required=True, metavar="befehl")

    cmd = sub.add_parser("doctor", parents=[out, tools], help="Werkzeuge prüfen (ohne ein Gerät anzusprechen)")
    cmd.add_argument("engine", nargs="?")

    cmd = sub.add_parser("build", parents=[out, tools, sources], help="Programme je ABI bauen")
    cmd.add_argument("engine")
    cmd.add_argument("--out", help="jniLibs-Ordner (Vorgabe <engine>/out/jniLibs)")
    cmd.add_argument("--abi", action="append", help="nur diese ABI (mehrfach; Vorgabe alle des Pins)")
    cmd.add_argument("--force", action="store_true", help="neu bauen, auch wenn unverändert")
    cmd.add_argument("--jobs", type=int, help="parallele Übersetzer (Vorgabe: Zahl der Kerne)")
    cmd.add_argument("--reference", help="Beleg oder versions.json zum Vergleich der sha256")
    cmd.add_argument("--strict", action="store_true", help="mit --reference: 'anders' ist Rückgabe 1")
    cmd.add_argument("--data-out", help="Ordner der Laufzeitdaten (Vorgabe <engine>/out/data; nur Engines mit Daten)")

    cmd = sub.add_parser("record", parents=[out], help="Baubeleg schreiben")
    cmd.add_argument("engine")
    cmd.add_argument("--from", dest="from_dir", help="jniLibs-Ordner (Vorgabe wie build --out)")
    cmd.add_argument("--data", dest="data_dir", help="Ordner der Laufzeitdaten (Vorgabe wie build --data-out)")
    cmd.add_argument("--work", help="Arbeitsordner mit den Stempeln (Vorgabe .work/)")
    cmd.add_argument("--out", help="Beleg (Vorgabe <engine>/out/record.json)")
    cmd.add_argument("--import", dest="import_file", help="versions.json lesen und dessen Eintrag übernehmen")

    cmd = sub.add_parser("import-reference", parents=[out],
                         help="Referenz-Beleg aus dem Baubeleg eines Werkzeugs des Programms (records/<stand>-imported."
                              "json; Beispiel: tests/fixtures/upstream_build_record.json)")
    cmd.add_argument("engine")
    cmd.add_argument("build_record", metavar="baubeleg", help="JSON des fremden Werkzeugs (nur gelesen)")
    cmd.add_argument("--out", help="Beleg (Vorgabe <engine>/records/<stand>-imported.json)")

    cmd = sub.add_parser("smoke", parents=[out, tools], help="Rauchtest per adb auf genau einem Gerät")
    cmd.add_argument("engine")
    cmd.add_argument("--device", help="adb-Seriennummer; Pflicht, ohne Vorgabe; muss in .local/allowed_devices stehen")
    cmd.add_argument("--from", dest="from_dir", help="jniLibs-Ordner (Vorgabe wie build --out)")
    cmd.add_argument("--data", dest="data_dir", help="Ordner der Laufzeitdaten (Vorgabe wie build --data-out)")
    cmd.add_argument("--abi", action="append", help="nur diese ABI (Vorgabe: was das Gerät kann und gebaut ist)")
    cmd.add_argument("--record", help="Beleg (Vorgabe <engine>/out/record.json)")
    cmd.add_argument("--transcripts", help="Ordner für uci.txt, multipv.txt, searches.txt, handshake.txt je ABI")
    cmd.add_argument("--keep", action="store_true", help="Programme auf dem Gerät lassen")
    cmd.add_argument("--cache", action="append", default=[], metavar="ORDNER",
                     help="nur mit runtime im Rezept: Cache mit <cache>/<engine>/runtime/… (mehrfach, nur lesend)")
    cmd.add_argument("--runtime-choice", metavar="ID", help="Wahl einer Bibliothek aus runtime im Pin (Vorgabe: die "
                                                         "erste)")

    cmd = sub.add_parser("runtime", parents=[out, sources],
                         help="Laufzeitdateien aus runtime im Pin bereitstellen (Bibliotheken, Modelle)")
    cmd.add_argument("engine")
    cmd.add_argument("--choice", help="Wahl einer Bibliothek (id aus dem Pin); Pflicht, wenn eine Bibliothek mehr als "
                                      "eine Wahl hat")
    cmd.add_argument("--abi", action="append", help="nur diese ABI (mehrfach; Vorgabe alle des Pins)")
    cmd.add_argument("--name", action="append", help="nur diese Datei (mehrfach; Vorgabe: alle Bibliotheken)")
    cmd.add_argument("--out", help="Zielordner (Vorgabe <engine>/out/runtime): jniLibs/<abi>/ und models/")

    many = argparse.ArgumentParser(add_help=False)
    many.add_argument("engines", nargs="+", metavar="engine", help="eine oder mehrere Engines (alle: jede im Repo)")
    recs = argparse.ArgumentParser(add_help=False)
    recs.add_argument("--record", action="append", default=[], metavar="[ENGINE=]DATEI",
                      help="Beleg (Vorgabe <engine>/out/record.json); bei mehreren Engines <engine>=<datei>, mehrfach")

    cmd = sub.add_parser("check-apk", parents=[out, recs, choice], help="APK/AAB gegen die Belege prüfen")
    cmd.add_argument("engines", nargs="+", metavar="engine", help="eine oder mehrere Engines (alle: jede im Repo)")
    cmd.add_argument("package")
    cmd.add_argument("--abi", action="append", help="diese ABI muss das Programm haben (mehrfach)")
    cmd.add_argument("--release", action="store_true",
                     help="Freigabe: jede ABI mit Bibliotheken im Paket braucht das Programm")

    cmd = sub.add_parser("data", parents=[out], help="Laufzeitdaten in ein App-Projekt kopieren")
    cmd.add_argument("engine")
    cmd.add_argument("--into", required=True, help="Ordner im App-Projekt, z. B. <app>/assets/engines")
    cmd.add_argument("--data", dest="data_dir", help="Ordner der Laufzeitdaten (Vorgabe <engine>/out/data)")

    cmd = sub.add_parser("libs", parents=[out, many, recs], help="Programme mehrerer Engines in einen Ordner sammeln")
    cmd.add_argument("--out", required=True, help="Lieferordner, z. B. dist/jniLibs (Eigenschaft engineLibs der App)")
    cmd.add_argument("--abi", action="append", help="nur diese ABI (mehrfach); jede Engine muss sie haben")

    cmd = sub.add_parser("source-bundle", parents=[out, sources, texts, many, recs, choice],
                         help="Quellpaket (Stufe 2)")
    cmd.add_argument("--out", help="Zielordner (Vorgabe dist/)")
    cmd.add_argument("--label", default="local", help="z. B. App-Version, nur für den Dateinamen")
    cmd.add_argument("--source-url", action="append", default=[], metavar="[ENGINE=]URL", help=URL_HELP)
    cmd.add_argument("--abi", action="append", help=ABI_HELP)
    cmd.add_argument("--release", action="store_true",
                     help="verweigert ein Rezept mit nicht committeten Änderungen; packt nur Dateien aus dem Git")

    cmd = sub.add_parser("notice", parents=[texts, many, recs, choice],
                         help="Einträge und Texte für Lizenzseite, Store-Text, AGB (Stufe 2)")
    cmd.add_argument("--source-url", action="append", required=True, metavar="[ENGINE=]URL", help=URL_HELP)
    cmd.add_argument("--label", help="Label der Quellpakete, nur für {bundle} in --source-url")
    cmd.add_argument("--format", choices=("json", "text"), default="json")
    cmd.add_argument("--lang", choices=notice.LANGS, help="nur für --format text (Vorgabe: beide)")
    cmd.add_argument("--app-store", default=notice.DEFAULT_APP_STORE,
                     help="Store im Satz „Ihre Rechte“ (Vorgabe: Google Play; leer: ohne Store)")
    cmd.add_argument("--out", help="in diese Datei schreiben (UTF-8, LF) statt auf stdout")
    cmd.add_argument("--abi", action="append", help=ABI_HELP)
    cmd.add_argument("--release", action="store_true",
                     help="verweigert Einträge ohne Lizenz-Beleg im Pin (ohne: Hinweise auf stderr)")
    return parser


def main(argv=None, root=None):
    utf8_streams()
    if sys.version_info < (3, 12):
        print("Fehler env.python: Python 3.12 oder neuer nötig", file=sys.stderr)
        return ENV
    root = Path(os.path.abspath(root)) if root else DEFAULT_ROOT
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exit_:
        return exit_.code if isinstance(exit_.code, int) else ARGS
    ui = Output(args.command, getattr(args, "json", False), to_stderr=args.command in DOCUMENT_ON_STDOUT)
    try:
        rc = COMMANDS[args.command](args, root, ui)
    except EsError as error:
        ui.error(error)
        rc = error.rc
    except OSError as error:
        # Datei- und Systemfehler ohne eigenen Code: Umgebung (3), nie „Befund“ (1)
        ui.error(EsError("fs.error", f"{type(error).__name__}: {error}", ENV))
        rc = ENV
    except Exception as error:                      # noqa: BLE001 - letzter Rückhalt, mit eigenem Rückgabecode
        print(traceback.format_exc(), file=sys.stderr, flush=True)
        ui.error(EsError("internal.error", f"unerwarteter Fehler im Werkzeug: {type(error).__name__}: {error}",
                         INTERNAL))
        rc = INTERNAL
    ui.finish(rc)
    return rc


# ---------------------------------------------------------------------------- Hilfen

def _default_out(root, recipe):
    return root / recipe.name / "out" / "jniLibs"


def _default_record(root, recipe):
    return root / recipe.name / "out" / "record.json"


def _default_data(root, recipe):
    return root / recipe.name / "out" / "data"


def _load(root, name):
    """Das Rezept einer Engine, sein Pin gegen das ganze Schema geprüft (pin.invalid, 4). Jeder Befehl außer doctor
    bricht so bei einem Pin ab, der nicht zum Schema passt; doctor zählt es als Befund."""
    recipe = registry.load(root, name)
    pins.require(pins.problems(recipe.pin, recipe.folder), f"{recipe.name}: pin.json")
    return recipe


def _recipes(root, names):
    """Die Rezepte zu den genannten Engines, jedes einmal; ``alle`` heißt: jede im Repo."""
    if any(name in ALL for name in names):
        if len(names) > 1:
            raise EsError("args.engines", f"{ALL[0]!r} gilt allein, ohne weitere Namen", ARGS)
        names = registry.engines(root)
        if not names:
            raise EsError("args.unknown_engine", "keine Engine im Repo", ARGS)
    return [_load(root, name) for name in dict.fromkeys(names)]


def _by_engine(values, recipes, option):
    """{Engine: Wert} aus ``[<engine>=]<wert>``; ohne Namen gilt der Wert für alle (nur einmal erlaubt)."""
    names = [recipe.name for recipe in recipes]
    result, common = {}, []
    for value in values or []:
        name, sep, rest = value.partition("=")
        if sep and name in names:
            if name in result:
                raise EsError("args.option", f"{option} nennt {name} zweimal", ARGS)
            result[name] = rest
        else:
            common.append(value)
    if len(common) > 1:
        raise EsError("args.option", f"{option} mehrfach ohne <engine>= davor: {', '.join(common)}", ARGS)
    if common:
        for name in names:
            result.setdefault(name, common[0])
    return result


def _records(root, recipes, values):
    """Die Belege der Engines (Vorgabe <engine>/out/record.json). Ein Beleg ohne <engine>= gilt nur bei einer Engine."""
    names = [recipe.name for recipe in recipes]
    if len(recipes) > 1 and any(value.partition("=")[0] not in names for value in values or []):
        raise EsError("args.record", "bei mehreren Engines --record <engine>=<datei>", ARGS)
    given = _by_engine(values, recipes, "--record")
    return [_read_record(given.get(recipe.name) or _default_record(root, recipe), recipe.name in given)
            for recipe in recipes]


def _source_urls(recipes, values, label):
    """{Engine: URL}; setzt {engine} und {bundle} ein."""
    urls = _by_engine(values, recipes, "--source-url")
    for recipe in recipes:
        url = urls.get(recipe.name)
        if not url:
            continue
        if "{bundle}" in url:
            if not label:
                raise EsError("args.label", "{bundle} in --source-url braucht --label (wie bei source-bundle)", ARGS)
            url = url.replace("{bundle}", bundle.bundle_name(recipe, label))
        urls[recipe.name] = url.replace("{engine}", recipe.name)
    return urls


def _runtime_choices(recipes, values, release):
    """Die ausgelieferte Wahl je Engine aus ``--runtime-choice [<engine>=]<id>``, {Engine: id oder
    None}. Eine id, die keine der genannten Engines kennt, ist ``runtime.choice`` (2); ohne ``<engine>=`` gilt sie für
    die Engines, die sie kennen. ``--release`` verlangt eine Wahl für jede Bibliothek mit mehr als einer
    (``runtime.choice_required``, 2): Lizenzseite und Quellangebot gelten nur für die ausgelieferte Fassung."""
    names = [recipe.name for recipe in recipes]
    given = _by_engine(values, recipes, "--runtime-choice")
    named = {value.partition("=")[0] for value in values or [] if value.partition("=")[0] in names}
    chosen = {}
    for recipe in recipes:
        wanted = given.get(recipe.name)
        if wanted and wanted not in runtime.choice_ids(recipe.pin):
            if recipe.name in named or len(recipes) == 1:
                raise EsError("runtime.choice", f"{recipe.name}: keine Bibliothek unter runtime im Pin hat die Wahl "
                                                f"{wanted!r} (vorhanden: {', '.join(runtime.choice_ids(recipe.pin)) or '–'})",
                              ARGS)
            wanted = None
        still = runtime.open_choices(runtime.with_choice(recipe.pin, wanted))
        if release and still:
            ids = ", ".join(runtime.choice_ids(recipe.pin))
            raise EsError("runtime.choice_required", f"{recipe.name}: {', '.join(still)} hat mehrere Wahlen ({ids}): "
                                                     "--release verlangt --runtime-choice <id>, die Wahl, die die App "
                                                     "ausliefert (nur für sie gelten Lizenzseite und Quellangebot)",
                          ARGS)
        chosen[recipe.name] = wanted
    if values and not any(chosen.values()):
        raise EsError("runtime.choice", f"--runtime-choice {', '.join(values)}: keine der Engines hat diese Wahl", ARGS)
    return chosen


def _runtime_files(recipes, values):
    """Die ausgelieferten Laufzeitdateien je Engine aus ``--runtime-file [<engine>=]<name>`` (mehrfach), {Engine:
    [Namen] oder None}; None heißt: nicht genannt (dann gelten alle als mögliche). Ohne ``<engine>=`` gilt ein Name für
    jede der Engines, deren Pin ihn unter runtime nennt. Ein Name, den keine (bzw. die genannte) Engine kennt, ist
    ``runtime.unknown`` (2). Nennt eine Engine Dateien, kommen ihre Bibliotheken unter runtime immer dazu (das Programm
    lädt sie bei jedem Start; ``runtime.with_libraries``), so sehen notice, source-bundle und check-apk dieselbe Liste."""
    names = {recipe.name: recipe for recipe in recipes}
    shipped = {}
    for value in values or []:
        engine, sep, name = value.partition("=")
        targets = [names[engine]] if sep and engine in names else None
        if targets is None:
            name = value
            targets = [recipe for recipe in recipes if name in runtime.entries(recipe.pin)]
        known = [recipe for recipe in targets if name in runtime.entries(recipe.pin)]
        if not known:
            where = targets[0].name if len(targets) == 1 else ", ".join(names)
            raise EsError("runtime.unknown", f"--runtime-file {value}: {name!r} steht nicht unter runtime im Pin "
                                             f"({where})", ARGS)
        for recipe in known:
            shipped.setdefault(recipe.name, [])
            if name not in shipped[recipe.name]:
                shipped[recipe.name].append(name)
    return {recipe.name: runtime.with_libraries(recipe.pin, shipped.get(recipe.name)) for recipe in recipes}


def _shipped_pin(recipe, wanted, files):
    """Der Pin für die Auslieferung: zuerst die Wahl (``runtime.with_choice``), dann die Laufzeitdateien
    (``runtime.with_files``)."""
    return runtime.with_files(runtime.with_choice(recipe.pin, wanted), files)


def _release_hints(recipe, ui):
    """Ohne --release: was die Freigabe am Pin verweigern würde, als Hinweis, für source-bundle und notice gleich:
    weitere Quellen und URLs unter .invalid (``notice.release_problems``), dann Lizenzen ohne Beleg
    (``notice.unconfirmed``). recipe.pin ist schon der Pin der Auslieferung (``_shipped_pin``). Den Beleg und den
    Stand des Rezepts meldet ``_record_hint``."""
    for code, message in notice.release_problems(recipe.pin):
        ui.hint(code, f"{recipe.name}: {message} (nur eine Probe; --release verweigert das)", engine=recipe.name)
    missing = notice.unconfirmed(recipe.pin)
    if missing:
        ui.hint("notice.unconfirmed", f"{recipe.name}: Lizenz ohne Beleg im Pin: {', '.join(missing)} (nur eine Probe; "
                                      "--release verweigert das)", engine=recipe.name)


def _check_label(label):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", label):
        raise EsError("args.label", f"--label {label!r}: nur Buchstaben, Ziffern und ._+-", ARGS)


def _read_record(path, explicit):
    path = Path(path)
    if not path.is_file():
        raise EsError("args.record", f"Beleg fehlt: {path}" + ("" if explicit else " (erst es.py record)"), ARGS)
    try:
        data = read_json(path)
    except (OSError, ValueError) as error:
        raise EsError("args.record", f"Beleg nicht lesbar: {path}: {error}", ARGS) from None
    if not isinstance(data, dict) or not isinstance(data.get("abis", {}), dict):
        raise EsError("args.record", f"Beleg nicht lesbar: {path}: kein Baubeleg (JSON-Objekt mit 'abis')", ARGS)
    return data


def _absolute(path):
    """Absoluter Pfad: Übersetzer und Linker laufen im Netz-Ordner, relative Pfade gälten sonst dort."""
    return Path(os.path.abspath(path))


def _setup_sources(args, root):
    caches = [_absolute(cache) for cache in args.cache]
    guard = WriteGuard(caches)
    store = guard.check(_absolute(args.store if args.store else root / ".cache"))
    work = guard.check(_absolute(args.work if args.work else root / ".work"))
    _caches_outside(caches, store, work)
    return caches, guard, store, work


def _caches_outside(caches, *targets):
    """Kein Cache liegt unter einem Ordner, in den das Werkzeug schreibt (dort wird auch gelöscht und ersetzt)."""
    for cache in caches:
        for target in targets:
            if is_inside(cache, target):
                raise EsError("args.cache", f"--cache {cache} liegt unter {target}, wo das Werkzeug schreibt und "
                                            "löscht: einen Cache außerhalb von Speicher, Arbeitsordner und Ausgabe "
                                            "nehmen", ARGS)


def _record_problem(root, recipe, record, code):
    """Was --release am Beleg verweigert, als (Code, Meldung), sonst None; dazu der Stand des Rezepts. Der Beleg muss ein
    eigener Bau sein (kein Import) und mit dem committeten Rezept entstanden sein, das jetzt gilt (dieselbe Regel für
    source-bundle und notice)."""
    if record.get("imported"):
        return ("record.imported", f"{recipe.name}: --release verlangt einen eigenen Beleg, keinen Import "
                                   f"({(record.get('imported') or {}).get('from')})"), None
    state = records.recipe_state(root, recipe.name)
    recorded = record.get("recipe") or {}
    if state["dirty"] or not state["files"] or recorded.get("dirty") is not False \
            or recorded.get("files") != state["files"]:
        return (code, f"{recipe.name}: --release verlangt ein committetes Rezept, mit dem auch der Beleg entstand "
                      f"(jetzt: Dateien {state['files']}, nicht committet: {state['dirty']}; Beleg: Dateien "
                      f"{recorded.get('files')}, nicht committet: {recorded.get('dirty')}; erst committen, dann "
                      "es.py record)"), state
    return None, state


def _release_record(root, recipe, record, code):
    """--release: _record_problem ist ein Fehler. Liefert den Stand."""
    problem, state = _record_problem(root, recipe, record, code)
    if problem:
        raise EsError(problem[0], problem[1], FINDING)
    return state


def _record_hint(root, recipe, record, code, ui):
    """Ohne --release: _record_problem als Hinweis (notice wie source-bundle). Liefert den Stand."""
    problem, state = _record_problem(root, recipe, record, code)
    if problem:
        ui.hint(problem[0], problem[1] + " (nur eine Probe; --release verweigert das)", engine=recipe.name)
    return state if state is not None else records.recipe_state(root, recipe.name)


def _check_abis(abis, allowed, what="Pin"):
    for abi in abis:
        if abi not in allowed:
            raise EsError("args.abi", f"ABI {abi!r} nicht im {what} ({', '.join(allowed)})", ARGS)


def _known_serials(root, *extra):
    """Seriennummern, die nie in einen Beleg dürfen: --device und die Einträge der Erlaubnisliste."""
    return [serial for serial in extra if serial] + known_entries(root / ALLOWLIST)


def _first_line(text):
    return (text or "").splitlines()[0].strip() if (text or "").strip() else "?"


# ---------------------------------------------------------------------------- Befehle

def cmd_doctor(args, root, ui):
    rc = OK
    ui.say(f"engine-sources {__version__}")
    good = sys.version_info >= (3, 12)
    ui.say(f"   Python {sys.version.split()[0]} ({platform.python_implementation()}), zlib "
           f"{zlib.ZLIB_RUNTIME_VERSION}: {'ok' if good else 'zu alt (3.12 oder neuer nötig)'}")
    if not good:
        rc = ENV
    try:
        git = proc.run(["git", "--version"], check=False, timeout=60, env=proc.git_env(), code="env.git", rc=ENV)
        git_text = git.stdout.strip() if git.returncode == 0 else ""
    except EsError:
        git_text = ""
    if git_text:
        ui.say(f"   Git: {git_text}")
    else:
        ui.hint("env.git", "Git fehlt: nötig für Quellen aus --cache oder dem Netz und für --release; der Nachbau "
                           "aus einem entpackten Quellpaket braucht es nicht")
    ui.result["git"] = git_text or None
    names = [args.engine] if args.engine else registry.engines(root)
    ui.result["engines"] = {}
    for name in names:
        recipe = registry.load(root, name)
        bad = [f"pin.json: {problem}" for problem in pins.problems(recipe.pin, recipe.folder)]
        for problem in bad:
            ui.finding("pin.invalid", f"{name}: {problem}")
        for problem in smoke.recipe_problems(getattr(recipe, "smoke", None), recipe.pin):
            ui.finding("smoke.recipe", f"{name}: recipe.py: {problem}")
            rc = rc or SOURCE
        if bad:
            rc = rc or SOURCE
            continue                                # ohne gültigen Pin lassen sich die Werkzeuge nicht prüfen
        pin = recipe.pin["toolchain"]
        try:
            tools = toolchain.find_toolchain(recipe.pin, args.sdk, args.ndk)
            clang = tools.clang_version
            same = clang == pin["clang"]
            ui.say(f"   {name}: NDK {tools.ndk_version} (= Pin) unter {tools.ndk} "
                   f"(SDK aus {tools.sdk_source or '--ndk'})")
            ui.say(f"   {name}: clang: {clang}")
            ui.say(f"   {name}: clang-Zeile wie im Pin: {'ja' if same else 'NEIN'}; API {pin['api']}; "
                   f"llvm-strip: da")
            if not same:
                ui.hint("ndk.clang", f"{name}: clang-Zeile weicht vom Pin ab: {pin['clang']}")
            ui.result["engines"][name] = {"ndk": tools.ndk_version, "clang": clang, "clang_as_pin": same}
        except EsError as error:
            ui.finding(error.code, f"{name}: {error.message}")
            rc = ENV
        for tool, found in hosttools.checks(recipe.pin, sdk=args.sdk, go=args.go, store=root / ".cache"):
            if isinstance(found, EsError):
                ui.finding(found.code, f"{name}: {found.message}")
                rc = ENV
                continue
            where = found.cmake if tool == "cmake" else found.exe
            ui.say(f"   {name}: {tool} {found.version} (= Pin): {where}")
            ui.result["engines"].setdefault(name, {})[tool] = found.version
        if recipe.pin.get("patches") and not git_text:
            ui.finding("env.git", f"{name}: der Pin nennt Patches, und die wendet git apply an")
            rc = ENV
        if runtime.entries(recipe.pin):
            ui.say(f"   {name}: Laufzeitdateien (runtime im Pin): " + ", ".join(
                f"{item} ({meta['kind']}" + (f", {len(meta.get('choices') or [])} Wahl(en)" if meta.get("choices") else "")
                + ")" for item, meta in runtime.entries(recipe.pin).items()))
        chosen = pins.dataset(recipe.pin)
        if chosen:
            ui.say(f"   {name}: Datensatz {chosen} (vorhanden: {', '.join(recipe.pin.get('datasets') or {})})")
            ui.result["engines"].setdefault(name, {})["dataset"] = chosen
        missing = notice.unconfirmed(recipe.pin)
        if missing:
            ui.hint("notice.unconfirmed", f"{name}: Lizenz ohne Beleg im Pin: {', '.join(missing)} (jede Freigabe "
                                          "mit --release verweigert das)")
        for code, message in notice.release_problems(recipe.pin):         # Platzhalter
            ui.hint(code, f"{name}: {message} (jede Freigabe mit --release verweigert das)")
    try:
        exe = toolchain.find_adb(args.sdk)
        version = proc.run([exe, "version"], check=False, timeout=60, code="adb.missing", rc=ENV)
        mine = _first_line(version.stdout)
        ui.say(f"   adb: {exe} ({mine}; nur 'adb version', kein Gerät angesprochen)")
        ui.result["adb"] = {"path": str(exe), "version": mine}
        other = shutil.which("adb")
        if other and not same_path(other, exe):
            theirs = _first_line(proc.run([other, "version"], check=False, timeout=60, code="adb.missing",
                                          rc=ENV).stdout)
            if theirs != mine:
                ui.hint("adb.versions", f"im PATH liegt ein anderes adb ({other}: {theirs}): Ein Aufruf des einen "
                                        "kann den laufenden adb-Server des anderen beenden und neu starten (das "
                                        f"trennt alle Geräte kurz); smoke nimmt nur {exe}")
            else:
                ui.say(f"   adb im PATH: {other} (gleiche Version)")
    except EsError as error:
        ui.hint(error.code, error.message)
    _doctor_allowlist(root, ui)
    return rc


def _doctor_allowlist(root, ui):
    """Liest die Erlaubnisliste wie smoke und meldet Kodierung, Zahl der Einträge und auffällige Zeilen; die
    Einträge selbst zeigt doctor nicht."""
    allow, name = root / ALLOWLIST, ALLOWLIST.as_posix()
    ui.result["allowlist"] = allow.is_file()
    if not allow.is_file():
        ui.hint("adb.allowlist_missing", f"{name} fehlt: smoke verweigert dann jedes Gerät")
        return
    try:
        info = inspect_allowlist(allow)
    except EsError as error:
        ui.hint(error.code, error.message.replace(str(allow), name) + "; smoke verweigert dann jedes Gerät")
        return
    count = info["entries"]
    ui.say(f"   Erlaubnisliste {name}: vorhanden, {count} {'Eintrag' if count == 1 else 'Einträge'}, "
           f"{info['encoding']}, {info['newline']} (Einträge werden nicht gezeigt)")
    if not count:
        ui.hint("adb.allowlist_empty", f"{name} hat keinen Eintrag: smoke verweigert jedes Gerät")
    for number, problem in info["problems"]:
        ui.hint("adb.allowlist_line", f"{name}, Zeile {number}: {problem}", line=number)
    ui.result["allowlist_check"] = {"entries": count, "encoding": info["encoding"], "newline": info["newline"],
                                    "problem_lines": [number for number, _problem in info["problems"]]}


def cmd_build(args, root, ui):
    recipe = _load(root, args.engine)
    if args.strict and not args.reference:
        raise EsError("args.strict", "--strict gilt nur zusammen mit --reference", ARGS)
    abis = args.abi or recipe.abis
    _check_abis(abis, recipe.abis)
    caches, guard, store, work = _setup_sources(args, root)
    out_dir = _absolute(args.out if args.out else _default_out(root, recipe))
    for cache in caches:
        if is_inside(out_dir, cache):
            raise EsError("args.out_in_cache", f"--out {out_dir} liegt im Cache {cache} (nur lesend)", ARGS)
    guard.check(out_dir)
    data_dir = _absolute(args.data_out if args.data_out else _default_data(root, recipe))
    guard.check(data_dir)
    _caches_outside(caches, out_dir, data_dir)
    reference = records.load_reference(args.reference, recipe.name) if args.reference else None
    tools = toolchain.find_toolchain(recipe.pin, args.sdk, args.ndk)
    hosttools.attach(tools, recipe.pin, sdk=args.sdk, go=args.go, store=store, guard=guard)
    allowed, pinned = pins.needed_allowed(recipe.pin)
    clang = tools.clang_version
    ui.say(f"NDK {tools.ndk_version}: {clang}")
    if clang != recipe.pin["toolchain"]["clang"]:
        ui.hint("ndk.clang", "clang-Zeile weicht vom Pin ab")
    if pins.dataset(recipe.pin):
        ui.say(f"   Datensatz: {pins.dataset(recipe.pin)}")
        ui.result["dataset"] = pins.dataset(recipe.pin)
    started_all = time.monotonic()
    sources = fetch.ensure_sources(recipe, store, caches, work, offline=args.offline, guard=guard, ui=ui)
    sources = patches.prepare(recipe, sources, work, guard, ui)
    if pins.go_version(recipe.pin) and same_path(sources.src, sources.pristine):
        raise EsError("build.copy_tree", f"{recipe.name}: Go schreibt go.mod und go.sum in den Baum, und das Rezept "
                                         "baut im Speicher: copy_tree = True im Rezept setzen", BUILD)
    jobs = args.jobs or os.cpu_count() or 4
    binary = recipe.binary
    nets = [sources.nets / name for name in recipe.pin.get("nets", {})]
    nets += getattr(recipe, "embedded", lambda _sources: [])(sources)
    needles = [root, store, work, out_dir, *caches, Path.home(), Path.cwd(), tools.ndk]
    if tools.sdk:
        needles.append(tools.sdk)
    results, different = {}, []
    for abi in abis:
        key = recipe.stamp_key(abi)
        dest = out_dir / abi / f"lib{binary}.so"
        stamp_path = records.stamp_file(work, recipe.name, abi)
        stamp = records.read_stamp(stamp_path)
        if not args.force and dest.is_file() and records.stamp_ok(stamp, key, sha256_file(dest)):
            state, seconds = "unverändert", 0.0
        else:
            ui.say(f"== {recipe.name} {abi}: bauen ({jobs} parallel)")
            started = time.monotonic()
            folder = work / recipe.name / abi
            if args.force:
                guard.rmtree(folder)
            guard.mkdir(folder)
            guard.unlink(stamp_path)
            built = folder / binary
            guard.unlink(built)
            used = recipe.build(tools, abi, sources, built, folder / "obj", jobs)
            guard.mkdir(dest.parent)
            part = guard.check(dest.with_name(dest.name + ".part"))
            tools.strip(built, part)
            try:
                bad = elf.problems(elf.read(part), toolchain.ABIS[abi]["machine"])
            except elf.ElfError as error:
                bad = [("elf", str(error))]
            if bad:
                part.unlink(missing_ok=True)
                raise EsError("build.elf", f"{abi}: kein Android-PIE: " + "; ".join(text for _, text in bad), BUILD)
            guard.replace(part, dest)
            seconds = round(time.monotonic() - started, 1)
            stamp = {"key": key, "sha256": sha256_file(dest), "size": dest.stat().st_size,
                     "built": {"clang": clang, "host": tools.host, "seconds": seconds, "jobs": jobs,
                               "sources": used}}
            state = "gebaut"
        size = dest.stat().st_size
        digest = stamp["sha256"]
        info = elf.read(dest)
        bad = elf.problems(info, toolchain.ABIS[abi]["machine"])
        if bad:
            raise EsError("build.elf", f"{abi}: " + "; ".join(text for _, text in bad), BUILD)
        needed = elf.needed(dest)
        foreign = [name for name in needed if name not in allowed]
        if foreign and pinned:
            raise EsError("build.needed", f"{abi}: NEEDED {', '.join(foreign)}, der Pin erlaubt nur "
                                          f"{', '.join(allowed)}", BUILD)
        if foreign:
            ui.hint("build.needed", f"{abi}: NEEDED {', '.join(foreign)} außer Bionic ({', '.join(elf.BIONIC)}): "
                                    "das Programm hinge an weiteren .so")
        leaks = find_paths(dest.read_bytes(), needles, exclude=[net.read_bytes() for net in nets if net.is_file()])
        if leaks:
            ui.hint("build.path_leak", f"{abi}: lokale Pfade im Programm: {', '.join(leaks)}")
        line = (f"   {abi}: {state}, {fmt_bytes(size)}, sha256 {digest}, {seconds} s, "
                f"ELF {info['type']} {info['machine']} {info['interp']} p_align {info['aligns']}, "
                f"NEEDED {' '.join(needed) or '–'}, Pfade im Programm: {'keine' if not leaks else len(leaks)}")
        entry = {"state": state, "size": size, "sha256": digest, "seconds": seconds, "elf": elf.summary(info),
                 "needed": needed, "path_leaks": leaks}
        if reference:
            name, wanted = reference
            want = wanted.get(abi)
            equal = bool(want) and want.get("sha256") == digest and want.get("size") in (None, size)
            stamp["reference"] = {"name": name, "equal": equal, "sha256": (want or {}).get("sha256")}
            line += f", Referenz {name}: {'gleich' if equal else 'anders'}"
            entry["reference"] = {"name": name, "equal": equal}
            if not equal:
                different.append(abi)
                if want is None:
                    ui.hint("build.not_reproducible", f"{abi}: die Referenz {name} nennt diese ABI nicht")
                else:
                    ui.hint("build.not_reproducible", f"{abi}: sha256 {digest[:16]}… ≠ {name} "
                                                      f"{str(want.get('sha256'))[:16]}…")
        guard.write_json(stamp_path, stamp)
        ui.say(line)
        results[abi] = entry
    for abi in toolchain.ABIS:
        other = out_dir / abi / f"lib{binary}.so"
        if abi not in abis and other.is_file():
            stamp = records.read_stamp(records.stamp_file(work, recipe.name, abi))
            if not records.stamp_ok(stamp, recipe.stamp_key(abi), sha256_file(other)):
                ui.hint("build.stale_abi", f"{other} gehört zu keinem Stempel des aktuellen Pins (alter Bau?)")
    if datatree.data_dir(recipe.pin):
        # zuerst der Stempel weg, dann schreiben: ein abgebrochener Lauf passt so zu keinem Beleg
        data_stamp = records.data_stamp_file(work, recipe.name)
        guard.unlink(data_stamp)
        index, written, removed = datatree.write(recipe, sources.src, data_dir, guard)
        guard.write_json(data_stamp, {"key": records.data_key(recipe), "version": index["version"]})
        total = sum(item["size"] for item in index["files"])
        ui.say(f"   Laufzeitdaten {index['dataDir']}: {len(index['files'])} Dateien, {fmt_bytes(total)}, version "
               f"{index['version']} ({written} geschrieben, {removed} entfernt)")
        ui.result["data"] = {"dir": str(data_dir), "dataDir": index["dataDir"], "version": index["version"],
                             "files": len(index["files"]), "size": total}
    ui.say(f"   zusammen {round(time.monotonic() - started_all, 1)} s")
    ui.result.update(out=str(out_dir), abis=results)
    return FINDING if different and args.strict else OK


def cmd_record(args, root, ui):
    recipe = _load(root, args.engine)
    guard = WriteGuard()
    if args.import_file:
        out = Path(args.out) if args.out else (root / recipe.name / "records" /
                                               f"{pins.label(recipe.pin)}-imported.json")
        record = records.import_versions(args.import_file, recipe)
    else:
        from_dir = Path(args.from_dir) if args.from_dir else _default_out(root, recipe)
        work = Path(args.work) if args.work else root / ".work"
        out = Path(args.out) if args.out else _default_record(root, recipe)
        data_dir = Path(args.data_dir) if args.data_dir else _default_data(root, recipe)
        record = records.build_record(recipe, from_dir, work, records.recipe_state(root, recipe.name), data_dir)
        try:
            old = read_json(out) if out.is_file() else None
        except ValueError:
            old = None
        expect = getattr(recipe, "smoke", None)
        records.keep_smoke(record, old, recipe.pin, expect.get("runtime") if isinstance(expect, dict) else None)
    bad = records.problems(record, _known_serials(root))
    if bad:
        raise EsError("record.private", "der Beleg enthielte: " + "; ".join(bad), FINDING)
    guard.write_text(out, records.dumps(record))
    ui.say(f"Beleg: {out}")
    for abi, item in sorted(record["abis"].items()):
        ui.say(f"   {abi}: {item['path']}, {fmt_bytes(item['size'])}, sha256 {item['sha256']}")
    state = record["recipe"]
    ui.say(f"   Rezept: commit {state.get('commit')}, Dateien {state.get('files')}, nicht committet: "
           f"{state.get('dirty')}")
    if record.get("data", {}).get("version"):
        ui.say(f"   Laufzeitdaten {record['data']['dataDir']}: {record['data']['files']} Dateien, version "
               f"{record['data']['version']}")
    for patch in record.get("patches", []):
        ui.say(f"   Patch {patch['file']}: sha256 {patch['sha256']}")
    if record.get("reproduces"):
        ui.say(f"   reproduziert byte-gleich: {record['reproduces']}")
    ui.result.update(out=str(out), record=record)
    return OK


def cmd_import_reference(args, root, ui):
    """Referenz-Beleg aus dem Baubeleg eines Werkzeugs des Programms selbst (records.import_upstream): nur ein sauberer
    Bau (dirty false) genau am Commit und Tree des Pins; sonst ein Befund, und nichts wird geschrieben."""
    recipe = _load(root, args.engine)
    record = records.import_upstream(args.build_record, recipe)
    bad = records.problems(record, _known_serials(root))
    if bad:
        raise EsError("record.private", "der Beleg enthielte: " + "; ".join(bad), FINDING)
    out = _absolute(args.out if args.out else root / recipe.name / "records" /
                    f"{pins.label(recipe.pin)}-imported.json")
    missing = [abi for abi in recipe.abis if abi not in record["abis"]]
    if missing:
        ui.hint("import.abi_missing", f"der Baubeleg nennt {', '.join(missing)} nicht: für diese ABI gibt es keine "
                                      "Referenz")
    WriteGuard().write_text(out, records.dumps(record))
    ui.say(f"Referenz: {out} (aus {Path(args.build_record).name}, {record['imported']['tool']})")
    ui.say(f"   Stand: commit {record['source']['commit']}, tree {record['source']['tree']}, nicht committet: False")
    for abi, item in sorted(record["abis"].items()):
        ui.say(f"   {abi}: {fmt_bytes(item['size'])}, sha256 {item['sha256']}")
    ui.result.update(out=str(out), record=record)
    return OK


def cmd_smoke(args, root, ui):
    allow = root / ALLOWLIST
    check_device(args.device, allow)            # vor allem anderen, vor jedem adb-Aufruf
    recipe = _load(root, args.engine)
    from_dir = Path(args.from_dir) if args.from_dir else _default_out(root, recipe)
    record_path = Path(args.record) if args.record else _default_record(root, recipe)
    record = None
    if record_path.is_file() or args.record:
        record = _read_record(record_path, bool(args.record))
    else:
        ui.hint("smoke.no_record", f"kein Beleg unter {record_path}: sha256 wird vor dem Hochladen nicht geprüft")
    abis = args.abi or recipe.abis
    _check_abis(abis, recipe.abis)
    files, missing = _smoke_runtime(args, root, recipe, from_dir, abis, ui)      # vor jedem adb-Aufruf
    adb = Adb(args.device, allowlist=allow, exe=toolchain.find_adb(args.sdk))
    guard = WriteGuard()
    results = smoke.run_smoke(adb, recipe, from_dir=from_dir, abis=abis, explicit=bool(args.abi), record=record,
                              transcripts=args.transcripts, keep=args.keep, guard=guard, ui=ui,
                              data_dir=Path(args.data_dir) if args.data_dir else _default_data(root, recipe),
                              runtime_files=files, runtime_missing=missing)
    if record is not None:
        tested = {abi: result for abi, result in results.items() if result.get("ok") is not None}
        if tested:
            record.setdefault("smoke", {}).update(tested)
            bad = records.problems(record, _known_serials(root, args.device))
            if bad:
                raise EsError("record.private", "der Beleg enthielte: " + "; ".join(bad), FINDING)
            guard.write_text(record_path, records.dumps(record))
            ui.say(f"   Abschnitt smoke in {record_path} geschrieben")
    if args.transcripts:
        ui.say(f"   Mitschnitte: {args.transcripts}")
    ui.result["smoke"] = results
    return FINDING if ui.findings else OK


RUNTIME_GONE = ("runtime.offline_missing", "runtime.missing", "runtime.hash")


def _smoke_runtime(args, root, recipe, from_dir, abis, ui):
    """Die Laufzeitdateien, die das Rezept für den Rauchtest nennt, je gebauter ABI aus Speicher
    (.cache/) und --cache, geprüft gegen den Pin, vor der Geräteabfrage. Liefert ({ABI: [(Name, Datei, {size, sha256,
    choice})]}, {ABI: Fehler}): Fehlt einer ABI eine Datei, entscheidet run_smoke, ob sie getestet würde (dann Abbruch)
    oder nicht (dann Hinweis). Fehlt sie jeder gebauten ABI, bricht der Test hier ab, vor jedem adb-Aufruf. Ohne
    runtime im Rezept leer."""
    names = recipe.smoke.get("runtime") if isinstance(getattr(recipe, "smoke", None), dict) else None
    if not names:
        if args.cache or args.runtime_choice:
            ui.hint("smoke.runtime_unused", "--cache und --runtime-choice gelten nur mit runtime im Rezept")
        return {}, {}
    bad = smoke.recipe_problems(recipe.smoke, recipe.pin)
    if bad:
        raise EsError("smoke.recipe", f"{recipe.name}: " + "; ".join(bad), SOURCE)
    caches = [_absolute(cache) for cache in args.cache]
    guard = WriteGuard(caches)
    store, work = root / ".cache", guard.check(root / ".work")
    _caches_outside(caches, store, work)
    libraries = [name for name in names if runtime.entry(recipe.pin, name)["kind"] == "library"]
    if args.runtime_choice and not any(runtime.known_choice(recipe.pin, name, args.runtime_choice)
                                       for name in libraries):
        raise EsError("runtime.choice", f"keine Bibliothek im Rezept hat die Wahl {args.runtime_choice!r}", ARGS)
    files, missing, built = {}, {}, []
    for abi in abis:
        if not (Path(from_dir) / abi / f"lib{recipe.binary}.so").is_file():
            continue                                # nicht gebaut: smoke meldet das selbst
        built.append(abi)
        for name in names:
            library = name in libraries
            wanted = args.runtime_choice if library and args.runtime_choice and runtime.known_choice(
                recipe.pin, name, args.runtime_choice) else None
            try:
                found = runtime.find(recipe.name, recipe.pin, name, abi if library else None, store=store,
                                     caches=caches, work=work, guard=guard, wanted=wanted, offline=True, ui=ui)
            except EsError as error:
                if error.code not in RUNTIME_GONE:
                    raise
                missing.setdefault(abi, error)
                continue
            info = {"size": found["size"], "sha256": found["sha256"],
                    **({"choice": found["choice"]} if found["choice"] else {})}
            files.setdefault(abi, []).append((name, found["path"], info))
            ui.say(f"   {abi}: {name} {fmt_bytes(found['size'])}, sha256 geprüft ({found['origin']}"
                   + (f", Wahl {found['choice']})" if found["choice"] else ")"))
    if built and all(abi in missing for abi in built):
        raise missing[built[0]]
    for abi in missing:
        files.pop(abi, None)
    return files, missing


def _check_one(recipe, record, package, args, ui, many, wanted=None, files=None):
    """Ein Paket gegen den Beleg einer Engine; liefert (Ergebnis, Ergebnis der Laufzeitdaten). wanted: die ausgelieferte
    Wahl aus --runtime-choice; files: die ausgelieferten Laufzeitdateien aus --runtime-file (oder
    None)."""
    extra = {"engine": recipe.name} if many else {}
    title = f"{recipe.name}: " if many else ""
    if not pins.same_source(record, recipe.pin):
        ui.hint("apk.record_not_pin", title + "der Beleg gehört nicht zum Pin dieses Rezepts (anderer Stand der "
                                              "Engine)", **extra)
    try:
        result = apk.check_package(package, record, recipe.binary, args.abi, release=args.release)
        data = apk.check_data(package, record, release=args.release)
    except ZIP_ERRORS as error:
        raise EsError("args.package", f"kein lesbares Zip: {package}: {type(error).__name__}: {error}",
                      ARGS) from None
    ui.say(f"{title}{result['kind'].upper()} {package.name}: geprüft {', '.join(result['checked']) or '–'}"
           + (f" ({len(result['entries'])} Einträge)" if len(result["entries"]) != len(result["checked"]) else "")
           + (f", Laufzeitdaten {data['files']} Dateien" if data["index"] else "")
           + (", Freigabe-Regel" if args.release else ""))
    result["findings"] = result["findings"] + data["findings"]
    result["hints"] = result["hints"] + data["hints"]
    # Freigabe: kein Import als Beleg (dem fehlen keptTree und Datenordner), keine Lizenz ohne Beleg im Pin
    release = result["findings"] if args.release else result["hints"]
    if record.get("imported"):
        release.append({"code": "apk.record_imported", "abi": None,
                        "message": "der Beleg ist ein Import (fremder Bau, ohne keptTree und ohne Laufzeitdaten): für "
                                   "die Freigabe den eigenen Beleg nehmen"})
    pin = _shipped_pin(recipe, wanted, files)            # was für die ausgelieferte Wahl gilt
    missing = notice.unconfirmed(pin)
    if missing:
        release.append({"code": "notice.unconfirmed", "abi": None,
                        "message": f"Lizenz ohne Beleg im Pin: {', '.join(missing)} (die Freigabe verlangt jeden "
                                   "Beleg)"})
    for code, message in notice.release_problems(pin):                  # Platzhalter
        release.append({"code": code, "abi": None, "message": message})
    if runtime.entries(recipe.pin):
        try:
            checked = apk.check_runtime(package, recipe.pin, recipe.binary, release=args.release, wanted=wanted,
                                        shipped=files)
        except ZIP_ERRORS as error:
            raise EsError("args.package", f"kein lesbares Zip: {package}: {type(error).__name__}: {error}",
                          ARGS) from None
        result["findings"] += checked["findings"]
        result["hints"] += checked["hints"]
        result["runtime"] = {"choices": checked["choices"], "lines": checked["lines"]}
        for line in checked["lines"]:
            ui.say(f"   {title}{line}")
    for item in result["findings"]:
        ui.finding(item["code"], title + item["message"], abi=item["abi"], **extra)
    for item in result["hints"]:
        ui.hint(item["code"], title + item["message"], abi=item["abi"], **extra)
    ui.say("   Ergebnis: " + ("alles da und byte-gleich zum Beleg" if not result["findings"] else
                              f"{len(result['findings'])} Befund(e)"))
    return result, data


def cmd_check_apk(args, root, ui):
    recipes = _recipes(root, args.engines)
    belege = _records(root, recipes, args.record)
    if args.abi:
        for recipe in recipes:
            _check_abis(args.abi, recipe.abis)
    package = Path(args.package)
    if not package.is_file():
        raise EsError("args.package", f"Paket fehlt: {package}", ARGS)
    many = len(recipes) > 1
    chosen = _runtime_choices(recipes, args.runtime_choice, args.release)
    files = _runtime_files(recipes, args.runtime_file)
    details, findings = {}, 0
    for recipe, record in zip(recipes, belege):
        result, data = _check_one(recipe, record, package, args, ui, many, chosen[recipe.name], files[recipe.name])
        findings += len(result["findings"])
        details[recipe.name] = {"kind": result["kind"], "checked": result["checked"], "entries": result["entries"]}
        if data["index"]:
            details[recipe.name]["data"] = {"index": data["index"], "files": data["files"]}
        if "runtime" in result:
            details[recipe.name]["runtime"] = result["runtime"]
    _other_engines(root, recipes, package, ui)
    if many:
        ui.result.update(kind=next(iter(details.values()))["kind"], engines=details)
    else:
        ui.result.update(details[recipes[0].name])
    return FINDING if findings else OK


def _other_engines(root, recipes, package, ui):
    """Hinweis auf Engines dieses Repos, deren Programm im Paket liegt, die aber niemand prüfen wollte."""
    named = {recipe.name for recipe in recipes}
    programs = apk.bundled_programs(package)
    for name in registry.engines(root):
        if name in named:
            continue
        try:
            program = f"lib{registry.load(root, name).binary}.so"
        except Exception:                           # noqa: BLE001 - ein fremdes, unfertiges Rezept stört hier nicht
            continue
        if program in programs:
            ui.hint("apk.engine_unchecked", f"{program} liegt auch im Paket, {name} wurde aber nicht geprüft: "
                                            f"check-apk mit allen Engines der App aufrufen (dazu {name})", engine=name)


def cmd_data(args, root, ui):
    recipe = _load(root, args.engine)
    directory = datatree.data_dir(recipe.pin)
    if not directory:
        raise EsError("data.none", f"{recipe.name} hat keine Laufzeitdaten", ARGS)
    folder = _absolute(args.data_dir if args.data_dir else _default_data(root, recipe))
    into = _absolute(args.into)
    if is_inside(into, folder) or is_inside(folder, into / directory):
        raise EsError("args.into", f"--into {into} überschneidet sich mit {folder}", ARGS)
    index, written, removed = datatree.copy_into(folder, directory, into, WriteGuard())
    total = sum(item["size"] for item in index["files"])
    ui.say(f"{recipe.name}: {into / directory}: {len(index['files'])} Dateien, {fmt_bytes(total)}, version "
           f"{index['version']} ({written} geschrieben, {removed} entfernt)")
    ui.say(f"   Verzeichnis: {into / (directory + '.json')}")
    found = datatree.find_pubspec(into)
    lines = datatree.asset_lines(index, found[1] if found else into.name)
    missing = []
    if found:
        listed = datatree.listed_assets(found[0] / "pubspec.yaml")
        missing = [line for line in lines if line not in listed]
    else:
        ui.hint("data.no_pubspec", f"über {into} liegt keine pubspec.yaml: die Zeilen unten beginnen mit "
                                   f"{into.name}/, bitte an den Ort im App-Projekt anpassen")
    ui.say("   pubspec.yaml, unter flutter: assets: (jede Ordnerebene einzeln, Flutter nimmt Unterordner nicht mit):")
    for line in lines:
        ui.say(f"    - {line}")
    if missing:
        ui.hint("data.pubspec_missing", f"{len(missing)} dieser Zeilen stehen noch nicht in der pubspec.yaml",
                lines=missing)
    elif found:
        ui.say("   alle Zeilen stehen schon in der pubspec.yaml")
    ui.result.update(into=str(into), dataDir=directory, version=index["version"], files=len(index["files"]),
                     written=written, removed=removed, assets=lines, missing=missing)
    return OK


def cmd_libs(args, root, ui):
    recipes = _recipes(root, args.engines)
    belege = _records(root, recipes, args.record)
    if args.abi:
        for recipe in recipes:
            _check_abis(args.abi, recipe.abis)
    out = _absolute(args.out)
    for recipe in recipes:
        own = _default_out(root, recipe)
        if is_inside(out, own) or is_inside(own, out):
            raise EsError("args.out", f"--out {out} überschneidet sich mit {own}", ARGS)
    files = libs.plan([(recipe, record, _default_out(root, recipe)) for recipe, record in zip(recipes, belege)],
                      args.abi)
    for name, missing in libs.uneven(files).items():
        ui.hint("libs.uneven", f"{name} fehlt für {', '.join(missing)}: ein Gerät mit dieser ABI hätte die Engine nicht")
    for recipe in recipes:
        missing = notice.unconfirmed(recipe.pin)
        if missing:
            ui.hint("notice.unconfirmed", f"{recipe.name}: Lizenz ohne Beleg im Pin: {', '.join(missing)} (nicht zur "
                                          "Weitergabe; --release verweigert das)", engine=recipe.name)
    copied, same, removed, strange = libs.collect(files, out, WriteGuard())
    ui.say(f"Lieferordner {out}: {len(files)} Programme ({len(copied)} kopiert, {len(same)} unverändert, "
           f"{len(removed)} entfernt)")
    for name, _abi, source, rel, sha in files:
        ui.say(f"   {rel}: {name}, {fmt_bytes(source.stat().st_size)}, sha256 {sha}")
    for rel in removed:
        ui.say(f"   entfernt: {rel} (früher von hier geliefert)")
    if strange:
        ui.hint("libs.foreign", f"nicht von hier und ohne Beleg: {', '.join(strange[:5])}")
    ui.say(f"   Liste: {libs.list_path(out)}; in der App: engineLibs={out.as_posix()}")
    ui.result.update(out=str(out), files=[{"path": rel, "engine": name, "abi": abi, "sha256": sha}
                                          for name, abi, _source, rel, sha in files],
                     copied=copied, removed=removed, foreign=strange)
    return OK


def cmd_source_bundle(args, root, ui):
    recipes = _recipes(root, args.engines)
    belege = _records(root, recipes, args.record)
    for recipe, record in zip(recipes, belege):
        if not pins.same_source(record, recipe.pin):
            raise EsError("record.stale", f"{recipe.name}: der Beleg gehört nicht zum Pin dieses Rezepts", FINDING)
        notice.record_abis(record, args.abi, recipe.name)              # --abi: vor dem Holen der Quellen prüfen
    _check_label(args.label)
    urls = _source_urls(recipes, args.source_url, args.label)
    chosen = _runtime_choices(recipes, args.runtime_choice, args.release)
    files = _runtime_files(recipes, args.runtime_file)
    for recipe in recipes:
        recipe.pin = _shipped_pin(recipe, chosen[recipe.name], files[recipe.name])     # was die App ausliefert
        if args.release and not urls.get(recipe.name):
            raise EsError("args.source_url", f"{recipe.name}: --release verlangt --source-url (der Ort steht im NOTICE "
                                             "des Pakets und auf der Lizenzseite)", ARGS)
        blocked = notice.release_problems(recipe.pin)                     # Platzhalter
        if args.release and blocked:
            raise EsError(blocked[0][0], f"{recipe.name}: " + "; ".join(message for _code, message in blocked)
                          + " (--release verweigert das)", FINDING)
        if args.release:
            notice.check_release_values(urls.get(recipe.name), args.contact)
        else:
            _release_hints(recipe, ui)
    results = []
    for recipe, record in zip(recipes, belege):
        if len(recipes) > 1:
            ui.say(f"== {recipe.name}")
        results.append(_bundle_one(recipe, record, urls.get(recipe.name), args, root, ui,
                                   shipped=files[recipe.name] is not None))
    if len(results) == 1:
        ui.result.update(results[0])
    else:
        ui.result["bundles"] = [{"engine": recipe.name, **result} for recipe, result in zip(recipes, results)]
    return OK


def _bundle_one(recipe, record, source_url, args, root, ui, shipped=False):
    """Das Quellpaket einer Engine. shipped: die App hat ihre Laufzeitdateien genannt (--runtime-file; der Pin ist
    schon gefiltert)."""
    recipe_files = None
    if args.release:
        state = _release_record(root, recipe, record, "bundle.recipe_dirty")
        recipe_files = [path for path, _mode, _blob in records.tracked_files(root, recipe.name, docs=True)]
        skipped = sorted(set(bundle.worktree_files(root, recipe.name)) - set(recipe_files))
        if skipped:
            ui.hint("bundle.untracked_skipped", f"{len(skipped)} Datei(en) nicht im Git, nicht im Paket: "
                                                + ", ".join(skipped[:5]) + (" …" if len(skipped) > 5 else ""))
    else:
        state = _record_hint(root, recipe, record, "bundle.recipe_dirty", ui)
    caches, guard, store, work = _setup_sources(args, root)
    out_dir = _absolute(args.out if args.out else root / "dist")
    for cache in caches:
        if is_inside(out_dir, cache):
            raise EsError("args.out_in_cache", f"--out {out_dir} liegt im Cache {cache} (nur lesend)", ARGS)
    guard.check(out_dir)
    _caches_outside(caches, out_dir)
    started = time.monotonic()
    sources = fetch.ensure_sources(recipe, store, caches, work, offline=args.offline, guard=guard, ui=ui)
    changed, index = (), None
    if recipe.pin.get("patches"):
        sources = patches.prepare(recipe, sources, work, guard, ui)
        changed = patches.changed_files(work, recipe)
        got = patches.patched_tree(work, recipe)
        if record.get("patchedTree") != got:
            raise EsError("record.stale", f"der Beleg nennt den gepatchten Baum {record.get('patchedTree')}, die "
                                          f"Quellen ergeben {got}", FINDING)
    if datatree.data_dir(recipe.pin):
        index = datatree.build_index(recipe.name, datatree.data_dir(recipe.pin),
                                     datatree.collect(recipe, sources.src))
        if (record.get("data") or {}).get("version") != index["version"]:
            raise EsError("record.stale", f"der Beleg nennt Laufzeitdaten {(record.get('data') or {}).get('version')}, "
                                          f"die Quellen ergeben {index['version']}", FINDING)
    name = bundle.bundle_name(recipe, args.label)
    url = source_url or f"{name}.tar.gz"
    if not source_url:
        ui.hint("bundle.no_source_url", "ohne --source-url nennt NOTICE im Paket nur den Dateinamen")
    text = notice.render_text(notice.build_notice(recipe, record, url, release=args.release, contact=args.contact,
                                                  runtime_shipped=shipped, abis=args.abi))
    path, digest, count = bundle.make_bundle(root, recipe, record, sources, text, out_dir, args.label, guard,
                                             recipe_files=recipe_files, changed=changed, index=index)
    made_with = {"python": sys.version.split()[0], "zlib": zlib.ZLIB_RUNTIME_VERSION,
                 "zlib_ng": getattr(zlib, "ZLIBNG_VERSION", None)}
    ui.say(f"Quellpaket: {path}")
    ui.say(f"   {count} Dateien, {fmt_bytes(path.stat().st_size)}, sha256 {digest}, "
           f"{round(time.monotonic() - started, 1)} s")
    ui.say(f"   daneben: {path.name}.sha256")
    ui.say(f"   erzeugt mit Python {made_with['python']}, zlib {made_with['zlib']}"
           + (f" (zlib-ng {made_with['zlib_ng']})" if made_with["zlib_ng"] else "")
           + ": die gzip-Bytes hängen daran; byte-gleich vergleichbar sind SHA256SUMS und das innere tar")
    return {"bundle": str(path), "sha256": digest, "files": count, "size": path.stat().st_size,
            "made_with": made_with}


def cmd_notice(args, root, ui):
    recipes = _recipes(root, args.engines)
    belege = _records(root, recipes, args.record)
    if args.label:
        _check_label(args.label)
    urls = _source_urls(recipes, args.source_url, args.label)
    chosen = _runtime_choices(recipes, args.runtime_choice, args.release)
    files = _runtime_files(recipes, args.runtime_file)
    for recipe in recipes:
        recipe.pin = _shipped_pin(recipe, chosen[recipe.name], files[recipe.name])     # was die App ausliefert
    results = [notice.build_notice(recipe, record, urls.get(recipe.name), release=args.release, contact=args.contact,
                                   app_store=args.app_store, runtime_shipped=files[recipe.name] is not None,
                                   abis=args.abi)
               for recipe, record in zip(recipes, belege)]
    if args.release:
        for recipe, record in zip(recipes, belege):
            _release_record(root, recipe, record, "notice.recipe_dirty")
    else:                                       # wie source-bundle; auf stderr, das Dokument bleibt unverändert
        for recipe, record in zip(recipes, belege):
            _release_hints(recipe, ui)
            _record_hint(root, recipe, record, "notice.recipe_dirty", ui)
    result = results[0] if len(results) == 1 else notice.merge(recipes, results, args.contact)
    if args.format == "text":
        text = notice.render_text(result, [args.lang] if args.lang else notice.LANGS)
    else:
        text = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    if args.out:
        out = WriteGuard().write_bytes(_absolute(args.out), text.encode("utf-8"))
        print(f"geschrieben: {out} ({fmt_bytes(out.stat().st_size)}, UTF-8)", file=sys.stderr, flush=True)
    else:
        sys.stdout.write(text)
        sys.stdout.flush()
    return OK


RUNTIME_LIST = "runtime.json"


def cmd_runtime(args, root, ui):
    """Laufzeitdateien aus runtime im Pin in einen Ordner der App: Bibliotheken nach
    <ziel>/jniLibs/<abi>/ (zweiter srcDir der App), Modelle nach <ziel>/models/. Jede Datei geprüft (Größe, sha256).
    Hat eine Bibliothek mehr als eine Wahl, ist --choice Pflicht (runtime.choice_required, 2): Welche Fassung die App
    ausliefert, entscheidet sie, nicht die Reihenfolge im Pin. <ziel>/runtime.json nennt je Datei Wahl, ABI, Größe und
    sha256; stammen die ABIs einer Bibliothek aus verschiedenen Wahlen (etwa nach zwei Läufen mit --abi), kommt der
    Hinweis runtime.mixed_choices."""
    recipe = _load(root, args.engine)
    if not runtime.entries(recipe.pin):
        raise EsError("runtime.none", f"{recipe.name} hat keine Laufzeitdateien (runtime im Pin)", ARGS)
    abis = args.abi or recipe.abis
    _check_abis(abis, recipe.abis)
    names = args.name or runtime.names(recipe.pin, "library")
    for name in names:
        runtime.entry(recipe.pin, name)
    libraries = [name for name in names if runtime.entry(recipe.pin, name)["kind"] == "library"]
    if args.choice and not any(runtime.known_choice(recipe.pin, name, args.choice) for name in libraries):
        raise EsError("runtime.choice", f"keine der Bibliotheken hat die Wahl {args.choice!r}", ARGS)
    still = [name for name in libraries if len(runtime.entry(recipe.pin, name)["choices"]) > 1
             and not (args.choice and runtime.known_choice(recipe.pin, name, args.choice))]
    if still:
        ids = ", ".join(item["id"] for name in still for item in runtime.entry(recipe.pin, name)["choices"])
        raise EsError("runtime.choice_required", f"{', '.join(still)} hat mehrere Wahlen ({ids}): --choice <id> nennen, "
                                                 "die Fassung, die die App ausliefert (hat die App schon eine aus einem "
                                                 "anderen Paket, legt sie keine zweite dazu)", ARGS)
    caches, guard, store, work = _setup_sources(args, root)
    out = _absolute(args.out if args.out else root / recipe.name / "out" / "runtime")
    for cache in caches:
        if is_inside(out, cache):
            raise EsError("args.out_in_cache", f"--out {out} liegt im Cache {cache} (nur lesend)", ARGS)
    guard.check(out)
    _caches_outside(caches, out)
    placed = []
    for name in names:
        library = name in libraries
        wanted = args.choice if library and args.choice and runtime.known_choice(recipe.pin, name, args.choice) \
            else None
        for abi in abis if library else [None]:
            found = runtime.find(recipe.name, recipe.pin, name, abi, store=store, caches=caches, work=work,
                                 guard=guard, wanted=wanted, offline=args.offline, ui=ui)
            dest = out / "jniLibs" / abi / name if library else out / "models" / name
            same = dest.is_file() and dest.stat().st_size == found["size"] and sha256_file(dest) == found["sha256"]
            if not same:
                guard.copy(found["path"], dest)
            rel = dest.relative_to(out).as_posix()
            ui.say(f"   {rel}: {fmt_bytes(found['size'])}, sha256 {found['sha256']}, "
                   + ("unverändert" if same else f"aus {found['origin']}")
                   + (f", Wahl {found['choice']}" if found["choice"] else ""))
            placed.append({"path": rel, "size": found["size"], "sha256": found["sha256"], "choice": found["choice"],
                           "copied": not same})
    listed = _runtime_list(out, recipe, placed, guard, ui)
    if libraries:
        ui.say(f"   in der App als zweiter jniLibs-Ordner: {(out / 'jniLibs').as_posix()} (nur, wenn die App diese "
               "Bibliothek nicht schon aus einem anderen Paket hat)")
    ui.result.update(out=str(out), files=placed, list=str(listed))
    return OK


def _runtime_list(out, recipe, placed, guard, ui):
    """Schreibt <ziel>/runtime.json: was im Ziel liegt, je Datei {name, abi, choice, size, sha256}. Einträge früherer
    Läufe bleiben, solange ihre Datei unverändert da ist (Größe und sha256). Liefert den Pfad."""
    path = out / RUNTIME_LIST
    try:
        old = read_json(path) if path.is_file() else {}
    except (OSError, ValueError):
        old = {}
    files = {}
    for rel, item in ((old.get("files") or {}) if isinstance(old, dict) else {}).items():
        dest = out / rel
        same = isinstance(item, dict) and dest.is_file() and dest.stat().st_size == item.get("size")
        if same and sha256_file(dest) == item.get("sha256"):
            files[rel] = item
    for item in placed:
        parts = item["path"].split("/")
        files[item["path"]] = {"name": parts[-1], "abi": parts[1] if parts[0] == "jniLibs" else None,
                               "choice": item["choice"], "size": item["size"], "sha256": item["sha256"]}
    guard.write_json(path, {"format": 1, "engine": recipe.name, "files": files})
    by_name = {}
    for item in files.values():
        if item.get("abi"):
            by_name.setdefault(item["name"], {}).setdefault(str(item.get("choice")), []).append(item["abi"])
    for name, choices in sorted(by_name.items()):
        if len(choices) > 1:
            ui.hint("runtime.mixed_choices", f"{name}: die ABIs im Ziel stammen aus verschiedenen Wahlen ("
                    + "; ".join(f"{choice}: {', '.join(sorted(abis))}" for choice, abis in sorted(choices.items()))
                    + "): Lizenzseite und Quellangebot gelten für eine Wahl; alle ABIs mit derselben --choice holen")
    ui.say(f"   Liste: {path.as_posix()}")
    return path


COMMANDS = {"doctor": cmd_doctor, "build": cmd_build, "record": cmd_record, "smoke": cmd_smoke,
            "check-apk": cmd_check_apk, "data": cmd_data, "libs": cmd_libs, "source-bundle": cmd_source_bundle,
            "notice": cmd_notice, "runtime": cmd_runtime, "import-reference": cmd_import_reference}
