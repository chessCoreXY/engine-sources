# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: ELF-Kopf lesen: Klasse, Typ (DYN = PIE), Maschine, PT_INTERP, p_align der PT_LOAD, DT_NEEDED

import struct

PT_LOAD = 1
PT_DYNAMIC = 2
PT_INTERP = 3
DT_NULL, DT_NEEDED, DT_STRTAB, DT_STRSZ = 0, 1, 5, 10
TYPES = {1: "REL", 2: "EXEC", 3: "DYN", 4: "CORE"}
MIN_ALIGN = 16384           # 16-KB-Seiten (Vorgabe von Google Play)
# Was ein eigenständiges Engine-Programm laden darf: nur Bionic
BIONIC = ("libc.so", "libm.so", "libdl.so")


class ElfError(ValueError):
    """Kein lesbares 64-bit-ELF (little endian)."""


class ElfTruncated(ElfError):
    """Der gelesene Anfang reicht nicht für die Programmköpfe (dann die ganze Datei lesen)."""


def _programs(data):
    if len(data) < 64 or data[:4] != b"\x7fELF":
        raise ElfError("kein ELF")
    if data[4] != 2:
        raise ElfError("kein 64-bit-ELF")
    if data[5] != 1:
        raise ElfError("nicht little endian")
    (e_type, machine, _version, _entry, phoff, _shoff, _flags, _ehsize, phentsize,
     phnum) = struct.unpack_from("<HHIQQQIHHH", data, 16)
    if phnum and phentsize < 56:
        raise ElfError("Programmköpfe zu klein")
    programs = []
    for index in range(phnum):
        offset = phoff + index * phentsize
        if offset + 56 > len(data):
            raise ElfTruncated("Programmköpfe abgeschnitten")
        p_type, _flags, p_offset, p_vaddr, _paddr, p_filesz, _memsz, p_align = struct.unpack_from(
            "<IIQQQQQQ", data, offset)
        programs.append({"type": p_type, "offset": p_offset, "vaddr": p_vaddr, "filesz": p_filesz,
                         "align": p_align})
    return e_type, machine, programs


def parse(data):
    """Liest Kopf und Programmköpfe aus den ersten Bytes einer Datei."""
    e_type, machine, programs = _programs(data)
    interp, aligns = None, []
    for program in programs:
        if program["type"] == PT_INTERP:
            end = program["offset"] + program["filesz"]
            if end > len(data):
                raise ElfTruncated("PT_INTERP abgeschnitten")
            interp = data[program["offset"]:end].rstrip(b"\0").decode("ascii", "replace")
        elif program["type"] == PT_LOAD:
            aligns.append(program["align"])
    return {"class": 64, "type": TYPES.get(e_type, str(e_type)), "machine": machine, "interp": interp,
            "aligns": aligns, "align": min(aligns) if aligns else None}


def _span(file, offset, size, total, what):
    """size Bytes ab offset aus einer seekbaren Datei der Größe total. Liegt der Bereich nicht ganz in der Datei,
    ElfError, bevor seek oder read laufen: Werte aus dem Kopf (p_offset, p_filesz, DT_STRSZ) reichen bis 2^64, und
    seek und read lehnen solche Zahlen sonst mit OverflowError, ValueError oder MemoryError ab."""
    if offset < 0 or size < 0 or offset > total or size > total - offset:
        raise ElfError(f"{what} reicht über das Ende der Datei (Versatz {offset}, {size} B, Datei {total} B)")
    file.seek(offset)
    chunk = file.read(size)
    if len(chunk) != size:
        raise ElfError(f"Datei endet vor dem Ende von {what}")
    return chunk


def _total(file):
    """Größe einer seekbaren Datei (offene Datei oder ``io.BytesIO``)."""
    return file.seek(0, 2)


def read(path, head=1 << 20):
    """parse() auf den Anfang einer Datei (reicht der nicht, die ganze Datei)."""
    with open(path, "rb") as file:
        data = file.read(head)
        try:
            return parse(data)
        except ElfTruncated:
            file.seek(0)
            return parse(file.read())


def needed(path, head=1 << 20):
    """DT_NEEDED einer Datei auf der Platte (liest gezielt PT_DYNAMIC und die Zeichentabelle, nicht die ganze Datei).

    Liefert die Namen in der Reihenfolge der Datei; ohne PT_DYNAMIC eine leere Liste. Versatz und Länge aus dem Kopf
    werden vor dem Lesen gegen die Größe der Datei geprüft (sonst ElfError)."""
    with open(path, "rb") as file:
        data = file.read(head)
        try:
            _type, _machine, programs = _programs(data)
        except ElfTruncated:
            file.seek(0)
            _type, _machine, programs = _programs(file.read())
        total = _total(file)

        def at(offset, size, what="einem Abschnitt"):
            return _span(file, offset, size, total, what)

        dynamic = next((program for program in programs if program["type"] == PT_DYNAMIC), None)
        if dynamic is None:
            return []
        raw = at(dynamic["offset"], dynamic["filesz"], "PT_DYNAMIC")
        offsets, strtab, strsz = [], None, None
        for index in range(len(raw) // 16):
            tag, value = struct.unpack_from("<qQ", raw, index * 16)
            if tag == DT_NULL:
                break
            if tag == DT_NEEDED:
                offsets.append(value)
            elif tag == DT_STRTAB:
                strtab = value
            elif tag == DT_STRSZ:
                strsz = value
        if not offsets:
            return []
        if strtab is None or strsz is None:
            raise ElfError("DT_NEEDED ohne Zeichentabelle")
        segment = next((program for program in programs if program["type"] == PT_LOAD
                        and program["vaddr"] <= strtab < program["vaddr"] + program["filesz"]), None)
        if segment is None:
            raise ElfError("Zeichentabelle liegt in keinem PT_LOAD")
        table = at(strtab - segment["vaddr"] + segment["offset"], strsz, "der Zeichentabelle")
        result = []
        for offset in offsets:
            end = table.find(b"\0", offset)
            if offset >= len(table) or end < 0:
                raise ElfError("DT_NEEDED zeigt aus der Zeichentabelle")
            result.append(table[offset:end].decode("utf-8", "replace"))
        return result


DT_VERDEF, DT_VERDEFNUM = 0x6FFFFFFC, 0x6FFFFFFD
VER_FLG_BASE = 1
VERDEF_SIZE = 20            # Elf64_Verdef


def version_definitions(file):
    """Die Versionsnamen, die eine Bibliothek definiert (``.gnu.version_d``, etwa ``VERS_1.2.3``), aus einer
    seekbaren Datei (offene Datei oder ``io.BytesIO``). Gelesen über PT_DYNAMIC (DT_VERDEF, DT_VERDEFNUM, DT_STRTAB):
    Das übersteht ``strip``, denn der dynamische Linker braucht es. Ohne Versionsdefinitionen eine leere Liste; der
    Eintrag mit VER_FLG_BASE (der Name der Datei selbst) zählt nicht. Jeder Versatz und jede Länge aus der Datei wird
    vor dem Lesen gegen ihre Größe geprüft, ebenso die Zahl der Einträge (sonst ElfError, nie OverflowError oder
    MemoryError)."""
    file.seek(0)
    data = file.read(1 << 20)
    try:
        _type, _machine, programs = _programs(data)
    except ElfTruncated:
        file.seek(0)
        _type, _machine, programs = _programs(file.read())
    total = _total(file)

    def at(vaddr, size, what="einem Abschnitt"):
        segment = next((program for program in programs if program["type"] == PT_LOAD
                        and program["vaddr"] <= vaddr < program["vaddr"] + program["filesz"]), None)
        if segment is None:
            raise ElfError("Adresse liegt in keinem PT_LOAD")
        return _span(file, vaddr - segment["vaddr"] + segment["offset"], size, total, what)

    dynamic = next((program for program in programs if program["type"] == PT_DYNAMIC), None)
    if dynamic is None:
        return []
    raw = _span(file, dynamic["offset"], dynamic["filesz"], total, "PT_DYNAMIC")
    tags = {}
    for index in range(len(raw) // 16):
        tag, value = struct.unpack_from("<qQ", raw, index * 16)
        if tag == DT_NULL:
            break
        tags.setdefault(tag, value)
    if DT_VERDEF not in tags:
        return []
    if DT_STRTAB not in tags or DT_STRSZ not in tags:
        raise ElfError("DT_VERDEF ohne Zeichentabelle")
    table = at(tags[DT_STRTAB], tags[DT_STRSZ], "der Zeichentabelle")
    names, address, count = [], tags[DT_VERDEF], tags.get(DT_VERDEFNUM, 0)
    if count > total // VERDEF_SIZE:
        raise ElfError(f"DT_VERDEFNUM {count}: mehr Versionsdefinitionen, als in die Datei passen")
    for _index in range(count):
        _version, flags, _ndx, _cnt, _hash, aux, following = struct.unpack(
            "<HHHHIII", at(address, VERDEF_SIZE, "einer Versionsdefinition"))
        if following and following < VERDEF_SIZE:
            raise ElfError(f"Versionsdefinitionen überlappen (vd_next {following})")
        name, _next = struct.unpack("<II", at(address + aux, 8, "einer Versionsdefinition"))
        end = table.find(b"\0", name)
        if name >= len(table) or end < 0:
            raise ElfError("Versionsname zeigt aus der Zeichentabelle")
        if not flags & VER_FLG_BASE:
            names.append(table[name:end].decode("utf-8", "replace"))
        if not following:
            break
        address += following
    return names


def summary(info):
    """Die Felder für den Baubeleg."""
    return {"type": info["type"], "machine": info["machine"], "interp": info["interp"], "align": info["align"]}


def problems(info, machine, interp="/system/bin/linker64", min_align=MIN_ALIGN):
    """Abweichungen von einem Android-PIE der ABI: Liste (Code-Endung, Meldung)."""
    found = []
    if info["type"] != "DYN":
        found.append(("elf_type", f"Typ {info['type']} statt DYN (PIE)"))
    if info["machine"] != machine:
        found.append(("elf_machine", f"Maschine {info['machine']} statt {machine}"))
    if info["interp"] != interp:
        found.append(("elf_interp", f"PT_INTERP {info['interp']!r} statt {interp!r}"))
    if not info["aligns"] or min(info["aligns"]) < min_align:
        found.append(("align", f"p_align der PT_LOAD {info['aligns']} (verlangt: jedes ≥ {min_align})"))
    return found
