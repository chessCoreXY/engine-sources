# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Fehler mit Meldungs-Code und Rückgabecode

"""Rückgabecodes und der eine Fehlertyp des Werkzeugs.

Die Meldungs-Codes (z. B. ``ndk.missing``) sind die Schnittstelle; die Texte sind eigene deutsche Sätze.
"""

OK = 0          # gut
FINDING = 1     # Befund: check-apk oder smoke negativ, --reference anders (nur mit --strict), Beleg passt nicht
ARGS = 2        # Aufruf falsch
ENV = 3         # Umgebung fehlt (NDK, adb, Erlaubnisliste, Gerät)
SOURCE = 4      # Quellen: Commit, Tree, Prüfsummen, offline und nicht vorhanden
BUILD = 5       # Bau gescheitert
INTERNAL = 70   # unerwarteter Fehler im Werkzeug (Ausnahme ohne Meldungs-Code; wie EX_SOFTWARE), nie gleich „Befund“


class EsError(Exception):
    """Abbruch mit Meldungs-Code, Meldung und Rückgabecode."""

    def __init__(self, code, message, rc):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.rc = rc
