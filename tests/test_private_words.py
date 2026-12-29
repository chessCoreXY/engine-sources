# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: kein Wort aus einer privaten Liste in den Dateien, Pfaden und Commits des Repos

"""Wer das Repo aus einer eigenen Umgebung pflegt, hält eine Liste von Wörtern, die hier nie stehen sollen (Namen
von Apps, Personen, Geräten, Orte des eigenen Rechners). Die Liste liegt außerhalb des Repos; ES_DENY_WORDS_FILE nennt
sie: ein Wort je Zeile, Groß- und Kleinschreibung egal, Zeilen mit # sind Kommentare. Ohne die Variable wird der Test
übersprungen, ebenso ohne eigenen Git-Arbeitsbaum (etwa ein ZIP des Repos oder ein entpacktes Quellpaket).

**Marke ``@copyright``:** Eine Wortzeile darf hinten `` @copyright`` tragen (``<wort> @copyright``). So ein Wort
(etwa der Name des Rechteinhabers) darf nur in einer Copyright-Zeile stehen, also in einer Zeile, die
``Copyright (c)`` oder ``SPDX-FileCopyrightText`` enthält (genau so geschrieben). In jeder anderen Zeile, in Pfaden,
in Autor, Committer, Mail und Nachricht der Commits und Tags und in den Namen der Refs ist es verboten wie jedes Wort.
Ein Wort ohne Marke ist überall verboten, auch in einer Copyright-Zeile.

Geprüft werden:

- alle Dateien, die git kennt oder die neu und nicht ignoriert sind, und ihre Pfade. Textdateien (UTF-8 ohne NUL) je
  Zeile; alle anderen als Bytes, jedes Wort als UTF-8 und als UTF-16LE, ASCII ohne Unterschied von Groß und klein
  (die Zeile eines Worts mit Marke reicht dort bis zum nächsten Zeilenende derselben Kodierung, ``LINE_ENDS``);
- Autor, Committer, beider Mail und die Nachricht **jedes** Commits (``git log --all``) und jedes annotierten Tags,
  dazu die Namen aller Refs (Zweige, Tags, Stash, Notizen);
- Inhalt und Pfade **jedes** Commits: UTF-8 je Zeile (``git grep -i -a -F -f`` in Stapeln),
  jeder Inhalt dazu als Bytes mit jedem Wort in UTF-16LE (``git cat-file --batch``, wie im Arbeitsbaum), die Pfade aus
  ``git ls-tree``. Die Marke gilt hier wie im Arbeitsbaum: Zeilenenden sind überall dieselben (``LINE_ENDS``: die von
  ``str.splitlines`` und NUL), in Text, in Binärdaten und in den Zeilen von ``git grep`` (das nur an LF trennt).

Treffer werden mit Ort (Datei und Zeile, Datei und Byte, Commit und Feld) und der Nummer des Worts in der Liste
gemeldet, nie mit dem Inhalt der Zeile oder dem Wort selbst (außer, es steht im Pfad: dann ist der Pfad der Ort)."""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.helpers import ROOT

VARIABLE = "ES_DENY_WORDS_FILE"
BATCH = 40                                             # Commits je Aufruf von git grep
MARKED = re.compile(r"(.+?)\s+@copyright", re.IGNORECASE)  # <wort> @copyright (die ganze Zeile, ohne Rand)
UNKNOWN_MARK = re.compile(r".+\s@\S+")                  # ein anderer Zusatz: Fehler statt eines Worts, das nie trifft
LINE_ENDS = "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029\x00"    # wie str.splitlines, dazu NUL (Binärdaten)
LINE_SPLIT = re.compile("[" + "".join(f"\\u{ord(char):04x}" for char in LINE_ENDS) + "]")
COPYRIGHT_LINE = ("Copyright (c)", "SPDX-FileCopyrightText")
CODECS = ("utf-8", "utf-16-le")                         # Kodierungen der Wörter in Binärdateien


class CopyrightOnly(str):
    """Ein Wort der Liste mit der Marke ``@copyright``: erlaubt nur in einer Copyright-Zeile (``copyright_line``)."""


def load_words(path):
    """Die Wörter der Liste, klein (``casefold``), in ihrer Reihenfolge; ein Wort mit Marke als ``CopyrightOnly``."""
    words = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        marked = MARKED.fullmatch(line)
        if not marked and UNKNOWN_MARK.fullmatch(line):
            raise ValueError(f"{path}: unbekannter Zusatz in einer Wortzeile (erlaubt ist nur @copyright)")
        words.append(CopyrightOnly(marked.group(1).casefold()) if marked else line.casefold())
    return words


def git(root, *args, check=True):
    """Git nur lesend (``--no-optional-locks``), Ausgabe als Bytes."""
    return subprocess.run(["git", "--no-optional-locks", "-C", str(root), *args], capture_output=True,
                          check=check).stdout


def own_worktree(root):
    """root ist die Wurzel eines eigenen Git-Arbeitsbaums (nicht ein Ordner in einem anderen Repo, kein ZIP)."""
    try:
        top = subprocess.run(["git", "--no-optional-locks", "-C", str(root), "rev-parse", "--show-toplevel"],
                             capture_output=True)
    except OSError:
        return False                                   # kein Git
    text = top.stdout.decode("utf-8", "replace").strip()
    return top.returncode == 0 and bool(text) and os.path.normcase(os.path.realpath(text)) == \
        os.path.normcase(os.path.realpath(root))


def repo_files(root):
    """Versionierte und neue, nicht ignorierte Dateien (relativ, mit /)."""
    found = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    return sorted({name for name in found.decode("utf-8").split("\0") if name})


def text_of(path):
    """Der Inhalt als Text, None für Binärdateien (NUL-Byte oder kein UTF-8)."""
    data = path.read_bytes()
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def copyright_line(line):
    """Die Zeile ist eine Copyright-Zeile: Sie enthält ``Copyright (c)`` oder ``SPDX-FileCopyrightText``."""
    return any(mark in line for mark in COPYRIGHT_LINE)


def word_numbers(text, words):
    """Die Nummern (ab 1) der Wörter, die in text stehen (ohne Unterschied von Groß und klein), gleich ob mit Marke:
    für Pfade, Commit-Angaben und Namen der Refs."""
    folded = text.casefold()
    return [number for number, word in enumerate(words, 1) if word in folded]


def line_numbers(line, words):
    """Die Nummern der Wörter, die in dieser Zeile verboten stehen: jedes, außer einem Wort mit Marke in einer
    Copyright-Zeile. Enthält line noch Zeilenenden (``LINE_ENDS``; ``git grep`` trennt nur an LF), zählt jede
    Teilzeile für sich."""
    found = []
    for part in LINE_SPLIT.split(line):
        allowed = copyright_line(part)
        found += [number for number in word_numbers(part, words)
                  if number not in found and not (allowed and isinstance(words[number - 1], CopyrightOnly))]
    return found


def byte_needles(word, codecs=CODECS):
    """Ein Wort als Bytes zum Suchen in Binärdateien: [(Kodierung, Bytes)], ASCII klein (wie ``bytes.lower``)."""
    return [(codec, word.encode(codec).lower()) for codec in codecs]


def in_copyright_line(data, at, size, codec):
    """Steht ``data[at:at + size]`` in einer Copyright-Zeile? Die Zeile reicht vom Zeilenende davor bis zum Zeilenende
    danach (``LINE_ENDS``, auch NUL), in dieser Kodierung und (bei UTF-16LE) im selben Raster wie die Fundstelle; die
    Marke zählt nur in diesem Raster. Geprüft an den Bytes, wie sie sind."""
    unit = 2 if codec == "utf-16-le" else 1
    start, end = at % unit, len(data)
    for char in LINE_ENDS:
        sep = char.encode(codec)
        before = data.rfind(sep, 0, at)
        while before >= 0 and (at - before) % unit:
            before = data.rfind(sep, 0, before + len(sep) - 1)
        if before >= 0:
            start = max(start, before + len(sep))
        after = data.find(sep, at + size)
        while after >= 0 and (after - at) % unit:
            after = data.find(sep, after + 1)
        if after >= 0:
            end = min(end, after)
    line = data[start:end]
    for mark in COPYRIGHT_LINE:
        needle = mark.encode(codec)
        pos = line.find(needle)
        while pos >= 0 and (start + pos - at) % unit:
            pos = line.find(needle, pos + 1)
        if pos >= 0:
            return True
    return False


def byte_hits(data, words, codecs=CODECS):
    """[(Byte, Nummer)] in Binärdaten: je Wort und Kodierung die erste Stelle, an der es verboten steht (ein Wort mit
    Marke darf in einer Copyright-Zeile derselben Kodierung stehen; dann zählt die nächste Stelle)."""
    lower = data.lower()
    found = []
    for number, word in enumerate(words, 1):
        for codec, needle in byte_needles(word, codecs):
            at = lower.find(needle)
            while at >= 0 and isinstance(word, CopyrightOnly) and in_copyright_line(data, at, len(needle), codec):
                at = lower.find(needle, at + 1)
            if at >= 0:
                found.append((at, number))
    return found


def hits(root, words):
    """[(Ort, Nummer des Worts)] in den Dateien des Arbeitsbaums und ihren Pfaden; Ort ist ``pfad`` (der Pfad selbst),
    ``pfad:zeile`` (Text) oder ``pfad@byte`` (Binärdatei)."""
    found = []
    for name in repo_files(root):
        found += [(name, number) for number in word_numbers(name, words)]
        path = root / name
        if not path.is_file():
            continue                                       # gelöscht, aber noch im Index
        text = text_of(path)
        if text is None:
            found += [(f"{name}@{at}", number) for at, number in byte_hits(path.read_bytes(), words)]
            continue
        for line_number, line in enumerate(text.splitlines(), 1):
            found += [(f"{name}:{line_number}", number) for number in line_numbers(line, words)]
    return found


FIELDS = ("Autor", "Mail des Autors", "Committer", "Mail des Committers", "Nachricht")
TAG_FIELDS = ("Tagger", "Mail des Taggers", "Nachricht")


def meta_hits(root, words):
    """[(Ort, Nummer)] in Autor, Committer, Mails und Nachricht jedes Commits und in Tagger und Nachricht jedes
    annotierten Tags; Ort ist ``commit <hash>: <Feld>`` bzw. ``tag <name>: <Feld>``. Hier gilt die Marke nicht: Jedes
    Wort ist verboten, auch in einer Zeile mit ``Copyright (c)``."""
    found = []
    log = git(root, "log", "--all", "-z", "--format=%H%x1f%an%x1f%ae%x1f%cn%x1f%ce%x1f%B")
    for item in log.decode("utf-8", "replace").split("\0"):
        if not item.strip():
            continue
        commit, *values = item.strip("\n").split("\x1f")
        for field, value in zip(FIELDS, values):
            found += [(f"commit {commit[:12]}: {field}", number) for number in word_numbers(value, words)]
    tags = git(root, "for-each-ref", "refs/tags", "--format=%(objecttype)%1f%(refname:short)%1f%(taggername)%1f"
                                                 "%(taggeremail)%1f%(contents)%00")
    for item in tags.decode("utf-8", "replace").split("\0"):
        kind, _sep, rest = item.strip("\n").partition("\x1f")
        if kind != "tag":
            continue                                       # ein leichter Tag hat keine eigenen Angaben
        name, *values = rest.split("\x1f")
        for field, value in zip(TAG_FIELDS, values):
            found += [(f"tag {name}: {field}", number) for number in word_numbers(value, words)]
    for name in git(root, "for-each-ref", "--format=%(refname)%00").decode("utf-8", "replace").split("\0"):
        name = name.strip("\n")                           # Zweige, Tags, Stash, Notizen
        found += [(f"ref {name}", number) for number in word_numbers(name, words) if name]
    return found


def commits_after(root, base=None):
    """Jeder Commit aus allen Refs; mit base (im Repo vorhanden) nur die danach."""
    known = base is not None and subprocess.run(["git", "--no-optional-locks", "-C", str(root), "cat-file", "-e", f"{base}^{{commit}}"],
                           capture_output=True).returncode == 0
    listed = git(root, "rev-list", "--all", *([f"^{base}"] if known else []))
    return listed.decode("ascii").split()


def blob_data(root, oids):
    """Die Inhalte dieser Objekte als Bytes, in derselben Reihenfolge (ein Aufruf ``git cat-file --batch``)."""
    if not oids:
        return []
    out = subprocess.run(["git", "--no-optional-locks", "-C", str(root), "cat-file", "--batch"],
                         input=("\n".join(oids) + "\n").encode("ascii"), capture_output=True, check=True).stdout
    found, at = [], 0
    for _oid in oids:
        end = out.index(b"\n", at)                        # <oid> <typ> <größe>, dann der Inhalt und ein LF
        start = end + 1
        size = int(out[at:end].split()[2])
        found.append(out[start:start + size])
        at = start + size + 1
    return found


def commit_hits(root, words, commits, batch=BATCH):
    """[(Ort, Nummer)] im Inhalt (``git grep -i -a -F -f``, je Stapel von Commits) und in den Pfaden (``git ls-tree``)
    der Commits; Ort ist ``commit <hash>:<pfad>:<zeile>`` bzw. ``commit <hash>:<pfad>``. Dazu jeder Inhalt (je Objekt
    einmal) als Bytes mit jedem Wort in UTF-16LE, Ort ``commit <hash>:<pfad>@<byte>`` (git grep sucht nur UTF-8). Ein
    Wort mit Marke zählt im Inhalt nur außerhalb einer Copyright-Zeile, im Pfad immer.
    Die Liste geht als Datei an git grep, in einem eigenen temporären Ordner (nie im Repo)."""
    found = []
    if not commits or not words:
        return found
    with tempfile.TemporaryDirectory() as tmp:
        patterns = Path(tmp) / "words.txt"
        patterns.write_bytes("".join(f"{word}\n" for word in words).encode("utf-8"))
        for start in range(0, len(commits), batch):
            chunk = commits[start:start + batch]
            out = subprocess.run(["git", "--no-optional-locks", "-C", str(root), "grep", "-i", "-a", "-F", "-z", "-n",
                                  "-f", str(patterns), *chunk], capture_output=True)
            if out.returncode not in (0, 1):               # 1: kein Treffer
                raise AssertionError(f"git grep: Rückgabe {out.returncode}")
            for line in out.stdout.split(b"\n"):
                if not line:
                    continue
                place, _sep, rest = line.partition(b"\0")  # <commit>:<pfad> \0 <zeile> \0 <inhalt>
                number, _sep, content = rest.partition(b"\0")
                where = place.decode("utf-8", "replace")
                text = content.decode("utf-8", "replace")
                # 0: git grep fand ein Wort, casefold nicht (melden statt verschweigen)
                for word_number in line_numbers(text, words) if word_numbers(text, words) else [0]:
                    found.append((f"commit {where[:12]}{where[40:]}:{number.decode('ascii', 'replace')}",
                                  word_number))
    seen = set()
    for commit in commits:
        blobs = []
        for item in git(root, "ls-tree", "-r", "-z", commit).decode("utf-8", "replace").split("\0"):
            if not item:
                continue
            meta, _tab, name = item.partition("\t")      # <modus> <typ> <objekt>, Tab, <pfad>
            found += [(f"commit {commit[:12]}:{name}", number) for number in word_numbers(name, words)]
            _mode, kind, oid = meta.split()
            if kind == "blob" and oid not in seen:
                seen.add(oid)
                blobs.append((oid, name))
        for (_oid, name), data in zip(blobs, blob_data(root, [oid for oid, _name in blobs])):
            found += [(f"commit {commit[:12]}:{name}@{at}", number)
                      for at, number in byte_hits(data, words, ("utf-16-le",))]
    return found


def report(found):
    return "; ".join(f"{where} #{number}" for where, number in found)


class PrivateWords(unittest.TestCase):
    def test_helpers(self):
        """Die Hilfen selbst, ohne Liste: Kommentare, Großschreibung, Binärdateien als Bytes (UTF-8 und UTF-16LE)."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "list.txt").write_text("# Kommentar\n\nGeheim\n  zweites Wort \n", encoding="utf-8")
            words = load_words(tmp / "list.txt")
            self.assertEqual(words, ["geheim", "zweites wort"])
            self.assertFalse(any(isinstance(word, CopyrightOnly) for word in words))
            (tmp / "a.bin").write_bytes(b"GEHEIM\0")
            (tmp / "b.txt").write_bytes("x\nein GEHEIM\n".encode("utf-8"))
            self.assertIsNone(text_of(tmp / "a.bin"))
            self.assertEqual(text_of(tmp / "b.txt"), "x\nein GEHEIM\n")
            self.assertEqual(byte_needles("geheim"),
                             [("utf-8", b"geheim"), ("utf-16-le", "geheim".encode("utf-16-le"))])
            self.assertIn(dict(byte_needles("geheim"))["utf-16-le"], "x GeHeIm y".encode("utf-16-le").lower())
            self.assertEqual(word_numbers("Ein ZWEITES Wort und geheim", words), [1, 2])
            self.assertFalse(own_worktree(tmp), "kein Git-Arbeitsbaum")

    def test_marked_words(self):
        """Spielliste mit Marke: in einer Copyright-Zeile erlaubt, in einer anderen Zeile verboten; ein Wort ohne Marke
        auch in einer Copyright-Zeile verboten; als Bytes in UTF-8 und UTF-16LE ebenso, je Zeile der eigenen
        Kodierung."""
        with tempfile.TemporaryDirectory() as tmp:
            listed = Path(tmp) / "list.txt"
            listed.write_text("# Kommentar mit @copyright\nMusterfrau @copyright\ngeheim\nzweites Wort\t@copyright\n"
                              "@copyright\n", encoding="utf-8")
            words = load_words(listed)
        self.assertEqual(words, ["musterfrau", "geheim", "zweites wort", "@copyright"])
        self.assertEqual([isinstance(word, CopyrightOnly) for word in words], [True, False, True, False])
        self.assertEqual(line_numbers("# Copyright (c) 2026 Erika Musterfrau", words), [])
        self.assertEqual(line_numbers('SPDX-FileCopyrightText = "2026 Erika Musterfrau"', words), [])
        self.assertEqual(line_numbers("Autorin: Erika Musterfrau", words), [1])
        self.assertEqual(line_numbers("# Copyright (c) 2026 Geheim und Musterfrau", words), [2], "ohne Marke verboten")
        self.assertEqual(line_numbers("Copyright (c) 2026 X\rvon Musterfrau\r", words), [1], "CR trennt Zeilen")
        self.assertEqual(line_numbers("Copyright (c) 2026 Musterfrau\rweiter\r", words), [])
        self.assertEqual(line_numbers("copyright (C) 2026 Musterfrau", words), [1], "nur genau so geschrieben")
        self.assertEqual(word_numbers("musterfrau-ordner/a.txt", words), [1], "im Pfad immer verboten")
        for codec in CODECS:
            with self.subTest(codec=codec):
                good = "# Copyright (c) 2026 Musterfrau\n".encode(codec)
                bad = "von Musterfrau\n".encode(codec)
                self.assertEqual(byte_hits(b"\0\1" + good, words, (codec,)), [])
                self.assertEqual(byte_hits(b"\0\1" + good + bad, words, (codec,)),
                                 [(2 + len(good) + len("von ".encode(codec)), 1)])
                self.assertEqual(byte_hits(b"\0" + bad + good, words, (codec,)), [(1 + len("von ".encode(codec)), 1)])
        self.assertEqual(byte_hits(b"Copyright (c) " + "Musterfrau".encode("utf-16-le"), words, ("utf-16-le",)),
                         [(14, 1)], "eine Copyright-Zeile in einer anderen Kodierung zählt nicht")
        for codec in ("utf-8", "utf-16-le"):                  # CR, FF und NUL beenden die Zeile auch in Binärdaten
            for end in ("\r", "\x0c", "\u2028", "\x00" * 40):
                data = f"Copyright (c) 2026 X{end}/home/Musterfrau/a.o".encode(codec)
                self.assertEqual([number for _at, number in byte_hits(data, words, (codec,))], [1], (codec, end))
                self.assertEqual(line_numbers(data.decode(codec), words), [1], (codec, end))
            self.assertEqual(byte_hits("Copyright (c) 2026 Musterfrau".encode(codec), words, (codec,)), [], codec)
        odd = b"A" + "Copyright (c) ".encode("utf-16-le") + b"\x01" + "Musterfrau".encode("utf-16-le")
        self.assertEqual(byte_hits(odd, words, ("utf-16-le",)), [(30, 1)], "Marke in anderem Raster zählt nicht")
        with tempfile.TemporaryDirectory() as tmp:
            listed = Path(tmp) / "list.txt"
            listed.write_text("Musterfrau @COPYRIGHT\n", encoding="utf-8")
            self.assertEqual([(word, isinstance(word, CopyrightOnly)) for word in load_words(listed)],
                             [("musterfrau", True)], "Marke ohne Unterschied von Groß und klein")
            listed.write_text("Musterfrau @copyrite\n", encoding="utf-8")
            with self.assertRaises(ValueError, msg="unbekannter Zusatz"):
                load_words(listed)

    @unittest.skipUnless(shutil.which("git"), "kein git im PATH")
    def test_scan_in_a_repo(self):
        """Ein Repo zum Wegwerfen: Treffer in Text, Binärdatei (UTF-16LE), Pfad, Commit-Angaben und, nach der Basis,
        in Inhalt und Pfaden eines Commits; die Meldung nennt nur Ort und Nummer."""
        from tests.helpers import git as test_git
        words = ["geheim", "anderswo"]
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            test_git(repo, "init", "--quiet")
            self.assertTrue(own_worktree(repo))
            (repo / "sub").mkdir()
            self.assertFalse(own_worktree(repo / "sub"), "ein Ordner in einem Repo ist kein eigener Arbeitsbaum")
            (repo / "a.txt").write_text("sauber\n", encoding="utf-8")
            test_git(repo, "add", "-A")
            test_git(repo, "commit", "--quiet", "-m", "erster")
            base = git(repo, "rev-parse", "HEAD").decode("ascii").strip()
            (repo / "a.txt").write_text("sauber\nhier GEHEIM\n", encoding="utf-8")
            (repo / "b.bin").write_bytes(b"\0\1" + "x Anderswo".encode("utf-16-le"))
            (repo / "geheim-ordner").mkdir()
            (repo / "geheim-ordner" / "c.txt").write_text("ok\n", encoding="utf-8")
            self.assertEqual(sorted(hits(repo, words)), [("a.txt:2", 1), ("b.bin@6", 2), ("geheim-ordner/c.txt", 1)])
            self.assertEqual(meta_hits(repo, words), [])
            test_git(repo, "add", "-A")
            test_git(repo, "commit", "--quiet", "-m", "Nachricht mit Anderswo")
            after = commits_after(repo, base)
            self.assertEqual(len(after), 1)
            self.assertEqual(len(commits_after(repo, "0" * 40)), 2, "ohne die Basis: jeder Commit")
            self.assertEqual(meta_hits(repo, words), [(f"commit {after[0][:12]}: Nachricht", 2)])
            found = commit_hits(repo, words, after)
            self.assertEqual(sorted(where.split(":", 1)[1] for where, _number in found),
                             ["a.txt:2", "b.bin@6", "geheim-ordner/c.txt"], "UTF-16LE auch in der Geschichte")
            self.assertNotIn("hier", report(found), "der Inhalt der Zeile steht nicht in der Meldung")
            self.assertEqual(commit_hits(repo, words, commits_after(repo, after[0])), [])
            test_git(repo, "branch", "zweig-geheim")
            self.assertIn(("ref refs/heads/zweig-geheim", 1), meta_hits(repo, words), "Namen der Refs")
            self.assertEqual(blob_data(repo, []), [])

    @unittest.skipUnless(shutil.which("git"), "kein git im PATH")
    def test_marked_words_in_a_repo(self):
        """Spielliste mit Marke in einem Repo zum Wegwerfen: Arbeitsbaum und Geschichte gleich (Text, UTF-8 und
        UTF-16LE in Binärdateien); im Pfad, in der Nachricht (auch in einer Zeile mit „Copyright (c)“) und im Namen
        eines Refs verboten."""
        from tests.helpers import git as test_git
        words = [CopyrightOnly("musterfrau"), "geheim"]
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            test_git(repo, "init", "--quiet")
            (repo / "a.txt").write_text("sauber\n", encoding="utf-8")
            test_git(repo, "add", "-A")
            test_git(repo, "commit", "--quiet", "-m", "erster")
            base = git(repo, "rev-parse", "HEAD").decode("ascii").strip()
            (repo / "a.txt").write_text("# Copyright (c) 2026 Erika Musterfrau\nvon Musterfrau\n", encoding="utf-8")
            (repo / "REUSE.toml").write_text('SPDX-FileCopyrightText = "2026 Erika Musterfrau"\n', encoding="utf-8")
            (repo / "c.txt").write_text("# Copyright (c) 2026 Geheim\n", encoding="utf-8")
            good = "Copyright (c) 2026 Musterfrau\n".encode("utf-16-le")
            (repo / "b.bin").write_bytes(b"\0\1" + good + "von Musterfrau".encode("utf-16-le"))
            (repo / "u.bin").write_bytes(b"\0Copyright (c) Musterfrau\n\0von Musterfrau\n")
            (repo / "musterfrau-ordner").mkdir()
            (repo / "musterfrau-ordner" / "d.txt").write_text("ok\n", encoding="utf-8")
            wide_at = 2 + len(good) + len("von ".encode("utf-16-le"))
            want = [("a.txt:2", 1), (f"b.bin@{wide_at}", 1), ("c.txt:1", 2), ("musterfrau-ordner/d.txt", 1),
                    ("u.bin@31", 1)]
            self.assertEqual(sorted(hits(repo, words)), want)
            test_git(repo, "add", "-A")
            test_git(repo, "commit", "--quiet", "-m", "Copyright (c) 2026 Musterfrau")
            after = commits_after(repo, base)
            self.assertEqual(meta_hits(repo, words), [(f"commit {after[0][:12]}: Nachricht", 1)],
                             "in Commit-Angaben gilt die Marke nicht")
            found = commit_hits(repo, words, after)
            self.assertEqual(sorted(where.split(":", 1)[1] for where, _number in found),
                             ["a.txt:2", f"b.bin@{wide_at}", "c.txt:1", "musterfrau-ordner/d.txt", "u.bin:2"])
            test_git(repo, "branch", "zweig-musterfrau")
            self.assertIn(("ref refs/heads/zweig-musterfrau", 1), meta_hits(repo, words), "Namen der Refs")

    def test_no_private_words(self):
        listed = os.environ.get(VARIABLE)
        if not listed:
            self.skipTest(f"{VARIABLE} nicht gesetzt")
        if not own_worktree(ROOT):
            self.skipTest("kein eigener Git-Arbeitsbaum (ZIP oder entpacktes Quellpaket)")
        words = load_words(listed)
        self.assertTrue(words, f"{VARIABLE}: die Liste ist leer")
        found = hits(ROOT, words)
        self.assertEqual(found, [], "Treffer (Ort, Nummer des Worts in der Liste): " + report(found))
        found = meta_hits(ROOT, words)
        self.assertEqual(found, [], "Treffer in Commits und Tags: " + report(found))
        found = commit_hits(ROOT, words, commits_after(ROOT))
        self.assertEqual(found, [], "Treffer in Inhalt und Pfaden der Commits: " + report(found))


if __name__ == "__main__":
    unittest.main()
