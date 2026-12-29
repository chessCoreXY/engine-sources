# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Bau-Werkzeuge neben clang: CMake und Ninja aus dem SDK, Go; Suche, Versionen, saubere Umgebung

"""Welche Werkzeuge eine Engine außer dem NDK braucht, steht im Pin (``toolchain.cmake``, ``toolchain.go``). Dieses
Modul findet sie in genau dieser Version und gibt sie dem Rezept als ``tools.cmake`` und ``tools.go``. Es lädt nie ein
Werkzeug herunter: CMake kommt aus dem SDK-Manager, Go als offizielles Archiv von Hand.

Das Rezept legt den Bau fest (Optionen, Ziel, Paket); hier steht nur, was für jede Engine gleich ist: der Aufruf mit
einer Umgebung, in die keine Einstellung des Rechners hineinwirkt. Geschrieben und gelöscht wird über die Schreibsperre
des Aufrufs (``tools.guard``, gesetzt von ``attach``), also nie unter einem ``--cache``.
"""

import os
import shutil
import sys
from pathlib import Path

from . import gomod, pins, proc
from .errors import BUILD, ENV, EsError
from .fsutil import WriteGuard
from .toolchain import exe_suffix, find_sdk

GOARCH = {"arm64-v8a": "arm64", "x86_64": "amd64"}
# Variablen, die einen Bau von außen verändern würden
BUILD_VARS = {"CC", "CXX", "CPP", "AR", "AS", "LD", "NM", "RANLIB", "STRIP", "CFLAGS", "CXXFLAGS", "CPPFLAGS",
              "LDFLAGS", "ASMFLAGS", "CPATH", "C_INCLUDE_PATH", "CPLUS_INCLUDE_PATH", "LIBRARY_PATH", "CL", "_CL_",
              "INCLUDE", "LIB", "LIBPATH", "NINJA_STATUS", "VERBOSE", "PKG_CONFIG_PATH", "SOURCE_DATE_EPOCH"}
BUILD_PREFIXES = ("CMAKE_", "GO", "CGO_", "ANDROID_NDK", "CCC_", "CLANG_")


def _guard(tools, guard=None):
    """Die Schreibsperre des Aufrufs (``tools.guard``); ohne sie (Aufruf außerhalb der CLI) eine ohne Cache-Wurzeln."""
    return guard or getattr(tools, "guard", None) or WriteGuard()


def clean_env(environ=None):
    """Umgebung ohne Variablen, die den Bau verändern (Compiler, Flags, CMake- und Go-Einstellungen, GIT_*)."""
    environ = os.environ if environ is None else environ
    env = proc.git_env(environ)
    return {key: value for key, value in env.items()
            if key.upper() not in BUILD_VARS and not key.upper().startswith(BUILD_PREFIXES)}


# ---------------------------------------------------------------------------- CMake und Ninja

class CMake:
    """CMake und Ninja aus einem SDK-Paket ``cmake;<version>``."""

    def __init__(self, version, cmake, ninja):
        self.version = version
        self.cmake = Path(cmake)
        self.ninja = Path(ninja)

    def build(self, tools, *, source, tree, target, options, jobs, artifact=None):
        """Konfiguriert source neu nach tree (vorher geleert), baut target und liefert den Pfad des Programms.

        Vor den options des Rezepts stehen nur der Generator (Ninja) und die Toolchain-Datei des NDK; ABI, API-Stufe,
        STL und Bautyp gehören in die options und damit in die Flags des Belegs."""
        source, tree = Path(source), Path(tree)
        _guard(tools).rmtree(tree)
        env = clean_env()
        proc.run([self.cmake, "-S", source, "-B", tree, "-G", "Ninja", f"-DCMAKE_MAKE_PROGRAM={self.ninja}",
                  f"-DCMAKE_TOOLCHAIN_FILE={tools.ndk / 'build' / 'cmake' / 'android.toolchain.cmake'}",
                  *options], env=env, timeout=1800, code="build.failed", rc=BUILD)
        proc.run([self.cmake, "--build", tree, "--target", target, "-j", str(max(1, jobs))], env=env, timeout=7200,
                 code="build.failed", rc=BUILD)
        made = tree / (artifact or target)
        if not made.is_file():
            raise EsError("build.failed", f"CMake hat {artifact or target} nicht erzeugt: {made}", BUILD)
        return made


def find_cmake(pin, sdk=None, environ=None, platform=None):
    """CMake und Ninja der Version aus dem Pin im SDK; sonst cmake.missing bzw. ninja.missing (3)."""
    want = pins.cmake_version(pin)
    _source, sdk_path = find_sdk(sdk, environ, platform)
    if not sdk_path:
        raise EsError("cmake.missing", "kein Android-SDK gefunden, also kein CMake (--sdk, ANDROID_HOME)", ENV)
    folder = Path(sdk_path) / "cmake" / want / "bin"
    exe = exe_suffix(platform)
    for code, name in (("cmake.missing", "cmake"), ("ninja.missing", "ninja")):
        if not (folder / f"{name}{exe}").is_file():
            raise EsError(code, f"{name} {want} fehlt: {folder / f'{name}{exe}'} (SDK-Manager: cmake;{want})", ENV)
    return CMake(want, folder / f"cmake{exe}", folder / f"ninja{exe}")


# ---------------------------------------------------------------------------- Go

class Go:
    """Eine Go-Werkzeugkette (GOROOT) in fester Version."""

    def __init__(self, version, root, platform=None):
        self.version = version
        self.root = Path(root)
        self.exe = self.root / "bin" / f"go{exe_suffix(platform)}"

    def environment(self, tools, abi, work, extra=None):
        """Umgebung für go: alles Veränderliche unter work, kein Netz, keine Einstellungen des Rechners, cgo mit clang
        aus dem NDK. extra (aus dem Rezept, z. B. GOARM64) kommt zuletzt, darf aber Netz und Ablage nicht ändern."""
        work = Path(work)
        clang = str(tools.cc(False))
        if " " in clang:                            # Go trennt CC an Leerzeichen, versteht aber Anführungszeichen
            clang = f'"{clang}"'
        home = work / "home"
        env = clean_env()
        env.update({"GOENV": "off", "GOTOOLCHAIN": "local", "GOWORK": "off", "GOROOT": str(self.root),
                    "GOOS": "android", "GOARCH": GOARCH[abi], "CGO_ENABLED": "1",
                    "CC": f"{clang} {tools.target(abi)}", "GOFLAGS": "-mod=mod"})
        env.update(extra or {})
        # Ablage und Netz: nicht verhandelbar
        env.update({"GOPROXY": "off", "GOSUMDB": "off", "GOVCS": "*:off", "GOPATH": str(work / "path"),
                    "GOMODCACHE": str(work / "mod"), "GOCACHE": str(work / "cache"), "GOTMPDIR": str(work / "tmp"),
                    "HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(home), "LOCALAPPDATA": str(home),
                    "XDG_CONFIG_HOME": str(home), "XDG_CACHE_HOME": str(home)})
        guard = _guard(tools)
        for folder in ("path", "mod", "cache", "tmp", "home"):
            guard.mkdir(work / folder)
        return env

    def build(self, tools, abi, *, tree, work, out, package, args=(), env=None, jobs=2, modules=(), folder=None,
              guard=None):
        """``go build`` im Arbeitsbaum tree (nie im Speicher: -mod=mod schreibt go.mod und go.sum).

        modules und folder: die Module des Pins und ihr Ordner im Speicher; sie kommen vor dem Bau in den Modul-Cache
        unter work, und go.sum kommt in den Baum. ``-buildvcs=false`` ist immer gesetzt: Der Arbeitsordner kann in einem
        fremden Git liegen, dessen Stand sonst ins Programm käme."""
        guard = _guard(tools, guard)
        tree, work = Path(tree), Path(work)
        environment = self.environment(tools, abi, work, env)
        wanted = None
        if modules:
            gomod.fill_cache(folder, modules, work / "mod", guard)
            wanted = gomod.write_sum(tree, modules, guard)
        proc.run([self.exe, "build", "-buildvcs=false", "-p", str(max(1, jobs)), *args, "-o", out, package], cwd=tree,
                 env={**environment, "GOMAXPROCS": str(max(1, jobs))}, timeout=7200, code="build.failed", rc=BUILD)
        if wanted is not None:
            after = (tree / "go.sum").read_text(encoding="utf-8")
            extra = sorted(set(after.splitlines()) - set(wanted.splitlines()))
            if extra:
                raise EsError("build.modules", "go hat Module benutzt, die der Pin nicht nennt: "
                              + ", ".join(" ".join(line.split()[:2]) for line in extra[:5]), BUILD)
        if not Path(out).is_file():
            raise EsError("build.failed", f"go build hat {out} nicht erzeugt", BUILD)
        return out


def go_version_of(root):
    """Version einer Go-Werkzeugkette aus ihrer Datei VERSION ('go1.27.3' → '1.27.3'), ohne sie zu starten."""
    path = Path(root) / "VERSION"
    try:
        first = path.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return None
    return first.removeprefix("go") if first.startswith("go") else None


def go_candidates(pin, go=None, store=None, environ=None, platform=None):
    """[(Herkunft, GOROOT)] in der Reihenfolge --go, eigener Speicher (.cache/_go), GOROOT, PATH."""
    environ = os.environ if environ is None else environ
    want = pins.go_version(pin)
    exe = f"go{exe_suffix(platform or sys.platform)}"
    if go:
        path = Path(go)
        if path.is_file():
            path = path.parent.parent
        elif not (path / "bin" / exe).is_file() and (path / "go" / "bin" / exe).is_file():
            path = path / "go"                      # der ausgepackte Ordner, der go/ enthält
        return [("--go", path)]
    found = []
    if store:
        found.append(("Speicher", Path(store) / "_go" / f"go{want}" / "go"))
    if environ.get("GOROOT"):
        found.append(("GOROOT", Path(environ["GOROOT"])))
    which = shutil.which("go", path=environ.get("PATH", ""))
    if which:
        found.append(("PATH", Path(which).resolve().parent.parent))
    return found


def find_go(pin, go=None, store=None, environ=None, platform=None):
    """Go genau in der Version des Pins; sonst go.version bzw. go.missing (3)."""
    want = pins.go_version(pin)
    seen = []
    for origin, root in go_candidates(pin, go, store, environ, platform):
        found = Go(want, root, platform)
        have = go_version_of(root)
        if have == want and found.exe.is_file():
            return found
        if have or origin == "--go":
            seen.append(f"{origin} {root}: {have or 'kein Go'}")
    how = (f"Go {want}: offizielles Archiv auspacken nach .cache/_go/go{want}/ (dann liegt dort go/bin) oder --go <ordner> "
           "nennen")
    if seen:
        raise EsError("go.version", f"{'; '.join(seen)}; der Pin verlangt {want}. {how}", ENV)
    raise EsError("go.missing", how, ENV)


# ---------------------------------------------------------------------------- für build und doctor

def checks(pin, *, sdk=None, go=None, store=None, environ=None, platform=None):
    """[(Name, Werkzeug oder EsError)] für alles, was der Pin außer dem NDK verlangt."""
    result = []
    if pins.cmake_version(pin):
        try:
            result.append(("cmake", find_cmake(pin, sdk, environ, platform)))
        except EsError as error:
            result.append(("cmake", error))
    if pins.go_version(pin):
        try:
            result.append(("go", find_go(pin, go, store, environ, platform)))
        except EsError as error:
            result.append(("go", error))
    return result


def attach(tools, pin, *, sdk=None, go=None, store=None, guard=None):
    """Hängt tools.cmake und tools.go an (None, wenn der Pin sie nicht verlangt) und die Schreibsperre des Aufrufs als
    tools.guard; fehlt ein Werkzeug: EsError (3)."""
    tools.guard = guard or WriteGuard()
    tools.cmake = tools.go = None
    for name, found in checks(pin, sdk=sdk, go=go, store=store):
        if isinstance(found, EsError):
            raise found
        setattr(tools, name, found)
    return tools
