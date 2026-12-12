"""Bounded spelling hints, not navigational guidance or speaker identification.

Sector call signs/channels: Port of Rotterdam, VHF communication procedure
VTS and HCC, version 2.0 February 2026, appendix 1.
https://www.portofrotterdam.com/sites/default/files/2026-02/procedure-vhf-communicatie-vts-hcc-2026_0.pdf
Place-name groups are recognition hints for neighboring traffic, not sector boundaries.
"""
from __future__ import annotations

import hashlib
import re

PROFILES = ("general", "rotterdam_rijnmond")
MAX_CUSTOM_CHARS = 2000
MAX_CUSTOM_TERMS = 80
MAX_TERM_CHARS = 64
MAX_PROMPT_CHARS = 360
MAX_PROMPT_TERMS = 24

GENERAL = (
    "richting stad", "richting zee", "opvaart", "afvaart", "opvarend", "afvarend",
    "stuurboord", "bakboord", "verkeerspost", "inkomend", "uitgaand", "voor de mond",
    "rondgaan", "oversteken", "verhalen", "oplopen", "blauwe bord", "blauwe kegels",
    "goede wacht", "VHF", "ATIS", "VTS", "HCC", "loods", "pilot",
)
VLAARDINGEN = (
    "Vlaardingen", "Delta Hotel", "Vulcaanhaven", "KW-haven", "Koningin Wilhelminahaven",
    "Zevenmanshaven", "Koggehaven", "Buitenhaven", "Oude Haven", "Vlaardingerhoofd",
    "Westerhoofd", "Oosterhoofd", "Vopak Vlaardingen", "Westtak", "Oosthavenkade",
    "Delflandse Buitensluis", "Deltabrug", "Nelson Mandelabrug", "Maasboulevard",
)
MAASSLUIS = (
    "Maassluis", "veer Maassluis-Rozenburg", "veerpont Maassluis", "havenmond Maassluis",
    "Buitenhaven Maassluis", "Binnenhaven Maassluis", "Govert van Wijnkade",
    "Stadhuiskade", "Keersluis Maassluis", "Monstersche Sluis", "Havenspoorbrug",
    "Koepaardbrug", "Schansbrug", "Het Scheur", "Maeslantkering",
)
BOTLEK = (
    "Botlek", "Laurenshaven", "Sint-Laurenshaven", "Vopak Laurenshaven",
    "3e Pet", "3e Petroleumhaven", "Chemiehaven", "Welplaathaven", "Geulhaven",
    "Brittanniëhaven", "Seinehaven", "Botlekbrug", "Vondelingenplaat",
    "Oude Maas", "Hartelkanaal",
)
PERNIS = (
    "Pernis", "1e Pet", "2e Pet", "eerste Pet", "tweede Pet", "1e Petroleumhaven",
    "2e Petroleumhaven", "Shell", "Eemhaven", "Waalhaven", "Heijplaat",
    "Schiedam", "Wiltonhaven", "Wilhelminahaven", "Voorhaven", "Schiedamse Schie",
)
WEST = (
    "Rozenburg", "Landtong", "veerstoep", "Calandkanaal", "Calandbrug",
    "Rozenburgsesluis", "Hartelsluis", "Hartelbrug", "4e Petroleumhaven",
    "4e Pet", "Beneluxhaven", "Dintelhaven", "Mississippihaven", "Amazonehaven",
    "Yangtzehaven", "Calandhaven", "Pistoolhaven", "Beerkanaal", "Europoort",
    "Maasvlakte", "Hoek van Holland", "Breeddiep", "Nieuwe Waterweg",
)
CITY = (
    "Nieuwe Maas", "Merwehaven", "Vierhavens", "Parksluis", "Delfshavense Schie",
    "Erasmusbrug", "Koninginnebrug", "Van Brienenoordbrug", "Nieuwe Leuvebrug",
    "Boerengatbrug", "Noordereiland", "RPA", "KRVE", "ECT",
)
SECTOR_NAMES = {
    1: "Sector Maas Aanloop", 2: "Sector Pilot Maas", 3: "Sector Maasmond",
    60: "Sector Waalhaven", 61: "Sector Botlek", 62: "Sector Oude Maas",
    63: "Sector Eemhaven", 65: "Sector Rozenburg", 66: "Sector Europoort",
    80: "Sector Maassluis", 81: "Sector Maasbruggen",
}
# Priority anchors are always included before optional rotating terms.
ANCHORS = {
    61: ("Delta Hotel", "Vulcaanhaven", "KW-haven", "Laurenshaven", "Sint-Laurenshaven", "3e Pet"),
    63: ("1e Pet", "2e Pet", "Pernis", "Eemhaven", "Delta Hotel", "Vulcaanhaven"),
    80: ("Maassluis", "veer Maassluis-Rozenburg", "havenmond Maassluis", "Het Scheur", "Delta Hotel"),
    65: ("Rozenburg", "veer Maassluis-Rozenburg", "Landtong", "Calandkanaal"),
    62: ("Oude Maas", "Botlekbrug", "Spijkenisserbrug", "Hartelkanaal"),
    60: ("Waalhaven", "Eemhaven", "Heijplaat", "Merwehaven"),
    66: ("Europoort", "Hartelkanaal", "Calandkanaal", "4e Pet"),
    81: ("Nieuwe Maas", "Erasmusbrug", "Van Brienenoordbrug"),
    3: ("Hoek van Holland", "Nieuwe Waterweg", "Maasmond"),
}
LOCAL_FALLBACK = ("Delta Hotel", "Vulcaanhaven", "KW-haven", "Laurenshaven", "Maassluis",
                  "veer Maassluis-Rozenburg", "1e Pet", "2e Pet", "3e Pet")
POOLS = {
    61: VLAARDINGEN + BOTLEK + MAASSLUIS + PERNIS,
    63: PERNIS + VLAARDINGEN + BOTLEK,
    80: MAASSLUIS + VLAARDINGEN + WEST,
    65: WEST + MAASSLUIS + BOTLEK,
    62: BOTLEK + ("Spijkenisserbrug", "Spijkenisse", "Hartelbrug"),
    60: PERNIS + CITY, 66: WEST + BOTLEK, 81: CITY + PERNIS,
    1: WEST, 2: WEST, 3: WEST, 18: BOTLEK + ("Spijkenisserbrug",),
    20: CITY, 22: WEST + CITY,
}
ALL_REGIONAL = tuple(dict.fromkeys((*SECTOR_NAMES.values(), *VLAARDINGEN, *MAASSLUIS, *BOTLEK,
                                     *PERNIS, *WEST, *CITY, "Spijkenisserbrug", "Spijkenisse")))
# Spoken channel labels only; never infer a channel from the transcript.
def channel_number(label):
    match = re.match(r"^VHF\s*0*(\d{1,2})(?!\d)", str(label or "").strip(), re.I)
    return int(match.group(1)) if match else None

def custom_terms(text):
    if not isinstance(text, str) or len(text) > MAX_CUSTOM_CHARS:
        raise ValueError("Custom vocabulary must be at most 2000 characters.")
    if any(ord(c) < 32 and c not in "\r\n\t" for c in text):
        raise ValueError("Invalid vocabulary character.")
    terms = list(dict.fromkeys(" ".join(part.split()) for part in re.split(r"[,;\n]+", text) if part.strip()))
    if len(terms) > MAX_CUSTOM_TERMS or any(len(term) > MAX_TERM_CHARS for term in terms):
        raise ValueError("Use at most 80 terms of 64 characters each.")
    return terms

def rotated(terms, key):
    if not terms:
        return ()
    offset = int.from_bytes(hashlib.sha256(str(key).encode()).digest()[:4], "big") % len(terms)
    return terms[offset:] + terms[:offset]

def build_prompt(prefs, channel=None, recording_id="", ais_names=()):
    """Bound prompt length; custom and local terms precede optional variants."""
    candidates = []
    if prefs.get("vocabulary"):
        profile = prefs.get("vocabulary_profile", "rotterdam_rijnmond")
        number = channel_number(channel)
        regional = profile == "rotterdam_rijnmond"
        if regional and number in SECTOR_NAMES:
            candidates.append(SECTOR_NAMES[number])
        # Only a short selection of user terms per recording. All remain saved.
        custom = custom_terms(prefs.get("custom_vocabulary", ""))
        candidates.extend(custom[:3])
        candidates.extend(rotated(tuple(custom[3:]), recording_id)[:3])
        if regional:
            candidates.extend(ANCHORS.get(number, LOCAL_FALLBACK))
        candidates.extend(GENERAL[:4])
        candidates.extend(tuple(ais_names)[:3])
        if regional:
            pool = POOLS.get(number, VLAARDINGEN + MAASSLUIS + BOTLEK + PERNIS)
            candidates.extend(rotated(pool, recording_id))
        candidates.extend(rotated(GENERAL[4:], recording_id))
    else:
        candidates.extend(ais_names)
    selected, seen = [], set()
    for term in candidates:
        term = str(term).strip()
        if not term or term.casefold() in seen:
            continue
        proposed = ", ".join([*selected, term]) + "."
        if len(proposed) > MAX_PROMPT_CHARS:
            continue
        selected.append(term)
        seen.add(term.casefold())
        if len(selected) >= MAX_PROMPT_TERMS:
            break
    return ", ".join(selected) + "." if selected else ""
