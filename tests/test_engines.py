# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: sammelt die Tests der Engine-Pakete aus <engine>/tests/test_*.py (ein Ordner bringt seine Tests mit)

"""Die Tests eines Engine-Pakets liegen in dessen Ordner (``<engine>/tests/``): Wer den Ordner löscht, entfernt auch
seine Tests, und hier bricht nichts. Dieses Modul lädt sie für
``python -I -B -m unittest discover -s tests -t .``; allein: ``python -I -B -m unittest tests.test_engines``.
In die Kennung des Rezepts und ins Quellpaket gehen ``<engine>/tests/`` nicht ein (common/record.py)."""

import importlib.util
import unittest

from common import registry
from tests.helpers import ROOT


def engine_test_files(root=ROOT):
    """[(Engine, Datei)] aller Testdateien der Engines, sortiert."""
    return [(name, path) for name in registry.engines(root)
            for path in sorted((root / name / "tests").glob("test_*.py"))]


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    for name, path in engine_test_files():
        spec = importlib.util.spec_from_file_location(f"engine_tests.{name}.{path.stem}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        suite.addTests(loader.loadTestsFromModule(module))
    return suite
