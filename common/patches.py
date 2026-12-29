# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Patches: prüfen, auf eine Arbeitskopie anwenden (git apply ohne Einfluss der Git-Einstellungen)

"""Der Quellbaum im Speicher bleibt unverändert und wird wie immer gegen den Pin geprüft. Patches wirken nur auf die
Arbeitskopie ``<work>/<engine>/tree``.

- Die Patch-Dateien liegen im Repo mit LF; ``sha256`` im Pin gilt für genau diese Bytes. ``newline`` nennt das
  Zeilenende der **Quellen**: Mit ``crlf`` bekommen die Zeilen in den Abschnitten (Kontext, plus, minus) vor dem
  Anwenden CRLF; die Kopfzeilen bleiben.
- Angewendet wird mit ``git apply`` im Ordner der Arbeitskopie, ohne globale, System- oder Repo-Einstellungen und
  ohne das Git-Repo, in dem der Arbeitsordner vielleicht liegt. (Sonst ließe ``git apply`` in einem Unterordner eines
  Repos Dateien **still** aus und meldete trotzdem Erfolg.)
- Danach wird nachgerechnet: jede Datei, die ein Patch nennt, hat sich geändert, und keine andere. Die Prüfsumme des
  gepatchten Baums (filelist.py) steht im Beleg; nennt der Pin ``patchedTree``, muss sie gleich sein.
"""

import re
import shutil
from pathlib import Path

from . import filelist, pins, proc
from .errors import SOURCE, EsError
from .fetch import Sources
from .fsutil import read_json, sha256_bytes

HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
STATE_FORMAT = 1


class Patch:
    """Ein Patch des Pins, mit geprüftem Inhalt (LF)."""

    def __init__(self, folder, meta):
        self.meta = meta
        self.file = meta["file"]
        self.sha256 = meta["sha256"]
        self.newline = meta["newline"]
        path = Path(folder) / self.file
        data = path.read_bytes()
        if b"\r" in data:
            raise EsError("patch.newline", f"{self.file}: die Patch-Datei selbst muss LF haben (das Zeilenende der "
                                           "Quellen steht in 'newline')", SOURCE)
        if sha256_bytes(data) != self.sha256:
            raise EsError("patch.hash", f"{self.file}: sha256 {sha256_bytes(data)} statt {self.sha256} im Pin", SOURCE)
        try:
            self.text = data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise EsError("patch.newline", f"{self.file}: kein UTF-8 ({error})", SOURCE) from None
        self.files = touched(self.text)
        if not self.files:
            raise EsError("patch.failed", f"{self.file}: kein Abschnitt 'diff' gefunden", SOURCE)
        bad = [name for name in self.files if not pins.relative(name)]
        if bad:
            raise EsError("patch.failed", f"{self.file}: unzulässiger Pfad {bad[0]!r}", SOURCE)

    def prepared(self):
        """Die Bytes für git apply, mit dem Zeilenende der Quellen."""
        text = with_crlf(self.text) if self.newline == "crlf" else self.text
        return text.encode("utf-8")


def _name(line):
    """Dateiname einer ---/+++-Zeile ohne a/ bzw. b/; None für /dev/null."""
    name = line[4:].split("\t", 1)[0].strip()
    if name == "/dev/null":
        return None
    return name.split("/", 1)[1] if "/" in name else name


def _lines(text):
    """(Zeile, ob sie in einem Abschnitt liegt) je Zeile eines Patches."""
    left_old = left_new = 0
    for line in text.split("\n"):
        if left_old > 0 or left_new > 0:
            mark = line[:1]
            if mark == "-":
                left_old -= 1
            elif mark == "+":
                left_new -= 1
            elif mark != "\\":                      # Kontext (auch eine ganz leere Zeile)
                left_old -= 1
                left_new -= 1
            yield line, True
            continue
        match = HUNK.match(line)
        if match:
            left_old = int(match.group(1)) if match.group(1) is not None else 1
            left_new = int(match.group(2)) if match.group(2) is not None else 1
        yield line, False


def touched(text):
    """Die Dateien, die ein Patch ändert (sortiert): aus den ---/+++-Zeilen und aus Umbenennungen."""
    names = set()
    for line, inside in _lines(text):
        if inside:
            continue
        if line.startswith(("--- ", "+++ ")):
            name = _name(line)
            if name:
                names.add(name)
        elif line.startswith(("rename from ", "rename to ", "copy to ")):
            names.add(line.split(" ", 2)[2].strip())
    return sorted(names)


def with_crlf(text):
    """Zeilen in den Abschnitten mit CRLF; Kopfzeilen und '\\ No newline' bleiben."""
    result = []
    for line, inside in _lines(text):
        if inside and not line.startswith("\\"):
            result.append((line or " ") + "\r")     # eine leere Kontextzeile heißt in einem Patch ' '
        else:
            result.append(line)
    return "\n".join(result)


def load(recipe):
    """Die Patches des Pins, geprüft (leer ohne Patches)."""
    pins.require(pins.patch_problems(recipe.pin, recipe.folder), f"{recipe.name}: pin.json")
    return [Patch(recipe.folder, meta) for meta in recipe.pin.get("patches") or []]


def fingerprint(pin):
    """{Datei: {sha256, newline}} für Stempel-Schlüssel und Beleg."""
    return {patch["file"]: {"sha256": patch["sha256"], "newline": patch["newline"]}
            for patch in pin.get("patches") or []}


def apply_env(folder, environ=None):
    """Umgebung für git apply: keine Einstellungen von außen, kein Repo."""
    env = {key: value for key, value in proc.git_env(environ).items()
           if not key.upper().startswith("GIT_CONFIG") and key.upper() not in ("XDG_CONFIG_HOME", "GIT_ATTR_SOURCE")}
    nowhere = Path(folder) / ".no-git"
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
                "GIT_ATTR_NOSYSTEM": "1", "GIT_DIR": str(nowhere), "GIT_CEILING_DIRECTORIES": str(folder)})
    return env


def apply(tree, patch, work):
    """Wendet einen Patch auf tree an; patch.failed (4), wenn er nicht passt oder nicht alles ändert, was er nennt."""
    tree, work = Path(tree), Path(work)
    prepared = work / (Path(patch.file).name + ".prepared")
    prepared.write_bytes(patch.prepared())
    before = {name: _state(tree / name) for name in patch.files}
    command = ["git", "-c", "core.autocrlf=false", "-c", "core.eol=lf", "-c", "core.attributesFile=/dev/null",
               "-c", "apply.whitespace=nowarn", "-c", "apply.ignoreWhitespace=no", "apply", "--whitespace=nowarn",
               "-p1"]
    env = apply_env(tree.parent)
    try:
        for extra in (["--check"], []):
            result = proc.run([*command, *extra, prepared], cwd=tree, env=env, check=False, timeout=300,
                              code="patch.failed", rc=SOURCE)
            if result.returncode != 0:
                text = " ".join(((result.stdout or "") + (result.stderr or "")).split())[:400]
                raise EsError("patch.failed", f"{patch.file} passt nicht auf die Quellen: {text}", SOURCE)
    finally:
        prepared.unlink(missing_ok=True)
    same = [name for name in patch.files if _state(tree / name) == before[name]]
    if same:
        raise EsError("patch.failed", f"{patch.file}: git apply meldet Erfolg, aber unverändert: {', '.join(same)}",
                      SOURCE)


def _state(path):
    return filelist.entry(path, path.name) if path.is_file() else None


def differences(before, after):
    """[(Pfad, sha256 vorher oder None, sha256 nachher oder None)] zweier Listen aus filelist.scan()."""
    old = {item["path"]: item["sha256"] for item in before}
    new = {item["path"]: item["sha256"] for item in after}
    return [(name, old.get(name), new.get(name)) for name in sorted(old.keys() | new.keys())
            if old.get(name) != new.get(name)]


def wants_copy(recipe):
    return bool(recipe.pin.get("patches")) or bool(getattr(recipe, "copy_tree", False))


def prepare(recipe, sources, work, guard, ui):
    """Sources mit der (gepatchten) Arbeitskopie als src. Ohne Patches und ohne ``copy_tree`` bleibt alles, wie es ist.

    Eine vorhandene Arbeitskopie wird nur benutzt, wenn sie zu Pin und Patches passt und ihre nachgerechnete Prüfsumme
    noch stimmt; sonst entsteht sie neu."""
    base = Path(work) / recipe.name
    sources.work = base
    if not wants_copy(recipe):
        return sources
    patches = load(recipe)
    tree, state_path = base / "tree", base / "tree.json"
    wanted = {"format": STATE_FORMAT, "source": pins.stamp_source(recipe.pin), "patches": fingerprint(recipe.pin)}
    state = _read_state(state_path)
    pinned = recipe.pin.get("patchedTree")
    if state and state.get("wanted") == wanted and tree.is_dir() and state.get("changed") is not None \
            and (not pinned or state.get("tree") == pinned) and state.get("tree") == digest(tree):
        ui.say(f"   Arbeitskopie: {_count(len(patches))}, Baum {state['tree'][:19]}… (nachgerechnet)")
    else:
        part = guard.check(base / "tree.part")
        guard.mkdir(base)
        guard.rmtree(part)
        guard.rmtree(tree)
        shutil.copytree(sources.pristine, part, symlinks=True)
        before = filelist.scan(part)
        for patch in patches:
            apply(part, patch, base)
        after = filelist.scan(part)
        changed = differences(before, after)
        named = {name for patch in patches for name in patch.files}
        strange = [name for name, _old, _new in changed if name not in named]
        if strange:
            raise EsError("patch.failed", f"geändert, aber in keinem Patch genannt: {', '.join(strange[:5])}", SOURCE)
        got = f"sha256:{filelist.version(after)}"
        if pinned and got != pinned:
            raise EsError("patch.tree_mismatch", f"der gepatchte Baum ergibt {got} statt {pinned} (patchedTree)",
                          SOURCE)
        guard.replace(part, tree)
        state = {"wanted": wanted, "tree": got, "changed": [list(item) for item in changed]}
        guard.write_json(state_path, state)
        ui.say(f"   Arbeitskopie: {_count(len(patches))}, {len(changed)} Datei(en) geändert, Baum {got}")
    return Sources(tree, sources.nets, sources.stamp, pristine=sources.pristine, archive=sources.archive,
                   modules=sources.modules, work=base)


def _count(number):
    return "ohne Patch" if not number else f"{number} Patch" if number == 1 else f"{number} Patches"


def digest(tree):
    return f"sha256:{filelist.folder_version(tree)}"


def _read_state(path):
    try:
        state = read_json(path)
    except (OSError, ValueError):
        return None
    return state if isinstance(state, dict) else None


def changed_files(work, recipe):
    """Die Liste (Pfad, sha256 vorher, nachher) der Arbeitskopie, wie prepare() sie festgehalten hat."""
    state = _read_state(Path(work) / recipe.name / "tree.json") or {}
    return [tuple(item) for item in state.get("changed") or []]


def patched_tree(work, recipe):
    """Prüfsumme der Arbeitskopie beim letzten prepare(), None ohne Patches."""
    if not recipe.pin.get("patches"):
        return None
    return (_read_state(Path(work) / recipe.name / "tree.json") or {}).get("tree")


def changes_text(pin, changed):
    """CHANGES im Quellpaket: was gegenüber den unveränderten Quellen geändert ist, wann und warum (de und en)."""
    lines = ["Änderungen gegenüber den unveränderten Quellen (liegen unter store/ vollständig bei). Die Patches liegen "
             "unter", "engine-sources/<engine>/; der Bau wendet sie auf eine Kopie an.", "",
             "Changes to the unmodified sources (included in full under store/). The patches are under "
             "engine-sources/<engine>/;", "the build applies them to a copy.", ""]
    for patch in pin.get("patches") or []:
        lines += [f"{patch['file']}  ({patch['date']}, {patch['licence']})", f"  sha256 {patch['sha256']}",
                  f"  de: {patch['note']['de']}", f"  en: {patch['note']['en']}", ""]
    if changed:
        lines.append("Geänderte Dateien / changed files (sha256 vorher -> nachher, before -> after):")
        for name, old, new in changed:
            lines += [f"  {name}", f"    {old or '–'} -> {new or '–'}"]
    return "\n".join(lines).rstrip("\n") + "\n"
