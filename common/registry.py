# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: findet die Engines (jeder Ordner mit recipe.py) und lädt ihr Rezept

import hashlib
import importlib.util
from pathlib import Path

from .errors import ARGS, EsError


def engines(root):
    """Namen aller Engines: Ordner direkt unter root mit einer recipe.py (sortiert)."""
    root = Path(root)
    return sorted(path.parent.name for path in root.glob("*/recipe.py")
                  if not path.parent.name.startswith((".", "_")))


def load(root, name):
    """Lädt <root>/<name>/recipe.py und gibt dessen Recipe(<ordner>) zurück; unbekannt: args.unknown_engine (2)."""
    root = Path(root)
    known = engines(root)
    if name not in known:
        raise EsError("args.unknown_engine",
                      f"unbekannte Engine {name!r}; vorhanden: {', '.join(known) or '–'}", ARGS)
    path = root / name / "recipe.py"
    tag = hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()[:12]
    spec = importlib.util.spec_from_file_location(f"es_recipe_{name}_{tag}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Recipe(root / name)
