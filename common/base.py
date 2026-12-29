# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Grundklasse für Rezepte: Pin laden, Stempel-Schlüssel, Vorgaben für Daten, Patches und Bau

"""Ein Rezept ist die Klasse ``Recipe`` in ``<engine>/recipe.py``. Es kann von BaseRecipe erben (dann schreibt es nur
``flags`` und ``build``) oder alles selbst mitbringen; das Werkzeug benutzt nur die Namen, die hier stehen.
"""

import hashlib
import json
from pathlib import Path

from . import compiling, datatree, pins, toolchain
from .compiling import expand  # noqa: F401 - Rezepte nehmen expand von hier


def code_digest(paths):
    """sha256 über Dateien, deren Inhalt den Bau bestimmt: ändert sich eine, passt kein alter Stempel."""
    digest = hashlib.sha256()
    for path in paths:
        path = Path(path)
        digest.update(path.name.encode("utf-8") + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


class BaseRecipe:
    """Vorgaben. Eine Engine überschreibt, was sie braucht."""

    # Was der Rauchtest erwartet; expect_id ist Pflicht, eine Vorgabe gibt es nicht
    smoke = {}
    # Module aus common/, deren Code den Bau bestimmt (gehen in den Stempel-Schlüssel ein); common/compiling.py geht
    # immer ein (code_files)
    helpers = (toolchain,)
    # eigene Dateien neben recipe.py, die in den Bau eingehen (z. B. ein Ersatz-Header), relativ zum Ordner
    files = ()
    # immer in einer Arbeitskopie bauen (z. B. Go: der Bau schreibt go.mod), auch ohne Patches
    copy_tree = False
    # erhöhen, wenn sich am Bau etwas ändert, das sonst nirgends im Schlüssel steht
    stamp_version = 1

    def __init__(self, folder):
        self.folder = Path(folder)
        # mit Datensätzen im Pin gilt der gewählte (pins.with_dataset); ohne bleibt der Pin, wie er ist
        self.pin = pins.with_dataset(json.loads((self.folder / "pin.json").read_text(encoding="utf-8")),
                                     self.folder.name)

    @property
    def name(self):
        return self.folder.name

    @property
    def dataset(self):
        """Name des gewählten Datensatzes (``dataset`` im Pin) oder None."""
        return pins.dataset(self.pin)

    @property
    def binary(self):
        return self.pin["binary"]

    @property
    def abis(self):
        return list(self.pin["abis"])

    # ------------------------------------------------ das schreibt die Engine

    def flags(self, abi):
        """Alle Flags der ABI als {name: Liste oder Text}, ohne lokale Pfade (Platzhalter ``<name>``); sie stehen so im
        Beleg."""
        raise NotImplementedError

    def build(self, tools, abi, sources, out, objdir, jobs):
        """Baut nach out (ungestrippt); liefert die benutzten Quelldateien (relativ zu sources.src)."""
        raise NotImplementedError

    def check_tree(self, src_root):
        """Prüft am unveränderten Quellbaum, was zum Pin passen muss (Vorgabe: nichts)."""

    def data_files(self, src_root):
        """{Pfad im Datenordner: Datei oder Bytes}; Vorgabe: die Ordner aus ``data`` im Pin."""
        return datatree.from_folders(self.pin, src_root)

    def embedded(self, sources):
        """Dateien, die ins Programm eingebettet werden und nicht unter ``nets`` im Pin stehen: Die Suche nach lokalen
        Pfaden überspringt ihren Inhalt (Zufallsbytes gäben falsche Treffer)."""
        return []

    def stamp_extra(self, abi):
        """Weitere Werte für den Stempel-Schlüssel (JSON)."""
        return {}

    # ------------------------------------------------ Hilfen

    def code_files(self):
        """Dateien, deren Inhalt in den Stempel-Schlüssel eingeht: das Rezept, der Bau-Code (common/compiling.py, auch
        ``expand``), die Module aus ``helpers`` und die eigenen Dateien aus ``files``. base.py selbst geht nicht ein:
        Es enthält nur Vorgaben, die den Bau nicht bestimmen."""
        modules = list(dict.fromkeys(Path(module.__file__) for module in (compiling, *self.helpers)))
        return [self.folder / "recipe.py", *modules, *(self.folder / name for name in self.files)]

    def stamp_key(self, abi):
        """Alles, was das Programm bestimmt (für Stempel und record.stale)."""
        pin = self.pin
        key = {"stamp": self.stamp_version, "engine": self.name, "abi": abi, "source": pins.stamp_source(pin),
               "nets": {name: meta["sha256"] for name, meta in pin.get("nets", {}).items()},
               "patches": {patch["file"]: {"sha256": patch["sha256"], "newline": patch["newline"]}
                           for patch in pin.get("patches") or []},
               "modules": {f"{item['path']}@{item['version']}": item["h1"] for item in pin.get("modules") or []},
               "flags": self.flags(abi), "extra": self.stamp_extra(abi), "copy": bool(self.copy_tree),
               "ndk": pin["toolchain"]["ndk"], "api": pin["toolchain"]["api"],
               "cmake": pins.cmake_version(pin), "go": pins.go_version(pin), "code": code_digest(self.code_files())}
        return json.loads(json.dumps(key))          # so, wie der Stempel aus der Datei zurückkommt

    def compile_link(self, tools, abi, sources, out, objdir, jobs, files, *, cwd, cxx=True, places=None):
        """Übersetzt files [(Pfad, Zusatzflags)] und linkt out mit den Flags der ABI (``cxx`` bzw. ``c``, und ``ld``).

        places: Werte für Platzhalter in den Flags; ``<src>`` und ``<engine>`` gibt es immer (common/compiling.py)."""
        return compiling.compile_link(self, tools, abi, sources, out, objdir, jobs, files, cwd=cwd, cxx=cxx,
                                      places=places)
