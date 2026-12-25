"""Read-only live traffic snapshot for the experimental combined 2D/3D map.

Reuses existing receiver monitor sources; does not open SDR hardware, start
services, claim receiver roles, or change AIS/ADS-B decoder settings.
"""
from __future__ import annotations

import math
from pathlib import Path
import re
import time
from typing import Any

from core import config, receiver_monitor, vessel_camera

# European inland ERI vessel/convoy type list (ES-RIS Annex 6 / EU 2019/838).
# Values: (human-readable type, visual profile). 8450 is deliberately generic;
# this is NOT proof of Customs, police, emergency or port-authority identity.
INLAND_AIS_TYPES: dict[int, tuple[str, str]] = {
    8000: ("Vessel type unknown", "vessel"),
    8010: ("Motor freighter", "cargo"),
    8020: ("Motor tanker", "tanker"),
    8021: ("Motor tanker liquid cargo type N", "tanker"),
    8022: ("Motor tanker liquid cargo type C", "chemical_tanker"),
    8023: ("Motor tanker dry bulk as liquid", "powder_tanker"),
    8030: ("Container vessel", "container"),
    8040: ("Gas tanker", "gas_tanker"),
    8050: ("Motor freighter tug", "cargo"),
    8060: ("Motor tanker tug", "tanker"),
    8070: ("Motor freighter with vessels alongside", "cargo"),
    8080: ("Motor freighter with tanker", "tanker"),
    8090: ("Motor freighter pushing freighters", "cargo"),
    8100: ("Motor freighter pushing tank vessels", "tanker"),
    8110: ("Tug freighter", "tug"),
    8120: ("Tug tanker", "tug"),
    8130: ("Tug freighter coupled", "tug"),
    8140: ("Tug freighter/tanker coupled", "tug"),
    8150: ("Freight barge", "barge_cargo"),
    8160: ("Tank barge", "barge_tanker"),
    8161: ("Tank barge liquid cargo type N", "barge_tanker"),
    8162: ("Tank barge liquid cargo type C", "chemical_barge"),
    8163: ("Tank barge dry bulk as liquid", "powder_barge"),
    8170: ("Freight barge with containers", "container_barge"),
    8180: ("Gas tank barge", "gas_barge"),
    8210: ("Push convoy 1 cargo barges", "convoy_cargo"),
    8220: ("Push convoy 2 cargo barges", "convoy_cargo"),
    8230: ("Push convoy 3 cargo barges", "convoy_cargo"),
    8240: ("Push convoy 4 cargo barges", "convoy_cargo"),
    8250: ("Push convoy 5 cargo barges", "convoy_cargo"),
    8260: ("Push convoy 6 cargo barges", "convoy_cargo"),
    8270: ("Push convoy 7 cargo barges", "convoy_cargo"),
    8280: ("Push convoy 8 cargo barges", "convoy_cargo"),
    8290: ("Push convoy 9 or more cargo barges", "convoy_cargo"),
    8310: ("Push convoy 1 barges including tanker/gas barge", "convoy_tanker"),
    8320: ("Push convoy 2 barges including tanker/gas barge", "convoy_tanker"),
    8330: ("Push convoy 3 barges including tanker/gas barge", "convoy_tanker"),
    8340: ("Push convoy 4 barges including tanker/gas barge", "convoy_tanker"),
    8350: ("Push convoy 5 barges including tanker/gas barge", "convoy_tanker"),
    8360: ("Push convoy 6 barges including tanker/gas barge", "convoy_tanker"),
    8370: ("Push convoy 7 barges including tanker/gas barge", "convoy_tanker"),
    8380: ("Push convoy 8 barges including tanker/gas barge", "convoy_tanker"),
    8390: ("Push convoy 9 or more barges including tanker/gas barge", "convoy_tanker"),
    8400: ("Single tug", "tug"),
    8410: ("Tug with tow", "tug"),
    8420: ("Assisting tug", "tug"),
    8430: ("Pushboat", "pushboat"),
    8440: ("Passenger vessel, ferry or cruise ship", "passenger"),
    8441: ("Ferry", "ferry"),
    8442: ("Red Cross vessel", "passenger"),
    8443: ("Cruise vessel", "cruise"),
    8444: ("Passenger vessel without accommodation", "passenger"),
    8445: ("Day-trip high-speed vessel", "passenger"),
    8446: ("Day-trip hydrofoil", "passenger"),
    8447: ("Sailing cruise vessel", "passenger"),
    8448: ("Sailing passenger vessel without accommodation", "passenger"),
    8450: ("Service vessel, police patrol or port service (unspecified)", "service"),
    8451: ("Service vessel", "service"),
    8452: ("Police patrol vessel", "police"),
    8453: ("Port service vessel", "service"),
    8454: ("Navigation surveillance vessel", "service"),
    8460: ("Work/maintenance vessel, crane, dredger or buoy vessel", "workboat"),
    8470: ("Towed object unspecified", "vessel"),
    8480: ("Fishing vessel", "fishing"),
    8490: ("Bunker vessel", "bunker"),
    8500: ("Chemical tank barge", "chemical_barge"),
    8510: ("Object unspecified", "vessel"),
    1500: ("Sea-going cargo vessel", "cargo"),
    1510: ("Sea-going container vessel", "container"),
    1520: ("Sea-going bulk carrier", "bulk"),
    1530: ("Sea-going tanker", "tanker"),
    1540: ("Sea-going gas tanker", "gas_tanker"),
    1850: ("Pleasure craft over 20m", "pleasure"),
    1900: ("High-speed craft", "vessel"),
    1910: ("Hydrofoil", "vessel"),
    1920: ("Fast catamaran", "catamaran"),
}


def inland_ais_type(code: int | None) -> tuple[str, str] | None:
    return INLAND_AIS_TYPES.get(code) if isinstance(code, int) else None


MAX_TARGETS = 2000
# AIS-Catcher retains moored vessel positions beyond the live correlation window.
# Keep bounded historical positions on the MAP ONLY; Emergency Monitor/ATIS
# still enforce their existing strict freshness and validation requirements.
AIS_LIVE_MAX_AGE = receiver_monitor.AIS_VESSEL_MAX_AGE_SECONDS
AIS_DISPLAY_MAX_AGE = 24 * 60 * 60  # Last reported position, up to one day old.
# readsb/tar1090 can show an aircraft for up to a minute after its last position.
ADSB_MAX_AGE = 60.0
ADSB_FILE_MAX_AGE = 30.0
ADSB_HTTP_URLS = ("http://127.0.0.1/tar1090/data/aircraft.json",)
DEFAULT_CENTER = [4.35, 51.91]  # Rotterdam/Rijnmond prototype only
# These are conservative display hints only; do not alter AIS/ATIS alerts.
_WTG_NAME_RE = re.compile(r"^(?:WTG|WIND[ -]?TURBINE)(?=$|[\s#._/-]|\d)", re.I)
_PLATFORM_CODE_RE = re.compile(r"^(?:P|L|K|Q)[ -]?\d{1,3}(?:[-/][A-Z0-9]+)?$", re.I)
_PLATFORM_NAME_RE = re.compile(
    r"^(?:(?:OFFSHORE[ -]+)?(?:OIL[ -]+|GAS[ -]+)?PLATFORM|"
    r"(?:DRILLING[ -]+)?RIG)(?:\b|[- #])", re.I,
)
# An AIS Aid-to-Navigation can be named "Q13A-A PLATFORM", rather than
# beginning with PLATFORM. Only match this suffix on fixed/AtoN evidence.
_PLATFORM_AID_WORD_RE = re.compile(r"\bPLATFORM\b", re.I)
_RPA_NAME_RE = re.compile(r"^RPA(?:[ -]?(\d{1,2})|[ -]+ZERO)(?:$|[\s./-])", re.I)
# Confirmed Port of Rotterdam craft. The original RPA12 profile/model is reused.
# Named RPA fleet members (including RPA 8 and RPA ZERO) also match above.
# IMPORTANT: 246537000 was formerly police vessel P5; a stale P5 name must
# not override the police-boat profile merely because its MMSI is on this list.
_RPA_FLEET_MMSI = {
    "246537000": 6,   # RPA 6, ex-P5
    "244050426": 10,  # RPA 10
    "244100055": 11,  # RPA 11
    "244050469": 12,  # RPA 12
    "244757000": 16,  # RPA 16
}
# Verified approximate overall dimensions (metres), NOT AIS antenna offsets.
# AIS dimensions always take precedence. Only use these values with a matching
# MMSI and matching RPA name, plus a usable AIS heading/course.
_RPA_PUBLISHED_DIMENSIONS = {
    "246537000": (26.0, 6.0),
    "244050426": (29.0, 8.0),
    "244100055": (28.0, 8.0),
    "244050469": (28.78, 8.20),
    "244757000": (31.33, 8.22),
}
_POLICE_NAME_RE = re.compile(r"\b(?:WATERPOLITIE|POLITIE|POLICE)\b", re.I)
_POLICE_P_NUMBER_RE = re.compile(r"^P[ -]?\d{1,2}(?:$|[ -])", re.I)
# MSTX 12, MSTX12, MSTX-13 are local high-speed water taxis.
_WATERTAXI_NAME_RE = re.compile(r"^MSTX(?=$|[\s._/-]|\d)", re.I)
# Operator-supplied amphibious fleet identities. Match a known MMSI,
# accepting missing static fields but never explicit conflicting identifiers.
_AMPHIBIOUS_FLEET = {
    "244690547": ("SPLASHTOURS1", "02332751", "PE6418"),
    "244750342": ("FLOATINGDUTCHMAN", "02332846", "PB4872"),
    "244005089": ("SPLASHTOURS3", "02336180", "PE6656"),
}


def amphibious_identity(name, mmsi, eni="", callsign=""):
    ident=str(mmsi or "").strip().removesuffix(".0")
    known=_AMPHIBIOUS_FLEET.get(ident)
    if known is None:
        return False
    normalize=lambda value: re.sub(r"[^A-Z0-9]","",str(value or "").upper())
    label=normalize(name)
    reported_eni=str(eni or "").strip().removesuffix(".0")
    call=normalize(callsign)
    return (label in ("",ident,known[0])
            and (not reported_eni.strip("0") or reported_eni.zfill(8)==known[1])
            and (not call or call==known[2]))


# Koninklijke Roeiers Vereeniging Eendracht: KRVE 65 / K.R.V.E. 62.
# Their HSC craft differ from MSTX water taxis in cabin and fender shape.
_KRVE_NAME_RE = re.compile(r"^K\.?R\.?V\.?E\.?(?=$|[\s._/-]|\d)", re.I)
# Shiptype 52=tug; 31/32=towing; navstatus 11/12=towing/pushing.
_TUG_NAME_RE = re.compile(
    r"(?:^|[\s._/-])(?:TUG|TUGBOAT|SLEPER|SLEEPBOOT)(?:$|[\s._/-]|\d)"
    r"|^MULTRATUG(?:$|[\s._/-]|\d)|^SMIT(?:$|[\s._/-])", re.I,
)
_TUG_STATUS_RE = re.compile(r"\b(?:TUGGING|TOWING|PUSHING|TOWED|PUSHED)\b", re.I)
# Only split ERI 8460 work craft into a more specific model when its
# *explicit name* supports the equipment; the generic code alone does not.
_DREDGER_NAME_RE = re.compile(r"\b(?:DREDGER|BAGGERSCHIP|HOPPER DREDGER|ZANDZUIGER)\b", re.I)
_CRANE_NAME_RE = re.compile(r"\b(?:CRANE SHIP|FLOATING CRANE|KRAANSCHIP|HIJSBOK)\b", re.I)
# Curated special-purpose ships: identities from operator/classification sources.
# Adding ships here must require an independently confirmed IMO/ENI and MMSI.
# Never infer a ship's operator or actual on-deck equipment from AIS type 99.
KNOWN_SPECIAL_VESSELS = (
    {
        "name": "SKANDI CALEDONIA",
        "imo": "9281657",
        "eni": "",
        "mmsi": "258765000",
        "profile": "offshore_supply",
        "source": "https://www.dof.com/fleet/skandi-caledonia",
    },
)
# These strict names explicitly identify a function; ordinary vessel names,
# company names, destinations or a bare "SUPPLY"/"CABLE" are insufficient.
_SPECIAL_NAME_PROFILES = (
    (re.compile(r"^(?:PSV|PLATFORM SUPPLY VESSEL|OFFSHORE SUPPLY VESSEL)(?:\b|[- ])", re.I), "offshore_supply"),
    (re.compile(r"\b(?:PLATFORM SUPPLY VESSEL|OFFSHORE SUPPLY VESSEL)\b", re.I), "offshore_supply"),
    (re.compile(r"\b(?:RESEARCH VESSEL|RESEARCH SHIP|SURVEY VESSEL|SURVEY SHIP)\b", re.I), "research_vessel"),
    (re.compile(r"\b(?:CABLE LAYING VESSEL|CABLE LAYER|CABLE SHIP|KABELLEGGER)\b", re.I), "cable_vessel"),
    (re.compile(r"\b(?:OFFSHORE CONSTRUCTION VESSEL|CONSTRUCTION SUPPORT VESSEL|SUBSEA CONSTRUCTION VESSEL)\b", re.I), "offshore_construction"),
    (re.compile(r"\b(?:HEAVY LIFT VESSEL|HEAVY LIFT SHIP|CRANE VESSEL|CRANE SHIP|KRAANSCHIP|HIJSBOK)\b", re.I), "crane_ship"),
    (re.compile(r"\b(?:DREDGER|DREDGING VESSEL|BAGGERSCHIP|ZANDZUIGER|HOPPER DREDGER)\b", re.I), "dredger"),
)


def special_ship_match(name: str, shiptype: int | None, shipclass: int | None,
                       *, mmsi: str = "", imo: str = "", eni: str = "") -> tuple[str, str] | None:
    """Return profile and evidence only for explicitly supported AIS 90/99.

    A registry identity requires two agreeing identifiers. Inconsistent IMO
    or ENI values invalidate an MMSI/name match. A descriptive AIS name
    is weaker evidence, explicitly shown as name-based in the map popup.
    """
    if shiptype not in (90, 99) or shipclass in (10, 11, 12) or str(mmsi).startswith("99"):
        return None
    normalized_name = re.sub(r"[^A-Z0-9]", "", str(name or "").upper())
    mmsi = str(mmsi or "").strip().removesuffix(".0")
    imo = str(imo or "").strip().removesuffix(".0")
    eni = str(eni or "").strip().removesuffix(".0")
    for known in KNOWN_SPECIAL_VESSELS:
        if imo and known["imo"] and imo != known["imo"]:
            continue
        if eni and known["eni"] and eni != known["eni"]:
            continue
        name_match = normalized_name == re.sub(r"[^A-Z0-9]", "", known["name"])
        imo_match = bool(imo and known["imo"] and imo == known["imo"])
        eni_match = bool(eni and known["eni"] and eni == known["eni"])
        mmsi_match = bool(mmsi and known["mmsi"] and mmsi == known["mmsi"])
        if (imo_match and (name_match or mmsi_match)
                or eni_match and (name_match or mmsi_match)
                or mmsi_match and name_match):
            return known["profile"], "Verified vessel registry (IMO / MMSI / name)"
    for pattern, profile in _SPECIAL_NAME_PROFILES:
        if pattern.search(str(name or "")):
            return profile, "Descriptive AIS name only (not independently verified)"
    return None


TRACK_WINDOW_SECONDS = 3600
TRACK_POINT_LIMIT = 300
TRACK_URL_PREFIXES = ("http://127.0.0.1:8119/api/path.geojson?",
                      "http://localhost:8119/api/path.geojson?")
# Native AIS-Catcher collection endpoint, not an artificial browser-local trail.
TRACK_ALL_URLS = ("http://127.0.0.1:8119/api/allpath.geojson",
                  "http://localhost:8119/api/allpath.geojson")
TRACK_ALL_MAX_SHIPS = 1200
TRACK_ALL_POINT_LIMIT = 150
TRACK_ALL_TOTAL_POINTS = 45000


def display_profile(name: str, shiptype: int | None, shipclass: int | None,
                    nav_status: Any = None, *, mmsi: str = "",
                    callsign: str = "", speed_knots: float | None = None,
                    destination: str = "", imo: str = "", eni: str = "") -> str:
    """Conservative AIS-based display hint; never changes alerts or AIS records.

    AIS-Catcher: class 11 = base station, class 12 = Aid-to-Navigation.
    Type 55 = law-enforcement vessel. A 'P15' name alone proves neither
    a fixed platform nor a police boat.
    """
    label = str(name or "").strip()
    callsign = str(callsign or "").strip()
    is_station = shipclass in (11, 12)
    is_aton_mmsi = str(mmsi or "").startswith("99")
    fixed_evidence = is_station or is_aton_mmsi
    # Port of Rotterdam Authority (RPA) vessels are separate from the police.
    # Recognize the known fleet by MMSI even if a receiver lacks the ship name,
    # but never override an explicit former police P-number/identity.
    rpa_name = _RPA_NAME_RE.match(label) or _RPA_NAME_RE.match(callsign)
    former_police_identity = (_POLICE_P_NUMBER_RE.match(label)
                              or _POLICE_P_NUMBER_RE.match(callsign)
                              or _POLICE_NAME_RE.search(label))
    known_rpa = (str(mmsi or "") in _RPA_FLEET_MMSI
                 and not former_police_identity
                 and not (shiptype is not None and
                          (70 <= shiptype <= 89 or shiptype in (30, 32))))
    if not fixed_evidence and (rpa_name or known_rpa):
        return "port_authority"
    # A real ship's reported type takes priority over suggestive short names.
    if shiptype == 55 and not is_station:
        return "police"
    if (not fixed_evidence and shipclass not in (2, 6, 8, 9, 10, 13)
            and (shiptype in (None, 0, 90, 99, 1900, 1920, 8440, 8441, 8443, 8444, 8445, 8446)
                 or shiptype is not None and (40 <= shiptype <= 49 or 60 <= shiptype <= 69))
            and amphibious_identity(label,mmsi,eni,callsign)):
        return "amphibious"
    if not fixed_evidence:
        is_hsc = (shipclass == 7 or shiptype == 1900
                  or (shiptype is not None and 40 <= shiptype <= 49))
        if is_hsc and (_KRVE_NAME_RE.match(label)
                       or _KRVE_NAME_RE.match(callsign)):
            return "krve"
        if shiptype != 55 and (_WATERTAXI_NAME_RE.match(label)
                               or _WATERTAXI_NAME_RE.match(callsign)):
            return "watertaxi"
        if _POLICE_NAME_RE.search(label) or _POLICE_NAME_RE.search(callsign):
            return "police"
        # P1/P15 identifiers are common for Rijnmond police boats, but
        # require the AIS special-ship class, NOT a bare name match.
        if shipclass == 5 and (_POLICE_P_NUMBER_RE.match(label)
                               or _POLICE_P_NUMBER_RE.match(callsign)):
            return "police"
    # Numbered drinking-water fleet names, not generic ERI 8000 or WATERMAN.
    # Keep aircraft, fixed marks and explicit incompatible ship types intact.
    water_name = re.fullmatch(
        r"(?:D[. ]*W[. ]*S[. ]*[- ]*\d{1,3}(?:[- ]+WATERMAN)?|"
        r"WATERMAN[- ]+DWS[- ]*\d{1,3}|"
        r"(?:DRINKWATER(?:BOOT)?|WATERBOOT)[- ]*\d{1,3})", label, re.I)
    water_type = (shiptype in (None, 0, 80, 89, 90, 99, 8000, 8020, 8090, 8490)
                  or shiptype == 52)
    if not fixed_evidence and shipclass not in (9, 10) and water_type and water_name:
        return "water_supply"
    # Inland ERI codes describe hull/deck type, not operator identity.
    # Fixed navigation marks must never become ships from a stray ERI code.
    # Preserve explicit port-authority and police matches above.
    inland = inland_ais_type(shiptype)
    if inland is not None and not fixed_evidence:
        if shiptype == 8460 and _DREDGER_NAME_RE.search(label):
            return "dredger"
        if shiptype == 8460 and _CRANE_NAME_RE.search(label):
            return "crane_workboat"
        return inland[1]
    # AIS-Catcher class 10 is an AIS helicopter/AIS-SART aircraft target,
    # not a marine hull. MMSI 111205511 (PILOT SERVICES SV) reports this.
    if shipclass == 10 and not fixed_evidence:
        return "ais_helicopter"
    if fixed_evidence and _WTG_NAME_RE.search(label):
        return "offshore_wtg"
    if fixed_evidence and (_PLATFORM_CODE_RE.fullmatch(label)
                           or _PLATFORM_NAME_RE.match(label)
                           or _PLATFORM_AID_WORD_RE.search(label)):
        return "offshore_platform"
    status = str(nav_status or "").strip()
    # PLATFORM P15 C is an actual offshore installation reporting AIS
    # shiptype 99 (Other), MMSI 245453000, navstatus 6 and zero speed.
    # Do not classify vessel names like P15 or underway police boats here.
    steady_object = "STEADY OBJECT" in str(destination or "").upper()
    if (_PLATFORM_NAME_RE.match(label) and shiptype == 99
            and not re.search(r"\bPLATFORM SUPPLY\b", label, re.I)
            and speed_knots is not None and 0 <= speed_knots <= 0.5
            and (status in ("5", "6") or steady_object)):
        return "offshore_platform"
    # AIS 90/99 are otherwise unspecified: specialize only with a
    # verified catalog identity or an explicit descriptive name. Do not
    # reclassify ordinary cargo/tanker codes or emergency/port services.
    special = special_ship_match(
        label, shiptype, shipclass, mmsi=mmsi, imo=imo, eni=eni)
    if special is not None and not fixed_evidence:
        return special[0]
    # No moving vessel may be interpreted as a fixed installation by name.
    # Maritime AIS types are broad but still permit distinct *illustrative*
    # craft outlines. Names alone are not evidence of emergency authority.
    if not fixed_evidence:
        maritime_special = {
            30: "fishing", 33: "workboat", 36: "sailing",
            50: "pilot", 51: "rescue", 53: "port_service",
            54: "oil_response",
        }
        if shiptype in maritime_special:
            # A mis-set "sailing" type must never turn a recognized KRVE
            # service craft or P-number patrol identifier into a yacht.
            if shiptype == 36 and (
                    _KRVE_NAME_RE.match(label) or _KRVE_NAME_RE.match(callsign)
                    or _POLICE_P_NUMBER_RE.match(label)
                    or _POLICE_P_NUMBER_RE.match(callsign)):
                pass
            elif shiptype == 33 and _DREDGER_NAME_RE.search(label):
                return "dredger"
            else:
                return maritime_special[shiptype]
    if (shiptype in (31, 32, 52) or _TUG_NAME_RE.search(label)
            or status in ("11", "12") or _TUG_STATUS_RE.search(status)):
        return "tug"
    # AIS types 60-69 are passenger vessels. Retain special service profiles
    # resolved above and do not mistake generic Class B for a passenger ship.
    if (shiptype is not None and 60 <= shiptype <= 69) or shipclass == 4:
        return "passenger"
    if (shiptype is not None and 80 <= shiptype <= 89) or shipclass == 6:
        return "tanker"
    if (shiptype is not None and 70 <= shiptype <= 79) or shipclass == 2:
        return "cargo"
    # ONLY ordinary Class B recreation targets; Class B is a transponder
    # class, not proof of recreational use. Retain all known professional
    # vessel classifications, including tug, police and cargo, above.
    # 36=sailing, 37=pleasure craft; some Class B units omit static type.
    if (not fixed_evidence and shipclass == 3
            and shiptype in (None, 0, 36, 37, 99)
            and not (_KRVE_NAME_RE.match(label) or _KRVE_NAME_RE.match(callsign))
            and not (_POLICE_P_NUMBER_RE.match(label)
                     or _POLICE_P_NUMBER_RE.match(callsign))):
        return "pleasure"
    return "vessel"



def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def _inland_code(item: dict) -> int | None:
    """First *known* ERI field, ignoring unset zeros and invalid placeholders."""
    for key in ("inland_shiptype", "eri_shiptype", "shiptype_eri", "inland_type"):
        value = _num(item.get(key))
        if value is not None and value.is_integer() and int(value) in INLAND_AIS_TYPES:
            return int(value)
    return None


def _position(item: dict, latitude: tuple[str, ...], longitude: tuple[str, ...]):
    lat = next((n for key in latitude if (n := _num(item.get(key))) is not None), None)
    lon = next((n for key in longitude if (n := _num(item.get(key))) is not None), None)
    if lat is None or lon is None or not -90 <= lat <= 90 or not -180 <= lon <= 180:
        return None
    return round(lon, 6), round(lat, 6)


def _label(item: dict, names: tuple[str, ...], limit: int = 72) -> str:
    for key in names:
        label = str(item.get(key) or "").strip()
        if label:
            return label[:limit]
    return ""


def _direction(item: dict, names: tuple[str, ...]) -> float | None:
    value = next((n for key in names if (n := _num(item.get(key))) is not None), None)
    return round(value, 1) if value is not None and 0 <= value < 360 else None


def _fresh_adsb_file(source: str | None) -> bool:
    if not source:
        return False
    try:
        return 0 <= time.time() - Path(source).stat().st_mtime <= ADSB_FILE_MAX_AGE
    except OSError:
        return False


def vessels(payload: Any) -> list[dict]:
    """Identified AIS-Catcher positions, including clearly marked old fixes."""
    ships = receiver_monitor._extract_list(payload, ("ships", "vessels", "targets", "data"))
    selected = []
    seen = set()
    for item in ships:
        mmsi = str(item.get("mmsi") or "").strip().removesuffix(".0")
        if not re.fullmatch(r"[0-9]{9}", mmsi) or mmsi in seen:
            continue
        pos = _position(item, ("lat", "latitude"), ("lon", "longitude"))
        if pos is None:
            continue
        validated = _num(item.get("validated"))
        # Map display is not an ATIS/alert match: include uncertain positions
        # but label them clearly, never silently call them validated.
        validation_state = ("verified" if validated == 1 else
                            "unverified" if validated is not None else "unknown")
        age = next((v for k in ("last_signal", "last_signal_seconds", "age")
                    if (v := _num(item.get(k))) is not None), None)
        if age is not None and not 0 <= age <= AIS_DISPLAY_MAX_AGE:
            continue
        position_stale = age is not None and age > AIS_LIVE_MAX_AGE
        seen.add(mmsi)
        speed = next((v for k in ("speed", "sog") if (v := _num(item.get(k))) is not None), None)
        if speed is not None and not 0 <= speed < 102.3:
            speed = None
        course = _direction(item, ("cog", "course", "heading"))
        # AIS-Catcher ships.json includes type and offsets from the antenna.
        # Render real-size hulls only with all four plausible dimensions.
        # Unlike a course over ground, true heading can position a moored hull.
        raw_dims = [_num(item.get(key)) for key in
                    ("to_bow", "to_stern", "to_port", "to_starboard")]
        to_bow = to_stern = to_port = to_starboard = None
        length = _num(item.get("length"))
        if all(value is not None for value in raw_dims):
            bow, stern, port, starboard = raw_dims
            if (bow >= 0 and stern >= 0 and port >= 0 and starboard >= 0
                    and 5 <= bow + stern <= 450
                    and 2 <= port + starboard <= 90):
                to_bow, to_stern, to_port, to_starboard = (
                    bow, stern, port, starboard)
                length = bow + stern
        if length is None or not 5 <= length <= 450:
            length = None
        heading = _direction(item, ("heading",))
        # A 511/unknown AIS heading must not be treated as north.
        hull_heading = heading if heading is not None else (
            course if speed is not None and speed > 0.5 else None)
        has_hull = to_bow is not None and hull_heading is not None
        shipclass = _num(item.get("shipclass"))
        shiptype = _num(item.get("shiptype"))
        beam = to_port + to_starboard if to_port is not None else _num(item.get("width"))
        if beam is not None and not 0 < beam <= 90:
            beam = None
        draught = _num(item.get("draught"))
        if draught is not None and not 0 <= draught <= 25:
            draught = None
        name = _label(item, ("shipname", "name"), 70) or mmsi
        # Some AIS-Catcher builds expose the 4-digit ERI code separately.
        # A four-digit native shiptype is already an ERI code; never treat
        # maritime 0-99 codes as inland codes without explicit evidence.
        eri_code = _inland_code(item)
        normalized_type = int(shiptype) if shiptype is not None and 0 <= shiptype <= 9999 else None
        if eri_code is None and normalized_type in INLAND_AIS_TYPES:
            eri_code = normalized_type
        normalized_class = int(shipclass) if shipclass is not None and 0 <= shipclass <= 13 else None
        nav_status = _label(item, ("status","nav_status","navigation_status"), 40)
        callsign = _label(item, ("callsign",), 24)
        destination = _label(item, ("destination",), 90)
        imo = _label(item, ("imo",), 15)
        eni = _label(item, ("eni",), 15)
        profile = display_profile(
            name, eri_code if eri_code is not None else normalized_type, normalized_class, nav_status,
            mmsi=mmsi, callsign=callsign, speed_knots=speed,
            destination=destination or "", imo=imo, eni=eni)
        special = special_ship_match(
            name, normalized_type, normalized_class, mmsi=mmsi, imo=imo, eni=eni)
        # A mobile offshore vessel is not a stationary platform. Only these
        # two *fixed* profiles suppress ordinary AIS hull geometry.
        if profile in ("offshore_wtg", "offshore_platform", "ais_helicopter"):
            has_hull = False
        # When live AIS reports no full offsets, a verified fleet member may
        # use its OWN published length/beam for a clearly approximate 3D hull.
        # Do not apply this to a P5 police vessel using the former RPA6 MMSI,
        # an unrelated RPA number, or any other ship with the same name.
        hull_geometry_source = "AIS dimensions"
        hull_bearing_approximate = False
        published = _RPA_PUBLISHED_DIMENSIONS.get(mmsi)
        rpa_match = _RPA_NAME_RE.match(name)
        matching_name = (rpa_match is not None
                         and rpa_match.group(1) is not None
                         and int(rpa_match.group(1)) == _RPA_FLEET_MMSI.get(mmsi))
        if (profile == "port_authority" and published is not None
                and matching_name and not has_hull):
            if hull_heading is None and course is not None:
                hull_heading = course
            if hull_heading is not None:
                hull_bearing_approximate = heading is None
                if to_bow is None:
                    fallback_length, fallback_beam = published
                    to_bow = to_stern = fallback_length / 2
                    to_port = to_starboard = fallback_beam / 2
                    length = fallback_length
                    beam = fallback_beam
                    hull_geometry_source = (
                        "Published dimensions; approximate AIS position offset")
                has_hull = True
        # Scoped Class B pleasure-craft illustration. Other ship types
        # retain precisely their pre-existing geometry and fallback rules.
        if profile in ("pleasure", "sailing") and not has_hull:
            if to_bow is None:
                # Overall length/beam may be reported even without the
                # four antenna offsets; preserve plausible figures.
                sketch_length = length if length is not None and 5 <= length <= 45 else 11.0
                sketch_beam = beam if beam is not None and 2 <= beam <= 12 else 3.2
                to_bow = to_stern = sketch_length / 2
                to_port = to_starboard = sketch_beam / 2
                length, beam = sketch_length, sketch_beam
                hull_geometry_source = (
                    "Illustrative Class B leisure/sailing hull; antenna offsets unavailable")
            if hull_heading is None:
                hull_heading = 0.0  # explicit neutral north-up drawing
            hull_bearing_approximate = heading is None
            has_hull = True
        # Small moored tugs can report dimensions without a heading or offsets.
        # Keep real AIS size; never invent a size for an unidentified hull.
        if (profile == "tug" and normalized_class not in (9, 10, 11, 12)
                and not mmsi.startswith("99") and not has_hull and length is not None
                and beam is not None and 8 <= length <= 450 and 2 <= beam <= 90):
            if to_bow is None:
                to_bow = to_stern = length / 2
                to_port = to_starboard = beam / 2
                hull_geometry_source = "AIS length/beam; illustrative centered antenna"
            if hull_heading is None:
                hull_heading = course if course is not None else 0.0
                hull_bearing_approximate = True
            has_hull = True
        # Phase 1 ERI geometry: when AIS-Catcher reports overall dimensions
        # but omits antenna offsets, preserve the real length/beam and place
        # the antenna at an explicitly illustrative midship position.
        # Only apply to a recognized inland vessel with a usable AIS bearing.
        # Do not invent dimensions or north-up headings for other ships.
        if (eri_code is not None and profile in
                ("cargo", "tanker", "tug", "service", "police",
                 "barge_cargo", "barge_tanker", "container_barge",
                 "gas_barge", "chemical_barge", "powder_barge",
                 "convoy_cargo", "convoy_tanker", "pushboat", "workboat",
                 "container", "bulk", "gas_tanker", "powder_tanker",
                 "chemical_tanker", "bunker", "water_supply", "ferry", "cruise",
                 "catamaran", "fishing", "dredger", "crane_workboat")
                and not has_hull and to_bow is None
                and length is not None and beam is not None
                and (5 if profile in ("service", "pushboat", "workboat",
                                      "fishing", "dredger", "crane_workboat",
                                      "catamaran", "ferry") else 12) <= length <= 450
                and 2 <= beam <= 90
                and hull_heading is not None):
            to_bow = to_stern = length / 2
            to_port = to_starboard = beam / 2
            hull_geometry_source = (
                "Reported AIS length/beam; illustrative antenna position (ERI)")
            hull_bearing_approximate = heading is None
            has_hull = True
        # Passenger ferries sometimes provide a valid AIS class/type but no
        # dimensions (for example SPES). Draw an explicitly illustrative hull
        # instead of leaving only a small AIS arrow at close 3D zoom.
        if profile == "passenger" and not has_hull:
            if to_bow is None:
                sketch_length = length if length is not None and 12 <= length <= 120 else 26.0
                sketch_beam = beam if beam is not None and 3 <= beam <= 24 else 7.0
                to_bow = to_stern = sketch_length / 2
                to_port = to_starboard = sketch_beam / 2
                length, beam = sketch_length, sketch_beam
                hull_geometry_source = (
                    "Illustrative passenger hull; AIS antenna offsets unavailable")
            if hull_heading is None:
                hull_heading = course if course is not None else 0.0
            hull_bearing_approximate = heading is None
            has_hull = True
        # The bus illustration must remain explicitly approximate when AIS
        # antenna offsets are absent. Real raw offsets are separately used
        # by the hazard observer, never these drawing dimensions.
        if profile == "amphibious" and not has_hull:
            if to_bow is None:
                sketch_length = length if length is not None and 5 <= length <= 25 else 12.0
                sketch_beam = beam if beam is not None and 2 <= beam <= 5 else 2.6
                to_bow = to_stern = sketch_length / 2
                to_port = to_starboard = sketch_beam / 2
                length, beam = sketch_length, sketch_beam
                hull_geometry_source = "Illustrative amphibious bus; AIS antenna offsets unavailable"
            if hull_heading is None:
                hull_heading = course if course is not None else 0.0
            hull_bearing_approximate = heading is None
            has_hull = True
        camera = vessel_camera.for_vessel(mmsi, name)
        selected.append({
            "type": "ais", "id": mmsi, "name": name,
            **({"webcam_url": camera["page_url"]} if camera else {}),
            "render_profile": profile,
            "is_offshore_structure": profile in ("offshore_wtg", "offshore_platform"),
            "special_profile_evidence": ("Operator-supplied amphibious fleet identity (MMSI)"
                                         if profile == "amphibious" else
                                         special[1] if special is not None and profile == special[0] else None),
            "callsign": callsign, "lon": pos[0], "lat": pos[1],
            "validation_state": validation_state,
            "position_stale": position_stale,
            "course": course,
            "heading": heading,
            "hull_heading": hull_heading if has_hull else None,
            "to_bow": to_bow, "to_stern": to_stern,
            "to_port": to_port, "to_starboard": to_starboard,
            "hull_available": has_hull,
            "hull_geometry_source": hull_geometry_source if has_hull else None,
            "hull_bearing_approximate": hull_bearing_approximate,
            "length_m": round(length, 1) if length is not None else None,
            "shipclass": normalized_class,
            "shiptype": normalized_type,
            "inland_type_code": eri_code,
            "inland_type_name": INLAND_AIS_TYPES[eri_code][0] if eri_code is not None else None,
            # ERI 8290/8390 means *nine or more*, not exactly nine.
            # Even where the number is specified, arrangement and individual
            # barge dimensions are not; the 3D layout stays schematic.
            "inland_convoy_barges": ((eri_code % 100) // 10
                                    if eri_code is not None and
                                    (8210 <= eri_code <= 8290
                                     or 8310 <= eri_code <= 8390)
                                    else None),
            "imo": imo,
            "eni": eni,
            "destination": destination,
            "country": _label(item, ("country",), 45),
            "nav_status": nav_status,
            "beam_m": round(beam, 1) if beam is not None else None,
            "draught_m": round(draught, 1) if draught is not None else None,
            "speed_knots": round(speed, 1) if speed is not None else None,
            "age_seconds": round(age, 1) if age is not None else None,
        })
        if len(selected) >= MAX_TARGETS:
            break
    return selected


def _is_helicopter(item: dict) -> bool:
    """Helicopter using ADS-B category, ICAO type and type description only."""
    category = str(item.get("category") or "").strip().upper()
    desc = str(item.get("desc") or "").strip().upper()
    typ = str(item.get("t") or item.get("type") or "").strip().upper()
    return (
        category == "A7"
        or bool(re.match(r"^H[0-9][A-Z]$", desc))
        or "HELICOPTER" in desc or "ROTORCRAFT" in desc
        or bool(re.match(
            r"^(?:H1\d\d|H5\d\d|H60|EC\d\d|AS\d\d|AW\d{2,3}|"
            r"R(?:22|44|66)|B0[56]|B4(?:07|12|29)|S(?:76|92)|"
            r"MD5\d|NH90|CH47|UH1|MI8|G2CA)$", typ))
    )


def aircraft(payload: Any) -> list[dict]:
    """Readsb observations younger than 30 seconds, with valid positions."""
    planes = receiver_monitor._extract_list(payload, ("aircraft",))
    selected = []
    seen = set()
    for item in planes:
        ident = str(item.get("hex") or "").strip().lower()
        # readsb prefixes non-ICAO addresses with ~ (e.g. TIS-B).
        if not re.fullmatch(r"~?[0-9a-f]{6}", ident) or ident in seen:
            continue
        position_data = item
        pos = _position(item, ("lat",), ("lon",))
        # tar1090 may retain the last known position in lastPosition.
        if pos is None and isinstance(item.get("lastPosition"), dict):
            position_data = item["lastPosition"]
            pos = _position(position_data, ("lat",), ("lon",))
        age = _num(position_data.get("seen_pos"))
        if age is None:
            age = _num(item.get("seen_pos"))
        if age is None:
            age = _num(item.get("seen"))
        if pos is None or age is None or not 0 <= age <= ADSB_MAX_AGE:
            continue
        seen.add(ident)
        altitude = next((n for k in ("alt_geom", "alt_baro")
                         if (n := _num(item.get(k))) is not None), None)
        speed = _num(item.get("gs"))
        selected.append({
            "type": "adsb", "id": ident, "name": _label(item, ("flight",), 20) or ident.upper(),
            "lon": pos[0], "lat": pos[1],
            "course": _direction(item, ("track",)),
            "registration": _label(item, ("r", "registration"), 20),
            # readsb's "type" is the message/source kind ("adsb_icao"),
            # never the ICAO aircraft designator. That is the "t" field.
            "aircraft_type": _label(item, ("t",), 20),
            "description": _label(item, ("desc",), 80),
            "is_helicopter": _is_helicopter(item),
            "operator": _label(item, ("ownOp", "operator"), 80),
            "squawk": _label(item, ("squawk",), 6),
            "category": _label(item, ("category",), 12),
            "baro_rate": round(rate) if (rate := _num(item.get("baro_rate"))) is not None and -10000 <= rate <= 10000 else None,
            "speed_knots": round(speed, 1) if speed is not None and 0 <= speed <= 2000 else None,
            "altitude_ft": round(altitude) if altitude is not None and -2000 <= altitude <= 70000 else None,
            "age_seconds": round(age, 1),
        })
        if len(selected) >= MAX_TARGETS:
            break
    return selected


def all_tracks_snapshot(minutes: int = 15) -> dict:
    """Read and bound genuine historical paths for all currently displayed ships.

    The AIS-Catcher endpoint is read-only and tracks are shown only for vessels
    present in our AIS map snapshot. Named fixed installations never get trails.
    Gaps and implausible jumps are split rather than joined by false segments.
    """
    # 1–60 minutes, bounded even when called outside the Flask route.
    window_seconds = max(60, min(TRACK_WINDOW_SECONDS, int(minutes) * 60))
    empty = {"type": "FeatureCollection", "features": []}
    payload, _ = receiver_monitor._read_json_url(TRACK_ALL_URLS, timeout=1.0)
    if not isinstance(payload, dict) or payload.get("type") != "FeatureCollection":
        return {"ok": True, "available": False, "track_count": 0,
                "point_count": 0, "geojson": empty}
    paths = payload.get("features")
    if not isinstance(paths, list):
        return {"ok": True, "available": False, "track_count": 0,
                "point_count": 0, "geojson": empty}
    ais_payload, _ = receiver_monitor._read_ais_ships()
    allowed = {}
    if ais_payload is not None:
        for ship in vessels(ais_payload):
            if not ship["is_offshore_structure"]:
                allowed[ship["id"]] = ship
    now = time.time()
    features, drawn, used_points = [], set(), 0
    for feature in paths[:MAX_TARGETS * 2]:
        if len(drawn) >= TRACK_ALL_MAX_SHIPS or used_points >= TRACK_ALL_TOTAL_POINTS:
            break
        if not isinstance(feature, dict):
            continue
        properties, geometry = feature.get("properties"), feature.get("geometry")
        if not isinstance(properties, dict) or not isinstance(geometry, dict):
            continue
        if geometry.get("type") != "LineString":
            continue
        ident = str(properties.get("mmsi", ""))
        ship = allowed.get(ident)
        if ship is None or ident in drawn:
            continue
        coords, times = geometry.get("coordinates"), properties.get("timestamps_start")
        if not isinstance(coords, list) or not isinstance(times, list):
            continue
        # AIS-Catcher writes its path newest-first; retain only a bounded hour.
        samples = []
        for point, ts in zip(coords[:6000], times[:6000]):
            if not isinstance(point, (list, tuple)) or len(point) < 2:
                continue
            lon, lat, stamp = _num(point[0]), _num(point[1]), _num(ts)
            if (lon is None or lat is None or stamp is None
                    or not -180 <= lon <= 180 or not -90 <= lat <= 90
                    or not now - window_seconds <= stamp <= now + 60):
                continue
            samples.append((stamp, [round(lon, 6), round(lat, 6)]))
        samples.sort(key=lambda v: v[0])
        limit = min(TRACK_ALL_POINT_LIMIT, TRACK_ALL_TOTAL_POINTS - used_points)
        samples = samples[-limit:]
        lines, segment, previous = [], [], None
        for stamp, point in samples:
            if previous is not None:
                last_stamp, last_point = previous
                if (stamp-last_stamp > 900
                        or abs(point[0]-last_point[0]) > .3
                        or abs(point[1]-last_point[1]) > .3):
                    if len(segment) >= 2:
                        lines.append(segment)
                    segment = []
                if point == last_point:
                    previous = (stamp, point)
                    continue
            segment.append(point)
            previous = (stamp, point)
        if len(segment) >= 2:
            lines.append(segment)
        if not lines:
            continue
        points = sum(len(line) for line in lines)
        used_points += points
        drawn.add(ident)
        for line in lines:
            features.append({"type": "Feature",
                "geometry": {"type": "LineString", "coordinates": line},
                "properties": {"mmsi": ident, "shipclass": ship["shipclass"] or 1}})
    return {"ok": True, "available": True, "track_count": len(drawn),
            "point_count": used_points,
            "geojson": {"type": "FeatureCollection", "features": features}}


def track_snapshot(mmsi: str) -> dict:
    """Read a bounded native AIS-Catcher vessel track; no fabricated history.

    AIS-Catcher already collects tracks independently of the Map Lab viewer.
    Never modifies its settings, services, receivers or hardware.
    """
    ident = str(mmsi or "")
    empty = {"type": "FeatureCollection", "features": []}
    if not re.fullmatch(r"[0-9]{9}", ident):
        return {"ok": False, "available": False, "mmsi": ident[:20],
                "point_count": 0, "geojson": empty}
    urls = tuple(prefix + ident for prefix in TRACK_URL_PREFIXES)
    payload, _ = receiver_monitor._read_json_url(urls, timeout=0.75)
    if not isinstance(payload, dict) or payload.get("type") != "Feature":
        return {"ok": True, "available": False, "mmsi": ident,
                "point_count": 0, "geojson": empty}
    geometry, props = payload.get("geometry"), payload.get("properties")
    if (not isinstance(geometry, dict) or geometry.get("type") != "LineString"
            or not isinstance(props, dict) or str(props.get("mmsi")) != ident):
        return {"ok": True, "available": False, "mmsi": ident,
                "point_count": 0, "geojson": empty}
    coords, times = geometry.get("coordinates"), props.get("timestamps_start")
    if not isinstance(coords, list) or not isinstance(times, list):
        return {"ok": True, "available": False, "mmsi": ident,
                "point_count": 0, "geojson": empty}
    now = time.time()
    samples = []
    for point, ts in zip(coords[:20000], times[:20000]):
        if not isinstance(point, list) or len(point) < 2:
            continue
        lon, lat, recorded = _num(point[0]), _num(point[1]), _num(ts)
        if (lon is None or lat is None or recorded is None
                or not -180 <= lon <= 180 or not -90 <= lat <= 90
                or not now - TRACK_WINDOW_SECONDS <= recorded <= now + 60):
            continue
        samples.append((recorded, [round(lon, 6), round(lat, 6)]))
    samples = sorted(samples, key=lambda row: row[0])[-TRACK_POINT_LIMIT:]
    features, segment, previous = [], [], None
    def flush():
        if len(segment) >= 2:
            features.append({"type": "Feature",
                             "geometry": {"type": "LineString", "coordinates": segment[:]},
                             "properties": {"mmsi": ident}})
    for ts, point in samples:
        if previous:
            last_ts, last_point = previous
            if (ts - last_ts > 900 or abs(point[0]-last_point[0]) > 0.3
                    or abs(point[1]-last_point[1]) > 0.3):
                flush()
                segment = []
            if point == last_point:
                previous = (ts, point)
                continue
        segment.append(point)
        previous = (ts, point)
    flush()
    return {"ok": True, "available": True, "mmsi": ident,
            "point_count": sum(len(f["geometry"]["coordinates"]) for f in features),
            "geojson": {"type": "FeatureCollection", "features": features}}


def snapshot() -> dict:
    """One bounded, read-only snapshot with explicit per-source availability."""
    center = list(DEFAULT_CENTER)
    station = None
    try:
        home = config.get_home_position()
        if home.get("configured"):
            pos = _position(home, ("latitude",), ("longitude",))
            if pos is not None:
                center = list(pos)
                name = _label(home, ("name",), 64) or "My station"
                altitude = _num(home.get("altitude_m"))
                station = {
                    "name": name, "lon": pos[0], "lat": pos[1],
                    "altitude_m": round(altitude, 1) if altitude is not None else None,
                    "source": "SDRCC Home Position",
                }
    except (OSError, ValueError, TypeError, KeyError):
        pass

    ais_payload, _ = receiver_monitor._read_ais_ships()
    ais_rows = receiver_monitor._extract_list(ais_payload, ("ships", "vessels", "targets", "data"))
    # ships.json is a compact live-position feed. AIS-Catcher can provide
    # static antenna offsets in ships_full.json that the compact feed omits.
    # Enrich only matching MMSIs; keep the trusted live position/age from
    # ships.json and never alter the receiver monitor or ATIS correlation.
    full_payload, _ = receiver_monitor._read_json_url(
        ("http://127.0.0.1:8119/api/ships_full.json",
         "http://localhost:8119/api/ships_full.json"), timeout=0.75) if ais_payload is not None else (None, None)
    full_rows = receiver_monitor._extract_list(
        full_payload, ("ships", "vessels", "targets", "data"))
    static_by_mmsi = {
        str(row.get("mmsi") or "").strip().removesuffix(".0"): row
        for row in full_rows if isinstance(row, dict)
    }
    enriched_rows = []
    for row in ais_rows:
        identity = str(row.get("mmsi") or "").strip().removesuffix(".0")
        details = static_by_mmsi.get(identity, {})
        static_keys = ("to_bow", "to_stern", "to_port", "to_starboard",
                       "length", "width", "heading",
                       "inland_shiptype", "eri_shiptype", "shiptype_eri",
                       "inland_type", "imo", "eni")
        enrich = {
            key: details[key] for key in static_keys
            if row.get(key) in (None, "") and details.get(key) not in (None, "")
        }
        # Some receiver versions only carry the 4-digit ERI type in the full
        # record's "shiptype". Import it as separate inland metadata only for
        # a generic/unknown live maritime type; never overwrite live shiptype.
        if _inland_code({**row, **enrich}) is None:
            detailed_type = _num(details.get("shiptype"))
            live_type = _num(row.get("shiptype"))
            if (detailed_type is not None and detailed_type.is_integer()
                    and int(detailed_type) in INLAND_AIS_TYPES
                    and live_type in (None, 0, 1, 99)):
                enrich["inland_shiptype"] = int(detailed_type)
        enriched_rows.append({**row, **enrich} if enrich else row)
    ships = vessels(enriched_rows) if ais_payload is not None else []

    adsb_payload, adsb_source = receiver_monitor._read_json_file(receiver_monitor.READSB_AIRCRAFT_FILES)
    adsb_live = isinstance(adsb_payload, dict) and _fresh_adsb_file(adsb_source)
    planes = aircraft(adsb_payload) if adsb_live else []
    # tar1090 can serve current readsb data while its disk file is absent, stale,
    # or lacks a usable position. This is a loopback-only READ; no service changes.
    if not planes:
        http_payload, http_source = receiver_monitor._read_json_url(ADSB_HTTP_URLS)
        generated_at = _num(http_payload.get("now")) if isinstance(http_payload, dict) else None
        http_live = (generated_at is not None
                     and 0 <= time.time() - generated_at <= ADSB_FILE_MAX_AGE)
        if http_live:
            http_planes = aircraft(http_payload)
            if http_planes or not adsb_live:
                adsb_payload, adsb_source = http_payload, http_source
                adsb_live, planes = True, http_planes
    adsb_rows = receiver_monitor._extract_list(adsb_payload, ("aircraft",)) if adsb_live else []
    return {
        "ok": True, "read_only": True, "center": center, "station": station,
        "ais": {"available": ais_payload is not None, "count": len(ships),
                "source_count": len(ais_rows),
                "unverified_count": sum(ship["validation_state"] == "unverified" for ship in ships),
                "targets": ships},
        "adsb": {"available": adsb_live, "count": len(planes),
                 "source_count": len(adsb_rows), "source": adsb_source if adsb_live else None,
                 "targets": planes},
        "refresh_seconds": 10,
    }
