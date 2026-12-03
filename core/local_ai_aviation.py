"""Aggregate fresh local ADS-B observations; no individual aircraft tracking."""
from collections import Counter
import json
import math
import os
import re
import time

from core import local_ai_reception as reception, local_ai_maritime as maritime
from core.local_ai_maritime import distance_km, finite, MARITIME_WORDS, HISTORY_WORDS, LIVE_WORDS

AVIATION_QUERY=re.compile(r"\b(?:ads[- ]?b|vliegtuig\w*|luchtvaart|vluchten|aircraft|airplanes?|flights?|aviation|helicopter\w*|helikopter\w*)\b",re.I)
CURRENT_QUERY=re.compile(r"\b(?:hoeveel|how many|stijg\w*|daal\w*|dalen|climb\w*|descend\w*|descending)\b",re.I)
HELP_QUERY=re.compile(r"\b(?:knop|button|menu|tabblad|install\w*|instell\w*|settings|configur\w*|how to|hoe werkt|waar vind)\b",re.I)


def is_live_question(question):
    return bool(AVIATION_QUERY.search(question) and (LIVE_WORDS.search(question) or CURRENT_QUERY.search(question))
                and not MARITIME_WORDS.search(question) and not HISTORY_WORDS.search(question)
                and not HELP_QUERY.search(question))


# Bounded count grammar. Unsupported filters must not become exact counts.
_COUNT_PREFIX = re.compile(r"^(?:(?:en|and)\s+)?(?P<language>hoeveel|how many)\s+(.+)$", re.I)
_RADIUS_CLAUSE = re.compile(r"(?<!\w)(?:binnen|within)\s+\d+(?:[.,]\d+)?\s*(?:km|kilometers?|nm|zeemijl(?:en)?|nautical miles?)(?=\s|$)", re.I)
_NOW_SUFFIX = re.compile(r"\s+(?:nu|momenteel|now|currently)$", re.I)
_ALL = r"(?:vliegtuigen|aircraft|airplanes)"
_HELI = r"(?:helikopters|helicopters)"
_MOTION_PATTERNS = {
    "Climbing": r"(?:stijgen|zijn aan het stijgen|are climbing|climbing)",
    "Descending": r"(?:dalen|zijn aan het dalen|are descending|descending)",
    "Near level": r"(?:vliegen horizontaal|are flying level|are level)",
    "ground": r"(?:staan op de grond|zijn op de grond|are on the ground|on the ground)",
}
_FOLLOW_PREFIX = re.compile(r"^(?:daarvan|ervan|daaronder|of those|of them|of these)(?:\s+|$)", re.I)
_RECEIVE = r"(?:ontvang ik|zie ik|heb ik|do I receive|can I see|are there|zijn er)"
_NUMBER = r"-?\d+(?:[.,]\d+)?"
_UNIT = r"(?:ft|feet|foot|voet|knopen|knots?|kts?)"
_RANGE = re.compile(r"(?:tussen|between)\s+(?P<low>"+_NUMBER+r")(?:\s*(?P<first_unit>"+_UNIT+r"))?\s+(?:en|and)\s+(?P<high>"+_NUMBER+r")\s*(?P<unit>"+_UNIT+r")\b",re.I)
_COMPARE = re.compile(r"(?P<operator>sneller dan|harder dan|faster than|langzamer dan|slower than|meer dan|minder dan|greater than|less than|ten minste|at least|at most|minstens|hoogstens|maximaal|boven|onder|above|below|over|under)\s+(?P<value>"+_NUMBER+r")\s*(?P<unit>"+_UNIT+r")\b",re.I)
_LOWER = {"sneller dan","harder dan","faster than","meer dan","greater than","ten minste","at least","minstens","boven","above","over"}
_INCLUSIVE = {"ten minste","at least","minstens","at most","hoogstens","maximaal"}
_SPEED_ONLY = {"sneller dan","harder dan","faster than","langzamer dan","slower than"}
# The observer already uses these plausibility bounds for aggregate fields.
_NUMERIC_FIELDS = {"altitude":("ft",(-2000,70000)), "speed":("knots",(0,2000))}


def _field(unit):
    return "altitude" if unit.lower() in ("ft","feet","foot","voet") else "speed"


def _numeric_clause(text):
    """Parse one complete comparison or inclusive range; no unit guessing."""
    match = _RANGE.match(text)
    if match:
        field = _field(match["unit"])
        if match["first_unit"] and _field(match["first_unit"]) != field:
            raise ValueError("Use the same unit on both range bounds.")
        unit, limits = _NUMERIC_FIELDS[field]
        low, high = (float(match[key].replace(",",".")) for key in ("low","high"))
        if not limits[0] <= low <= high <= limits[1]:
            raise ValueError(f"Invalid ADS-B {field} range ({limits[0]}–{limits[1]} {unit}).")
        return field,{f"min_{field}_{unit}":low,f"max_{field}_{unit}":high,
                      f"min_{field}_inclusive":True,f"max_{field}_inclusive":True},match.end()
    match = _COMPARE.match(text)
    if not match:
        return None
    field = _field(match["unit"])
    operator = match["operator"].lower()
    if operator in _SPEED_ONLY and field != "speed":
        return None
    unit, limits = _NUMERIC_FIELDS[field]
    value = float(match["value"].replace(",","."))
    if not limits[0] <= value <= limits[1]:
        raise ValueError(f"Invalid ADS-B {field} filter ({limits[0]}–{limits[1]} {unit}).")
    side = "min" if operator in _LOWER else "max"
    return field,{f"{side}_{field}_{unit}":value,f"{side}_{field}_inclusive":operator in _INCLUSIVE},match.end()


def _merge_numeric(previous,current):
    result={}
    for field,(unit,_) in _NUMERIC_FIELDS.items():
        bounds=maritime.intersect_bounds(previous,current,field=field,unit=unit,label=f"ADS-B {field}")
        if any(bounds[f"{side}_{field}_{unit}"] is not None for side in ("min","max")):
            result.update(bounds)
    return result


def _tail(text):
    """Consume only allowlisted phrases and AND-combined numeric clauses."""
    text=text.strip()
    if not text or re.fullmatch(_RECEIVE,text,re.I):
        return None,{}
    text=re.sub(r"^(?:die|that|which)\s+","",text,flags=re.I)
    motion=None
    for key,pattern in _MOTION_PATTERNS.items():
        match=re.match(pattern+r"(?=\s|$)",text,re.I)
        if match:
            motion=key
            text=text[match.end():].strip()
            break
    if not text:
        return (motion,{}) if motion else None
    # A connector or ordinary flight/receive verb can precede the numeric
    # clauses, but only exact comparisons may supply a bound.
    if motion is None:
        text=re.sub(r"^(?:"+_RECEIVE+r"|vliegen|vliegt|fly|flying|are flying)\s+","",text,flags=re.I)
    elif re.match(r"^(?:en|and)\s+",text,re.I):
        text=re.sub(r"^(?:en|and)\s+","",text,flags=re.I)
    filters={}
    for _ in range(4):
        text=re.sub(r"^(?:(?:met|with)\s+(?:(?:een|a|the|gemelde|reported)\s+)*(?:(?:hoogte|altitude|snelheid|speed|ground speed|grondsnelheid)\s+(?:van\s+|of\s+)?)?|op\s+een\s+hoogte\s+van\s+)","",text,flags=re.I).strip()
        clause=_numeric_clause(text)
        if clause is None:
            return None
        field,bounds,consumed=clause
        filters=_merge_numeric(filters,bounds)
        text=text[consumed:].strip()
        if not text:
            return motion,filters
        text=re.sub(r"^(?:en|and)\s+","",text,flags=re.I)
        # Allow motion after the numeric clause as well, but never OR,
        # negation, unrecognized conditions or a second conflicting motion.
        matched=next((key for key,pattern in _MOTION_PATTERNS.items() if re.fullmatch(pattern,text,re.I)),None)
        if matched is not None:
            if motion is not None and matched != motion:
                return None
            return matched,filters
    return None


def _one_plan(question,previous,default_radius):
    q=question.strip().rstrip("?.!").strip()
    match=_COUNT_PREFIX.fullmatch(q)
    if not match or HISTORY_WORDS.search(q) or HELP_QUERY.search(q):
        return None
    nl=match.group("language").lower()=="hoeveel"
    rest=_NOW_SUFFIX.sub("",match.group(2).strip())
    radii=list(_RADIUS_CLAUSE.finditer(rest))
    if len(radii)>1:
        raise ValueError("Specify one supported radius in km.")
    radius_text=radii[0].group(0) if radii else ""
    if radii:
        r=radii[0]
        rest=(rest[:r.start()]+" "+rest[r.end():]).strip()
    rest=_NOW_SUFFIX.sub("",rest).strip()
    rest=" ".join(rest.split())
    follow_match=_FOLLOW_PREFIX.match(rest)
    follow=bool(follow_match or (not rest and radius_text and re.match(r"^(?:en|and)\s+",q,re.I)))
    if follow:
        if previous is None:
            return None
        if follow_match:
            rest=rest[follow_match.end():].strip()
        target=previous["target"]
        motion=previous["motion"]
        filters=previous.get("filters",{})
        if re.fullmatch(r"(?:zijn|are)\s+"+_HELI,rest,re.I):
            target="helicopters"
        elif rest:
            parsed=_tail(rest)
            if parsed is None:
                return None
            requested,new_filters=parsed
            if requested is None and not new_filters:
                return None
            if requested and motion and requested!=motion:
                return None
            motion=requested or motion
            filters=_merge_numeric(filters,new_filters)
        elif not radius_text:
            return None
    else:
        noun=re.match(r"^("+_ALL+"|"+_HELI+r")(?:\s+|$)",rest,re.I)
        if not noun:
            return None
        target="helicopters" if re.fullmatch(_HELI,noun.group(1),re.I) else "aircraft"
        parsed=_tail(rest[noun.end():])
        if parsed is None:
            return None
        motion,filters=parsed
    if motion=="ground" and filters:
        raise ValueError("Altitude and speed filters exclude reported ground aircraft.")
    radius=maritime.question_radius(radius_text,previous["radius_km"] if follow else default_radius,RADII)
    plan={"radius_km":radius,"target":target,"motion":motion,"language":"nl" if nl else "en"}
    if filters:
        plan["filters"]=filters
    return plan


def query_plan(question, conversation=(), default_radius=25, *, prior_plan=None):
    """Count bounded live selections; never reuse previous answer numbers."""
    previous=prior_plan
    for turn in conversation:
        try:
            previous=_one_plan(turn["question"],previous,default_radius)
        except ValueError:
            previous=None
    return _one_plan(question,previous,default_radius)


def _numeric_description(filters,nl):
    parts=[]
    for field,(unit,_) in _NUMERIC_FIELDS.items():
        bounds=[]
        for side in ("min","max"):
            value=filters.get(f"{side}_{field}_{unit}")
            if value is None:
                continue
            inclusive=filters.get(f"{side}_{field}_inclusive")
            word=({"min":("minstens","boven"),"max":("hoogstens","onder")} if nl else
                  {"min":("at least","above"),"max":("at most","below")})[side][0 if inclusive else 1]
            bounds.append(f"{word} {value:g}")
        if bounds:
            label=("gemelde hoogte" if field=="altitude" else "gemelde grondsnelheid") if nl else ("reported altitude" if field=="altitude" else "reported ground speed")
            units="voet" if nl and field=="altitude" else "knopen" if nl else unit
            parts.append(label+" "+(" en " if nl else " and ").join(bounds)+" "+units)
    return (" en " if nl else " and ").join(parts)


def query_answer(evidence, plan):
    if not plan or not evidence or evidence.get("radius_km")!=plan["radius_km"]:
        return None
    nl=plan["language"]=="nl"
    radius=plan["radius_km"]
    if evidence.get("status")!="ok":
        return ("Actuele ADS-B-gegevens zijn niet beschikbaar; dit is geen telling van nul vliegtuigen."
                if nl else "Live ADS-B data is unavailable; this is not a zero-aircraft count.")
    target,motion=plan["target"],plan["motion"]
    filters=plan.get("filters",{})
    count=evidence.get(target)
    unknown=None
    unknown_fields={}
    if filters:
        result=evidence.get("query_result",{})
        if evidence.get("query_plan")!=plan or type(result.get("count")) is not int:
            return ("Geen betrouwbare gefilterde ADS-B-telling beschikbaar." if nl else "No reliable filtered ADS-B count is available.")
        count=result["count"]
        unknown_fields=result.get("unknown_fields",{})
    elif motion=="ground":
        count=evidence.get("helicopters_ground" if target=="helicopters" else "ground_aircraft")
    elif motion:
        counts=evidence.get("helicopter_vertical_motion" if target=="helicopters" else "vertical_motion") or {}
        count=counts.get(motion)
        unknown=counts.get("Unknown")
    if type(count) is not int:
        return None
    if nl:
        noun=("helikopter" if count==1 else "helikopters") if target=="helicopters" else ("vliegtuig" if count==1 else "vliegtuigen")
        suffix={None:"","ground":" met gemelde grondstatus","Climbing":" met gemelde stijgsnelheid van minstens 500 ft/min","Descending":" met gemelde daalsnelheid van minstens 500 ft/min","Near level":" met gemelde verticale snelheid tussen -500 en 500 ft/min"}[motion]
        if filters:
            suffix+=(" en " if suffix else " met ")+_numeric_description(filters,True)
        answer=f"Binnen {radius} km van de ingestelde Home Position ontvang je momenteel {count} {'uniek' if count==1 and target=='aircraft' else 'unieke'} {noun}{suffix}."
        if target=="aircraft":
            answer+=" Dit totaal omvat ook helikopters; gronddoelen zoals voertuigen zijn uitgesloten."
        if unknown:
            answer+=f" Verticale snelheid onbekend voor {unknown} ontvangen doelen in deze selectie."
        if filters:
            for field,label in (("altitude","hoogte"),("speed","grondsnelheid"),("motion","verticale snelheid")):
                if unknown_fields.get(field):
                    answer+=f" Onbekende of ongeldige {label} bij {unknown_fields[field]} doelen in de typeselectie (uitgesloten als dit veld vereist is)."
            answer+=" Gemelde grondstatus is uitgesloten; de leeftijd van afzonderlijke meetvelden is niet gegarandeerd."
        return answer+"\n\nBron: actuele, unieke ADS-B-posities van maximaal 30 seconden oud; geen historische samples."
    noun=("helicopter" if count==1 else "helicopters") if target=="helicopters" else "aircraft"
    suffix={None:"","ground":" reporting ground status","Climbing":" reporting climb rate of at least 500 ft/min","Descending":" reporting descent rate of at least 500 ft/min","Near level":" reporting vertical rate between -500 and 500 ft/min"}[motion]
    if filters:
        suffix+=(" and " if suffix else " with ")+_numeric_description(filters,False)
    answer=f"Within {radius} km of the configured Home Position, you currently receive {count} unique {noun}{suffix}."
    if target=="aircraft":
        answer+=" This includes helicopters and excludes surface vehicles."
    if unknown:
        answer+=f" Vertical rate is unknown for {unknown} received targets in this selection."
    if filters:
        for field,label in (("altitude","altitude"),("speed","ground speed"),("motion","vertical rate")):
            if unknown_fields.get(field):
                answer+=f" Missing or invalid {label} for {unknown_fields[field]} targets in the type selection (excluded when this field is required)."
        answer+=" Reported ground status is excluded; individual field ages are not guaranteed."
    return answer+"\n\nSource: live unique ADS-B positions at most 30 seconds old; not historical samples."


def comparison(root,*,now=None):
    """Reuse read-only comparison engine; supply only aggregate ADS-B evidence."""
    from core import local_ai_performance
    data=local_ai_performance.snapshot(root,now=now)
    adsb=data["services"]["adsb"]
    return {"kind":"aviation_comparison","source":data["source"],"observed_utc":data["observed_utc"],
            "current":data["current"],"baseline":data["baseline"],"adsb":adsb,
            "status":"ok" if any(m["change_pct"] is not None for m in adsb["metrics"].values()) else "insufficient",
            "scope":data["scope"]+" ADS-B station-wide; simultaneous sampled aircraft, not unique flights or local-radius history."}

RADII = (10, 25, 50, 100, 200)
MAX_BYTES = 8*1024*1024
MAX_ROWS = 10000
POSITION_AGE = 30


def fresh_json(paths, now, max_age):
    for path in paths:
        try:
            with path.open("rb") as handle:
                age = now-os.fstat(handle.fileno()).st_mtime
                if not -1 <= age <= max_age:
                    continue
                raw=handle.read(MAX_BYTES+1)
            if len(raw)>MAX_BYTES:
                continue
            value=json.loads(raw)
            if isinstance(value,dict):
                return value
        except (OSError,ValueError,UnicodeError):
            continue
    return None


def decoder_window(payload,now):
    """Validated recent readsb interval, never cumulative totals or inferred zero."""
    missing={"status":"unavailable","reason":"Fresh readsb last1min statistics unavailable."}
    sample=payload.get("last1min") if isinstance(payload,dict) else None
    if not isinstance(sample,dict):
        return missing
    start,end=finite(sample.get("start")),finite(sample.get("end"))
    if start is None or end is None or not 45<=end-start<=75 or not -1<=now-end<=20:
        return dict(missing,reason="readsb last1min window is stale or incomplete.")
    local=sample.get("local")
    if not isinstance(local,dict):
        return dict(missing,reason="readsb local sample counters unavailable.")
    def counter(value):
        if type(value) not in (int,float) or not math.isfinite(value) or not 0<=value<=1e13 or value!=int(value):
            return None
        return int(value)
    processed=counter(local.get("samples_processed"))
    if processed is None:
        return dict(missing,reason="readsb processed-sample counter unavailable.")
    return {"status":"ok","start_utc":reception.utc(int(start)),"end_utc":reception.utc(int(end)),
            "start_epoch":start,"end_epoch":end,"seconds":round(end-start,1),
            "samples_processed":processed,"samples_dropped":counter(local.get("samples_dropped")),
            "samples_lost":counter(local.get("samples_lost")),"messages":counter(sample.get("messages"))}


def positioned_rows(payload, now):
    """Reuse the same freshness and deduplication for all aircraft observations."""
    if not isinstance(payload,dict) or not isinstance(payload.get("aircraft"),list):
        return {"status":"unavailable","reason":"Fresh aircraft data unavailable."}
    stamp=finite(payload.get("now"))
    if stamp is None or not -1<=now-stamp<=5:
        return {"status":"unavailable","reason":"Aircraft snapshot timestamp missing or stale."}
    rows=payload["aircraft"]
    if len(rows)>MAX_ROWS:
        return {"status":"unavailable","reason":"Aircraft observation limit exceeded."}
    targets={}
    for row in rows:
        if not isinstance(row,dict):
            continue
        ident=str(row.get("hex") or "").lower()
        pos_age=finite(row.get("seen_pos"))
        seen=finite(row.get("seen"))
        a,b=finite(row.get("lat")),finite(row.get("lon"))
        if (not re.fullmatch(r"~?[0-9a-f]{6}",ident) or pos_age is None or not 0<=pos_age<=POSITION_AGE
                or seen is None or not 0<=seen<=POSITION_AGE
                or a is None or b is None or abs(a)>90 or abs(b)>180 or (a==0 and b==0)):
            continue
        previous=targets.get(ident)
        if previous is None or pos_age<previous[0]:
            targets[ident]=(pos_age,row)
    return {"status":"ok","stamp":stamp,"rows":[v[1] for v in targets.values()],"source_rows":len(rows)}


# Same broad plausibility ranges as the existing aggregate aviation view.
# These are local diagnostic bounds, not airworthiness or flight limits.
FIELD_BOUNDS={"alt_baro":(-2000,70000),"alt_geom":(-2000,70000),
              "gs":(0,2000),"baro_rate":(-15000,15000),"geom_rate":(-15000,15000)}


def field_quality(rows):
    fields={key:{"usable":0,"missing":0,"outside":0} for key in FIELD_BOUNDS}
    eligible=comparable=affected=alt_pairs=alt_diff=rate_pairs=rate_diff=0
    for row in rows:
        if str(row.get("category") or "").upper() in ("C1","C2","C3","C4","C5") or row.get("alt_baro")=="ground":
            continue
        eligible+=1
        values={}
        outside=False
        present=False
        for key,(low,high) in FIELD_BOUNDS.items():
            raw=row.get(key)
            value=finite(raw)
            if raw is None:
                fields[key]["missing"]+=1
            elif value is None or not low<=value<=high:
                fields[key]["outside"]+=1
                outside=True
                present=True
            else:
                fields[key]["usable"]+=1
                values[key]=value
                present=True
        comparable+=int(present)
        affected+=int(outside)
        if "alt_baro" in values and "alt_geom" in values:
            alt_pairs+=1
            alt_diff+=int(abs(values["alt_baro"]-values["alt_geom"])>=5000)
        if "baro_rate" in values and "geom_rate" in values:
            rate_pairs+=1
            rate_diff+=int(abs(values["baro_rate"]-values["geom_rate"])>=6000)
    return {"eligible":eligible,"comparable":comparable,"outside_rows":affected,
            "outside_pct":round(100*affected/comparable,2) if comparable else None,
            "fields":fields,"altitude_pairs":alt_pairs,"altitude_disagreements":alt_diff,
            "vertical_rate_pairs":rate_pairs,"vertical_rate_disagreements":rate_diff,
            "scope":"Fresh positioned reports excluding explicit ground and surface categories; local diagnostic field bounds only. Barometric/geometric differences may be normal or reflect different field ages. No identity, trajectory, verified manoeuvre or cause inferred."}


def quality_snapshot(payload,now):
    selected=positioned_rows(payload,now)
    if selected["status"]!="ok":
        return selected
    return dict(field_quality(selected["rows"]),status="ok",snapshot_epoch=selected["stamp"])


def summarize(payload, home, radius, now, *, selection=None):
    from core import traffic_map
    selected=positioned_rows(payload,now)
    if selected["status"]!="ok":
        return selected
    lat,lon=finite(home.get("latitude")),finite(home.get("longitude"))
    if not home.get("configured") or lat is None or lon is None or abs(lat)>90 or abs(lon)>180:
        return {"status":"unavailable","reason":"Configure SDRCC Home Position."}
    local=[(row,distance_km(lat,lon,finite(row["lat"]),finite(row["lon"]))) for row in selected["rows"]]
    local=[(row,distance) for row,distance in local if distance<=radius]
    bins=dict.fromkeys(("Below 5,000 ft","5,000–14,999 ft","15,000–24,999 ft","25,000+ ft","Unknown"),0)
    cats=Counter()
    vertical=dict.fromkeys(("Climbing","Descending","Near level","Unknown"),0)
    helicopter_vertical=dict.fromkeys(vertical,0)
    vertical_sources=dict.fromkeys(("Barometric","Geometric"),0)
    altitudes=[]
    speeds=[]
    ranges=[]
    ground=helicopters=helicopters_ground=surface=aircraft_count=0
    filters=selection.get("filters",{}) if selection else {}
    filtered_count=0
    unknown_fields={"altitude":0,"speed":0,"motion":0}
    for row,distance in local:
        category=str(row.get("category") or "").upper()
        if category in ("C1","C2","C3","C4","C5"):
            surface+=1
            continue
        aircraft_count+=1
        ranges.append(distance)
        helicopter=traffic_map._is_helicopter(row)
        helicopters+=int(helicopter)
        if helicopter:
            group="Rotorcraft"
        elif category in ("A1","A2","A3","A4","A5","A6"):
            group={"A1":"Light","A2":"Small","A3":"Large","A4":"High vortex","A5":"Heavy","A6":"High performance"}[category]
        elif category in ("B1","B2","B3","B4","B5","B6"):
            group="Other airborne category"
        else:
            group="Unknown category"
        cats[group]+=1
        if row.get("alt_baro")=="ground":
            ground+=1
            helicopters_ground+=int(helicopter)
            continue
        # Prefer reported barometric vertical rate; fall back to geometric.
        # Neither altitude differences nor missing values substitute for rate.
        rate=finite(row.get("baro_rate"))
        source="Barometric"
        if rate is None or abs(rate)>15000:
            rate=finite(row.get("geom_rate"))
            source="Geometric"
        if rate is None or abs(rate)>15000:
            motion="Unknown"
        else:
            vertical_sources[source]+=1
            motion="Climbing" if rate>=500 else "Descending" if rate<=-500 else "Near level"
        vertical[motion]+=1
        if helicopter:
            helicopter_vertical[motion]+=1
        altitude=finite(row.get("alt_baro"))
        if altitude is None:
            altitude=finite(row.get("alt_geom"))
        if altitude is None or not -2000<=altitude<=70000:
            bins["Unknown"]+=1
        else:
            altitudes.append(altitude)
            bins["Below 5,000 ft" if altitude<5000 else "5,000–14,999 ft" if altitude<15000 else "15,000–24,999 ft" if altitude<25000 else "25,000+ ft"]+=1
        speed=finite(row.get("gs"))
        if speed is not None and 0<=speed<=2000:
            speeds.append(speed)
        if filters and (selection["target"]=="aircraft" or helicopter):
            matches=True
            for field,(unit,limits) in _NUMERIC_FIELDS.items():
                if not any(filters.get(f"{side}_{field}_{unit}") is not None for side in ("min","max")):
                    continue
                value=altitude if field=="altitude" else speed
                if value is None or not limits[0]<=value<=limits[1]:
                    unknown_fields[field]+=1
                if not maritime.bounds_match(value,filters,field=field,unit=unit,limits=limits):
                    matches=False
            if selection["motion"]:
                if motion=="Unknown":
                    unknown_fields["motion"]+=1
                matches=matches and motion==selection["motion"]
            filtered_count+=int(matches)
    result={"status":"ok","aircraft":aircraft_count,"helicopters":helicopters,"ground_aircraft":ground,
            "helicopters_ground":helicopters_ground,"helicopter_vertical_motion":helicopter_vertical,
            "surface_targets_excluded":surface,"altitude_mean_ft":round(sum(altitudes)/len(altitudes)) if altitudes else None,
            "altitude_samples":len(altitudes),"speed_mean_knots":round(sum(speeds)/len(speeds),1) if speeds else None,
            "speed_samples":len(speeds),"max_range_nm":round(max(ranges)/1.852,1) if ranges else None,
            "altitude_bands":bins,"categories":dict(sorted(cats.items())),"vertical_motion":vertical,
            "vertical_rate_sources":vertical_sources,"vertical_threshold_fpm":500,"source_rows":selected["source_rows"],
            "field_quality":field_quality(row for row,_ in local)}
    if filters:
        result.update(query_plan=selection,query_result={"count":filtered_count,"unknown_fields":unknown_fields})
    return result


def snapshot(root, radius, *, now=None, selection=None):
    if type(radius) is not int or radius not in RADII:
        raise ValueError("Unsupported aviation radius")
    from core import config, receiver_monitor, local_ai_health
    state=local_ai_health.observe_service("ADS-B")
    now=time.time() if now is None else now
    base={"kind":"aviation","observed_utc":reception.utc(int(now)),"radius_km":radius,
          "source":"Local readsb aircraft.json and stats.json",
          "scope":"Received aircraft with positions and messages <=30s old; snapshot <=5s old. Counts are within radius, not total air traffic. Ground is explicit ADS-B ground status, surface categories excluded. Altitude/speed exclude reported ground aircraft. Categories are reported/inferred, not verified. Vertical motion excludes explicit ground and uses reported baro_rate or geom_rate, >=500 ft/min climbing, <=-500 descending; unknown if unavailable. Vertical-rate field age is not separately guaranteed. Message rate is station-wide last-minute decoder data, not radius-filtered. No individual locations, identifiers or tracking.",
          "message_rate_station":None,"decoder_window":{"status":"unavailable","reason":"Decoder not verified active."}}
    if state["state"]!="active":
        return dict(base,status="inactive" if state["state"]=="inactive" else "unavailable",reason="ADS-B service not confirmed active.")
    payload=fresh_json(receiver_monitor.READSB_AIRCRAFT_FILES,now,5)
    data=summarize(payload,config.get_home_position(),radius,now,selection=selection)
    stats=fresh_json(receiver_monitor.READSB_STATS_FILES,now,15)
    window=decoder_window(stats,now)
    base["decoder_window"]=window
    # Message rate has its own existing input; sample counters may be absent
    # on older decoders, so do not require them for valid rate observations.
    if data["status"]=="ok":
        rate=receiver_monitor._readsb_window_message_rate(stats)
        sample=stats.get("last1min",{}) if isinstance(stats,dict) else {}
        start,end=finite(sample.get("start")),finite(sample.get("end"))
        if start is not None and end is not None and 45<=end-start<=75 and -1<=now-end<=20:
            base["message_rate_station"]=round(rate,2) if rate is not None and math.isfinite(rate) and rate>=0 else None
    return dict(base,**data)
