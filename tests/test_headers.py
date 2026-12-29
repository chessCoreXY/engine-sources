# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests: Lizenzkopf in jeder .py/.md, ein Rechteinhaber, Lizenztexte mit Prüfsumme

import json
import os
import re
import unittest
from pathlib import Path

from common import registry
from common.fsutil import sha256_file
from tests.helpers import COPYRIGHT, ROOT

SKIP_DIRS = {".git", ".cache", ".work", ".local", "dist", "__pycache__", "out"}
GPL_SHA256 = "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986"
# der ältere Text der FSF (Links mit http statt https), so in manchen Quellbäumen
GPL_HTTP_SHA256 = "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903"
CC0_SHA256 = "a2010f343487d3f7618affe54f789f5487602331c0a8d03f49e9a7c547cf0499"


def own_files():
    for base, dirs, names in os.walk(ROOT):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(names):
            path = Path(base) / name
            if path.suffix in (".py", ".md"):
                yield path


class Headers(unittest.TestCase):
    def test_every_file_has_the_header(self):
        holders = set()
        python = re.compile(r"\A# SPDX-License-Identifier: MIT\n# Copyright \(c\) (\d{4}) (.+)\n# engine-sources: .+\n")
        markdown = re.compile(r"\A<!-- SPDX-License-Identifier: MIT -->\n<!-- Copyright \(c\) (\d{4}) (.+) -->\n"
                              r"<!-- engine-sources: .+ -->\n")
        checked = 0
        for path in own_files():
            rel = path.relative_to(ROOT).as_posix()
            text = path.read_text(encoding="utf-8")
            match = (python if path.suffix == ".py" else markdown).match(text)
            self.assertIsNotNone(match, f"Kopf fehlt: {rel}")
            holders.add(match.group(2))
            checked += 1
        self.assertGreater(checked, 20)
        licence = (ROOT / "LICENSE").read_text(encoding="utf-8")
        holder = re.search(r"^Copyright \(c\) \d{4} (.+)$", licence, re.M).group(1)
        self.assertEqual(holders, {holder})

    def test_same_holder_without_header(self):
        """Derselbe Rechteinhaber wie in LICENSE auch dort, wo kein Kopf nach test_every_file_has_the_header steht:
        REUSE.toml (Dateien ohne Kopf), die zweite Zeile jedes eigenen Patches (``<engine>/patches/``) und die
        Copyright-Angabe jeder Komponente mit ``version`` „this repository“ im Pin."""
        year, holder = re.search(r"^Copyright \(c\) (\d{4}) (.+)$", COPYRIGHT).groups()
        reuse = (ROOT / "REUSE.toml").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'^SPDX-FileCopyrightText = "(.+)"$', reuse, re.M), [f"{year} {holder}"])
        for name in registry.engines(ROOT):              # ohne Mindestzahl: eine Engine ohne Patches geht auch
            for path in sorted((ROOT / name / "patches").glob("*.patch")):
                with self.subTest(patch=f"{name}/patches/{path.name}"):
                    self.assertEqual(path.read_text(encoding="utf-8").split("\n")[1], COPYRIGHT)
            pin = json.loads((ROOT / name / "pin.json").read_text(encoding="utf-8"))
            for comp in pin.get("components") or []:
                if comp.get("version") == "this repository":  # eigene Datei dieses Repos: derselbe Rechteinhaber
                    with self.subTest(component=f"{name}/{comp.get('id')}"):
                        self.assertEqual(comp.get("copyright"), COPYRIGHT)

    def test_licence_texts(self):
        self.assertEqual(sha256_file(ROOT / "stockfish" / "licenses" / "GPL-3.0.txt"), GPL_SHA256)
        self.assertEqual(sha256_file(ROOT / "stockfish" / "licenses" / "CC0-1.0.txt"), CC0_SHA256)
        self.assertIn("MIT License", (ROOT / "LICENSE").read_text(encoding="utf-8"))

    def test_licence_texts_of_every_engine(self):
        """Jede Datei unter <engine>/licenses/ gehört zu einer Komponente (oder zu ``alsoUnder`` eines Programms), hat
        deren sha256 und LF; jeder GPL-Text ist einer der beiden Texte der FSF (mit https- bzw. http-Links, je wie im
        Quellbaum der Engine)."""
        for name in registry.engines(ROOT):
            folder = ROOT / name / "licenses"
            raw = json.loads((ROOT / name / "pin.json").read_text(encoding="utf-8"))
            named = {}
            for comp in raw.get("components") or []:
                for item in (comp, comp.get("alsoUnder") or {}):
                    if item.get("licenceFile"):
                        named.setdefault(item["licenceFile"], set()).add(item.get("licenceFileSha256"))
            files = sorted(f"licenses/{path.name}" for path in folder.iterdir() if path.is_file())
            with self.subTest(engine=name):
                self.assertEqual(files, sorted(named), "jede Lizenzdatei genau einmal im Pin genannt")
                for rel, wanted in named.items():
                    data = (ROOT / name / rel).read_bytes()
                    self.assertEqual(wanted, {sha256_file(ROOT / name / rel)}, rel)
                    self.assertNotIn(b"\r", data, rel)
                    if rel == "licenses/GPL-3.0.txt":
                        self.assertIn(sha256_file(ROOT / name / rel), (GPL_SHA256, GPL_HTTP_SHA256), rel)

    def test_gpl_equals_copying_at_pin(self):
        copying = ROOT / ".cache" / "stockfish" / "src" / "Copying.txt"
        if not copying.is_file():
            self.skipTest("kein Quellbaum im eigenen Speicher (.cache/); erst es.py build")
        self.assertEqual(copying.read_bytes(), (ROOT / "stockfish" / "licenses" / "GPL-3.0.txt").read_bytes())


if __name__ == "__main__":
    unittest.main()
