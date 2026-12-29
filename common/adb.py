# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: adb mit Pflicht-Gerät; jeder Aufruf "adb -s <gerät> …"

from . import proc
from .devices import check_device
from .errors import ENV, EsError


class Adb:
    """Spricht genau ein Gerät an. Das Gerät ist Pflicht und muss in der Erlaubnisliste stehen; geprüft wird im
    Konstruktor, also vor jedem Aufruf. Befehle, die alle Geräte oder den Server betreffen, gibt es hier nicht."""

    def __init__(self, device, *, allowlist=None, exe=None):
        self.device = check_device(device, allowlist)
        if exe is None:
            from .toolchain import find_adb
            exe = find_adb()
        self.exe = str(exe)

    def run(self, *args, check=True, timeout=600):
        return proc.run([self.exe, "-s", self.device, *args], check=check, timeout=timeout,
                        code="adb.failed", rc=ENV)

    def state(self):
        result = self.run("get-state", check=False, timeout=30)
        return (result.stdout or "").strip() or (result.stderr or "").strip()

    def getprop(self, name):
        return (self.run("shell", "getprop", name, timeout=60).stdout or "").strip()

    def shell(self, script, *, check=False, timeout=600):
        return self.run("shell", script, check=check, timeout=timeout)

    def push(self, local, remote):
        return self.run("push", str(local), remote, timeout=1800)

    def require_ready(self):
        """Zustand 'device' und fertig gestartet; sonst adb.device_state (3), ohne auf ein anderes Gerät
        auszuweichen."""
        state = self.state()
        if state != "device":
            raise EsError("adb.device_state", f"{self.device}: Zustand {state!r} statt 'device'", ENV)
        if self.getprop("sys.boot_completed") != "1":
            raise EsError("adb.device_state", f"{self.device}: noch nicht fertig gestartet (sys.boot_completed)",
                          ENV)
