# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Johannes Kindler
# engine-sources: Einträge und Texte für Lizenzseite, Store-Text und AGB-Satz (Vorlagen je Lizenzart)

"""Die Daten je Engine kommen aus ``pin.json`` (``components``) und dem Baubeleg; die Sätze hier sind allgemeine
Vorlagen je Lizenzart (Copyleft, freizügig, frei), ohne Engine-Namen. Technik-Einordnung, kein
Rechtsrat.

Arten einer Komponente (``kind``): ``copyleft`` (eigenes Programm unter GPL), ``permissive`` (eigenes Programm unter MIT
oder BSD), ``free`` (ein Teil oder Daten in einem Programm; ebenso jede Komponente mit ``embeddedIn``).

Ein Teil mit ``sameTermsAs`` (id des Programms, gleiche spdx; etwa Gewichte unter der Lizenz des Programms) bekommt zu
seiner Zeile den Satz ``sameTerms``: gleiche Bedingungen, ohne Gewährleistung, Quellen im Quellangebot, eigene Datei.
Mit ``runtime`` im Pin nennt der Eintrag des Programms auch die Laufzeitdateien (``runtimeFiles``; mit genau einer Wahl
der Bibliothek, etwa nach ``--runtime-choice``, dazu ``runtimeChoice``). ``runtimeFilesScope`` sagt, was die Liste ist:
``shipped`` (die App hat ihre Dateien mit ``--runtime-file`` genannt) oder ``possible`` (alle, die sie ausliefern kann;
im Text „mögliche Laufzeitdateien“).

Ein freizügiges Programm mit ``alsoUnder`` im Pin (es steht als Ganzes vorsorglich auch unter einer zweiten Lizenz, etwa
der GPL) bekommt zu seinem Eintrag ``alsoUnder`` (spdx, Name, voller Text; bei ``merge`` statt des Textes
``licenceTextId``), den Satz „Ihre Rechte“ der Copyleft-Vorlage mit der Kurzform dieser Lizenz und im Satz „Lizenz“
den Zusatz ``ALSO_UNDER``. Ohne ``alsoUnder``
ändert sich nichts.

Ein Teil mit ``displayName`` ({de, en}) im Pin heißt in seiner Zeile je Sprache so; ``name`` bleibt ein einfacher Text.

``build_notice`` gilt für eine Engine, ``merge`` fasst mehrere zu einem Dokument zusammen: gleiche Teile (etwa dieselbe
Laufzeitbibliothek) stehen dort einmal, gleiche Lizenztexte auch, Store-Text und AGB-Satz gelten für alle zusammen."""

import hashlib
import re

from . import companions, pins, runtime
from .errors import ARGS, FINDING, EsError

LICENCES = {
    "GPL-3.0-or-later": {
        "de": "GNU General Public License, Version 3 oder (nach Ihrer Wahl) jede spätere Version",
        "en": "GNU General Public License, version 3 or (at your option) any later version",
        "short": "GPL", "warranty": {"de": "GPL, Abschnitte 15 und 16", "en": "GPL, sections 15 and 16"}},
    "GPL-3.0-only": {
        "de": "GNU General Public License, Version 3", "en": "GNU General Public License, version 3",
        "short": "GPL", "warranty": {"de": "GPL, Abschnitte 15 und 16", "en": "GPL, sections 15 and 16"}},
    # Affero GPL: Gewährleistung wie bei der GPL in den Abschnitten 15 und 16; die Sätze der Vorlage
    # gelten unverändert („Die App selbst steht nicht unter der AGPL“)
    "AGPL-3.0-only": {
        "de": "GNU Affero General Public License, Version 3", "en": "GNU Affero General Public License, version 3",
        "short": "AGPL", "warranty": {"de": "AGPL, Abschnitte 15 und 16", "en": "AGPL, sections 15 and 16"}},
    "AGPL-3.0-or-later": {
        "de": "GNU Affero General Public License, Version 3 oder (nach Ihrer Wahl) jede spätere Version",
        "en": "GNU Affero General Public License, version 3 or (at your option) any later version",
        "short": "AGPL", "warranty": {"de": "AGPL, Abschnitte 15 und 16", "en": "AGPL, sections 15 and 16"}},
    "CC0-1.0": {"de": "CC0 1.0 Universell (Verzicht auf Rechte, gemeinfrei)",
                "en": "CC0 1.0 Universal (public domain dedication)"},
    "Apache-2.0 WITH LLVM-exception": {"de": "Apache License 2.0 mit LLVM-Ausnahme",
                                       "en": "Apache License 2.0 with LLVM exception"},
    "Apache-2.0": {"de": "Apache License 2.0", "en": "Apache License 2.0"},
    "Unlicense": {"de": "The Unlicense (gemeinfrei)", "en": "The Unlicense (public domain)"},
    "MIT": {"de": "MIT-Lizenz", "en": "MIT License"},
    "X11": {"de": "X11-Lizenz", "en": "X11 License"},
    "ISC": {"de": "ISC-Lizenz", "en": "ISC License"},
    "Zlib": {"de": "zlib-Lizenz", "en": "zlib License"},
    "BSD-2-Clause": {"de": "BSD-Lizenz mit 2 Klauseln", "en": "BSD 2-Clause License"},
    "BSD-3-Clause": {"de": "BSD-Lizenz mit 3 Klauseln", "en": "BSD 3-Clause License"},
    "LGPL-3.0-or-later": {
        "de": "GNU Lesser General Public License, Version 3 oder (nach Ihrer Wahl) jede spätere Version",
        "en": "GNU Lesser General Public License, version 3 or (at your option) any later version",
        "short": "LGPL"},
    "GPL-2.0-or-later": {
        "de": "GNU General Public License, Version 2 oder (nach Ihrer Wahl) jede spätere Version",
        "en": "GNU General Public License, version 2 or (at your option) any later version",
        "short": "GPL", "warranty": {"de": "GPL, Abschnitte 11 und 12", "en": "GPL, sections 11 and 12"}},
    # keine Lizenz angegeben (SPDX-Schlüsselwort; im Satz steht dann der Name, siehe line_licence). Eigene Kennungen
    # (LicenseRef-…) bringen ihren Namen im Pin mit (licenceName an der Komponente), nicht hier: Eine Engine mit einer
    # neuen Lizenz ändert so nichts in common/
    "NOASSERTION": {"de": "Lizenz nicht angegeben", "en": "licence not stated"},
}
LANGS = ("de", "en")

COPYLEFT = {
    "de": {
        "heading": "{display} – als eigenes Programm mitgeliefert",
        "licence": "Lizenz: {licence}.",
        "warranty": "{name} wird ohne jede Gewährleistung bereitgestellt ({warranty}).",
        "separateProgram": "Diese App startet {name} als getrenntes Programm und spricht mit ihm über das "
                           "{protocol}-Protokoll. Die App selbst steht nicht unter der {short}.",
        "source": "Quelltext: Den vollständigen Quelltext genau dieses Programms, mit Bau-Anleitung und allen "
                  "eingebetteten Daten, gibt es kostenlos und ohne Konto unter: {url}",
        "contact": "Falls dieser Link nicht mehr funktioniert: {contact}",
        "rights": "Ihre Rechte: Sie dürfen das {nameJoined}-Programm nach der {short} nutzen, untersuchen, ändern "
                  "und weitergeben. Die Nutzungsbedingungen dieser App{andStore} schränken diese Rechte nicht ein.",
        "authors": "Autorinnen und Autoren: siehe die Liste {authorsFile} im Quellpaket ({authorsPath}){authorsAt}.",
        "notAffiliated": "Nicht verbunden mit {project}.",
        "modified": "Unverändert aus den Quellen am Stand {version} gebaut.",
        "changed": "Gegenüber den Quellen am Stand {version} geändert: {changes} (Stand {changedDate}). Die "
                   "Änderungen liegen vollständig im Quellpaket.",
        "data": "Mitgelieferte Dateien: {origin}.",
        "store": "Enthält {programs}. Quelltext: {url}",
    },
    "en": {
        "heading": "{display} – included as a separate program",
        "licence": "Licence: {licence}.",
        "warranty": "{name} is provided without any warranty ({warranty}).",
        "separateProgram": "This app starts {name} as a separate program and talks to it over the {protocol} "
                           "protocol. The app itself is not licensed under the {short}.",
        "source": "Source code: the complete source code of exactly this program, with build instructions and "
                  "all embedded data, is available free of charge and without an account at: {url}",
        "contact": "If this link no longer works: {contact}",
        "rights": "Your rights: under the {short} you may use, study, change and share the {name} program. The "
                  "terms of this app{andStore} do not restrict these rights.",
        "authors": "Authors: see the list {authorsFile} in the source package ({authorsPath}){authorsAt}.",
        "notAffiliated": "Not affiliated with {project}.",
        "modified": "Built unmodified from the sources at {version}.",
        "changed": "Changed from the sources at {version}: {changes} (as of {changedDate}). The changes are "
                   "included in full in the source package.",
        "data": "Included files: {origin}.",
        "store": "Contains {programs}. Source code: {url}",
    },
}
PERMISSIVE = {
    "de": {
        "heading": "{display} – als eigenes Programm mitgeliefert",
        "licence": "Lizenz: {licence}. Der volle Text mit der Copyright-Zeile steht bei diesem Eintrag.",
        "warranty": "{name} wird ohne jede Gewährleistung bereitgestellt (siehe Lizenztext).",
        "separateProgram": "Diese App startet {name} als getrenntes Programm und spricht mit ihm über das "
                           "{protocol}-Protokoll.",
        "source": "Quelltext: Den Quelltext genau dieses Programms, mit Bau-Anleitung, gibt es kostenlos und ohne "
                  "Konto unter: {url}",
        "contact": "Falls dieser Link nicht mehr funktioniert: {contact}",
        "authors": COPYLEFT["de"]["authors"],
        "notAffiliated": COPYLEFT["de"]["notAffiliated"],
        "modified": COPYLEFT["de"]["modified"],
        "changed": COPYLEFT["de"]["changed"],
        "data": COPYLEFT["de"]["data"],
        "store": COPYLEFT["de"]["store"],
    },
    "en": {
        "heading": "{display} – included as a separate program",
        "licence": "Licence: {licence}. The full text with the copyright line is part of this entry.",
        "warranty": "{name} is provided without any warranty (see the licence text).",
        "separateProgram": "This app starts {name} as a separate program and talks to it over the {protocol} "
                           "protocol.",
        "source": "Source code: the source code of exactly this program, with build instructions, is available free "
                  "of charge and without an account at: {url}",
        "contact": "If this link no longer works: {contact}",
        "authors": COPYLEFT["en"]["authors"],
        "notAffiliated": COPYLEFT["en"]["notAffiliated"],
        "modified": COPYLEFT["en"]["modified"],
        "changed": COPYLEFT["en"]["changed"],
        "data": COPYLEFT["en"]["data"],
        "store": COPYLEFT["en"]["store"],
    },
}
PROGRAMS = {"copyleft": COPYLEFT, "permissive": PERMISSIVE}
FREE = {
    "de": "{name}: {licence}{where}.",
    "en": "{name}: {licence}{where}.",
}
WHERE = {"de": ", enthalten in {program}", "en": ", included in {program}"}
SAME_TERMS = {
    "de": "Für diesen Teil gelten dieselben Bedingungen wie für {program}: {licence}, ohne jede Gewährleistung "
          "({warranty}). Seine Quellen gehören zum Quellangebot von {program} ({url}); er wird als eigene Datei mit "
          "der App ausgeliefert.",
    "en": "The same terms as for {program} apply to this part: {licence}, without any warranty ({warranty}). Its "
          "sources belong to the source offer of {program} ({url}); it is shipped with the app as a separate file.",
}
NO_WARRANTY_SECTION = {"de": "siehe Lizenztext", "en": "see the licence text"}
# Laufzeitdateien am Programm: mit --runtime-file die ausgelieferten, sonst alle, die die App ausliefern kann
# (runtimeFilesScope "shipped" bzw. "possible")
RUNTIME_LABEL = {"de": "Laufzeitdateien", "en": "runtime files"}
RUNTIME_LABEL_POSSIBLE = {"de": "mögliche Laufzeitdateien", "en": "possible runtime files"}
AND_STORE = {"de": " und von {store}", "en": " and of {store}"}
ALSO_UNDER = {"de": " Vorsorglich gilt für das Programm als Ganzes auch die {also} (siehe „Ihre Rechte“).",
              "en": " As a precaution, the program as a whole is also available under the {also} (see “Your "
                    "rights”)."}
AUTHORS_AT = {"de": " und unter {url}", "en": " and at {url}"}
DEFAULT_APP_STORE = "Google Play"
TERMS = {
    "de": "Die App enthält freie Programme und Daten (u. a. {names}), die unter eigenen Lizenzen stehen (siehe "
          "Lizenzseite). Für diese Teile gelten nur deren Lizenzen. Nichts in diesen Bedingungen schränkt die Rechte "
          "aus diesen Lizenzen ein, insbesondere nicht das Recht, diese Programme zu untersuchen, zu ändern, "
          "rückzuübersetzen und weiterzugeben.",
    "en": "The app contains free programs and data (including {names}) that are under their own licences (see the "
          "licence page). Only those licences apply to these parts. Nothing in these terms restricts the rights "
          "under those licences, in particular the right to study, change, decompile and share these programs.",
}
TEXT_KEYS = ("heading", "licence", "warranty", "separateProgram", "source", "companions", "contact", "rights",
             "authors", "notAffiliated", "modified", "data")


def licence_name(spdx, lang, names=None):
    """Name der Lizenz; names: ``licenceName`` der Komponente ({de, en}), geht vor."""
    return (names or {}).get(lang) or LICENCES.get(spdx, {}).get(lang, spdx)


def line_name(comp, lang):
    """Name eines Teils in seiner Zeile: ``displayName`` ({de, en}), sonst ``name``."""
    return (comp.get("displayName") or {}).get(lang) or comp["name"]


def line_licence(spdx, lang, names=None):
    """Die Lizenz in der Zeile eines Teils: die SPDX-Kennung (nachschlagbar); bei ``NOASSERTION`` und eigenen Kennungen
    (``LicenseRef-…``) der Name, denn die Kennung sagt dort niemandem etwas."""
    if spdx == "NOASSERTION" or spdx.startswith("LicenseRef-"):
        return licence_name(spdx, lang, names)
    return spdx


def unconfirmed(pin):
    """Komponenten, deren Lizenz im Pin nicht belegt ist: ohne ``evidence`` oder mit Lizenztext ohne
    ``licenceFileSha256``. Jede Freigabe verweigert sie (notice, source-bundle, check-apk mit --release); ohne
    --release ist es ein Hinweis."""
    components = [comp for comp in pin.get("components") or [] if isinstance(comp, dict)]
    found = [comp["id"] for comp in components if not comp.get("evidence")]
    found += [f"{comp['id']} (licenceFileSha256 fehlt)" for comp in components
              if comp.get("licenceFile") and not comp.get("licenceFileSha256")]
    return found


def _licence_text(recipe, comp):
    """Der Lizenztext der Komponente aus dem Repo, geprüft gegen licenceFileSha256 aus dem Pin."""
    path = recipe.folder / comp["licenceFile"]
    data = path.read_bytes()
    want = comp.get("licenceFileSha256")
    if want and hashlib.sha256(data).hexdigest() != want:
        raise EsError("notice.licence_file", f"{path}: sha256 passt nicht zu licenceFileSha256 im Pin ({want[:16]}…)",
                      FINDING)
    return data.decode("utf-8")


def _changes(comp, lang, patches):
    """(Änderung, Datum) für den Satz „geändert“: aus der Komponente, sonst aus den Patches des Pins."""
    notes = [patch for patch in patches if isinstance(patch, dict)]
    changes = (comp.get("changes") or {}).get(lang) or "; ".join(
        (patch.get("note") or {}).get(lang, "").rstrip(".") for patch in notes)
    date = comp.get("changedDate") or max((str(patch.get("date", "")) for patch in notes), default="")
    return changes, date


def _modified_text(comp, lang, template, values, patches):
    """Satz zur Änderung (GPL §5a: eine geänderte Fassung mit Änderung und Datum kennzeichnen)."""
    if not comp.get("modified"):
        if patches:
            raise EsError("notice.modified_mismatch",
                          f"{comp['id']}: der Pin nennt Patches, aber 'modified' ist nicht true", FINDING)
        return template["modified"].format(**values)
    changes, date = _changes(comp, lang, patches)
    if not changes or not date:
        raise EsError("notice.modified_unlabelled",
                      f"{comp['id']}: 'modified' ist true, aber 'changes' ({lang}) oder 'changedDate' fehlt im Pin "
                      "(GPL §5a verlangt die Kennzeichnung mit Änderung und Datum)", FINDING)
    return template["changed"].format(**values, changes=changes, changedDate=date)


def _same_terms(comp, program, lang, source_url):
    """Satz für einen Teil unter denselben Bedingungen wie das Programm (``sameTermsAs``)."""
    info = LICENCES.get(comp["spdx"], {})
    return SAME_TERMS[lang].format(program=program["name"], url=source_url,
                                   licence=licence_name(comp["spdx"], lang, comp.get("licenceName")),
                                   warranty=info.get("warranty", NO_WARRANTY_SECTION)[lang])


def store_text(programs, lang):
    """Store-Text für [(Name, Lizenz, URL)]: je URL ein Satz, Programme mit derselben URL zusammen."""
    by_url = {}
    for name, spdx, url in programs:
        item = f"{name} ({spdx})"
        if item not in by_url.setdefault(url, []):
            by_url[url].append(item)
    return " ".join(COPYLEFT[lang]["store"].format(programs=", ".join(names), url=url)
                    for url, names in by_url.items())


INVALID_HOST = re.compile(r"[@.]invalid(?![A-Za-z0-9-])", re.IGNORECASE)


def check_release_values(source_url, contact):
    """--release: kein Platzhalter aus der Anleitung (``<besitzer>``, ``<url aus 8>``, ``<kontakt>``) in der URL oder
    im Kontakt. Spitze Klammern gehören in keine URL (RFC 3986); ein Kontakt wird ohne sie geschrieben. Ebenso kein Host
    unter ``.invalid`` (die Werte für Proben). Eine ``--source-url``, die sich nicht als URL
    zerlegen lässt (etwa ``https://[kaputt``), ist ``args.source_url`` (2), kein Fehler im Werkzeug."""
    for option, value, how in (("--source-url", source_url, ""),
                               ("--contact", contact, ", ohne spitze Klammern (z. B. 'Name, mail@example.org')")):
        if value and ("<" in value or ">" in value):
            raise EsError("args.placeholder", f"{option} {value!r} enthält < oder > (ein Platzhalter aus der "
                                              f"Anleitung?): --release verlangt den echten Wert{how}", ARGS)
        if option == "--source-url" and value:
            try:
                invalid = pins.placeholder(value)
            except ValueError as error:
                raise EsError("args.source_url", f"--source-url {value!r} ist keine gültige URL ({error})",
                              ARGS) from None
            invalid = invalid or any(pins.invalid_host(host) for _word, host in pins.url_hosts(value))
        else:
            invalid = bool(value) and (INVALID_HOST.search(value) is not None or any(
                pins.invalid_host(host) for _word, host in pins.url_hosts(value)))
        if invalid:
            raise EsError("args.placeholder", f"{option} {value!r} liegt unter .invalid (der Wert für Proben): "
                                              "--release verlangt den echten Wert", ARGS)


def release_problems(pin):
    """[(Code, Meldung)], die eine Freigabe verweigern, außer den Lizenz-Belegen (``unconfirmed``): weitere Quellen
    (``companions.release_problems``, nur Pins mit ``companionSources``) und, für jeden Pin, URLs unter ``.invalid``
    (``bundle.placeholder_url``)."""
    found = companions.release_problems(pin)
    places = pins.placeholder_urls(pin)
    if places:
        found.append(("bundle.placeholder_url", "URL unter .invalid (Platzhalter bis zur Veröffentlichung): "
                                                + ", ".join(f"{where.removeprefix('pin.')} {url}"
                                                            for where, url in places[:4])
                                                + (f" und {len(places) - 4} weitere" if len(places) > 4 else "")))
    return found


def record_abis(record, abis=None, engine=None):
    """Die ABIs, deren Dateien die Lizenzseite nennt: alle des Belegs oder, mit ``--abi``, nur diese (eine App liefert
    nicht jede aus). Eine ABI, die der Beleg nicht hat, ist ``args.abi`` (2)."""
    have = sorted(record.get("abis") or {})
    if not abis:
        return have
    missing = [abi for abi in dict.fromkeys(abis) if abi not in have]
    if missing:
        raise EsError("args.abi", (f"{engine}: " if engine else "") + f"--abi {', '.join(missing)}: nicht im Beleg "
                                  f"({', '.join(have) or '–'})", ARGS)
    return [abi for abi in have if abi in abis]


def build_notice(recipe, record, source_url, *, release=False, contact=None, app_store=DEFAULT_APP_STORE,
                 runtime_shipped=False, abis=None):
    """Einträge und Texte; source_url ist der Ort des Quellpakets genau dieser App-Version.

    contact: wohin man sich wendet, wenn der Link nicht mehr geht (empfohlen). app_store: Name des
    Stores für den Satz „Ihre Rechte“ (leer: ohne Store). runtime_shipped: Der Pin nennt unter ``runtime`` nur noch die
    Dateien, die die App ausliefert (``--runtime-file``, ``runtime.with_files``); sonst sind ``runtimeFiles`` alle
    möglichen (``runtimeFilesScope``). abis: die ABIs, die die App ausliefert (``--abi``, ``record_abis``); ohne sie
    nennen ``paths``, ``binaries`` und die Bibliotheken in ``runtimeFiles`` jede ABI des Belegs."""
    if not source_url:
        raise EsError("args.source_url", "--source-url fehlt (Ort des Quellpakets dieser App-Version)", ARGS)
    if release:
        check_release_values(source_url, contact)
    pin = recipe.pin
    if not pins.same_source(record, pin):
        raise EsError("record.stale", "der Beleg gehört nicht zum Pin dieses Rezepts", FINDING)
    shipped_abis = record_abis(record, abis, recipe.name)
    paths = [record["abis"][abi]["path"] for abi in shipped_abis]
    components = pin.get("components", [])
    by_id = {comp["id"]: comp for comp in components}
    missing = unconfirmed(pin)
    if release and missing:
        raise EsError("notice.unconfirmed",
                      f"Lizenz ohne Beleg im Pin: {', '.join(missing)} (--release verweigert das)", FINDING)
    blocked = release_problems(pin) if release else []
    if blocked:                                 # Quellangebot unvollständig oder Platzhalter-URL
        raise EsError(blocked[0][0], "; ".join(message for _code, message in blocked) + " (--release verweigert das)",
                      FINDING)
    patches = pin.get("patches") or []
    origin = (pin.get("data") or {}).get("origin") or {}
    entries, store, programs = [], [], []
    for comp in components:
        entry = {key: comp[key] for key in ("id", "name", "version", "spdx", "copyright", "upstreamUrl", "kind")
                 if key in comp}
        entry["licenceName"] = {lang: licence_name(comp["spdx"], lang, comp.get("licenceName")) for lang in LANGS}
        entry["confirmed"] = bool(comp.get("evidence"))
        if comp.get("evidence"):
            entry["evidence"] = comp["evidence"]
        if comp.get("licenceFile"):
            entry["licenceText"] = _licence_text(recipe, comp)
        for key in ("displayName", "licenceUrl", "licenceFileUpstream", "attribution", "note", "embeddedIn", "voluntary",
                    "authorsUrl", "sameTermsAs"):
            if key in comp:
                entry[key] = comp[key]
        if pins.is_program(comp):
            authors_path = f"store/{recipe.name}/src/{comp['authorsFile']}" if comp.get("authorsFile") else None
            entry.update(sourceUrl=source_url, paths=paths, modified=bool(comp.get("modified", False)))
            if authors_path:
                entry["authorsPath"] = authors_path
            if contact:
                entry["contact"] = contact
            also = comp.get("alsoUnder")
            if also:                            # vorsorglich auch unter dieser Lizenz
                entry["alsoUnder"] = {"spdx": also["spdx"],
                                      "licenceName": {lang: licence_name(also["spdx"], lang) for lang in LANGS},
                                      "licenceText": _licence_text(recipe, also)}
            if runtime.entries(pin):            # was das Programm zur Laufzeit lädt
                files, chosen = runtime.notice_files(pin, shipped_abis)
                entry["runtimeFiles"] = files
                entry["runtimeFilesScope"] = "shipped" if runtime_shipped else "possible"
                if chosen:
                    entry["runtimeChoice"] = chosen
            values = {"display": comp.get("display", comp["name"]), "name": comp["name"],
                      "nameJoined": comp["name"].replace(" ", "-"), "spdx": comp["spdx"],
                      "url": source_url, "version": comp.get("version", ""), "protocol": comp.get("protocol", "UCI"),
                      "contact": contact or "", "authorsFile": comp.get("authorsFile", ""),
                      "authorsPath": authors_path or ""}
            if patches:
                entry["patches"] = [{key: patch[key] for key in ("file", "sha256", "licence", "date", "note")
                                     if key in patch} for patch in patches if isinstance(patch, dict)]
            texts = {}
            for lang in LANGS:
                info = LICENCES.get(comp["spdx"], {})
                local = dict(values, licence=licence_name(comp["spdx"], lang, comp.get("licenceName")),
                             short=info.get("short", comp["spdx"]),
                             warranty=info.get("warranty", {}).get(lang, comp["spdx"]),
                             project=comp.get("project", {}).get(lang, comp["name"]),
                             andStore=AND_STORE[lang].format(store=app_store) if app_store else "",
                             authorsAt=AUTHORS_AT[lang].format(url=comp["authorsUrl"]) if comp.get("authorsUrl")
                             else "",
                             origin=str(origin.get(lang, "")).rstrip(". "))
                template = PROGRAMS[comp["kind"]][lang]
                texts[lang] = {}
                for key in TEXT_KEYS:
                    if key == "companions":         # nur mit companionSources im Pin
                        if companions.sentence(pin, lang):
                            texts[lang][key] = companions.sentence(pin, lang)
                        continue
                    if key == "rights" and also:    # alsoUnder: Satz der Copyleft-Vorlage mit dieser Lizenz
                        short = LICENCES.get(also["spdx"], {}).get("short", also["spdx"])
                        texts[lang][key] = COPYLEFT[lang][key].format(**dict(local, short=short))
                        continue
                    if key not in template or (key == "contact" and not contact) \
                            or (key == "authors" and not authors_path) or (key == "data" and not origin.get(lang)):
                        continue
                    if key == "modified":
                        texts[lang][key] = _modified_text(comp, lang, template, local, patches)
                    elif key == "licence" and also:  # alsoUnder: die zweite Lizenz gleich beim Satz „Lizenz“
                        texts[lang][key] = template[key].format(**local) + ALSO_UNDER[lang].format(
                            also=licence_name(also["spdx"], lang))
                    else:
                        texts[lang][key] = template[key].format(**local)
                texts[lang]["storeText"] = store_text([(comp["name"], comp["spdx"], source_url)], lang)
            store.append((comp["name"], comp["spdx"], source_url))
            entry["texts"] = texts
            programs.append(comp["name"])
        else:
            program = by_id.get(comp.get("embeddedIn"), {}).get("name")
            entry["texts"] = {lang: {"line": FREE[lang].format(
                name=line_name(comp, lang), licence=line_licence(comp["spdx"], lang, comp.get("licenceName")),
                where=WHERE[lang].format(program=program) if program else "")} for lang in LANGS}
            if comp.get("sameTermsAs"):
                for lang in LANGS:
                    entry["texts"][lang]["sameTerms"] = _same_terms(comp, by_id[comp["sameTermsAs"]], lang,
                                                                    source_url)
        entries.append(entry)
    names = ", ".join(programs) or ", ".join(comp["name"] for comp in components)
    result = {
        "format": 1, "engine": recipe.name, "sourceUrl": source_url,
        "binaries": paths,
        "entries": entries,
        "storeText": {lang: store_text(store, lang) for lang in LANGS},
        "termsClause": {lang: TERMS[lang].format(names=names) for lang in LANGS},
    }
    if contact:
        result["contact"] = contact
    if companions.entries(pin):
        result["companionSources"] = companions.notice_items(pin)
    return result


# ---------------------------------------------------------------------------- mehrere Engines

def _comparable(entry):
    return {key: value for key, value in entry.items() if key not in ("embeddedIn", "evidence", "note", "texts")}


def merge(recipes, results, contact=None):
    """Ein Dokument für mehrere Engines (Format 2) aus ihren Einzel-Ergebnissen.

    - Teile mit gleicher id und gleichem Inhalt stehen einmal, mit allen Programmen in ``embeddedIn``; gleiche id mit
      anderem Inhalt bleibt getrennt (dann heißt sie ``<engine>/<id>``);
    - volle Lizenztexte stehen einmal in ``licenceTexts``, die Einträge verweisen mit ``licenceTextId`` (ebenso
      ``alsoUnder`` eines Programms);
    - ``storeText`` und ``termsClause`` gelten für alle zusammen."""
    names = {entry["id"]: entry["name"] for result in results for entry in result["entries"]}
    entries, by_id, texts, store, programs, files = [], {}, {}, [], [], []

    def text_id(holder):
        """Den vollen Text aus holder (Eintrag oder alsoUnder) nach ``licenceTexts``, an seiner Stelle die id."""
        body = holder.pop("licenceText")
        key = f"{holder['spdx']}-{hashlib.sha256(body.encode('utf-8')).hexdigest()[:12]}"
        texts[key] = body
        holder["licenceTextId"] = key

    for recipe, result in zip(recipes, results):
        for source in result["entries"]:
            entry = dict(source)
            if "licenceText" in entry:
                text_id(entry)
            if "alsoUnder" in entry:
                entry["alsoUnder"] = dict(entry["alsoUnder"])
                text_id(entry["alsoUnder"])
            if entry.get("embeddedIn"):
                entry["embeddedIn"] = [entry["embeddedIn"]]
            if "sourceUrl" in entry:                # ein Programm
                entry["engine"] = recipe.name
                store.append((entry["name"], entry["spdx"], entry["sourceUrl"]))
                programs.append(entry["name"])
            old = by_id.get(entry["id"])
            if old is not None and "sourceUrl" not in entry and _comparable(old) == _comparable(entry):
                old["embeddedIn"] = list(dict.fromkeys(old.get("embeddedIn", []) + entry.get("embeddedIn", [])))
                continue
            if old is not None:
                entry["id"] = f"{recipe.name}/{entry['id']}"
            by_id[entry["id"]] = entry
            entries.append(entry)
        files += result["binaries"]
    for entry in entries:
        if "sourceUrl" not in entry:
            where = ", ".join(names[name] for name in entry.get("embeddedIn", []) if name in names)
            old = entry.get("texts") or {}
            entry["texts"] = {lang: {"line": FREE[lang].format(
                name=line_name(entry, lang), licence=line_licence(entry["spdx"], lang, entry.get("licenceName")),
                where=WHERE[lang].format(program=where) if where else ""),
                **{key: text for key, text in (old.get(lang) or {}).items() if key != "line"}} for lang in LANGS}
    merged = {
        "format": 2, "engines": [recipe.name for recipe in recipes],
        "sourceUrls": {recipe.name: result["sourceUrl"] for recipe, result in zip(recipes, results)},
        "binaries": sorted(files), "entries": entries, "licenceTexts": texts,
        "storeText": {lang: store_text(store, lang) for lang in LANGS},
        "termsClause": {lang: TERMS[lang].format(names=", ".join(dict.fromkeys(programs))) for lang in LANGS},
    }
    if contact:
        merged["contact"] = contact
    offered = {result["engine"]: result["companionSources"] for result in results if result.get("companionSources")}
    if offered:
        merged["companionSources"] = offered
    return merged


def render_text(notice, langs=LANGS):
    """Lesbarer Block (für NOTICE im Quellpaket): je Sprache alle Einträge und Texte, ohne die vollen
    Lizenztexte (die liegen als Dateien daneben)."""
    out = []
    titles = {"de": "Deutsch", "en": "English"}
    for lang in langs:
        out.append(f"== {titles.get(lang, lang)} ==")
        out.append("")
        for entry in notice["entries"]:
            texts = entry.get("texts", {}).get(lang, {})
            if "sourceUrl" in entry:
                out.append(texts.get("heading", entry["name"]))
                if entry.get("copyright"):
                    out.append(entry["copyright"])
                for key in TEXT_KEYS[1:]:
                    if key in texts:
                        out.append(texts[key])
                label = "Dateien im App-Paket" if lang == "de" else "Files in the app package"
                line = f"{label}: {', '.join(entry.get('paths', [])) or '–'}"
                if entry.get("runtimeFiles"):
                    versions = ", ".join(f"{name} {info['version']}"
                                         for name, info in (entry.get("runtimeChoice") or {}).items())
                    shipped = entry.get("runtimeFilesScope") == "shipped"
                    line += f"; {(RUNTIME_LABEL if shipped else RUNTIME_LABEL_POSSIBLE)[lang]}: " \
                            f"{', '.join(entry['runtimeFiles'])}" \
                            + (f" ({versions})" if versions else "")
                out.append(line)
            else:
                out.append(texts.get("line", entry["name"]))
                if entry.get("copyright"):
                    out.append(f"  {entry['copyright']}")
                if texts.get("sameTerms"):
                    out.append(f"  {texts['sameTerms']}")
                attribution = entry.get("attribution", {})
                if attribution.get(lang):
                    out.append(f"  {attribution[lang]}")
                for link in attribution.get("links", []):
                    out.append(f"  {link}")
            if entry.get("upstreamUrl"):
                out.append(f"  {entry['upstreamUrl']}")
            out.append("")
        offered = notice.get("companionSources")
        if offered:
            for engine, items in (offered.items() if isinstance(offered, dict) else [(None, offered)]):
                lines = companions.text_lines(items, lang)
                out.extend([lines[0][:-1] + f" ({engine}):" if engine else lines[0], *lines[1:], ""])
        field = "licenceTexts" if notice.get("format") == 2 else "licenceText"
        # Format 1 mit alsoUnder: der zweite Text steht dort am Eintrag (Format 2: in licenceTexts wie alle)
        also = field == "licenceText" and any("alsoUnder" in entry for entry in notice["entries"])
        out.append((f"Volle Lizenztexte: Feld {field} "
                    + ("" if field == "licenceTexts" else "der Einträge")
                    + (" und alsoUnder.licenceText" if also else "") + "; im Quellpaket COPYING und LICENSES/."
                    if lang == "de" else
                    f"Full licence texts: field {field}" + ("" if field == "licenceTexts" else " of the entries")
                    + (" and alsoUnder.licenceText" if also else "")
                    + "; in the source package COPYING and LICENSES/.").replace(" ;", ";"))
        out.append(("Store-Text: " if lang == "de" else "Store text: ") + notice["storeText"][lang])
        out.append(("AGB-Satz: " if lang == "de" else "Terms clause: ") + notice["termsClause"][lang])
        out.append("")
    return "\n".join(out).rstrip("\n") + "\n"
