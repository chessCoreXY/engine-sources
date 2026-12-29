# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Quellen und Daten holen: Speicher, Cache (nur lesend), Netz; Prüfsummen, Tree-Id des Speichers

"""Woher Quellen und Netze kommen, in dieser Reihenfolge:

1. der eigene Speicher ``--store`` (``<store>/<engine>/src``, ``nets/``, Stempel ``source.json``), wenn er zum Pin
   passt; liegt neben dem Speicher eine ``SHA256SUMS`` (entpacktes Quellpaket), wird zuerst alles dagegen geprüft;
2. ein oder mehrere ``--cache`` im Layout ``<cache>/<engine>/src`` (Git-Klon) und ``<cache>/<engine>/nets/<name>``,
   **nur lesend**: Git nur mit Plumbing und ``--no-optional-locks`` (``rev-parse``, ``cat-file -e``, ``archive``),
   nie ein Befehl, der den Index oder den Arbeitsbaum anfasst;
3. das Netz, außer bei ``--offline``: flacher Klon am Tag, HEAD muss genau der Commit des Pins sein; Netze gegen die
   volle sha256 des Pins.

Quellarten (``source.kind`` im Pin): ``git`` mit Tag (oben), ``git`` mit ``refKind`` ``commit`` (Stand ohne Tag; aus
dem Netz per ``fetch`` genau dieses Commits) und ``zip`` (ein Archiv mit fester sha256; im Cache
``<cache>/<engine>/<archiv>``, ausgepackt nach ``<store>/<engine>/src``). Go-Module holt gomod.py.

Bei jedem Lauf wird die Git-Tree-Id des Quellbaums im Speicher aus den Dateien selbst nachgerechnet (nur
Standardbibliothek) und mit dem Tree des Pins verglichen. Damit fallen eine geänderte, hinzugefügte oder fehlende
Datei im Speicher auf, ebenso ein Export, den Attribute (``export-ignore``, ``export-subst``, Filter) verändert
hätten. Bei einem Archiv gilt dasselbe mit der Listen-Prüfsumme aus filelist.py (``tree`` beginnt mit ``sha256:``),
dazu die sha256 des Archivs selbst. Lässt der Pin Dateien weg (``source.exclude``, omit.py), liegt im Speicher nur der
Rest, geprüft gegen ``keptTree``; ein Archiv ist dann nur zum Auspacken nötig.
"""

import hashlib
import http.client
import io
import os
import re
import tarfile
import urllib.request
from pathlib import Path, PurePosixPath

from . import __version__, archive, filelist, omit, pins, proc
from .errors import SOURCE, EsError
from .fsutil import read_json, sha256_file

USER_AGENT = f"engine-sources/{__version__}"
GIT = ["git", "--no-optional-locks", "-c", "core.autocrlf=false", "-c", "core.eol=lf"]


def git(repo, *args, check=True, binary=False):
    return proc.run([*GIT, "-C", str(repo), *args], check=check, binary=binary, timeout=600, env=proc.git_env(),
                    code="source.git", rc=SOURCE)


def _why(result):
    return " ".join((result.stderr or "").split())[:300] or f"Rückgabe {result.returncode}"


def git_head(repo):
    result = git(repo, "rev-parse", "--verify", "--quiet", "HEAD", check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def git_has_tree(repo, commit):
    return git(repo, "cat-file", "-e", f"{commit}^{{tree}}", check=False).returncode == 0


def git_tree(repo, commit):
    result = git(repo, "rev-parse", "--verify", "--quiet", f"{commit}^{{tree}}", check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def export_tree(repo, commit, dest, guard):
    """Schreibt den Baum von commit (aus den Git-Objekten, nicht aus dem Arbeitsbaum) nach dest.

    Liefert die Pfade der Dateien, die in Git ausführbar sind (für das Quellpaket und die Tree-Id).
    """
    data = git(repo, "archive", "--format=tar", commit, binary=True).stdout
    dest = Path(dest)
    part = dest.with_name(dest.name + ".part")
    guard.rmtree(part)
    guard.mkdir(part)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        members = tar.getmembers()
        executables = sorted(member.name for member in members if member.isfile() and member.mode & 0o111)
        tar.extractall(part, members=members, filter="data")
    guard.rmtree(dest)
    guard.replace(part, dest)
    return executables


# ---------------------------------------------------------------------------- Git-Tree-Id ohne Git

def _git_object(kind, body):
    return hashlib.sha1(f"{kind} {len(body)}\0".encode() + body).digest()


def tree_id(folder, executables=()):
    """Git-Tree-Id eines Ordners, wie ``git write-tree`` sie für diese Dateien ergäbe.

    Blob = sha1("blob <n>\\0" + Inhalt); Modus 100755 für die Pfade in executables (aus Git, nicht aus dem
    Dateisystem, das unter Windows keine Ausführbar-Bits kennt), 120000 für Verknüpfungen, sonst 100644; Ordner
    40000, sortiert nach Git-Regel (Ordnernamen mit "/" dahinter verglichen). Leere Ordner zählen nicht (Git kennt
    sie nicht)."""
    executables = set(executables)
    root = Path(folder)

    def walk(path, prefix):
        entries = []
        for child in path.iterdir():
            rel = f"{prefix}{child.name}"
            if child.is_symlink():
                body = os.readlink(child).replace("\\", "/").encode("utf-8")
                entries.append((child.name.encode("utf-8"), b"120000", _git_object("blob", body)))
            elif child.is_dir():
                sub = walk(child, f"{rel}/")
                if sub is not None:
                    entries.append((child.name.encode("utf-8") + b"/", b"40000", sub))
            elif child.is_file():
                mode = b"100755" if rel in executables else b"100644"
                entries.append((child.name.encode("utf-8"), mode, _git_object("blob", child.read_bytes())))
        if not entries:
            return None
        entries.sort(key=lambda entry: entry[0])
        body = b"".join(mode + b" " + name.rstrip(b"/") + b"\0" + digest for name, mode, digest in entries)
        return _git_object("tree", body)

    digest = walk(root, "")
    return (digest or _git_object("tree", b"")).hex()


# ---------------------------------------------------------------------------- Laden

class _TooLarge(Exception):
    pass


def download(url, dest, *, sha256, size=None, offline, guard, opener=None, limit=None):
    """Lädt url nach dest über <dest>.part; falsche Größe oder Prüfsumme löscht die .part-Datei.

    Mit size bricht das Laden ab, sobald mehr als size Bytes ankommen (ein falscher Server füllt so nicht die
    Platte). sha256=None prüft keine Prüfsumme (der Aufrufer prüft selbst); dann begrenzt limit die Größe."""
    dest = Path(dest)
    if offline:
        raise EsError("net.offline_missing", f"{dest.name} fehlt, und --offline verbietet das Laden", SOURCE)
    guard.mkdir(dest.parent)
    part = guard.check(dest.with_name(dest.name + ".part"))
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    opener = opener or urllib.request.urlopen
    total = 0
    try:
        with opener(request, timeout=300) as response, open(part, "wb") as file:
            while True:
                block = response.read(1 << 20)
                if not block:
                    break
                total += len(block)
                if (size is not None and total > size) or (limit is not None and total > limit):
                    raise _TooLarge()
                file.write(block)
    except _TooLarge:
        part.unlink(missing_ok=True)
        raise EsError("net.size", f"{url}: mehr als die {size if size is not None else limit} B des Pins, Laden "
                                  "abgebrochen", SOURCE) from None
    except (OSError, http.client.HTTPException, ValueError) as error:
        part.unlink(missing_ok=True)
        raise EsError("net.download", f"Laden fehlgeschlagen: {url}: {type(error).__name__}: {error}",
                      SOURCE) from None
    if size is not None and total != size:
        part.unlink()
        raise EsError("net.size", f"{url}: {total} B statt der {size} B des Pins", SOURCE)
    got = sha256_file(part) if sha256 is not None else None
    if got != sha256:
        part.unlink()
        raise EsError("net.hash", f"Prüfsumme falsch für {url}: {got} statt {sha256}", SOURCE)
    os.replace(part, dest)
    return dest


# ---------------------------------------------------------------------------- SHA256SUMS

def parse_sums(text):
    """SHA256SUMS: je Zeile '<hex>  <pfad>' (Pfad relativ, mit /)."""
    entries = []
    for line in text.splitlines():
        if not line.strip():
            continue
        digest, _, name = line.partition("  ")
        entries.append((digest.strip(), name.strip().lstrip("*")))
    return entries


def _bad_name(name):
    pure = PurePosixPath(name)
    return (not name or "\\" in name or pure.is_absolute() or ".." in pure.parts
            or re.match(r"^[A-Za-z]:", name) is not None)


def verify_sums(sums, base):
    """Prüft alle Dateien aus SHA256SUMS unter base; Abweichung: source.sums_mismatch (4).

    Pfade mit '..', absolute Pfade und Laufwerke gelten als Abweichung (gelesen würde nur, aber außerhalb)."""
    bad = []
    try:
        entries = parse_sums(Path(sums).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as error:
        raise EsError("source.sums_mismatch", f"{sums} nicht lesbar: {error}", SOURCE) from None
    for digest, name in entries:
        if _bad_name(name):
            bad.append(f"ungültiger Pfad: {name!r}")
            continue
        path = Path(base) / name
        if not path.is_file():
            bad.append(f"fehlt: {name}")
        elif sha256_file(path) != digest:
            bad.append(f"anders: {name}")
    if bad:
        raise EsError("source.sums_mismatch",
                      f"{len(bad)} Datei(en) passen nicht zu {sums}: " + ", ".join(bad[:5]), SOURCE)
    return len(entries)


# ---------------------------------------------------------------------------- Speicher, Cache, Netz

class Sources:
    """Wo Quellbaum und Netze liegen. ``src`` ist der Baum, aus dem gebaut wird: der unveränderte im Speicher oder
    (mit Patches) die Arbeitskopie; ``pristine`` ist immer der unveränderte im Speicher. ``archive`` ist das Zip
    (Quellart zip), ``modules`` der Ordner der Go-Module, ``work`` der Arbeitsordner der Engine (erst beim Bau)."""

    def __init__(self, src, nets, stamp, *, pristine=None, archive=None, modules=None, work=None):
        self.src = Path(src)
        self.nets = Path(nets)
        self.stamp = stamp
        self.pristine = Path(pristine) if pristine else self.src
        self.archive = Path(archive) if archive else None
        self.modules = Path(modules) if modules else None
        self.work = Path(work) if work else None


def read_source_stamp(path):
    """Der Stempel source.json; fehlt er oder ist er kaputt, gilt der Speicher als leer."""
    try:
        stamp = read_json(path)
    except (OSError, ValueError):
        return None
    return stamp if isinstance(stamp, dict) else None


def ensure_sources(recipe, store, caches, work, *, offline, guard, ui):
    """Stellt Quellbaum, Netze und Module des Pins im Speicher bereit und liefert Sources."""
    name = recipe.name
    pins.require(pins.source_problems(recipe.pin), f"{name}: pin.json")
    pin = recipe.pin["source"]
    store = Path(os.path.abspath(store))
    base = store / name
    src, nets, stamp_path = base / "src", base / "nets", base / "source.json"

    sums = store.parent / "SHA256SUMS"
    if sums.is_file():
        count = verify_sums(sums, store.parent)
        ui.say(f"   SHA256SUMS: {count} Dateien geprüft")

    if pins.kind(recipe.pin) == "zip":
        stamp, packed = _ensure_zip(recipe, caches, base, stamp_path, offline=offline, guard=guard, ui=ui)
    else:
        stamp = _ensure_git(recipe, caches, work, src, stamp_path, offline=offline, guard=guard, ui=ui)
        packed = None
    for net, meta in recipe.pin.get("nets", {}).items():
        _ensure_net(name, net, meta, nets, caches, offline=offline, guard=guard, ui=ui)
    folder = None
    if recipe.pin.get("modules"):
        from . import gomod                         # gomod braucht download() von hier
        pins.require(pins.module_problems(recipe.pin), f"{name}: pin.json")
        folder = gomod.ensure_modules(name, recipe.pin["modules"], base, caches, offline=offline, guard=guard, ui=ui)
    recipe.check_tree(src)
    check_named(recipe.pin, src, stamp)
    return Sources(src, nets, stamp, archive=packed, modules=folder)


def check_named(pin, src, stamp):
    """Was der Pin im Quellbaum nennt, ist da: ``copying`` (wird COPYING im Quellpaket) und jede ``authorsFile`` (die
    Lizenzseite verweist auf sie); ``licenceFileUpstream`` darf ``source.exclude`` nicht weglassen. Sonst source.exclude
    bzw. pin.invalid (4), bevor ein Paket ohne Lizenztext oder mit totem Verweis entsteht."""
    comps = [comp for comp in pin.get("components") or [] if isinstance(comp, dict)]
    needed = [pin.get("copying"), *(comp.get("authorsFile") for comp in comps)]
    needed = sorted({name for name in needed if isinstance(name, str) and name})
    omitted = set((stamp or {}).get("omitted") or [])
    gone = sorted(name for name in {*needed, *(comp.get("licenceFileUpstream") for comp in comps)} if name in omitted)
    if gone:
        raise EsError("source.exclude", f"source.exclude lässt weg, worauf der Pin zeigt (copying, authorsFile, "
                                        f"licenceFileUpstream): {', '.join(gone)}", SOURCE)
    missing = [name for name in needed if not pins.relative(name) or not (Path(src) / name).is_file()]
    if missing:
        raise EsError("pin.invalid", f"pin.json nennt Dateien, die im Quellbaum fehlen (copying, authorsFile): "
                                     f"{', '.join(missing)}", SOURCE)


def _ensure_git(recipe, caches, work, src, stamp_path, *, offline, guard, ui):
    """Quellart git: der Baum am Commit des Pins im Speicher (Tree-Id nachgerechnet); liefert den Stempel."""
    pin = recipe.pin["source"]
    want = pins.built_tree(recipe.pin)
    stamp = read_source_stamp(stamp_path) if stamp_path.is_file() else None
    changed = None
    same = bool(stamp) and stamp.get("commit") == pin["commit"] and stamp.get("tree") == pin["tree"] and src.is_dir()
    if same and stamp.get("keptTree") == pin.get("keptTree"):
        tree = tree_id(src, stamp.get("executable", []))
        if tree == want:
            ui.say(f"   Quellen: Speicher, {pin['ref']} {pin['commit'][:12]} (Tree nachgerechnet)")
        else:
            changed = tree
            ui.hint("source.store_changed",
                    f"{src}: Tree {tree} statt {want} (Datei geändert, hinzugefügt oder entfernt); "
                    "der Speicher wird neu bereitgestellt")
            stamp = None
    elif same:
        stamp = _narrow(recipe, src, stamp, stamp_path, guard, ui)      # None: der neue Rest braucht die Quelle
        if stamp is not None:
            return stamp
    else:
        stamp = None
    if stamp is None:
        stamp = _from_caches(recipe, caches, src, stamp_path, offline=offline, guard=guard, ui=ui)
        if stamp is None:
            if changed and offline:
                raise EsError("source.tree_mismatch",
                              f"{src}: der Speicher weicht vom Pin ab (Tree {changed} statt {want}), und "
                              "offline gibt es keinen Cache, aus dem er neu käme", SOURCE)
            stamp = _from_network(recipe, work, src, stamp_path, offline=offline, guard=guard, ui=ui)
        tree = tree_id(src, stamp.get("executable", []))
        if tree != pin["tree"]:
            raise EsError("source.tree_mismatch",
                          f"{src}: der Export ergibt Tree {tree} statt {pin['tree']} (Attribute wie export-ignore, "
                          "export-subst oder Filter im Quell-Repo?)", SOURCE)
        stamp = _omit(recipe, src, stamp, stamp_path, lambda: tree_id(src, stamp.get("executable", [])), guard, ui)
    return stamp


def _narrow(recipe, src, stamp, stamp_path, guard, ui):
    """Wechsel des Datensatzes ohne Quelle (Git): Lässt der neue Satz alles weg, was der Speicher schon weglässt, und
    mehr, entsteht der neue Rest aus dem vorhandenen; geprüft gegen ``keptTree`` des Pins. Sonst None (dann Cache oder
    Netz). Der Speicher muss vorher genau seinem Stempel entsprechen."""
    pin = recipe.pin["source"]
    if not pins.omitted(recipe.pin):
        return None                                 # der ganze Baum: die weggelassenen Dateien fehlen hier
    executables = stamp.get("executable", [])
    if tree_id(src, executables) != (stamp.get("keptTree") or pin["tree"]):
        return None
    old = set(stamp.get("omitted") or [])
    try:
        names = omit.chosen(sorted(set(filelist.walk(src)) | old), pin["exclude"])
    except EsError:
        return None
    if not old <= set(names):
        return None                                 # der neue Satz braucht Dateien, die der Speicher nicht mehr hat
    omit.delete(src, sorted(set(names) - old), guard)
    got = tree_id(src, executables)
    if got != pin["keptTree"]:
        raise EsError("source.kept_mismatch",
                      f"{src}: nach dem Weglassen von {len(names)} Datei(en) ergibt der Rest {got} statt "
                      f"{pin['keptTree']} (source.keptTree)", SOURCE)
    stamp = {**stamp, "exclude": pin["exclude"], "keptTree": pin["keptTree"], "omitted": names}
    guard.write_json(stamp_path, stamp)
    ui.say(f"   Quellen: Speicher, {pin['ref']} {pin['commit'][:12]}; anderer Datensatz: {len(names) - len(old)} "
           f"weitere Datei(en) weggelassen, Rest geprüft")
    return stamp


def _omit(recipe, src, stamp, stamp_path, tree, guard, ui):
    """Lässt die Dateien aus ``source.exclude`` weg und prüft den Rest; liefert den (ergänzten) Stempel."""
    if not pins.omitted(recipe.pin):
        return stamp
    pin = recipe.pin["source"]
    names = omit.remove(src, pin["exclude"], guard)
    got = tree()
    if got != pin["keptTree"]:
        raise EsError("source.kept_mismatch",
                      f"{src}: nach dem Weglassen von {len(names)} Datei(en) ergibt der Rest {got} statt "
                      f"{pin['keptTree']} (source.keptTree)", SOURCE)
    stamp = {**stamp, "exclude": pin["exclude"], "keptTree": pin["keptTree"], "omitted": names}
    guard.write_json(stamp_path, stamp)
    ui.say(f"   weggelassen: {len(names)} Datei(en) laut source.exclude, Rest geprüft")
    return stamp


def _ensure_zip(recipe, caches, base, stamp_path, *, offline, guard, ui):
    """Quellart zip: Archiv (sha256) und ausgepackter Baum (Listen-Prüfsumme); liefert (Stempel, Archiv)."""
    pin = recipe.pin["source"]
    name = pins.archive_name(recipe.pin)
    packed, src = Path(base) / name, Path(base) / "src"
    want = pins.built_tree(recipe.pin)
    stamp = read_source_stamp(stamp_path) if stamp_path.is_file() else None
    keys = ("url", "ref", "sha256", "size", "root", "tree", "date", "time")
    current = {key: pin[key] for key in keys}
    wanted = {**current, "keptTree": pin.get("keptTree")}
    fits = bool(stamp) and src.is_dir() and {key: stamp.get(key) for key in wanted} == wanted

    def tree():
        return "sha256:" + filelist.folder_version(src)

    if pins.omitted(recipe.pin) and fits and tree() == want:    # der Rest genügt, das Archiv braucht es nicht mehr
        ui.say(f"   Quellen: Speicher, {pin['ref']} (Baum nachgerechnet)")
        return stamp, None

    def valid(path):
        return path.is_file() and path.stat().st_size == pin["size"] and sha256_file(path) == pin["sha256"]

    if valid(packed):
        ui.say(f"   Quellen: Speicher, {name} (sha256 geprüft)")
    else:
        if packed.is_file():
            ui.hint("source.store_changed", f"{packed}: passt nicht zum Pin, wird neu bereitgestellt")
        for cache in caches:
            candidate = Path(cache) / recipe.name / name
            if not candidate.is_file():
                ui.hint("source.cache_missing", f"{cache}: kein Archiv {candidate}, übersprungen")
            elif valid(candidate):
                guard.copy(candidate, packed)
                ui.say(f"   Quellen: aus dem Cache kopiert, {name} (sha256 geprüft)")
                break
            else:
                ui.hint("source.archive_hash", f"{candidate}: Größe oder sha256 passt nicht zum Pin, übersprungen")
        else:
            if offline:
                raise EsError("source.offline_missing",
                              f"kein Archiv {name} für {recipe.name} {pin['ref']} im Speicher oder Cache, das zum Pin "
                              "passt (offline)", SOURCE)
            ui.say(f"   lade {pin['url']}")
            download(pin["url"], packed, sha256=pin["sha256"], size=pin["size"], offline=offline, guard=guard)

    if fits:
        got = tree()
        if got == want:
            ui.say(f"   Quellen: Speicher, {pin['ref']} (Baum nachgerechnet)")
            return stamp, packed
        ui.hint("source.store_changed", f"{src}: Baum {got} statt {want} (Datei geändert, hinzugefügt oder "
                                        "entfernt); wird neu ausgepackt")
    executables = archive.extract(packed, pin["root"], src, guard)
    got = tree()
    if got != pin["tree"]:
        raise EsError("source.tree_mismatch", f"{name}: der ausgepackte Baum ergibt {got} statt {pin['tree']}", SOURCE)
    stamp = {"kind": "zip", **current, "archive": name, "executable": executables}
    guard.write_json(stamp_path, stamp)
    ui.say(f"   Quellen: ausgepackt, {pin['ref']} ({pin['root'] or '–'}, Baum geprüft)")
    stamp = _omit(recipe, src, stamp, stamp_path, tree, guard, ui)
    return stamp, None if pins.omitted(recipe.pin) else packed     # weggelassen heißt auch: nicht im Archiv weitergeben


def _stamp(pin, executables):
    return {"url": pin["url"], "ref": pin["ref"], "commit": pin["commit"], "tree": pin["tree"],
            "date": pin["date"], "time": pin.get("time"), "executable": executables}


def _from_caches(recipe, caches, src, stamp_path, *, offline, guard, ui):
    pin = recipe.pin["source"]
    mismatches = []
    for cache in caches:
        repo = Path(cache) / recipe.name / "src"
        if not (repo / ".git").exists():
            ui.hint("source.cache_missing", f"{cache}: kein Git-Klon unter {repo}, übersprungen")
            continue
        check = git(repo, "cat-file", "-e", f"{pin['commit']}^{{tree}}", check=False)
        if check.returncode != 0:
            head = git(repo, "rev-parse", "--verify", "--quiet", "HEAD", check=False)
            seen = head.stdout.strip() if head.returncode == 0 else f"nicht lesbar ({_why(head)})"
            mismatches.append(f"{repo}: HEAD {seen}, der Pin verlangt {pin['commit']} ({_why(check)})")
            continue
        tree = git_tree(repo, pin["commit"])
        if tree != pin["tree"]:
            raise EsError("source.tree_mismatch", f"{repo}: Tree {tree} statt {pin['tree']}", SOURCE)
        executables = export_tree(repo, pin["commit"], src, guard)
        stamp = _stamp(pin, executables)
        guard.write_json(stamp_path, stamp)
        ui.say(f"   Quellen: aus dem Cache exportiert (git archive), {pin['ref']} {pin['commit'][:12]}")
        return stamp
    if mismatches and offline:
        raise EsError("source.commit_mismatch", "; ".join(mismatches), SOURCE)
    for text in mismatches:
        ui.hint("source.commit_mismatch", text)
    return None


def _from_network(recipe, work, src, stamp_path, *, offline, guard, ui):
    pin = recipe.pin["source"]
    if offline:
        raise EsError("source.offline_missing",
                      f"keine Quellen für {recipe.name} {pin['ref']} im Speicher oder Cache (offline)", SOURCE)
    clone = guard.check(Path(work) / recipe.name / "clone")
    guard.rmtree(clone)
    guard.mkdir(clone.parent)
    by_commit = pins.ref_kind(recipe.pin) == "commit"
    if by_commit:
        ui.say(f"   hole {pin['url']} {pin['commit'][:12]}")
        _fetch_commit(clone, pin)
    else:
        ui.say(f"   klone {pin['url']} {pin['ref']}")
        proc.run(["git", "-c", "core.autocrlf=false", "-c", "advice.detachedHead=false", "clone", "--quiet",
                  "--no-checkout", "--depth", "1", "--branch", pin["ref"], pin["url"], clone], timeout=1800,
                 env=proc.git_env(), code="source.git", rc=SOURCE)
    try:
        head = pin["commit"] if by_commit else git_head(clone)
        if head != pin["commit"]:
            raise EsError("source.commit_mismatch",
                          f"{pin['url']} {pin['ref']} zeigt auf {head}, der Pin verlangt {pin['commit']}", SOURCE)
        tree = git_tree(clone, head)
        if tree != pin["tree"]:
            raise EsError("source.tree_mismatch", f"Tree {tree} statt {pin['tree']}", SOURCE)
        executables = export_tree(clone, head, src, guard)
    finally:
        guard.rmtree(clone)
    stamp = _stamp(pin, executables)
    guard.write_json(stamp_path, stamp)
    ui.say(f"   Quellen: aus dem Netz geklont, {pin['ref']} {pin['commit'][:12]}")
    return stamp


def _fetch_commit(clone, pin):
    """Ein Commit ohne Tag: zuerst genau dieser Commit, flach. Gibt der Server einzelne Commits nicht her, alle
    Zweige (dann muss er in einem davon liegen)."""
    options = {"timeout": 1800, "env": proc.git_env(), "code": "source.git", "rc": SOURCE}
    proc.run(["git", "init", "--quiet", "--bare", clone], **options)
    fetch = ["git", "-c", "core.autocrlf=false", "-C", clone, "fetch", "--quiet", "--no-tags"]
    first = proc.run([*fetch, "--depth", "1", pin["url"], pin["commit"]], check=False, **options)
    if first.returncode == 0 and git_has_tree(clone, pin["commit"]):
        return
    proc.run([*fetch, pin["url"], "+refs/heads/*:refs/heads/*"], **options)
    if not git_has_tree(clone, pin["commit"]):
        raise EsError("source.commit_mismatch",
                      f"{pin['url']}: kein Zweig enthält den Commit {pin['commit']} des Pins ({_why(first)})", SOURCE)


def _ensure_net(engine, net, meta, nets, caches, *, offline, guard, ui):
    dest = Path(nets) / net

    def valid(path):
        return path.is_file() and path.stat().st_size == meta["size"] and sha256_file(path) == meta["sha256"]

    if valid(dest):
        ui.say(f"   Netz: Speicher, {net} (sha256 geprüft)")
        return dest
    for cache in caches:
        candidate = Path(cache) / engine / "nets" / net
        if candidate.is_file():
            if valid(candidate):
                guard.copy(candidate, dest)
                ui.say(f"   Netz: aus dem Cache kopiert, {net} (sha256 geprüft)")
                return dest
            ui.hint("net.hash", f"{candidate}: Prüfsumme passt nicht zum Pin, übersprungen")
    ui.say(f"   lade {meta['url']}")
    return download(meta["url"], dest, sha256=meta["sha256"], size=meta["size"], offline=offline, guard=guard)
