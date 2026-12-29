# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Einstieg der Befehle (python -I -B es.py <befehl> <engine> [optionen])

"""Mit ``-I`` steht der Ordner des Skripts nicht in sys.path; darum setzt es.py genau diesen einen Ordner selbst an den
Anfang. ``-B`` schreibt keine __pycache__."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from common.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], ROOT))
