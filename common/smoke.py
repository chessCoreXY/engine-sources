# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Rauchtest per adb: UCI-Dialoge auf dem Gerät, Auswertung, Mitschnitte (auch der Handschlag)

"""Bis zu drei Dialoge je ABI über ``printf … | timeout 120 <programm>``:

1. ``uci``, ``isready``, ``position startpos moves e2e4``, ``go movetime 500``, nach 3 s ``quit``. Erwartet: ``uciok``,
   ``id name`` mit der Kennung aus dem Rezept, ein ``bestmove``, Exit 0.
2. MultiPV: die Antwort auf ``uci`` nennt ``MultiPV`` mit einem Maximum ≥ n; nach ``setoption name MultiPV value n``
   und ``go depth 10`` gibt es in der letzten Tiefe n verschiedene ``multipv``-Nummern. Die Eingabe bleibt offen,
   bis ``bestmove`` kommt (die Shell auf dem Gerät wartet darauf), höchstens 60 s. Nur, wenn das Rezept ``multipv``
   verlangt: Nicht jede Engine kann mehrere Linien.
3. Zusatzsuchen (nur, wenn das Rezept ``searches`` nennt): je Suche eine Stellung, ``go …`` und warten auf
   ``bestmove``, so oft wie verlangt; jede muss genau den erwarteten Zug liefern. Das findet Fehler, die die erste
   Suche nicht zeigt (etwa, weil ihr Zug aus einem Buch kommt).

Braucht die Engine eine Umgebung (``env`` im Rezept) oder Laufzeitdaten, schiebt der Test die Daten vorher auf das
Gerät; ``{dataDir}`` in einem Wert wird der Ordner dort. Läuft ein Programm nicht unter der Übersetzung des Geräts
(``translated: False`` im Rezept), wird die übersetzte ABI übersprungen statt als Fehler gezählt.

Braucht das Programm Argumente (``args`` im Rezept, ``{dir}`` wird der Ordner des Programms auf dem Gerät) oder
Laufzeitdateien (``runtime`` im Rezept, Namen aus ``runtime`` im Pin, etwa eine Bibliothek und ein Modell), lädt der
Test diese Dateien je ABI neben das Programm und hängt die Argumente an jeden Aufruf. Ohne die beiden
Felder sind die Skripte zeichengleich wie vorher. Fehlt eine Laufzeitdatei nur für ABIs, die das Gerät gar nicht testet,
ist das ein Hinweis (``smoke.runtime_missing``); für eine ABI, die getestet würde, bricht der Test vor dem ersten
Hochladen ab.

Der Handschlag sind die Zeilen der Engine vom Start bis einschließlich ``uciok``, mit LF und einem LF am Ende. Nennt
das Rezept ``handshake_varies`` (Zeilenanfänge, deren Rest vom Gerät abhängt, etwa eine gemessene Spielstärke), geht
jede solche Zeile nur bis zu diesem Anfang in die sha256 im Beleg ein; der Mitschnitt ``handshake.txt`` bleibt, wie er
kam. Mitschnitte liegen unter ``<transcripts>/<engine>/<abi>/``.

``timeout`` gibt es in der Shell älterer Android-Stände (vor etwa Android 8) nicht; dann läuft der Dialog ohne die
Grenze auf dem Gerät, und es bleibt das Zeitlimit des adb-Aufrufs auf dem Rechner.
"""

import re
import shlex
import time
from pathlib import Path

from . import datatree
from .errors import SOURCE, EsError, FINDING
from .fsutil import sha256_bytes, sha256_file

DEVICE_ROOT = "/data/local/tmp/engine-sources"
DIALOG1 = ("uci", "isready", "position startpos moves e2e4", "go movetime 500")
DIALOG2 = ("uci", "setoption name MultiPV value {n}", "isready", "position startpos", "go depth 10")


def _printf(lines):
    return "printf '" + "".join(f"{line}\\n" for line in lines) + "'"


TIMEOUT = "T=; command -v timeout >/dev/null 2>&1 && T='timeout 120'; "
DIR = "{dir}"
PLACE = re.compile(r"\{[^{}]*\}")


def _assign(env):
    """Zuweisungen vor dem Programm ('' ohne Umgebung)."""
    return "".join(f"{name}={shlex.quote(value)} " for name, value in sorted((env or {}).items()))


def _args(args):
    """Argumente hinter dem Programm ('' ohne Argumente), für die Shell des Geräts gequotet."""
    return "".join(f" {shlex.quote(arg)}" for arg in args or ())


def dialog1_script(remote, env=None, args=None):
    return (f"{TIMEOUT}{{ {_printf(DIALOG1)}; sleep 3; printf 'quit\\n'; }} | {_assign(env)}$T {remote}{_args(args)} 2>&1; "
            f"echo \"exit=$?\"")


def dialog2_lines(n):
    return [line.format(n=n) for line in DIALOG2]


def dialog2_script(remote, folder, n, env=None, args=None):
    log = f"{folder}/multipv.out"
    wait = (f"i=0; while [ $i -lt 600 ]; do grep -q '^bestmove' {log} 2>/dev/null && break; sleep 0.1; "
            f"i=$((i+1)); done")
    return (f"{TIMEOUT}rm -f {log}; {{ {_printf(dialog2_lines(n))}; {wait}; printf 'quit\\n'; }} | "
            f"{_assign(env)}$T {remote}{_args(args)} > {log} 2>&1; echo \"exit=$?\" >> {log}; cat {log}; rm -f {log}")


SAFE = re.compile(r"[A-Za-z0-9 ./_=:+-]+")


def search_runs(searches):
    """[(UCI-Zeilen, erlaubte Züge)] aus ``searches`` des Rezepts, jede so oft wie ``repeat`` sagt."""
    runs = []
    for search in searches or []:
        lines = [f"position {search['position']}", f"go {search['go']}"]
        if not all(SAFE.fullmatch(line) for line in lines):
            raise EsError("smoke.recipe", f"searches: unzulässige Zeichen in {lines!r}", SOURCE)
        moves = search["bestmove"]
        moves = (moves,) if isinstance(moves, str) else tuple(moves)
        runs += [(lines, moves)] * int(search.get("repeat", 1))
    return runs


def dialog3_script(remote, folder, runs, env=None, args=None):
    """Nach jedem ``go`` wartet die Shell, bis das nächste ``bestmove`` da ist (höchstens 30 s): Manche Engine verwirft,
    was während einer Suche ankommt."""
    log = f"{folder}/searches.out"
    steps = [_printf(("uci", "isready"))]
    for number, (lines, _moves) in enumerate(runs, 1):
        steps.append(_printf(lines))
        steps.append(f"i=0; while [ $i -lt 300 ]; do c=$(grep -c '^bestmove' {log} 2>/dev/null); "
                     f"[ \"${{c:-0}}\" -ge {number} ] && break; sleep 0.1; i=$((i+1)); done")
    return (f"{TIMEOUT}rm -f {log}; {{ {'; '.join(steps)}; printf 'quit\\n'; }} | {_assign(env)}$T {remote}{_args(args)} "
            f"> {log} 2>&1; echo \"exit=$?\" >> {log}; cat {log}; rm -f {log}")


def lines_of(text):
    text = (text or "").replace("\r", "")
    return text.rstrip("\n").split("\n") if text.strip() else []


def handshake(lines):
    return lines[:lines.index("uciok") + 1] if "uciok" in lines else []


def handshake_text(lines):
    """Format der Vergleichsdatei für den Handschlag: Zeilen bis einschließlich uciok, LF, ein LF am Ende."""
    shake = handshake(lines)
    return "\n".join(shake) + "\n" if shake else ""


def engine_id(lines):
    return next((line[len("id name "):] for line in lines if line.startswith("id name ")), None)


def first_bestmove(lines):
    return next((line for line in lines if line.startswith("bestmove")), None)


def exit_line(lines):
    return next((line for line in reversed(lines) if line.startswith("exit=")), None)


def option_spin_max(lines, name):
    pattern = re.compile(rf"^option name {re.escape(name)} type spin\b.*\bmax (\d+)")
    for line in lines:
        match = pattern.match(line)
        if match:
            return int(match.group(1))
    return None


def multipv_count(lines):
    """Zahl der verschiedenen multipv-Nummern in der tiefsten Tiefe (nur info-Zeilen mit pv)."""
    depths = {}
    for line in lines:
        tokens = line.split()
        if not tokens or tokens[0] != "info" or "multipv" not in tokens or "depth" not in tokens or "pv" not in tokens:
            continue
        try:
            depth = int(tokens[tokens.index("depth") + 1])
            number = int(tokens[tokens.index("multipv") + 1])
        except (ValueError, IndexError):
            continue
        depths.setdefault(depth, set()).add(number)
    return len(depths[max(depths)]) if depths else 0


RECIPE_KEYS = ("expect_id", "expect_lines", "multipv", "searches", "env", "translated", "handshake_varies", "args",
               "runtime")


def _texts(value):
    return isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value)


def recipe_problems(expect, pin=None):
    """Was an ``smoke`` im Rezept nicht stimmt (leer: gut); ``expect_id`` ist Pflicht und nie leer. Mit pin: jeder
    Name unter ``runtime`` steht im Pin."""
    if not isinstance(expect, dict):
        return ["smoke: Objekt verlangt"]
    found = []
    unknown = sorted(set(expect) - set(RECIPE_KEYS))
    if unknown:
        found.append(f"smoke: unbekanntes Feld {unknown[0]!r} (erlaubt: {', '.join(RECIPE_KEYS)})")
    if not isinstance(expect.get("expect_id"), str) or not expect["expect_id"].strip():
        found.append("smoke.expect_id fehlt oder ist leer (Text, der in 'id name …' stehen muss)")
    for key in ("expect_lines", "handshake_varies"):
        if key in expect and not _texts(expect[key]):
            found.append(f"smoke.{key}: Liste von Zeilenanfängen verlangt")
    multipv = expect.get("multipv")
    if multipv is not None and (not isinstance(multipv, int) or isinstance(multipv, bool) or multipv < 2):
        found.append("smoke.multipv: ganze Zahl ab 2 verlangt (oder weglassen)")
    env = expect.get("env")
    if env is not None and (not isinstance(env, dict) or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in env.items())):
        found.append("smoke.env: Objekt {Name: Text} verlangt")
    if "translated" in expect and not isinstance(expect["translated"], bool):
        found.append("smoke.translated: true oder false verlangt")
    searches = expect.get("searches")
    if searches is not None and (not isinstance(searches, list) or not all(
            isinstance(item, dict) and {"position", "go", "bestmove"} <= set(item) for item in searches)):
        found.append("smoke.searches: Liste aus {position, go, bestmove[, repeat]} verlangt")
    args = expect.get("args")
    if args is not None and (not isinstance(args, list) or not all(isinstance(arg, str) for arg in args)
                             or any(PLACE.sub("", arg.replace(DIR, "")) != arg.replace(DIR, "") for arg in args)):
        found.append("smoke.args: Liste von Texten verlangt; Platzhalter nur {dir}")
    names = expect.get("runtime")
    if names is not None and not _texts(names):
        found.append("smoke.runtime: Liste von Namen aus runtime im Pin verlangt")
    elif names and pin is not None:
        known = pin.get("runtime") if isinstance(pin.get("runtime"), dict) else {}
        unknown = [name for name in names if name not in known]
        if unknown:
            found.append(f"smoke.runtime: {unknown[0]!r} steht nicht unter runtime im Pin")
    return found


def masked_handshake(text, varies):
    """Der Handschlag für die sha256 im Beleg: jede Zeile, die mit einem Anfang aus varies beginnt, nur bis dorthin."""
    if not varies:
        return text
    lines = []
    for line in text.split("\n"):
        prefix = next((item for item in varies if line.startswith(item)), None)
        lines.append(prefix if prefix is not None else line)
    return "\n".join(lines)


def evaluate_uci(lines, expect_id):
    shake = handshake(lines)
    name = engine_id(shake or lines)
    bestmove = first_bestmove(lines)
    end = exit_line(lines)
    errors = []
    if not shake:
        errors.append("kein uciok")
    if not name or expect_id not in name:
        errors.append(f"id name {name!r} enthält nicht {expect_id!r}")
    if not bestmove:
        errors.append("kein bestmove")
    if end != "exit=0":
        errors.append(f"Ende {end!r} statt 'exit=0'")
    return {"ok": not errors, "id": name, "bestmove": bestmove, "exit": end, "errors": errors}


def evaluate_multipv(lines, n):
    maximum = option_spin_max(lines, "MultiPV")
    count = multipv_count(lines)
    end = exit_line(lines)
    errors = []
    if end != "exit=0":
        errors.append(f"Ende {end!r} statt 'exit=0'")
    if maximum is None or maximum < n:
        errors.append(f"Option MultiPV mit Maximum {maximum} (verlangt ≥ {n})")
    if count != n:
        errors.append(f"{count} verschiedene multipv-Linien in der letzten Tiefe (verlangt {n})")
    if not first_bestmove(lines):
        errors.append("kein bestmove nach go depth 10")
    return {"ok": not errors, "max": maximum, "lines": count, "exit": end, "errors": errors}


def evaluate_searches(lines, runs):
    """Jede Suche genau ein ``bestmove`` mit einem erlaubten Zug, Ende mit exit=0."""
    moves = [line for line in lines if line.startswith("bestmove")]
    end = exit_line(lines)
    errors = []
    if end != "exit=0":
        errors.append(f"Ende {end!r} statt 'exit=0'")
    if len(moves) != len(runs):
        errors.append(f"{len(moves)} bestmove für {len(runs)} Suchen")
    for number, (line, (_sent, allowed)) in enumerate(zip(moves, runs), 1):
        if line.split()[1:2] not in [[move] for move in allowed]:
            errors.append(f"Suche {number}: {line!r} statt {' oder '.join(allowed)}")
    return {"ok": not errors, "moves": moves, "exit": end, "errors": errors}


def evaluate_lines(lines, expected):
    """Zeilenanfänge, die der Handschlag enthalten muss (``expect_lines`` im Rezept)."""
    return [f"keine Zeile {text!r} im Handschlag" for text in expected or []
            if not any(line.startswith(text) for line in handshake(lines))]


def transcript(sent, lines):
    """Mitschnitt beider Richtungen: '> ' gesendet, '< ' empfangen."""
    return "".join(f"> {line}\n" for line in sent) + "".join(f"< {line}\n" for line in lines)


def device_text(adb):
    model = adb.getprop("ro.product.model")
    release = adb.getprop("ro.build.version.release")
    level = adb.getprop("ro.build.version.sdk")
    return f"{model}, Android {release} (API {level})"


def check_against_record(record, from_dir, abis, binary):
    """Vor jedem adb-Aufruf: jedes vorhandene Programm der verlangten ABIs passt zum Beleg (sha256)."""
    if record is None:
        return
    recorded = record.get("abis") or {}
    for abi in abis:
        local = Path(from_dir) / abi / f"lib{binary}.so"
        if not local.is_file():
            continue
        want = recorded.get(abi) if isinstance(recorded, dict) else None
        if not isinstance(want, dict) or want.get("sha256") != sha256_file(local):
            raise EsError("record.stale", f"{abi}: {local} passt nicht zum Beleg (sha256); erst es.py record",
                          FINDING)


def check_data(recipe, folder, record):
    """Vor jedem adb-Aufruf: die Laufzeitdaten passen zu ihrem Verzeichnis und zum Beleg; liefert das Verzeichnis."""
    directory = datatree.data_dir(recipe.pin)
    if not directory:
        return None
    index = datatree.read_index(datatree.index_path(folder, directory))
    found = datatree.problems(folder, index)
    want = ((record or {}).get("data") or {}).get("version")
    if found or (record is not None and want != index["version"]):
        raise EsError("record.stale", f"{Path(folder) / directory} passt nicht zum "
                      + (f"Verzeichnis: {', '.join(found[:3])}" if found else "Beleg (version); erst es.py record"),
                      FINDING)
    return index


def device_env(recipe, data_folder):
    """Die Umgebung aus dem Rezept, ``{dataDir}`` eingesetzt."""
    env = {}
    for name, value in (recipe.smoke.get("env") or {}).items():
        if "{dataDir}" in value and not data_folder:
            raise EsError("smoke.recipe", f"{name} braucht {{dataDir}}, der Pin nennt keine Laufzeitdaten", SOURCE)
        env[name] = value.replace("{dataDir}", data_folder or "")
    return env


def device_args(recipe, folder):
    """Die Argumente aus dem Rezept, ``{dir}`` eingesetzt (der Ordner des Programms auf dem Gerät)."""
    return [arg.replace(DIR, folder) for arg in recipe.smoke.get("args") or []]


def skip_reason(abi, abilist, local, explicit, translated=True):
    """Warum eine ABI nicht getestet wird; None: sie wird getestet. ``abi_not_on_device``, ``missing`` (ausdrücklich
    verlangt, aber nicht gebaut: ein Befund), ``not_built``, ``translated`` (läuft nur übersetzt, und das Rezept sagt,
    dass das Programm das nicht kann)."""
    if abi not in abilist:
        return "abi_not_on_device"
    if not Path(local).is_file():
        return "missing" if explicit else "not_built"
    if abi != abilist[0] and not translated:
        return "translated"
    return None


def run_smoke(adb, recipe, *, from_dir, abis, explicit, record, transcripts, keep, guard, ui, data_dir=None,
              runtime_files=None, runtime_missing=None):
    """Rauchtest je ABI; liefert {abi: Ergebnis} und schreibt Mitschnitte. Befunde gehen an ui.

    Wird keine einzige ABI getestet (nichts gebaut, oder das Gerät kann keine gebaute ABI), ist das der Befund
    ``smoke.nothing_tested``: Ein grünes Ergebnis ohne Test gibt es nicht.

    runtime_files: {ABI: [(Name, Datei, {size, sha256, choice})]}, schon gegen den Pin geprüft; sie
    gehen vor dem ersten Dialog neben das Programm. runtime_missing: {ABI: EsError} für gebaute ABIs, denen eine
    Laufzeitdatei fehlt: Wird eine davon getestet, bricht der Test mit diesem Fehler ab, bevor etwas hochgeladen wird;
    sonst ein Hinweis."""
    binary = recipe.binary
    bad = recipe_problems(recipe.smoke, recipe.pin)
    if bad:
        raise EsError("smoke.recipe", f"{recipe.name}: " + "; ".join(bad), SOURCE)
    check_against_record(record, from_dir, abis, binary)          # vor jedem adb-Aufruf
    index = check_data(recipe, data_dir, record)
    remote_data = f"{DEVICE_ROOT}/data/{index['dataDir']}" if index else None
    env = device_env(recipe, remote_data)
    expect = recipe.smoke
    runs = search_runs(expect.get("searches"))
    adb.require_ready()
    abilist = [abi for abi in adb.getprop("ro.product.cpu.abilist").split(",") if abi]
    device = device_text(adb)
    ui.say(f"   Gerät: {device}, ABIs {','.join(abilist)}")
    n = expect.get("multipv")
    translated = expect.get("translated", True)
    for abi, error in (runtime_missing or {}).items():      # vor dem ersten Hochladen
        if abi not in abis:
            continue
        if skip_reason(abi, abilist, Path(from_dir) / abi / f"lib{binary}.so", explicit, translated) is None:
            raise error
        ui.hint("smoke.runtime_missing", f"{abi}: {error.message}; diese ABI wird auf diesem Gerät nicht getestet",
                abi=abi)
    results, pushed_data = {}, False
    try:
        for abi in abis:
            local = Path(from_dir) / abi / f"lib{binary}.so"
            reason = skip_reason(abi, abilist, local, explicit, translated)
            if reason == "abi_not_on_device":
                ui.hint("smoke.abi_not_on_device", f"{abi}: nicht in ro.product.cpu.abilist, übersprungen")
                results[abi] = {"device": device, "ok": None, "skipped": "abi_not_on_device"}
                continue
            if reason in ("missing", "not_built"):
                if explicit:
                    ui.finding("smoke.failed", f"{abi}: {local} fehlt", abi=abi)
                    results[abi] = {"device": device, "ok": False, "errors": ["Programm fehlt"]}
                else:
                    ui.hint("smoke.not_built",
                            f"{abi}: das Gerät kann {abi}, aber {local} fehlt (nicht gebaut), übersprungen")
                    results[abi] = {"device": device, "ok": None, "skipped": "not_built"}
                continue
            if reason == "translated":
                ui.hint("smoke.translated_skipped", f"{abi}: läuft auf diesem Gerät nur übersetzt, und das Rezept sagt, "
                                                    "dass das Programm das nicht kann; übersprungen")
                results[abi] = {"device": device, "ok": None, "skipped": "translated"}
                continue
            folder = f"{DEVICE_ROOT}/{abi}"
            remote = f"{folder}/{local.name}"
            started = time.monotonic()
            if index and not pushed_data:
                adb.shell(f"mkdir -p {DEVICE_ROOT}/data && rm -rf {remote_data}", check=True)
                adb.push(Path(data_dir) / index["dataDir"], f"{DEVICE_ROOT}/data/")
                pushed_data = True
            adb.shell(f"mkdir -p {folder}", check=True)
            adb.push(local, remote)
            for name, path, _info in (runtime_files or {}).get(abi, []):
                adb.push(path, f"{folder}/{name}")
            args = device_args(recipe, folder)
            adb.shell(f"chmod 755 {remote}", check=True)
            pushed = time.monotonic()
            first = lines_of(adb.shell(dialog1_script(remote, env, args), timeout=300).stdout)
            uci = evaluate_uci(first, expect["expect_id"])
            uci["errors"] += evaluate_lines(first, expect.get("expect_lines"))
            uci["ok"] = not uci["errors"]
            second = third = None
            multipv = searches = {"ok": True}
            if n:
                second = lines_of(adb.shell(dialog2_script(remote, folder, n, env, args), timeout=300).stdout)
                multipv = evaluate_multipv(second, n)
            if runs:
                third = lines_of(adb.shell(dialog3_script(remote, folder, runs, env, args),
                                           timeout=300 + 40 * len(runs)).stdout)
                searches = evaluate_searches(third, runs)
            shake = handshake_text(first)
            varies = expect.get("handshake_varies") or []
            hashed = masked_handshake(shake, varies)
            result = {"device": device, "ok": uci["ok"] and multipv["ok"] and searches["ok"], "id": uci["id"],
                      "bestmove": uci["bestmove"], "exit": uci["exit"], "translated": abi != abilist[0],
                      "seconds": round(time.monotonic() - pushed, 1),
                      "push_seconds": round(pushed - started, 1),
                      "handshake": f"sha256:{sha256_bytes(hashed.encode('utf-8'))}" if shake else None}
            if varies and shake:
                result["handshake_varies"] = list(varies)
            if index:
                result["data"] = index["version"]           # mit welchen Laufzeitdaten getestet (record.keep_smoke)
            if (runtime_files or {}).get(abi):
                result["runtime"] = {name: dict(info) for name, _path, info in runtime_files[abi]}
            if n:
                result.update(multipv=multipv["lines"], multipv_max=multipv["max"])
            if runs:
                result["searches"] = searches["moves"]
            if transcripts:
                base = Path(transcripts) / recipe.name / abi
                guard.write_text(base / "uci.txt", transcript([*DIALOG1, "(nach 3 s) quit"], first))
                if n:
                    guard.write_text(base / "multipv.txt",
                                     transcript([*dialog2_lines(n), "(nach bestmove) quit"], second))
                if runs:
                    sent = ["uci", "isready", *(line for lines, _moves in runs for line in lines),
                            "(je go nach bestmove weiter, am Ende) quit"]
                    guard.write_text(base / "searches.txt", transcript(sent, third))
                if shake:
                    guard.write_text(base / "handshake.txt", shake)
            if not uci["ok"]:
                ui.finding("smoke.failed", f"{abi}: " + "; ".join(uci["errors"]), abi=abi)
            if not multipv["ok"]:
                ui.finding("smoke.multipv", f"{abi}: " + "; ".join(multipv["errors"]), abi=abi)
            if not searches["ok"]:
                ui.finding("smoke.searches", f"{abi}: " + "; ".join(searches["errors"]), abi=abi)
            results[abi] = result
            state = "ok" if result["ok"] else "FEHLER"
            more = f", MultiPV {multipv['lines']} (max {multipv['max']})" if n else ""
            more += f", {len(searches['moves'])} Zusatzsuchen" if runs else ""
            ui.say(f"   {abi}: {state}, {uci['id']} -> {uci['bestmove']}{more}, "
                   f"{result['seconds']} s (Hochladen {result['push_seconds']} s), "
                   f"übersetzt: {'ja' if result['translated'] else 'nein'}")
    finally:
        if not keep:
            adb.shell(f"rm -rf {DEVICE_ROOT}")
    if not any(result.get("ok") is not None for result in results.values()):
        built = [abi for abi in abis if (Path(from_dir) / abi / f"lib{binary}.so").is_file()]
        ui.finding("smoke.nothing_tested",
                   f"keine ABI getestet (verlangt: {', '.join(abis)}; das Gerät kann: {','.join(abilist) or '–'}; "
                   f"gebaut unter {from_dir}: {', '.join(built) or '–'})")
    return results
