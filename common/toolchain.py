# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: SDK/NDK finden, Versionen gegen den Pin, Übersetzen und Linken, llvm-strip, Makefile-Variablen

import concurrent.futures
import os
import re
import sys
from pathlib import Path

from . import proc
from .errors import BUILD, ENV, SOURCE, EsError

# Android-ABIs, die das Werkzeug kennt: Ziel-Triple (mit API-Stufe dahinter) und ELF-Maschine
ABIS = {
    "arm64-v8a": {"triple": "aarch64-linux-android", "machine": 183},
    "x86_64": {"triple": "x86_64-linux-android", "machine": 62},
}
HOSTS = {"win32": "windows-x86_64", "linux": "linux-x86_64", "darwin": "darwin-x86_64"}
INTERP = "/system/bin/linker64"


def exe_suffix(platform=None):
    return ".exe" if (platform or sys.platform) == "win32" else ""


def make_var(text, name):
    """Wert einer Makefile-Variablen (auch mit Fortsetzungszeilen) als Wortliste."""
    text = text.replace("\r\n", "\n")
    match = re.search(rf"^{re.escape(name)}\s*=\s*((?:.*\\\n)*.*)$", text, re.M)
    if not match:
        raise EsError("source.makefile", f"{name} fehlt im Makefile", SOURCE)
    return match.group(1).replace("\\\n", " ").split()


def sdk_candidates(sdk=None, environ=None, platform=None):
    """Mögliche SDK-Orte in der Reihenfolge --sdk, ANDROID_HOME, ANDROID_SDK_ROOT, LOCALAPPDATA (bzw. HOME)."""
    environ = os.environ if environ is None else environ
    platform = platform or sys.platform
    found = []
    if sdk:
        found.append(("--sdk", Path(sdk)))
    for name in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if environ.get(name):
            found.append((name, Path(environ[name])))
    if platform == "win32":
        if environ.get("LOCALAPPDATA"):
            found.append(("LOCALAPPDATA", Path(environ["LOCALAPPDATA"]) / "Android" / "Sdk"))
    elif platform == "darwin":
        found.append(("HOME", Path.home() / "Library" / "Android" / "sdk"))
    else:
        found.append(("HOME", Path.home() / "Android" / "Sdk"))
    return found


def find_sdk(sdk=None, environ=None, platform=None):
    """Der erste gesetzte Ort gilt (kein stilles Weitersuchen)."""
    found = sdk_candidates(sdk, environ, platform)
    return found[0] if found else (None, None)


def ndk_revision(ndk):
    """Pkg.Revision aus source.properties des NDK, sonst None."""
    props = Path(ndk) / "source.properties"
    if not props.is_file():
        return None
    match = re.search(r"^Pkg\.Revision\s*=\s*(\S+)", props.read_text(encoding="utf-8", errors="replace"), re.M)
    return match.group(1) if match else None


class Toolchain:
    """clang aus dem NDK, direkt mit --target=<triple><api> (ohne die .cmd-Hüllen und ohne make)."""

    def __init__(self, ndk, version, api, *, sdk=None, sdk_source=None, platform=None):
        platform = platform or sys.platform
        self.ndk = Path(ndk)
        self.ndk_version = version
        self.api = api
        self.sdk = sdk
        self.sdk_source = sdk_source
        self.host = HOSTS.get(platform, platform)
        self.exe = exe_suffix(platform)
        self.bin = self.ndk / "toolchains" / "llvm" / "prebuilt" / self.host / "bin"
        self._clang_version = None

    def tool(self, name):
        return self.bin / f"{name}{self.exe}"

    def cc(self, cxx=True):
        return self.tool("clang++" if cxx else "clang")

    @property
    def clang_version(self):
        if self._clang_version is None:
            result = proc.run([self.tool("clang"), "--version"], timeout=120, code="ndk.missing", rc=ENV)
            self._clang_version = result.stdout.splitlines()[0].strip() if result.stdout else ""
        return self._clang_version

    def target(self, abi):
        return f"--target={ABIS[abi]['triple']}{self.api}"

    def strip(self, source, dest):
        proc.run([self.tool("llvm-strip"), "--strip-all", source, "-o", dest], timeout=600,
                 code="build.failed", rc=BUILD)

    def compile_link(self, abi, out, sources, cflags, ldflags, *, cwd, jobs, objdir, cxx=True):
        """Übersetzt sources [(Datei, Zusatzflags)] parallel nach objdir und linkt out.

        Objektnamen kommen aus den Pfaden relativ zum gemeinsamen Ordner; die Reihenfolge der Objekte beim Linken
        ist die Reihenfolge von sources.
        """
        objdir = Path(objdir)
        objdir.mkdir(parents=True, exist_ok=True)
        base = Path(os.path.commonpath([str(Path(source).parent) for source, _ in sources]))

        def object_name(source):
            return str(Path(source).relative_to(base)).replace(os.sep, "_").replace("/", "_") + ".o"

        names = [object_name(source) for source, _ in sources]
        clashes = sorted({name for name in names if names.count(name) > 1})
        if clashes:                     # z. B. a/b.cpp und a_b.cpp: ein Objekt überschriebe das andere
            raise EsError("build.failed", f"Objektnamen fallen zusammen: {', '.join(clashes)}", BUILD)

        def one(item):
            source, extra = item
            obj = objdir / object_name(source)
            proc.run([self.cc(cxx), self.target(abi), *cflags, *extra, "-c", source, "-o", obj], cwd=cwd,
                     timeout=3600, code="build.failed", rc=BUILD)
            return obj

        with concurrent.futures.ThreadPoolExecutor(max(1, jobs)) as pool:
            objects = list(pool.map(one, sources))
        proc.run([self.cc(cxx), self.target(abi), *ldflags, "-o", out, *objects], cwd=cwd, timeout=7200,
                 code="build.failed", rc=BUILD)


def find_toolchain(pin, sdk=None, ndk=None, environ=None, platform=None):
    """NDK nach --ndk, --sdk, ANDROID_HOME, ANDROID_SDK_ROOT, LOCALAPPDATA; Version muss dem Pin entsprechen."""
    want = pin["toolchain"]["ndk"]
    source, sdk_path = find_sdk(sdk, environ, platform)
    if ndk:
        ndk_path = Path(ndk)
    elif sdk_path:
        ndk_path = sdk_path / "ndk" / want
    else:
        raise EsError("ndk.missing", "kein Android-SDK gefunden (--sdk, --ndk, ANDROID_HOME, ANDROID_SDK_ROOT)", ENV)
    if not ndk_path.is_dir():
        raise EsError("ndk.missing", f"NDK {want} fehlt unter {ndk_path} (SDK-Manager: ndk;{want})", ENV)
    have = ndk_revision(ndk_path)
    if have != want:
        raise EsError("ndk.version", f"NDK {have or '?'} unter {ndk_path}, der Pin verlangt {want}", ENV)
    tools = Toolchain(ndk_path, have, pin["toolchain"]["api"], sdk=sdk_path, sdk_source=source, platform=platform)
    for name in ("clang", "clang++", "llvm-strip"):
        if not tools.tool(name).is_file():
            raise EsError("ndk.missing", f"{name} fehlt: {tools.tool(name)}", ENV)
    return tools


def find_adb(sdk=None, environ=None, platform=None):
    """adb aus platform-tools des SDK (nur der Ort; hier wird nichts aufgerufen)."""
    _source, sdk_path = find_sdk(sdk, environ, platform)
    if not sdk_path:
        raise EsError("adb.missing", "kein Android-SDK gefunden, also kein adb", ENV)
    path = sdk_path / "platform-tools" / f"adb{exe_suffix(platform)}"
    if not path.is_file():
        raise EsError("adb.missing", f"adb fehlt: {path}", ENV)
    return path
