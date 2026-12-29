# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Programme starten (Zeitlimit, Ausgabe kürzen, stdin geschlossen, saubere Git-Umgebung)

import os
import subprocess

from .errors import BUILD, EsError

# Diese Variablen lenken Git auf ein anderes Repo, einen anderen Index oder andere Objekte (z. B. in einem Hook
# gesetzt). Das Werkzeug liest immer genau den Ordner, den es mit -C nennt.
GIT_REDIRECTS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_PREFIX")


def git_env(environ=None):
    """Umgebung für Git: ohne Umlenkungen, ohne Passwortfrage am Terminal."""
    environ = os.environ if environ is None else environ
    env = {key: value for key, value in environ.items() if key.upper() not in GIT_REDIRECTS}
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def short(cmd, words=4):
    """Die ersten Wörter eines Aufrufs, für Meldungen."""
    parts = [str(part) for part in cmd]
    return " ".join(parts[:words]) + (" …" if len(parts) > words else "")


def tail(text, lines=25):
    """Die letzten Zeilen einer Ausgabe."""
    return "\n".join((text or "").splitlines()[-lines:])


def run(cmd, *, cwd=None, env=None, timeout=None, check=True, binary=False, input=None,
        code="proc.failed", rc=BUILD):
    """Startet cmd (Liste, ohne Shell) und sammelt stdout/stderr.

    Bei check=True wird ein Rückgabewert ungleich 0 zu EsError(code, …, rc) mit den letzten Zeilen der Ausgabe.
    binary=True liefert Bytes (für git archive). Ohne input ist stdin geschlossen (DEVNULL): ``adb shell`` liest
    sonst die Eingabe des Aufrufers leer, und ein Programm, das fragt, wartet nicht bis zum Zeitlimit.
    """
    cmd = [str(part) for part in cmd]
    options = {"cwd": cwd, "env": env, "timeout": timeout, "capture_output": True}
    if input is None:
        options["stdin"] = subprocess.DEVNULL
    else:
        options["input"] = input
    if not binary:
        options.update(text=True, encoding="utf-8", errors="replace")
    try:
        result = subprocess.run(cmd, **options)
    except FileNotFoundError:
        raise EsError(code, f"Programm nicht gefunden: {cmd[0]}", rc) from None
    except subprocess.TimeoutExpired:
        raise EsError(code, f"Zeitlimit von {timeout} s überschritten: {short(cmd)}", rc) from None
    if check and result.returncode != 0:
        if binary:
            output = (result.stderr or b"").decode("utf-8", "replace")
        else:
            output = (result.stdout or "") + (result.stderr or "")
        raise EsError(code, f"fehlgeschlagen (Rückgabe {result.returncode}): {short(cmd)}\n{tail(output)}", rc)
    return result
