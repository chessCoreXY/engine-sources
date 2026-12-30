# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Bau-Rezept für Zurichess (Go mit cgo und dem clang des NDK; Modul board aus dem Pin)

"""Zurichess am Pin (``pin.json``, Commit ohne Tag), unverändert, ohne Patches; das Modul
``bitbucket.org/zurichess/board`` kommt aus ``modules`` im Pin (go.sum-Prüfsummen nachgerechnet), Go lädt nichts.

Gebaut wird ``go build ./zurichess`` in einer Arbeitskopie (``copy_tree``: mit ``-mod=mod`` schreibt Go in ``go.mod``,
und ``go.sum`` fehlt im Projekt). Was für jede Go-Engine gleich ist, setzt ``tools.go`` (common/hosttools.py):
``GOOS=android``, ``GOARCH``, cgo mit dem clang des NDK (``--target=<triple><api>``), kein Netz, ``-buildvcs=false``.
``GOOS=android`` statt ``linux``: Dann meidet die Go-Laufzeit Systemaufrufe, die der seccomp-Filter der Apps verbietet,
und baut PIE. android/amd64 verlangt externes Linken; ``-linkmode=external`` gilt hier für beide ABIs (Threads und TLS
über Bionic). CPU-Stufe: arm64 ``v8.0``, amd64 ``v2``. ``main.buildTime`` steht fest auf dem Datum des Commits (wie
``zurichess/release.sh``); sonst sucht ``init()`` das eigene Programm mit ``exec.LookPath(os.Args[0])``.

Gemessen (06.11.2026): Die arm64-Übersetzung im x86_64-Emulator stürzt bei jedem Go-Programm ab; arm64 ist nur
auf einem arm64-Gerät prüfbar (``translated: False``).
"""

from common import gomod, hosttools, toolchain
from common.base import BaseRecipe

# CPU-Stufe je ABI (GOARM64 bzw. GOAMD64)
LEVEL = {"arm64-v8a": {"GOARM64": "v8.0"}, "x86_64": {"GOAMD64": "v2"}}
PACKAGE = "./zurichess"


class Recipe(BaseRecipe):
    smoke = {"expect_id": "zurichess", "multipv": 3, "translated": False}
    helpers = (toolchain, hosttools, gomod)
    copy_tree = True

    def flags(self, abi):
        date = self.pin["source"]["date"]
        return {"env": dict(LEVEL[abi]),
                "build": ["-trimpath", f"-ldflags=-s -w -linkmode=external -X main.buildTime={date}"]}

    def build(self, tools, abi, sources, out, objdir, jobs):
        flags = self.flags(abi)
        tools.go.build(tools, abi, tree=sources.src, work=sources.work / "go", out=out, package=PACKAGE,
                       args=flags["build"], env=flags["env"], jobs=jobs, modules=self.pin["modules"],
                       folder=sources.modules)
        return []
