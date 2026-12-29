# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Tests des ELF-Lesers mit eigenen synthetischen Köpfen

import io
import struct
import tempfile
import unittest
from pathlib import Path

from common import elf
from tests.helpers import make_elf


def elf_with_needed(names, pad=0):
    """ELF64 mit einem PT_LOAD über die ganze Datei und PT_DYNAMIC (DT_NEEDED, DT_STRTAB, DT_STRSZ) am Ende;
    pad Bytes Füllung davor (wie das eingebettete Netz vor .dynamic)."""
    strtab = b"\0" + b"".join(name.encode() + b"\0" for name in names)
    offsets, at = [], 1
    for name in names:
        offsets.append(at)
        at += len(name) + 1
    phnum = 2
    head_size = 64 + 56 * phnum
    strtab_offset = head_size + pad
    dynamic_offset = strtab_offset + len(strtab)
    dynamic = b"".join(struct.pack("<qQ", elf.DT_NEEDED, offset) for offset in offsets)
    dynamic += struct.pack("<qQ", elf.DT_STRTAB, strtab_offset + 0x1000)      # vaddr = offset + 0x1000
    dynamic += struct.pack("<qQ", elf.DT_STRSZ, len(strtab)) + struct.pack("<qQ", elf.DT_NULL, 0)
    total = dynamic_offset + len(dynamic)
    head = b"\x7fELF" + bytes([2, 1, 1, 0]) + b"\0" * 8
    head += struct.pack("<HHIQQQIHHHHHH", 3, 62, 1, 0, 64, 0, 0, 64, 56, phnum, 64, 0, 0)
    programs = struct.pack("<IIQQQQQQ", elf.PT_LOAD, 5, 0, 0x1000, 0x1000, total, total, 16384)
    programs += struct.pack("<IIQQQQQQ", elf.PT_DYNAMIC, 6, dynamic_offset, dynamic_offset + 0x1000,
                            dynamic_offset + 0x1000, len(dynamic), len(dynamic), 8)
    return head + programs + b"\xab" * pad + strtab + dynamic


def elf_with_versions(names, machine=62, base="libx.so", payload=b""):
    """ELF64 mit einem PT_LOAD über die ganze Datei und PT_DYNAMIC (DT_STRTAB, DT_STRSZ, DT_VERDEF, DT_VERDEFNUM):
    Versionsdefinitionen wie in .gnu.version_d, zuerst der Name der Datei (VER_FLG_BASE), dann names. payload steht vor
    den Tabellen (so unterscheiden sich zwei Dateien mit denselben Versionen, etwa eine gestrippte)."""
    strtab, offsets = b"\0", []
    for name in (base, *names):
        offsets.append(len(strtab))
        strtab += name.encode() + b"\0"
    phnum, base_vaddr = 2, 0x1000
    strtab_offset = 64 + 56 * phnum + len(payload)
    verdef_offset = strtab_offset + len(strtab)
    verdef = b""
    for index, offset in enumerate(offsets):
        following = 28 if index < len(offsets) - 1 else 0
        verdef += struct.pack("<HHHHIII", 1, elf.VER_FLG_BASE if index == 0 else 0, index + 1, 1, 0, 20, following)
        verdef += struct.pack("<II", offset, 0)
    dynamic_offset = verdef_offset + len(verdef)
    dynamic = b"".join(struct.pack("<qQ", tag, value) for tag, value in (
        (elf.DT_STRTAB, strtab_offset + base_vaddr), (elf.DT_STRSZ, len(strtab)),
        (elf.DT_VERDEF, verdef_offset + base_vaddr), (elf.DT_VERDEFNUM, len(offsets)), (elf.DT_NULL, 0)))
    total = dynamic_offset + len(dynamic)
    head = b"\x7fELF" + bytes([2, 1, 1, 0]) + b"\0" * 8
    head += struct.pack("<HHIQQQIHHHHHH", 3, machine, 1, 0, 64, 0, 0, 64, 56, phnum, 64, 0, 0)
    programs = struct.pack("<IIQQQQQQ", elf.PT_LOAD, 5, 0, base_vaddr, base_vaddr, total, total, 16384)
    programs += struct.pack("<IIQQQQQQ", elf.PT_DYNAMIC, 6, dynamic_offset, dynamic_offset + base_vaddr,
                            dynamic_offset + base_vaddr, len(dynamic), len(dynamic), 8)
    return head + programs + payload + strtab + verdef + dynamic


class ElfTest(unittest.TestCase):
    def test_android_pie(self):
        info = elf.parse(make_elf(machine=62))
        self.assertEqual((info["type"], info["machine"], info["interp"], info["aligns"], info["align"]),
                         ("DYN", 62, "/system/bin/linker64", [16384] * 3, 16384))
        self.assertEqual(elf.problems(info, 62), [])

    def test_exec_and_wrong_machine(self):
        info = elf.parse(make_elf(machine=183, e_type=2))
        codes = [code for code, _ in elf.problems(info, 62)]
        self.assertEqual(codes, ["elf_type", "elf_machine"])

    def test_without_interp(self):
        info = elf.parse(make_elf(interp=None))
        self.assertIsNone(info["interp"])
        self.assertEqual([code for code, _ in elf.problems(info, 62)], ["elf_interp"])

    def test_align_4096(self):
        info = elf.parse(make_elf(aligns=(16384, 4096)))
        self.assertEqual(info["align"], 4096)
        self.assertEqual([code for code, _ in elf.problems(info, 62)], ["align"])

    def test_not_64_bit_or_not_elf(self):
        for data in (make_elf(cls=1), make_elf(data=2), b"MZ" + b"\0" * 100, b""):
            with self.assertRaises(elf.ElfError):
                elf.parse(data)

    def test_truncated(self):
        with self.assertRaises(elf.ElfTruncated):
            elf.parse(make_elf()[:100])

    def test_needed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lib.so"
            path.write_bytes(elf_with_needed(["libm.so", "libdl.so", "libc.so"], pad=3 << 20))   # hinter 1 MiB
            self.assertEqual(elf.needed(path), ["libm.so", "libdl.so", "libc.so"])
            path.write_bytes(elf_with_needed(["libc++_shared.so", "libc.so"]))
            self.assertEqual(elf.needed(path), ["libc++_shared.so", "libc.so"])
            path.write_bytes(make_elf())                                          # ohne PT_DYNAMIC
            self.assertEqual(elf.needed(path), [])
            path.write_bytes(elf_with_needed(["libc.so"])[:-40])                  # abgeschnitten
            with self.assertRaises(elf.ElfError):
                elf.needed(path)

    def test_version_definitions(self):
        """Versionsnamen aus .gnu.version_d über PT_DYNAMIC (übersteht strip); der Name der Datei zählt nicht."""
        data = elf_with_versions(["VERS_1.2.3", "VERS_EXTRA"], payload=b"x" * 5000)
        self.assertEqual(elf.version_definitions(io.BytesIO(data)), ["VERS_1.2.3", "VERS_EXTRA"])
        self.assertEqual(elf.version_definitions(io.BytesIO(elf_with_needed(["libc.so"]))), [], "ohne DT_VERDEF")
        self.assertEqual(elf.version_definitions(io.BytesIO(make_elf())), [], "ohne PT_DYNAMIC")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lib.so"
            path.write_bytes(elf_with_versions(["VERS_9"], payload=b"y" * (2 << 20)))      # Tabellen hinter 1 MiB
            with open(path, "rb") as file:
                self.assertEqual(elf.version_definitions(file), ["VERS_9"])
        with self.assertRaises(elf.ElfError):
            elf.version_definitions(io.BytesIO(data[:-60]))                           # abgeschnitten


def patched(data, at, value, form="<Q"):
    """data mit value an der Stelle at (ein Feld eines Kopfs oder eines Eintrags in PT_DYNAMIC)."""
    data = bytearray(data)
    struct.pack_into(form, data, at, value)
    return bytes(data)


DYNAMIC_HEADER = 64 + 56            # der zweite Programmkopf der Test-Dateien ist PT_DYNAMIC
P_OFFSET, P_FILESZ = DYNAMIC_HEADER + 8, DYNAMIC_HEADER + 32
HUGE = (1 << 63, (1 << 64) - 1)


class ElfOutOfRange(unittest.TestCase):
    """Versatz und Länge aus dem Kopf über 2^63 oder hinter dem Ende der Datei sind ElfError, nie
    OverflowError, ValueError oder MemoryError aus seek und read (check-apk fängt nur ElfError)."""

    def versions(self, data):
        with self.assertRaises(elf.ElfError):
            elf.version_definitions(io.BytesIO(data))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lib.so"
            path.write_bytes(data)
            with open(path, "rb") as file, self.assertRaises(elf.ElfError):
                elf.version_definitions(file)

    def needed(self, data):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lib.so"
            path.write_bytes(data)
            with self.assertRaises(elf.ElfError):
                elf.needed(path)

    def test_version_definitions(self):
        data = elf_with_versions(["VERS_1"])
        self.assertEqual(elf.version_definitions(io.BytesIO(data)), ["VERS_1"])
        dynamic = len(data) - 5 * 16                     # DT_STRTAB, DT_STRSZ, DT_VERDEF, DT_VERDEFNUM, DT_NULL
        for value in HUGE:
            with self.subTest(value=value):
                self.versions(patched(data, P_OFFSET, value))                   # p_offset von PT_DYNAMIC
                self.versions(patched(data, P_FILESZ, value))                   # p_filesz von PT_DYNAMIC
                self.versions(patched(data, dynamic + 16 + 8, value))           # DT_STRSZ
                self.versions(patched(data, dynamic + 48 + 8, value))           # DT_VERDEFNUM
        self.versions(patched(data, P_OFFSET, len(data) + 100))                 # hinter dem Ende
        self.versions(patched(data, P_OFFSET, len(data) - 8))                   # reicht über das Ende
        self.versions(patched(data, dynamic + 16 + 8, len(data)))               # Zeichentabelle zu lang

    def test_needed(self):
        data = elf_with_needed(["libc.so"])
        self.assertEqual(self.read_needed(data), ["libc.so"])
        dynamic = len(data) - 4 * 16                     # DT_NEEDED, DT_STRTAB, DT_STRSZ, DT_NULL
        for value in HUGE:
            with self.subTest(value=value):
                self.needed(patched(data, P_OFFSET, value))
                self.needed(patched(data, P_FILESZ, value))
                self.needed(patched(data, dynamic + 32 + 8, value))             # DT_STRSZ
        self.needed(patched(data, P_OFFSET, len(data) + 100))
        self.needed(patched(data, dynamic + 32 + 8, len(data)))

    def read_needed(self, data):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lib.so"
            path.write_bytes(data)
            return elf.needed(path)

    def test_overlapping_definitions(self):
        """vd_next kleiner als ein Eintrag: Die Versionsdefinitionen überlappen (die Schleife liefe sonst lange)."""
        data = elf_with_versions(["VERS_1", "VERS_2"])
        first = len(data) - 5 * 16 - 3 * 28              # die erste der drei Versionsdefinitionen (je 20 + 8 B)
        self.assertEqual(elf.version_definitions(io.BytesIO(data)), ["VERS_1", "VERS_2"])
        self.versions(patched(data, first + 16, 1, "<I"))                       # vd_next


if __name__ == "__main__":
    unittest.main()
