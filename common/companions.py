# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: zusätzlich angebotene Quellen (companionSources im Pin): Schema, Text für die Lizenzseite, Sperren

"""Quellen, die zum Quellangebot eines Programms gehören, aber nicht in seinem Quellbaum liegen und
wegen ihrer Größe nicht ins Quellpaket kommen. Beispiele: die Quellen einer Bibliothek, die mit dem Programm ins
App-Paket kommt; die Ausgangsdateien von Daten, die das Programm liest (Gewichte vor einer Umwandlung). Sie werden
neben dem Quellpaket angeboten; ``notice`` nennt sie mit URL und sha256 (Lizenzseite und ``NOTICE`` im Quellpaket).

Eintrag in ``companionSources`` (Liste):

- ``id`` (einmalig, Buchstaben, Ziffern, ``._+-``), ``name`` (Text oder {de, en}), ``url`` (wo die Datei angeboten
  wird), ``note`` {de, en}: nur Dauerhaftes, denn der Text steht auf der Lizenzseite (offene Punkte gehören in die
  Doku der Engine);
- ``sha256`` und ``size`` der angebotenen Datei: fehlen sie, ist das Angebot noch nicht vollständig;
- wahlweise ``upstreamUrl`` (woher sie stammt) und ``for``: ids aus ``components``, ids von Wahlen in ``runtime``
  (dann zählt der Eintrag nur für diese Wahl, ``runtime.with_choice``) oder Namen von Dateien unter ``runtime``. Nennt
  ``for`` ein Modell aus ``runtime``, muss der Eintrag dieselbe Datei sein: gleiche sha256 und size (so kann keiner der
  beiden Werte allein veralten).

**Freigabe** (``--release`` bei ``notice``, ``source-bundle`` und ``check-apk``), nur für Pins mit dem Schlüssel:
verweigert, solange bei einem Eintrag sha256 oder size fehlt (``bundle.companion_missing``), eine ``url`` nicht https
ist (``bundle.companion_https``) oder, sobald alle sha256 da sind, eine ``note`` nach Arbeitsvermerk klingt („offen“,
„noch nicht“, „open“, „not yet“ …; ``bundle.companion_note``). URLs unter ``.invalid`` sperren jeden Pin
(``notice.release_problems``). Ohne den Schlüssel ändert sich an keiner Ausgabe und keiner Freigabe etwas.
Entfernen: diese Datei und die Zeilen, die sie aufrufen (``pins.problems``, ``notice``, ``cli``)."""

import re
import urllib.parse

KEY = "companionSources"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
HEX64 = re.compile(r"[0-9a-f]{64}")
FIELDS = ("id", "name", "url", "sha256", "size", "upstreamUrl", "for", "note")
TITLE = {"de": "Weitere Quellen zum Quellangebot (neben dem Quellpaket angeboten)",
         "en": "Further sources belonging to the source offer (offered next to the source package)"}
MISSING = {"de": "sha256 fehlt, Angebot noch nicht vollständig", "en": "sha256 missing, offer not complete yet"}
# Wörter eines Arbeitsvermerks: Sie gehören nicht auf die Lizenzseite (bundle.companion_note)
PROVISIONAL = re.compile(r"\b(?:offen|noch nicht|noch zu|vorläufig|ungeklärt|unbekannt|spiegeln|open(?! source)|"
                         r"not yet|to be|unclear|unknown|pending|todo|tbd)\b", re.IGNORECASE)
SENTENCE = {"de": "Zum vollständigen Quellangebot gehören außerdem: {items}.",
            "en": "The complete source offer also includes: {items}."}


def entries(pin):
    """Die Einträge (leer ohne den Schlüssel)."""
    value = pin.get(KEY)
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _url(value):
    """http(s)-URL, die sich zerlegen lässt (``https://[kaputt`` nicht: dann ein Fehler im Pin, keine Ausnahme)."""
    try:
        return _text(value) and urllib.parse.urlsplit(value).scheme in ("http", "https")
    except ValueError:
        return False


def _name(value):
    return _text(value) or (isinstance(value, dict) and _text(value.get("de")) and _text(value.get("en"))
                            and set(value) <= {"de", "en"})


def name(item, lang):
    """Der Name eines Eintrags in der Sprache (``name`` ist Text oder {de, en})."""
    value = item.get("name")
    return value.get(lang) or value.get("en") if isinstance(value, dict) else value


def _size(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def problems(pin):
    """Was an ``companionSources`` nicht zum Schema passt (leer: gut oder nicht da)."""
    if KEY not in pin:
        return []
    value = pin[KEY]
    if not isinstance(value, list):
        return [f"{KEY}: Liste verlangt"]
    ids = {comp.get("id") for comp in pin.get("components") or [] if isinstance(comp, dict)}
    runtime = pin.get("runtime") if isinstance(pin.get("runtime"), dict) else {}
    for meta in runtime.values():
        choices = meta.get("choices") if isinstance(meta, dict) else None
        ids.update(choice.get("id") for choice in choices or [] if isinstance(choice, dict))
    ids.update(runtime)
    found, seen = [], set()
    for index, item in enumerate(value):
        where = f"{KEY}[{index}]"
        if not isinstance(item, dict) or not NAME.fullmatch(str(item.get("id", ""))):
            found.append(f"{where}: Objekt mit id (Buchstaben, Ziffern, ._+-) verlangt")
            continue
        where = f"{KEY}[{item['id']}]"
        if item["id"] in seen:
            found.append(f"{where}: doppelt")
        seen.add(item["id"])
        unknown = sorted(set(item) - set(FIELDS))
        if unknown:
            found.append(f"{where}: unbekanntes Feld {unknown[0]!r} (erlaubt: {', '.join(FIELDS)})")
        if not _name(item.get("name")):
            found.append(f"{where}.name fehlt (Text oder {{de, en}})")
        for key in ("url", "upstreamUrl"):
            if key in item and not _url(item[key]) or key == "url" and key not in item:
                found.append(f"{where}.{key}: http- oder https-URL verlangt")
        if "sha256" in item and not HEX64.fullmatch(str(item["sha256"])):
            found.append(f"{where}.sha256: 64 Stellen hex verlangt (oder weglassen, solange unbekannt)")
        if "size" in item and not _size(item["size"]):
            found.append(f"{where}.size: ganze Zahl verlangt (oder weglassen)")
        note = item.get("note")
        if not isinstance(note, dict) or not _text(note.get("de")) or not _text(note.get("en")):
            found.append(f"{where}.note: de und en verlangt")
        targets = item.get("for", [])
        if not isinstance(targets, list) or not all(isinstance(target, str) and target in ids for target in targets):
            found.append(f"{where}.for: Liste von ids aus components, Wahlen aus runtime oder Namen aus runtime "
                         "verlangt")
            continue
        for target in (target for target in targets if isinstance(runtime.get(target), dict)):
            meta = runtime[target]
            if meta.get("kind") != "model":
                found.append(f"{where}.for: {target!r} ist eine Bibliothek mit Wahlen: die id einer Wahl nennen")
            elif (item.get("sha256"), item.get("size")) != (meta.get("sha256"), meta.get("size")):
                found.append(f"{where}: sha256 und size müssen gleich denen von runtime[{target}] sein (dieselbe "
                             "Datei)")
    return found


def release_problems(pin):
    """[(Code, Meldung)], die eine Freigabe verweigern; leer: nichts im Weg. Gilt nur für Pins mit
    ``companionSources``; Platzhalter-URLs prüft ``notice.release_problems`` für jeden Pin."""
    if KEY not in pin:
        return []
    found = []
    items = entries(pin)
    no_hash = [item["id"] for item in items if not item.get("sha256")]
    no_size = [item["id"] for item in items if item.get("sha256") and not _size(item.get("size"))]
    if no_hash or no_size:
        found.append(("bundle.companion_missing", f"{KEY} ohne " + "; ohne ".join(
            text for text in (f"sha256: {', '.join(no_hash)}" if no_hash else "",
                              f"size: {', '.join(no_size)}" if no_size else "") if text)
            + " (das Angebot dieser Quellen ist noch nicht vollständig)"))
    plain = [item["id"] for item in items if urllib.parse.urlsplit(str(item.get("url", ""))).scheme != "https"]
    if plain:
        found.append(("bundle.companion_https", f"{KEY} ohne https-URL: {', '.join(plain)}"))
    if not no_hash:
        noted = [f"{item['id']} ({lang}: {match.group(0)!r})" for item in items for lang in ("de", "en")
                 for match in [PROVISIONAL.search(str((item.get("note") or {}).get(lang, "")))] if match]
        if noted:
            found.append(("bundle.companion_note", f"{KEY}: note klingt nach Arbeitsvermerk und stünde so auf der "
                                                   f"Lizenzseite: {', '.join(noted)} (nur Dauerhaftes in note)"))
    return found


def notice_items(pin):
    """Die Einträge für die Lizenzseite (JSON): nur die Felder des Pins, in fester Reihenfolge."""
    return [{key: item[key] for key in FIELDS if key in item} for item in entries(pin)]


def sentence(pin, lang):
    """Satz für den Eintrag des Programms (leer ohne Einträge)."""
    items = [f"{name(item, lang)} ({item['url']})" for item in entries(pin)]
    return SENTENCE[lang].format(items="; ".join(items)) if items else ""


def text_lines(items, lang):
    """Zeilen für den lesbaren Block (NOTICE): je Eintrag Name, URL, sha256 und Größe (oder dass sie fehlen)."""
    lines = [TITLE[lang] + ":"]
    for item in items:
        if item.get("sha256"):
            check = f"sha256 {item['sha256']}" + (f", {item['size']} B" if "size" in item else "")
        else:
            check = MISSING[lang]
        lines.append(f"- {name(item, lang)}: {item['url']} ({check})")
        if item.get("upstreamUrl"):
            lines.append(f"  {'Herkunft' if lang == 'de' else 'Origin'}: {item['upstreamUrl']}")
        if (item.get("note") or {}).get(lang):
            lines.append(f"  {item['note'][lang]}")
    return lines
