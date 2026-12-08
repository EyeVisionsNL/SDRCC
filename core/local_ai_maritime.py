"""Local AIS and historical ATIS evidence, observer only."""
from collections import Counter
from contextlib import closing
import math
import re
import sqlite3
import time

from core import features, local_ai_reception

RADII = (10, 25, 50, 100)
DEFAULT_RADIUS = 25


def validate_radius(radius):
    if type(radius) is not int or radius not in RADII:
        raise ValueError("Invalid maritime radius.")
    return radius

MAX_INPUT = 10000
MAX_EXAMPLES = 12
MAX_AGE = 300

# Explicit historical questions retain the existing reception-history route.
MARITIME_WORDS = re.compile(r"\b(?:ais|ships?|vessels?|schepen|schip|scheepvaart|vaartuig\w*|sleepboten|sleepboot|tugs?|tankers?|cargo|containerschepen|binnenvaart|ferries|veerboten|maritime|maritiem\w*)\b", re.I)
LIVE_WORDS = re.compile(r"\b(?:nu|momenteel|actueel|actuele|live|current(?:ly)?|now|at present|op dit moment|op dit ogenblik|welke|which|actief|active)\b", re.I)
HISTORY_WORDS = re.compile(r"\b(?:gisteren|eergisteren|yesterday|histor\w*|afgelopen|laatste|vorige|last|past|previous|since|sinds|vandaag|today|week|maand|month|dagen|days|uren|hours|24h|7d|30d|vergelijk\w*|compare)\b", re.I)
AVIATION_WORDS = re.compile(r"\b(?:ads[- ]?b|vliegtuig\w*|vliegtuigen|aircraft|airplanes?|helikopter\w*|helicopter\w*)\b", re.I)
PROFILE_WORDS = {
    "tug": r"\b(?:tugs?|sleepboot|sleepboten)\b",
    "tanker": r"\b(?:tankers?|olietanker\w*)\b",
    "cargo": r"\b(?:cargo|vrachtschepen|vrachtschip|containerschepen|container ship\w*)\b",
}


def is_live_question(question):
    return bool(MARITIME_WORDS.search(question) and LIVE_WORDS.search(question)
                and not HISTORY_WORDS.search(question) and not AVIATION_WORDS.search(question))


# Chat queries use the existing observer, never historical samples or model arithmetic.
QUERY_COUNT = re.compile(r"\b(?:hoeveel|how many|aantal|count)\b", re.I)
QUERY_LIST = re.compile(r"\b(?:welke|which|list|noem|toon)\b", re.I)
QUERY_NEAREST = re.compile(r"\b(?:dichtstbijzijnd\w*|dichtst\s*bij|dichts\s*bij|nearest|closest)\b", re.I)
QUERY_FOLLOW = re.compile(r"\b(?:daarvan|ervan|daaronder|degene|die|dat|those|them|of these|of those|of them)\b", re.I)
QUERY_RADIUS_FOLLOW = re.compile(r"^\s*(?:en|and)\s+(?:hoeveel|how many|welke|which)\b", re.I)
QUERY_NOUN = re.compile(r"\b(?:ships?|vessels?|schepen|schip|vaartuig\w*|sleepboten|sleepboot|tugs?|tankers?|cargo|vrachtschepen|vrachtschip|containerschepen)\b", re.I)
QUERY_OTHER = re.compile(r"\b(?:berichten|messages?|samples?|signalen|signals?|percentage|gemiddeld\w*|average|maximaal|maximum|bereik|range|atis|marifoon|vhf|bestemming|destination|naar|richting|koers|course|lengte|length|stillig\w*|stilst\w*|stationary|anchored|moored|langzamer|slower|geschiedenis|history|knop|button|menu|tabblad|install\w*|instell\w*|settings|configur\w*|hoe werkt|how to)\b", re.I)
# Speeds are reported SOG, never inferred from movement or destination.
_SPEED_NUMBER = r"(\d+(?:[.,]\d+)?)"
_SPEED_UNIT = r"(?:knopen|knots?|kts?)"
QUERY_SPEED_RANGE = re.compile(r"\b(?:tussen|between)\s+" + _SPEED_NUMBER + r"(?:\s*" + _SPEED_UNIT + r")?\s+(?:en|and)\s+" + _SPEED_NUMBER + r"\s*" + _SPEED_UNIT + r"\b", re.I)
QUERY_SPEED = re.compile(r"\b(sneller dan|harder dan|faster than|above|over|meer dan|langzamer dan|slower than|below|under|minder dan|less than|minstens|ten minste|at least|hoogstens|at most|maximaal)\s+" + _SPEED_NUMBER + r"\s*" + _SPEED_UNIT + r"\b", re.I)
_SPEED_LOWER = {"sneller dan", "harder dan", "faster than", "above", "over", "meer dan", "minstens", "ten minste", "at least"}
_SPEED_INCLUSIVE = {"minstens", "ten minste", "at least", "hoogstens", "at most", "maximaal"}
# Strip only recognized complete clauses, then reject stray numbers, units,
# comparisons and unsupported words rather than pretending to count them.
_SPEED_REMAINDER = re.compile(r"^(?:(?:hoeveel|how|many|aantal|count|welke|which|list|noem|toon|en|and|daarvan|ervan|daaronder|of|those|these|them|degene|die|dat|zijn|is|are|varen|vaart|sailing|sail|moving|receive|ontvang|ontvangen|ik|we|do|you|i|zie|heb|see|currently|nu|momenteel|current|active|actief|binnen|within|met|with|een|a|the|gemelde|reported|snelheid|speed|schepen|schip|ships?|vessels?|sleepboot|sleepboten|tugs?|tankers?|cargo|vrachtschepen|vrachtschip|containerschepen|container|ship|het|ligt|liggen|dichtstbijzijnd\w*|dichtst|dichts|bij|nearest|closest|mij|me|kan|je|noemen|alsjeblieft|please|dan)\b|[\s?.!,;])*$", re.I)


def speed_selection(question):
    """Return one complete speed clause, or reject unsupported comparisons."""
    ranges = list(QUERY_SPEED_RANGE.finditer(question))
    singles = list(QUERY_SPEED.finditer(question))
    matches = ranges + singles
    if not matches:
        return None, question
    if len(matches) != 1:
        return None, question
    match = matches[0]
    if ranges:
        low, high = (float(value.replace(",", ".")) for value in match.groups())
        bounds = {"min_speed_knots":low, "max_speed_knots":high,
                  "min_speed_inclusive":True, "max_speed_inclusive":True}
    else:
        operator, raw = match.groups()
        operator = operator.lower()
        value = float(raw.replace(",", "."))
        prefix = "min" if operator in _SPEED_LOWER else "max"
        bounds = {prefix+"_speed_knots":value, prefix+"_speed_inclusive":operator in _SPEED_INCLUSIVE}
    if any(not 0 <= val <= 100 for key,val in bounds.items() if key.endswith("_knots")):
        raise ValueError("Unsupported vessel speed filter (0–100 knots).")
    if ranges and low > high:
        raise ValueError("The lower vessel speed must not exceed the upper speed.")
    return bounds, question[:match.start()] + " " + question[match.end():]


def intersect_bounds(previous, current, *, field, unit, label):
    """Shared numeric interval logic; subset follow-ups only narrow bounds."""
    result = {}
    for prefix in ("min", "max"):
        key, inclusive = f"{prefix}_{field}_{unit}", f"{prefix}_{field}_inclusive"
        candidates = [(row[key], bool(row.get(inclusive))) for row in (previous, current)
                      if row.get(key) is not None]
        if candidates:
            bound = (max if prefix == "min" else min)(value for value,_ in candidates)
            result[key] = bound
            result[inclusive] = all(flag for value,flag in candidates if value == bound)
        else:
            result[key] = None
            result[inclusive] = False
    low, high = result[f"min_{field}_{unit}"], result[f"max_{field}_{unit}"]
    if low is not None and high is not None and (low > high or
            low == high and not (result[f"min_{field}_inclusive"] and result[f"max_{field}_inclusive"])):
        raise ValueError(f"The combined {label} filters do not overlap.")
    return result


def intersect_speed(previous, current):
    return intersect_bounds(previous, current, field="speed", unit="knots", label="vessel speed")


def bounds_match(value, plan, *, field, unit, limits):
    low, high = plan.get(f"min_{field}_{unit}"), plan.get(f"max_{field}_{unit}")
    if low is None and high is None:
        return True
    value = finite(value)
    if value is None or not limits[0] <= value <= limits[1]:
        return False
    return ((low is None or value > low or value == low and plan.get(f"min_{field}_inclusive",False))
            and (high is None or value < high or value == high and plan.get(f"max_{field}_inclusive",False)))


def speed_matches(value, plan):
    return bounds_match(value, plan, field="speed", unit="knots", limits=(0,100))


QUERY_DUTCH = re.compile(r"\b(?:hoeveel|aantal|welke|dichtst\s*bij|dichts\s*bij|dichtstbijzijnd\w*|noem(?:en)?|toon|daarvan|ervan|daaronder|degene|schepen|sleepboten)\b", re.I)
QUERY_RADIUS = re.compile(r"\b(\d+(?:[.,]\d+)?)\s*(km|kilometers?|nm|zeemijl(?:en)?|nautical miles?)\b(?!\s*/)", re.I)


def question_radius(question, default, radii):
    matches = QUERY_RADIUS.findall(question)
    if not matches:
        return default
    if len(matches) != 1:
        raise ValueError("Specify one supported radius in km.")
    value, unit = matches[0]
    number = float(value.replace(",", "."))
    if unit.lower() not in ("km", "kilometer", "kilometers") or number not in radii:
        raise ValueError("Supported radius (km): " + ", ".join(map(str, radii)))
    return int(number)


def query_plan(question, conversation=(), default_radius=DEFAULT_RADIUS, *, prior_plan=None):
    """Recognize bounded NL/EN live queries; inherit only prior user filters."""
    previous = prior_plan
    for q in [turn["question"] for turn in conversation] + [question]:
        if HISTORY_WORDS.search(q) or AVIATION_WORDS.search(q):
            previous = None
            continue
        speed_clause, remainder = speed_selection(q)
        if QUERY_OTHER.search(remainder):
            previous = None
            continue
        if speed_clause is not None:
            clean = QUERY_RADIUS.sub(" ", remainder)
            if not _SPEED_REMAINDER.fullmatch(clean):
                previous = None
                continue
        explicit = bool(QUERY_NOUN.search(q))
        follow = bool(previous and (QUERY_FOLLOW.search(q)
                      or (QUERY_NEAREST.search(q) and not explicit)
                      or (not explicit and QUERY_RADIUS_FOLLOW.search(q) and (QUERY_RADIUS.search(q) or speed_clause is not None))))
        operation = ("nearest" if QUERY_NEAREST.search(q) else
                     "count" if QUERY_COUNT.search(q) else
                     "list" if QUERY_LIST.search(q) else None)
        if not operation or not (explicit or follow):
            previous = None
            continue
        if re.search(r"\b(?:minder dan|less than|below|under|at least|ten minste|minstens|hoogstens|at most|exactly|precies|tussen|between|sneller dan|faster than|langzamer dan|slower than)\b", remainder, re.I):
            previous = None
            continue
        profiles = [name for name, pattern in PROFILE_WORDS.items() if re.search(pattern, q, re.I)]
        # Never change an inherited type to a different type in a subset query.
        negation = re.sub(r"\bof (?:those|these|them)\b", "", remainder, flags=re.I)
        if (len(profiles) > 1 or re.search(r"\b(?:geen|zonder|except|excluding|without|not|niet|of|or)\b", negation, re.I)
                or (follow and profiles and previous["profile"] not in (None, profiles[0]))):
            previous = None
            continue
        if re.search(r"\b(?:knopen|knots?|kts?)\b", remainder, re.I):
            previous = None
            continue
        speed = intersect_speed(previous if follow else {}, speed_clause or {})
        radius = question_radius(q, previous["radius_km"] if follow else default_radius, RADII)
        previous = {
            "radius_km": radius, "operation": operation,
            "profile": profiles[0] if profiles else (previous["profile"] if follow else None),
            **speed,
            "language": "nl" if QUERY_DUTCH.search(q) else "en",
        }
    return previous


def query_answer(evidence):
    """Deterministic answer for supported count/list/nearest queries."""
    ais = evidence.get("ais", {})
    result = ais.get("query_result")
    plan = evidence.get("query_plan")
    if not isinstance(plan, dict):
        return None
    nl = plan["language"] == "nl"
    radius = plan["radius_km"]
    if ais.get("status") != "ok":
        return (f"Actuele AIS-gegevens binnen {radius} km zijn niet beschikbaar (status: {ais.get('status', 'unknown')}). Dit is geen telling van nul schepen."
                if nl else f"Live AIS data within {radius} km is unavailable (status: {ais.get('status', 'unknown')}). This is not a zero-vessel count.")
    if not isinstance(result, dict):
        return None
    profile = plan["profile"]
    label = ({"tug": "sleepboten", "tanker": "tankers", "cargo": "vrachtschepen"}.get(profile, "schepen")
             if nl else {"tug": "tugs", "tanker": "tankers", "cargo": "cargo vessels"}.get(profile, "vessels"))
    low, high = plan.get("min_speed_knots"), plan.get("max_speed_knots")
    bounds = []
    if low is not None:
        bounds.append(("minstens" if plan.get("min_speed_inclusive") else "boven") + f" {low:g}" if nl else ("at least" if plan.get("min_speed_inclusive") else "above") + f" {low:g}")
    if high is not None:
        bounds.append(("hoogstens" if plan.get("max_speed_inclusive") else "onder") + f" {high:g}" if nl else ("at most" if plan.get("max_speed_inclusive") else "below") + f" {high:g}")
    if bounds:
        label += (" met gemelde snelheid " + " en ".join(bounds) + " knopen" if nl else " with reported speed " + " and ".join(bounds) + " knots")
    n = result["count"]
    if n == 1:
        if nl:
            label = label.replace("sleepboten", "sleepboot", 1).replace("vrachtschepen", "vrachtschip", 1).replace("schepen", "schip", 1).replace("tankers", "tanker", 1)
        else:
            label = label.replace("vessels", "vessel", 1).replace("tugs", "tug", 1).replace("tankers", "tanker", 1)
    lead = (f"Binnen {radius} km van de ingestelde Home Position ontvang je momenteel {n} {('uniek' if profile is None or profile == 'cargo' else 'unieke') if n == 1 else 'unieke'} {label}."
            if nl else f"Within {radius} km of the configured Home Position, you currently receive {n} unique {label}.")
    if plan["operation"] != "count":
        examples = result["examples"][:1] if plan["operation"] == "nearest" else result["examples"]
        if examples:
            lines = [f"- {v['name']}: {v['distance_km']} km" for v in examples]
            lead += "\n\n" + ("Dichtstbijzijnde beschikbare naam:" if nl else "Nearest available named example:") if plan["operation"] == "nearest" else "\n\n" + ("Beschikbare scheepsnamen:" if nl else "Available vessel names:")
            lead += "\n" + "\n".join(lines)
        if result["names_limited"] or (n and not examples):
            lead += "\n\n" + ("De namenlijst is beperkt; niet alle ontvangen schepen worden individueel getoond." if nl else "The name list is limited; not all received vessels are shown individually.")
    if bounds and result["speed_unknown"]:
        lead += "\n\n" + (f"Snelheid onbekend voor {result['speed_unknown']} schepen in deze typeselectie." if nl else f"Speed is unknown for {result['speed_unknown']} vessels in this type selection.")
    return lead + "\n\n" + ("Bron: actuele, gevalideerde AIS-posities van maximaal 5 minuten oud; geen historische samples." if nl else "Source: live validated AIS positions no more than 5 minutes old; not historical samples.")


def _question_matches(vessel, question):
    if not question:
        return False
    profile = vessel.get("render_profile") or ""
    if profile in PROFILE_WORDS and re.search(PROFILE_WORDS[profile], question, re.I):
        return True
    for field in ("name", "destination"):
        value = str(vessel.get(field) or "").strip()
        if len(value) >= 3 and not value.isdecimal() and re.search(
            r"(?<!\w)" + re.escape(value) + r"(?!\w)", question, re.I
        ):
            return True
    return False


def distance_km(lat, lon, lat2, lon2):
    a, b = math.radians(lat), math.radians(lat2)
    h = math.sin((b-a)/2)**2 + math.cos(a)*math.cos(b)*math.sin(math.radians(lon2-lon)/2)**2
    return 6371.0088*2*math.asin(math.sqrt(max(0, min(1, h))))


def finite(value):
    try:
        v = float(value)
        return v if math.isfinite(v) and not isinstance(value, bool) else None
    except (ValueError, TypeError):
        return None


ATIS_MODES = {"atis_24h":"24h","atis_7d":"7d","atis_30d":"30d"}
ATIS_QUERY = re.compile(r"\b(?:atis|marifoon|vhf)\b",re.I)
ATIS_METRIC = re.compile(r"\b(?:hoeveel|how many|percentage|percent|ratio|rate|statistiek\w*|statistics|decode\w*|gedecodeerd|gematcht|matches|matchpercentage|match\w*|correlat\w*|koppeling\w*)\b",re.I)
ATIS_HELP = re.compile(r"\b(?:knop|button|menu|tabblad|install\w*|instell\w*|settings|configur\w*|how to|hoe werkt|waar vind)\b",re.I)
ATIS_OTHER_TIME = re.compile(r"\b(?:gisteren|eergisteren|yesterday|vandaag|today|sinds|since|vorige|previous|tomorrow|morgen)\b",re.I)


def atis_question_period(question):
    """Only unambiguous statistics requests; application help stays separate."""
    if not ATIS_QUERY.search(question) or not ATIS_METRIC.search(question) or ATIS_HELP.search(question) or AVIATION_WORDS.search(question):
        return None
    periods=[period for period,pattern in local_ai_reception.PERIODS if re.search(pattern,question,re.I)]
    if len(periods)==1 and not ATIS_OTHER_TIME.search(question):
        return periods[0]
    if periods or ATIS_OTHER_TIME.search(question) or HISTORY_WORDS.search(question):
        return None
    return "24h"


def _ratio(n,d):
    return round(100*n/d,1) if n is not None and d is not None and 0<=n<=d and d>0 else None


def atis_history(root, now, period="24h"):
    """Read the existing decoder/match/photo funnel once; no new collector."""
    if period not in local_ai_reception.WINDOWS:
        raise ValueError("Unsupported ATIS history period")
    source = "data/analytics/atis_statistics.sqlite3"
    start=now-local_ai_reception.WINDOWS[period]
    base = {"source": source, "period": period,
            "window_start_utc":local_ai_reception.utc(int(start)),
            "window_end_utc":local_ai_reception.utc(int(now)),
            "scope": "Station-wide recorded events, not unique vessels, voice transmissions or radius-filtered counts. Match means existing unique recent AIS correlation, not confirmed speaker identity. No per-channel history or monitoring coverage is recorded."}
    if not features.feature_enabled("traffic_voice"):
        return dict(base, status="disabled")
    path = root / source
    if not path.is_file():
        return dict(base, status="unavailable")
    deadline = time.monotonic()+1.0
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=.3)) as db:
            db.execute("PRAGMA query_only=ON")
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            db.execute("BEGIN")
            cols = {r[1] for r in db.execute("PRAGMA table_info(atis_events)")}
            if not {"ts","decoded"} <= cols:
                return dict(base, status="unavailable")
            fields = ("decoded","ais_matched","photo_found")
            projections = [f"SUM(CASE WHEN {c}=1 THEN 1 ELSE 0 END)" if c in cols else "NULL" for c in fields]
            n, *values = db.execute("SELECT COUNT(*), "+",".join(projections)+" FROM (SELECT * FROM atis_events WHERE ts > ? AND ts <= ? LIMIT 60001)", (start,now)).fetchone()
            if n > 60000:
                return dict(base,status="unavailable",reason="ATIS event limit exceeded; select a shorter period.")
            data={c: (v if v is not None else (0 if c in cols and n == 0 else None)) for c,v in zip(fields,values)}
            decoded,matched,photos=(data[c] for c in fields)
            return dict(base,status="ok" if n else "no_events",candidates=n,**data,
                        decode_pct=_ratio(decoded,n),ais_match_pct=_ratio(matched,decoded),
                        photo_pct=_ratio(photos,decoded),
                        decoded_without_match=(decoded-matched if decoded is not None and matched is not None and 0<=matched<=decoded else None))
    except (OSError,sqlite3.Error):
        return dict(base,status="unavailable")


def atis_snapshot(root, period, *, now=None):
    now=time.time() if now is None else now
    return dict(atis_history(root,now,period),kind="atis_analysis",
                observed_utc=local_ai_reception.utc(int(now)))


def summarize(payload, home, radius, *, question=None, selection=None):
    """Only fresh, validated, positioned MMSIs; map's existing profile logic."""
    from core import traffic_map, receiver_monitor
    rows = receiver_monitor._extract_list(payload, ("ships","vessels","targets","data"))
    if not (isinstance(payload,list) or isinstance(payload,dict) and (bool(rows) or any(isinstance(payload.get(k),(list,dict)) for k in ("ships","vessels","targets","data")))):
        return {"status":"unavailable"}
    if len(rows)>MAX_INPUT:
        return {"status":"unavailable","reason":"Feed exceeds observation limit"}
    lat,lon = finite(home.get("latitude")),finite(home.get("longitude"))
    if not home.get("configured") or lat is None or lon is None or abs(lat)>90 or abs(lon)>180:
        return {"status":"unavailable","reason":"Configure SDRCC Home Position for radius filtering"}
    # Filter before map normalization, so an older duplicate cannot hide a newer fix.
    selected={}
    for row in rows:
        mmsi=receiver_monitor._valid_mmsi(row.get("mmsi"))
        age=receiver_monitor._first_number(row,("last_signal","last_signal_seconds","age"))
        if not mmsi or age is None or not 0<=age<=MAX_AGE or finite(row.get("validated"))!=1:
            continue
        old=selected.get(mmsi)
        if old is None or age<old[0]:
            selected[mmsi]=(age,row)
    if len(selected)>traffic_map.MAX_TARGETS:
        return {"status":"unavailable","reason":"Validated map target limit exceeded"}
    vessels=traffic_map.vessels([v[1] for v in selected.values()])
    local=[]
    for v in vessels:
        if v.get("validation_state")!="verified" or v.get("age_seconds") is None or v["age_seconds"]>MAX_AGE:
            continue
        if v.get("is_offshore_structure") or v.get("shipclass") in (10,11,12) or str(v.get("id","")).startswith("99") or v.get("render_profile") in ("ais_helicopter","aton","ais_aton"):
            continue
        if v["lat"]==0 and v["lon"]==0:
            continue
        d=distance_km(lat,lon,v["lat"],v["lon"])
        if d<=radius:
            local.append((d,v))
    local.sort(key=lambda pair:pair[0])
    counts=Counter(v.get("render_profile") or "unknown" for _,v in local)
    moving=sum(v.get("speed_knots") is not None and v["speed_knots"]>.5 for _,v in local)
    speed_unknown=sum(v.get("speed_knots") is None for _,v in local)
    # Bounded, ordinary AIS vessel examples. No raw positions, destinations or
    # identifiers for emergency/law-enforcement vessels are sent to the model.
    ordinary=[(d,v) for d,v in local if not any(t in str(v.get("render_profile","")).lower() for t in ("police","rescue","sar","military","knrm","coastguard","port_authority","oil_response"))]
    matched = [(d,v) for d,v in ordinary if _question_matches(v, question)]
    chosen = matched if matched else ordinary
    examples=[{"name":str(v["name"])[:60],"profile":v.get("render_profile"),"distance_km":round(d,1),
               "speed_knots":v.get("speed_knots"),"age_seconds":v.get("age_seconds")} for d,v in chosen[:MAX_EXAMPLES]]
    result = {"status":"ok","validated_targets":len(local),"moving":moving,
              "stationary_or_slow":len(local)-moving-speed_unknown,"speed_unknown":speed_unknown,
              "by_profile":dict(sorted(counts.items())), "nearest_examples":examples,
              "examples_limited":len(chosen)>MAX_EXAMPLES,
              "source_rows":len(rows),"freshness_seconds":MAX_AGE}
    if selection is not None:
        profile = selection["profile"]
        typed = [(d, v) for d, v in local if profile is None or v.get("render_profile") == profile]
        filtered = [(d, v) for d, v in typed if speed_matches(v.get("speed_knots"), selection)]
        allowed_ids = {id(v) for _, v in ordinary}
        visible = [(d, v) for d, v in filtered if id(v) in allowed_ids]
        names = [{"name": str(v["name"])[:60], "distance_km": round(d, 1),
                  "speed_knots": v.get("speed_knots")} for d, v in visible[:MAX_EXAMPLES]]
        result["query_result"] = {
            "count": len(filtered), "examples": names,
            "speed_unknown": sum(finite(v.get("speed_knots")) is None or not 0 <= finite(v.get("speed_knots")) <= 100 for _, v in typed),
            "names_limited": len(names) < len(filtered),
        }
    if question is not None:
        for example, (_, vessel) in zip(examples, chosen):
            example["reported_destination"] = str(vessel.get("destination") or "")[:60] or None
            example["reported_navigation_status"] = str(vessel.get("nav_status") or "")[:40] or None
        result["vessel_examples"] = result.pop("nearest_examples")
        result["example_selection"] = "question_text_matches" if matched else "nearest_ordinary_vessels"
        result["text_match_count"] = len(matched)
    return result


def snapshot(root, radius, *, now=None, question=None, selection=None):
    radius=validate_radius(radius)
    now=time.time() if now is None else now
    from core import config, receiver_monitor, local_ai_health
    state=local_ai_health.observe_service("AIS")
    if state["state"]!="active":
        ais={"status":"inactive" if state["state"]=="inactive" else "unavailable"}
    else:
        data,_=receiver_monitor._read_ais_ships()
        ais=summarize(data,config.get_home_position(),radius,question=question,selection=selection)
    return {"kind":"maritime","observed_utc":local_ai_reception.utc(int(now)),
            "radius_km":radius,"source":"Local AIS-Catcher ships.json",
            "scope":"Current received AIS reports only; not all traffic. ATIS is station-wide last 24h.",
            "ais":ais,"atis":atis_history(root,now)}


def chat_snapshot(root, question, radius=DEFAULT_RADIUS, *, selection=None):
    """Use the same radius-filtered observer as Maritime Intelligence."""
    data = snapshot(root, validate_radius(radius), question=question, selection=selection)
    data["kind"] = "maritime_chat"
    if selection is not None:
        data["query_plan"] = selection
    return data


# Individual lookup supports ordinary commercial vessels, including AIS Other.
# Emergency, patrol and special-service profiles remain excluded.
LOOKUP_PROFILES = frozenset({
    "cargo", "tanker", "chemical_tanker", "powder_tanker", "gas_tanker",
    "container", "barge_cargo", "barge_tanker", "chemical_barge", "powder_barge",
    "container_barge", "gas_barge", "convoy_cargo", "convoy_tanker", "tug",
    "pushboat", "passenger", "ferry", "cruise", "fishing", "dredger",
})
LOOKUP_LIMIT = 8
LOOKUP_MAX_AGE = 86400
TRACK_PERIODS = {"1h":3600,"6h":21600,"24h":86400,"7d":604800}


def validate_track_period(period):
    if not isinstance(period,str) or period not in TRACK_PERIODS:
        raise ValueError("Unsupported vessel history period.")
    return period


def validate_vessel_query(query):
    if not isinstance(query, str) or not 2 <= len(query.strip()) <= 70:
        raise ValueError("Enter a vessel name (2–70 characters) or 9-digit MMSI.")
    query = " ".join(query.split())
    if not 2 <= len(query) <= 70 or (query.isdecimal() and not re.fullmatch(r"[0-9]{9}", query)):
        raise ValueError("Enter a vessel name or 9-digit MMSI.")
    return query


def search_vessels(payload, query):
    """Match identity before the map limit; never guess between multiple matches."""
    from core import traffic_map, receiver_monitor
    rows = receiver_monitor._extract_list(payload, ("ships", "vessels", "targets", "data"))
    if not (isinstance(payload, list) or isinstance(payload, dict) and
            (bool(rows) or any(isinstance(payload.get(k), (list, dict)) for k in ("ships", "vessels", "targets", "data")))):
        return {"status": "unavailable", "matches": []}
    if len(rows) > MAX_INPUT:
        return {"status": "unavailable", "matches": [], "reason": "Feed exceeds observation limit."}
    needle = query.casefold()
    # Resolve exact/partial identity against the feed BEFORE eligibility filters.
    # An unvalidated exact match must not silently become a different vessel.
    raw = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        ident = receiver_monitor._valid_mmsi(row.get("mmsi"))
        name = " ".join(str(row.get("shipname") or row.get("name") or "").strip(" @").split()).casefold()
        exact = ident == query if query.isdecimal() else name == needle
        if exact or (not query.isdecimal() and needle in name):
            raw.append((exact, ident, row))
    exact_match = any(exact for exact, _, _ in raw)
    if exact_match:
        raw = [item for item in raw if item[0]]
    if not raw:
        return {"status": "not_found", "match_count": 0, "matches": [], "matches_limited": False}
    by_id = {}
    for _, ident, row in raw:
        age = receiver_monitor._first_number(row, ("last_signal", "last_signal_seconds", "age"))
        if not ident or age is None or not 0 <= age <= LOOKUP_MAX_AGE or finite(row.get("validated")) != 1:
            continue
        if ident not in by_id or age < by_id[ident][0]:
            by_id[ident] = (age, row)
    if len(by_id) > traffic_map.MAX_TARGETS:
        return {"status": "too_many_matches", "matches": []}
    if not by_id:
        return {"status": "report_not_eligible", "matches": [], "match_count": 0,
                "reason": "Matching AIS data lacks a valid recent report (identity, validation or report age)."}
    found = []
    for v in traffic_map.vessels([row for _, row in by_id.values()]):
        # A generic map profile is eligible when explicitly reported as AIS
        # type Other (90–99); keep special-service and fixed-target exclusions.
        shiptype = v.get("shiptype")
        other = (v.get("render_profile") == "vessel" and isinstance(shiptype, int)
                 and 90 <= shiptype <= 99)
        if ((v.get("render_profile") not in LOOKUP_PROFILES and not other) or v.get("shipclass") in (9,10,11,12)
                or v.get("shiptype") in (35, 51, 55, 8442)
                or v.get("validation_state") != "verified" or v.get("is_offshore_structure")
                or str(v.get("id","")).startswith("99")
                or v.get("age_seconds") is None or (v["lat"] == 0 and v["lon"] == 0)):
            continue
        found.append({
            "name": str(v["name"])[:60], "mmsi": v["id"], "profile": v["render_profile"],
            "last_report_age_seconds": v["age_seconds"],
            "speed_knots": v.get("speed_knots"), "reported_course_deg": v.get("course"),
            "reported_destination": str(v.get("destination") or "")[:60] or None,
            "reported_navigation_status": str(v.get("nav_status") or "")[:40] or None,
            "length_m": v.get("length_m"),
        })
    if not found:
        return {"status": "report_not_eligible", "matches": [], "match_count": 0,
                "reason": "Matching AIS data does not meet the supported vessel type or position requirements."}
    found.sort(key=lambda v: (v["last_report_age_seconds"], v["mmsi"]))
    # Multiple exact identities must be resolved by MMSI even if one of
    # their reports was filtered. Never fetch the wrong individual track.
    raw_identities = {ident for _, ident, _ in raw}
    ambiguous = len(found) > 1 or (exact_match and len(raw_identities) > 1)
    result = {"status": "ambiguous" if ambiguous else "ok",
              "match_count": len(found), "matches": found[:LOOKUP_LIMIT],
              "matches_limited": len(found) > LOOKUP_LIMIT}
    if ambiguous and len(found) < len(raw_identities):
        result["reason"] = "Some matching AIS reports were not eligible; select a specific MMSI."
    return result


def summarize_track(payload, mmsi, now, period="1h"):
    """Read retained native points, never claim a requested window is complete."""
    window = TRACK_PERIODS[validate_track_period(period)]
    base = {"source": "Local AIS-Catcher path.geojson", "period":period,"window_seconds": window,
            "window_start_utc": local_ai_reception.utc(int(now-window)),
            "window_end_utc": local_ai_reception.utc(int(now)),
            "coverage":"unknown","scope":"Native retained points only; requested period is not a retention or coverage guarantee. No new track storage."}
    if not isinstance(payload, dict) or payload.get("type") != "Feature":
        return dict(base, status="unavailable")
    geometry, props = payload.get("geometry"), payload.get("properties")
    if (not isinstance(geometry, dict) or geometry.get("type") != "LineString"
            or not isinstance(props, dict) or str(props.get("mmsi")) != mmsi):
        return dict(base, status="unavailable")
    coords, times = geometry.get("coordinates"), props.get("timestamps_start")
    if not isinstance(coords, list) or not isinstance(times, list) or len(coords) != len(times) or len(coords) > 20000:
        return dict(base, status="unavailable")
    samples = {}
    native_times=[]
    for point, ts in zip(coords, times):
        if not isinstance(point, list) or len(point) < 2:
            continue
        lon, lat, recorded = finite(point[0]), finite(point[1]), finite(ts)
        if (lon is None or lat is None or recorded is None
                or not -180 <= lon <= 180 or not -90 <= lat <= 90
                or (lat == 0 and lon == 0) or not 0 <= recorded <= now):
            continue
        native_times.append(recorded)
        if now-window <= recorded:
            samples.setdefault(recorded, (lat, lon))
    if native_times:
        base.update(native_first_utc=local_ai_reception.utc(int(min(native_times))),
                    native_last_utc=local_ai_reception.utc(int(max(native_times))))
    ordered = sorted(samples.items())
    if not ordered:
        return dict(base, status="no_points", point_count=0)
    distance, gaps, segments = 0.0, 0, 0
    connected_seconds=0
    day_counts=Counter(local_ai_reception.utc(int(ts))[:10] for ts,_ in ordered)
    for (t1, p1), (t2, p2) in zip(ordered, ordered[1:]):
        if t2-t1 > 900 or abs(p2[0]-p1[0]) > .3 or abs(p2[1]-p1[1]) > .3:
            gaps += 1
            continue
        distance += distance_km(*p1, *p2)
        segments += 1
        connected_seconds+=t2-t1
    return dict(base, status="ok", point_count=len(ordered),
                days_with_points=len(day_counts),points_by_utc_day=dict(sorted(day_counts.items())),
                connected_interval_seconds=round(connected_seconds),
                observation_groups=gaps+1,
                first_point_utc=local_ai_reception.utc(int(ordered[0][0])),
                last_point_utc=local_ai_reception.utc(int(ordered[-1][0])),
                observed_span_seconds=round(ordered[-1][0]-ordered[0][0]),
                observed_distance_km=round(distance, 2) if segments else None,
                excluded_gaps=gaps, connected_intervals=segments)


def vessel_snapshot(query, *, now=None, period="1h"):
    """On-demand lookup and recent track for one unambiguous received vessel."""
    from core import local_ai_health, receiver_monitor, traffic_map
    query = validate_vessel_query(query)
    period=validate_track_period(period)
    now = time.time() if now is None else now
    result = {"kind": "vessel_history", "source": "Local AIS-Catcher ships.json",
              "observed_utc": local_ai_reception.utc(int(now)), "query": query,
              "history_period":period,
              "scope": "Retained validated ordinary vessel reports, station-wide, up to 24h report age; requested native history only where retained by AIS-Catcher. No guaranteed multi-day archive."}
    state = local_ai_health.observe_service("AIS")
    if state["state"] != "active":
        return dict(result, status="inactive" if state["state"] == "inactive" else "unavailable",
                    matches=[], history={"status": "not_requested"})
    payload, _ = receiver_monitor._read_ais_ships()
    result.update(search_vessels(payload, query))
    if result["status"] != "ok":
        return dict(result, history={"status": "not_requested"})
    ident = result["matches"][0]["mmsi"]
    if not re.fullmatch(r"[0-9]{9}", ident):
        return dict(result, history={"status": "unavailable"})
    track, _ = receiver_monitor._read_json_url(tuple(prefix+ident for prefix in traffic_map.TRACK_URL_PREFIXES), timeout=.75)
    return dict(result, history=summarize_track(track, ident, now, period))
