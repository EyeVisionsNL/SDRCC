"""Low-cost observer: persistent alert episodes, no model or receiver actions."""
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timedelta
import json
import hashlib
import logging
import math
import os
import re
import sqlite3
import statistics
import tempfile
import threading
import time
from uuid import uuid4

from core import local_ai_health as health, local_ai_reception as reception, local_ai_memory as memory
from core import local_ai_manoeuvres as learning, local_ai_zones as zones
from core import local_ai_hazards as hazards, local_ai_hazard_map as hazard_map, local_ai_map_coverage as adaptive_map

INTERVAL=60
CONFIRM=3
RATE_CONFIRM=5
CLEAR=3
HISTORY=40
MAX_PENDING=80
INCIDENT_LIMIT=10
INCIDENT_COOLDOWN=900
INCIDENT_MAX_AGE=3600
INCIDENT_TEXT_LIMIT=1200
RECOVERY_COOLDOWN=900
SOURCE="data/state/anomaly_monitor.json"
UPDATE="data/state/update_service_state.json"
LOG=logging.getLogger(__name__)
RULES={
    "ais_service":"AIS service failure / recovery exhausted",
    "ais_input":"AIS raw input flow",
    "adsb_service":"ADS-B service failure / recovery exhausted",
    "usb_identity":"Configured USB identity",
    "analytics":"Reception history freshness",
    "ais_rate":"AIS message rate",
    "adsb_rate":"ADS-B message rate",
    "adsb_density":"ADS-B received traffic density",
    "adsb_samples":"ADS-B raw sample flow",
    "adsb_drops":"ADS-B dropped samples",
    "adsb_fields":"ADS-B reported field quality",
    "ais_density":"AIS received traffic density",
    "ais_motion":"AIS abrupt reported speed drop",
    "ais_course":"AIS abrupt reported course change",
    "ais_loop":"AIS possible circular movement",
    "ais_consistency":"AIS inconsistent speed / position reports",
    **hazards.RULE_TITLES,
    "ram":"Available RAM",
    "disk":"Free disk space",
    "log_storage":"Log storage",
    "temperature":"CPU temperature",
    "load":"CPU load per logical CPU",
}


def result(state, detail, **metrics):
    return {"state":state,"detail":detail,**metrics}


def check_presentation(rule, row, checks, monitor_status="monitoring"):
    """Explain a check without changing its state, confirmation or alert rules.

    Conservative fallback for missing diagnostics. Never turn unknown into ok.
    """
    if monitor_status == "unavailable":
        return "unavailable"
    if monitor_status != "monitoring":
        return "standby"
    state=row.get("state","unknown")
    if state=="ok" and rule in ("adsb_rate","adsb_density") and row.get("traffic_classification")=="reduced_traffic":
        return "information"
    if state in ("ok","bad","hold"):
        return {"ok":"normal","bad":"threshold","hold":"watch"}[state]
    detail=str(row.get("detail","")).lower()
    service=rule.split("_",1)[0] if rule.startswith(("ais_","adsb_")) else None
    if service:
        service_row=checks.get(service+"_service",{})
        service_detail=str(service_row.get("detail","")).lower()
        if service_row.get("state")=="unknown" and service_detail.startswith("service: inactive;"):
            return "standby"
        if rule!=service+"_service" and service_row.get("state") not in (None,"ok"):
            return "unavailable"
    if rule in ("ais_rate","adsb_rate","ais_density","adsb_density"):
        if detail.startswith("baseline below"):
            return "insufficient"
        count,active,valid=(row.get(k) for k in ("window_samples","active_samples","valid_samples"))
        if row.get("current") is None and all(type(v) is int for v in (count,active,valid)):
            if count<10 or (10<=count<=20 and active!=count):
                return "collecting"
            return "unavailable"
        if row.get("current") is not None and row.get("baseline_mode")=="insufficient":
            return "learning"
    if rule in ("ais_land_track","ais_structure_contact") and detail.startswith("optional hazard geometry is disabled"):
        return "standby"
    if detail=="not observed" or detail.startswith((
        "waiting for a second native ais input counter",
        "waiting for distinct native ais counters",
        "ais input counters reset; waiting for a new baseline",
        "waiting for distinct fresh speed reports",
        "waiting for sufficient distinct fresh reports",
        "waiting for a distinct fresh readsb statistics interval",
        "waiting for a distinct fresh aircraft snapshot",
        "insufficient comparable reports",
        "no eligible fresh commercial ais speed observations",
        "no eligible fresh commercial ais navigation reports",
        "waiting for sufficient distinct fresh reports and applicable map/traffic context",
    )):
        return "collecting"
    return "unavailable"


def confirmation_count(key):
    # Navigation checks already require distinct same-vessel reports.
    return 1 if key in ("ais_motion","ais_course","ais_loop","ais_consistency",*hazards.RULES) else RATE_CONFIRM if key in ("ais_rate","adsb_rate","ais_density","adsb_density") else CONFIRM


def severity(key):
    return "critical" if key in ("ais_service","adsb_service","usb_identity") else "warning"


ADVICE = {
    "ais_input":"Check native AIS raw-input diagnostics and receiver connection. No messages alone is not an input failure.",
    "ais_rate":"Compare vessel activity and reception statistics; check antenna and RF path if the decrease persists.",
    "adsb_rate":"Compare aircraft activity and reception statistics; check antenna and RF path if the decrease persists.",
    "adsb_density":"Compare receiver availability and normal aviation traffic. Received counts are not total traffic or unique flights.",
    "adsb_samples":"Check readsb raw sample counters, receiver connection and service logs. Zero aircraft alone is not a sample-flow failure.",
    "adsb_drops":"Review readsb statistics and CPU/USB load. Dropped samples are a decoder observation, not proof of the underlying cause.",
    "adsb_fields":"Check readsb data quality and decoder logs. Local plausibility bounds are not flight safety limits; missing or asynchronous fields are not proof of a fault.",
    "ais_density":"Compare reception coverage and normal port traffic patterns. This is a received-count anomaly, not proof of congestion or a fault.",
    "ais_motion":"Check ordinary vessel observations in AIS-Catcher. Port manoeuvres and stale or incorrect AIS fields can explain a speed change; this is not a distress alert.",
    "ais_course":"Review unexpected course reports and local vessel evidence. Slow turns with corroborated departure or reverse-motion context are informational, not verified normal harbour operations.",
    "ais_loop":"Review the quality and coverage of received tracks. Circular manoeuvres may be normal; no intent is inferred.",
    "ais_consistency":"Check AIS report freshness, decoder data quality and RF reception. Inconsistent fields are not proof of spoofing or interference.",
    **hazards.ADVICE,
    "ais_service":"Check AIS service logs and receiver recovery history. Use existing recovery controls only when safe.",
    "adsb_service":"Check ADS-B service logs and receiver recovery history. Use existing recovery controls only when safe.",
    "usb_identity":"Check receiver presence, USB connection and binding; do not change bindings during a mission.",
    "analytics":"Check Reception Analytics sample freshness and the collector.",
    "ram":"Check memory usage and whether other workloads are active.",
    "disk":"Check free storage and recording retention.",
    "log_storage":"Review SDRCC and system log retention; do not delete active logs or receiver data.",
    "temperature":"Check cooling and ventilation.",
    "load":"Check running workloads and reception performance.",
}



def model_evidence(data):
    """Bound model input; only actual open episodes carry alert severity."""
    checks = data.get("checks", {})
    active = data.get("active", [])
    groups = {key: [] for key in ("ok", "unknown", "hold", "bad")}
    for rule, row in checks.items():
        state = row.get("state", "unknown")
        item = {"check": row.get("title", RULES.get(rule, rule)), "observation": row.get("detail"),
                "presentation": check_presentation(rule,row,checks,data.get("status","unavailable"))}
        if rule in learning.RULES:
            examples = row.get("local_vessels", []) + row.get("known_examples", [])
            categories = {v.get("map_context", {}).get("kind") for v in examples}
            item["mapped_context_categories"] = sorted(categories.intersection(t[2] for t in zones.TAGS))
            item["retained_geographic_matches"] = sum(v.get("learning_source") == "location" for v in row.get("known_examples", []))
        if state == "bad":
            item["consecutive"] = row.get("consecutive")
            item["confirm_required"] = row.get("confirm_required")
        groups.get(state, groups["unknown"]).append(item)
    episodes = [
        {"check": row.get("title", RULES.get(row.get("rule"), row.get("rule"))),
         "current_state": checks.get(row.get("rule"), {}).get("state", "unknown"),
         "severity": severity(row.get("rule")), "opened_utc": row.get("timestamp"),
         "acknowledged": bool(row.get("acknowledged_at"))}
        for row in active
    ]
    history = [
        {"check": row.get("title", RULES.get(row.get("rule"), row.get("rule"))),
         "event": row.get("transition"), "utc": row.get("timestamp")}
        for row in data.get("history", [])[:4]
    ]
    return {"kind": "anomaly_detection", "observed_utc": data.get("observed_utc"),
            "monitor_status": data.get("status"), "reason": data.get("reason"),
            "open_alert_count": None if data.get("status") == "unavailable" else len(episodes), "open_alerts": episodes,
            "checks_by_state": groups, "recent_past_events": history,
            "history_excerpt_count": len(history),
            "reception": {name: {"latest_sample": checks.get(name+"_rate", {}).get("latest_sample"),
                                  "comparison_state": checks.get(name+"_rate", {}).get("state", "unknown"),
                                  "comparison_reason": checks.get(name+"_rate", {}).get("detail"),
                                  "prior_days": checks.get(name+"_rate", {}).get("prior_days")}
                          for name in ("ais", "adsb")}}


def window_stats(db, service, end):
    # Fixed column names; only active, numeric samples count. Do not mix
    # receiver switches with continuous reception when evaluating alarms.
    if service not in ("ais", "adsb"):
        raise ValueError("Unknown reception service")
    on=service+"_on"
    rate=service+"_rate"
    extra=" AND typeof(ais_fresh) IN ('integer','real') AND ais_fresh>=0" if service=="ais" else ""
    count, active, n, avg = db.execute(
        f"SELECT COUNT(*), SUM(CASE WHEN {on}=1 THEN 1 ELSE 0 END), "
        f"COUNT(CASE WHEN {on}=1 AND typeof({rate}) IN ('integer','real') AND {rate} BETWEEN 0 AND 1e12{extra} THEN 1 END), "
        f"AVG(CASE WHEN {on}=1 AND typeof({rate}) IN ('integer','real') AND {rate} BETWEEN 0 AND 1e12{extra} THEN {rate} END) "
        "FROM samples WHERE ts>? AND ts<=?",(end-900,end)).fetchone()
    active=active or 0
    eligible=10<=count<=20 and active==count and n>=10 and n>=count*.8
    return {"count":count,"active":active,"valid":n,"mean":avg if eligible else None}


def rate_window(db, service, end):
    return window_stats(db,service,end)["mean"]


def latest_rate(db, service, now):
    """Newest collector sample, not a second poll of decoder counters."""
    if service not in ("ais", "adsb"):
        raise ValueError("Unknown reception service")
    on=service+"_on"
    rate=service+"_rate"
    extra=" AND typeof(ais_fresh) IN ('integer','real') AND ais_fresh>=0" if service=="ais" else ""
    row=db.execute(
        f"SELECT ts, {on}, CASE WHEN {on}=1 AND typeof({rate}) IN ('integer','real') "
        f"AND {rate} BETWEEN 0 AND 1e12{extra} THEN {rate} END "
        "FROM samples WHERE ts<=? ORDER BY ts DESC LIMIT 1",(now,)).fetchone()
    if row is None:
        return {"rate":None,"state":"unavailable","reason":"No reception sample"}
    stamp,active,value=row
    age=max(0,int(now-stamp))
    sample={"rate":None,"sample_utc":reception.utc(stamp),"age_seconds":age}
    if age>180:
        return dict(sample,state="stale",reason="Latest reception sample older than 180 seconds")
    if active!=1:
        return dict(sample,state="inactive" if active==0 else "unavailable",reason="Decoder not active in latest sample" if active==0 else "Decoder activity unavailable")
    if value is None:
        return dict(sample,state="unavailable",reason="Latest active sample has no valid message rate")
    return dict(sample,state="receiving" if value>0 else "zero",rate=round(value,2),
                reason="Latest active reception sample")


def density_window_stats(db, end, service="ais"):
    """Mean and coverage of simultaneous received targets, active minutes only."""
    fields={"ais":("ais_on","ais_fresh"),"adsb":("adsb_on","adsb_targets")}
    if service not in fields:
        raise ValueError("Unknown traffic density service")
    on,col=fields[service]
    count, active, valid, avg = db.execute(
        f"SELECT COUNT(*), SUM(CASE WHEN {on}=1 THEN 1 ELSE 0 END), "
        f"COUNT(CASE WHEN {on}=1 AND typeof({col}) IN ('integer','real') AND {col} BETWEEN 0 AND 1000000 THEN 1 END), "
        f"AVG(CASE WHEN {on}=1 AND typeof({col}) IN ('integer','real') AND {col} BETWEEN 0 AND 1000000 THEN {col} END) "
        "FROM samples WHERE ts>? AND ts<=?", (end-900,end)).fetchone()
    return {"count":count,"active":active or 0,"valid":valid,
            "mean":avg if 10<=count<=20 and active==count and valid>=10 and valid>=count*.8 else None}


def density_window(db, end, service="ais"):
    return density_window_stats(db,end,service)["mean"]


PATTERN_MIN_DAYS=3
PATTERN_WEEKDAY_WEEKS=8
PATTERN_DAYTYPE_DAYS=28
WEEKDAYS=("Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday")


def _unambiguous_epoch(wall):
    """Round-trip local wall time; skip DST gaps and repeated clock times."""
    matches=set()
    for fold in (0,1):
        try:
            stamp=wall.replace(fold=fold).timestamp()
            if datetime.fromtimestamp(stamp)==wall:
                matches.add(stamp)
        except (OSError,ValueError,OverflowError):
            continue
    return next(iter(matches)) if len(matches)==1 else None


def _day_type(wall):
    return "weekend" if wall.weekday()>=5 else "weekday"


def comparable_windows(now):
    """Same local clock, entire 15-min window; no mixed weekend/workday baseline."""
    now=int(now)
    end=datetime.fromtimestamp(now)
    start=datetime.fromtimestamp(now-900)
    context={"local_weekday":WEEKDAYS[end.weekday()],"local_time":end.strftime("%H:%M"),
             "local_timezone":time.strftime("%Z",time.localtime(now)),
             "day_type":_day_type(end)}
    same_weekday=[]
    same_daytype=[]
    if (_unambiguous_epoch(end)!=now or _unambiguous_epoch(start)!=now-900
            or end-start!=timedelta(seconds=900)):
        return context,same_weekday,same_daytype
    day_types=(_day_type(start),_day_type(end))
    for day in range(1,7*PATTERN_WEEKDAY_WEEKS+1):
        if day%7 and day>PATTERN_DAYTYPE_DAYS:
            continue
        past_end=end-timedelta(days=day)
        past_start=start-timedelta(days=day)
        if (_day_type(past_start),_day_type(past_end))!=day_types:
            continue
        epoch=_unambiguous_epoch(past_end)
        first=_unambiguous_epoch(past_start)
        if epoch is None or first is None or epoch-first!=900:
            continue
        if day%7==0:
            same_weekday.append(epoch)
        if day<=PATTERN_DAYTYPE_DAYS:
            same_daytype.append(epoch)
    return context,same_weekday,same_daytype


def calendar_event(wall):
    """Common calendar occasions, not a country-specific legal holiday list."""
    fixed={(1,1):"New Year's Day",(5,1):"1 May",(12,24):"Christmas Eve",
           (12,25):"Christmas Day",(12,26):"26 December",(12,31):"New Year's Eve"}
    if (wall.month,wall.day) in fixed:
        return fixed[(wall.month,wall.day)]
    # Gregorian Western Easter (Meeus/Jones/Butcher). Calendar context only;
    # neither public-holiday status nor reduced traffic is assumed worldwide.
    year=wall.year
    a=year%19
    b,c=divmod(year,100)
    d,e=divmod(b,4)
    f=(b+8)//25
    g=(b-f+1)//3
    h=(19*a+b-d-g+15)%30
    i,k=divmod(c,4)
    l=(32+2*e+2*i-h-k)%7
    m=(a+11*h+22*l)//451
    month,day=divmod(h+l-7*m+114,31)
    easter=datetime(year,month,day+1).date()
    return {-2:"Good Friday",0:"Easter Sunday",1:"Easter Monday",39:"Ascension Day",
            49:"Pentecost Sunday",50:"Pentecost Monday"}.get((wall.date()-easter).days)


def adsb_comparable_windows(now, windows=None):
    """Keep marked calendar windows out of ordinary ADS-B history."""
    context,weekday,daytype=windows if windows is not None else comparable_windows(now)
    def occasion(end):
        return calendar_event(datetime.fromtimestamp(end)) or calendar_event(datetime.fromtimestamp(end-900))
    # Reception history is retained for 90 days, so a yearly holiday has no
    # supported annual reference. Retain the ordinary-day comparator and
    # label the occasion; only measured RF + traffic evidence can reclassify.
    return (dict(context,calendar_context=occasion(now)),
            [stamp for stamp in weekday if not occasion(stamp)],
            [stamp for stamp in daytype if not occasion(stamp)])


def adsb_traffic_window(db,end):
    """Paired 15-minute metrics from the same valid, active samples."""
    rows=db.execute("SELECT adsb_on,adsb_rate,adsb_targets,adsb_range FROM samples WHERE ts>? AND ts<=?",
                    (end-900,end)).fetchall()
    if not 10<=len(rows)<=20 or any(row[0]!=1 for row in rows):
        return None
    def number(value,upper):
        return type(value) in (int,float) and math.isfinite(value) and 0<value<=upper
    # Actual zero reception is not quiet-traffic evidence. A few absent
    # range/position measurements are tolerated, but never measured zero flow.
    if any(row[1]==0 or row[2]==0 for row in rows):
        return None
    valid=[(rate,targets,reach) for _,rate,targets,reach in rows
           if number(rate,1e12) and number(targets,1e6) and number(reach,500)]
    if len(valid)<10 or len(valid)<len(rows)*.8:
        return None
    rates,targets,ranges=zip(*valid)
    return {"rate":statistics.mean(rates),"targets":statistics.mean(targets),
            "yield":sum(rates)/sum(targets),"range_nm":statistics.mean(ranges)}


def adsb_traffic_evidence(db,now,windows):
    """Joint historical medians; never divide unrelated sample windows."""
    current=adsb_traffic_window(db,now)
    if current is None:
        return None
    _,weekday,daytype=windows
    cache={}
    def values(epochs):
        found=[]
        for stamp in epochs:
            if stamp not in cache:
                cache[stamp]=adsb_traffic_window(db,stamp)
            if cache[stamp] is not None:
                found.append(cache[stamp])
        return found
    prior=values(weekday)
    mode="same_weekday"
    if len(prior)<PATTERN_MIN_DAYS:
        prior=values(daytype)
        mode="same_daytype"
    if len(prior)<PATTERN_MIN_DAYS:
        return None
    baseline={key:statistics.median(row[key] for row in prior) for key in current}
    return {"current":current,"baseline":baseline,"prior_days":len(prior),"baseline_mode":mode}


def classify_adsb_traffic(checks):
    """Downgrade only corroborated low received traffic, never a technical rule."""
    rate=checks.get("adsb_rate",{})
    density=checks.get("adsb_density",{})
    evidence=rate.get("traffic_evidence")
    if (rate.get("state") not in ("bad","hold") or density.get("state")!="bad"
            or (density.get("change_pct") or 0)>=0 or not evidence):
        return checks
    latest=rate.get("latest_sample") or {}
    if latest.get("state")!="receiving" or not (latest.get("rate") or 0)>0:
        return checks
    # Positive fresh native diagnostics are required. No known or missing
    # service/USB/sample/drop evidence can lower a warning.
    if any(checks.get(key,{}).get("state")!="ok"
           for key in ("analytics","adsb_service","usb_identity","adsb_samples","adsb_drops")):
        return checks
    samples=checks["adsb_samples"]
    if not (samples.get("samples_processed") or 0)>0 or not (samples.get("messages") or 0)>0:
        return checks
    fields=checks.get("adsb_fields",{})
    # Low traffic can leave fewer than ten comparable field reports. Accept
    # fresh small samples only with positive evidence and no outliers; missing,
    # repeated or suspicious fields do not grant an exception.
    if fields.get("state")!="ok" and not (
            fields.get("state")=="unknown" and fields.get("snapshot_epoch") is not None
            and 3<=fields.get("comparable_count",0)<10 and fields.get("outside_count")==0):
        return checks
    current,base=evidence["current"],evidence["baseline"]
    target_ratio=current["targets"]/base["targets"]
    yield_ratio=current["yield"]/base["yield"]
    range_ratio=current["range_nm"]/base["range_nm"]
    # Conservative guard: a proportional count/rate decline, at least a few
    # received aircraft, and a comparable observed RF range. These are local
    # samples and cannot establish total traffic or prove healthy hardware.
    if not (base["targets"]>=10 and base["range_nm"]>=20 and current["targets"]>=3
            and base["targets"]-current["targets"]>=10 and target_ratio<=.5
            and current["rate"]/base["rate"]<=.6 and .75<=yield_ratio<=1.5
            and range_ratio>=.8):
        return checks
    holiday=rate.get("calendar_context")
    summary=("Likely quieter received air traffic"+(" · "+holiday+" calendar context" if holiday else "")
             +". Message yield and observed range remain comparable; raw flow and drop checks normal. Cause not verified.")
    detail=(f"{summary} Paired 15-min means: {current['targets']:.1f} vs {base['targets']:.1f} aircraft, "
            f"{current['rate']:.2f} vs {base['rate']:.2f} msg/s, "
            f"{current['yield']:.2f} vs {base['yield']:.2f} msg/s per received target, "
            f"observed range {current['range_nm']:.1f} vs {base['range_nm']:.1f} NM; "
            f"{evidence['prior_days']} comparable active days.")
    classified=dict(checks)
    for key in ("adsb_rate","adsb_density"):
        original=checks[key]
        classified[key]=dict(original,state="ok",raw_state=original["state"],
                             traffic_classification="reduced_traffic",traffic_summary=summary,
                             detail=detail+" Original comparison: "+original["detail"])
    return classified


def pattern_baseline(now, read_window, windows=None):
    """Deterministic adaptive median of valid active history, not LLM training."""
    context,weekday,daytype=windows if windows is not None else comparable_windows(now)
    cache={}
    def values(epochs):
        found=[]
        for epoch in epochs:
            if epoch not in cache:
                cache[epoch]=read_window(epoch)
            if cache[epoch] is not None:
                found.append(cache[epoch])
        return found
    preferred=values(weekday)
    mode="same_weekday"
    prior=preferred
    if len(preferred)<PATTERN_MIN_DAYS:
        prior=values(daytype)
        mode="same_daytype"
    sufficient=len(prior)>=PATTERN_MIN_DAYS
    meta=dict(context,baseline_mode=mode if sufficient else "insufficient",
              prior_days=len(prior),same_weekday_days=len(preferred),
              min_prior_days=PATTERN_MIN_DAYS,
              baseline_min=round(min(prior),2) if sufficient else None,
              baseline_max=round(max(prior),2) if sufficient else None)
    if not sufficient:
        return None,meta
    return statistics.median(prior),meta


def pattern_label(meta):
    suffix=("; "+meta["calendar_context"]+" calendar context, ordinary-day reference"
            if meta.get("calendar_context") else "")
    if meta["baseline_mode"]=="same_weekday":
        return f"{meta['local_weekday']} at {meta['local_time']} local; {meta['prior_days']} comparable days / up to 8 weeks"+suffix
    if meta["baseline_mode"]=="same_daytype":
        return f"{meta['day_type']} at {meta['local_time']} local; {meta['prior_days']} comparable days / prior 28 days"+suffix
    return f"{meta['day_type']} at {meta['local_time']} local; {meta['prior_days']}/3 required; {meta['same_weekday_days']} same-weekday days"+suffix


def density_check(db, now, service="ais", *, windows=None):
    window=density_window_stats(db,now,service)
    current=window["mean"]
    baseline,meta=pattern_baseline(now,lambda end:density_window(db,end,service),windows)
    meta.update(window_samples=window["count"],active_samples=window["active"],valid_samples=window["valid"])
    label="AIS" if service=="ais" else "ADS-B"
    if current is None or baseline is None:
        detail=f"Comparable active {label} target windows: {pattern_label(meta)}; current {'available' if current is not None else 'unavailable'}"
        if current is None:
            detail+=f"; current 15-min window: {window['count']} samples, {window['active']} active, {window['valid']} valid (need 10-20 samples, continuously active, >=10 and >=80% valid)"
        return result("unknown",detail,current=current,baseline=baseline,**meta)
    if baseline<10:
        return result("unknown",f"Baseline below 10 simultaneous {label} targets; {pattern_label(meta)}",current=current,baseline=baseline,**meta)
    ratio=current/baseline
    delta=current-baseline
    # Require both a substantial absolute and relative change.
    bad=abs(delta)>=10 and (ratio<=.5 or ratio>=2)
    normal=.7<=ratio<=1.5 or abs(delta)<5
    return result("bad" if bad else "ok" if normal else "hold",
                  f"15-min mean {current:.1f} simultaneous targets; baseline {baseline:.1f} ({pattern_label(meta)}); {100*(ratio-1):+.1f}%",
                  current=current,baseline=baseline,change_pct=round(100*(ratio-1),1),**meta)


def history_checks(root, now):
    checks={key:result("unknown","Reception history unavailable") for key in ("analytics","ais_rate","adsb_rate","ais_density","adsb_density")}
    path=root/reception.SOURCE
    if not path.is_file():
        return checks
    deadline=time.monotonic()+1
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=.3)) as db:
            db.execute("PRAGMA query_only=ON")
            db.set_progress_handler(lambda:int(time.monotonic()>=deadline),1000)
            db.execute("BEGIN")
            newest=db.execute("SELECT MAX(ts) FROM samples WHERE ts<=?",(now,)).fetchone()[0]
            if newest is None:
                return checks
            age=now-newest
            checks["analytics"]=result("bad" if age>180 else "ok",f"Latest sample age: {int(age)} s")
            cols={r[1] for r in db.execute("PRAGMA table_info(samples)")}
            windows=comparable_windows(now) if age<=180 else None
            adsb_windows=adsb_comparable_windows(now,windows) if windows is not None else None
            if age<=180 and {"ais_on","ais_fresh"}<=cols:
                checks["ais_density"]=density_check(db,now,windows=windows)
            elif age>180:
                checks["ais_density"]=result("unknown","Reception history is stale")
            if age<=180 and {"adsb_on","adsb_targets"}<=cols:
                checks["adsb_density"]=density_check(db,now,"adsb",windows=adsb_windows)
            elif age>180:
                checks["adsb_density"]=result("unknown","Reception history is stale")
            for service in ("ais","adsb"):
                key=service+"_rate"
                required={service+"_on",key}|({"ais_fresh"} if service=="ais" else set())
                if not required<=cols:
                    checks[key]=result("unknown","Reception sample columns unavailable")
                    continue
                sample=latest_rate(db,service,now)
                if age>180:
                    checks[key]=result("unknown","Reception history is stale",latest_sample=sample)
                    continue
                window=window_stats(db,service,now)
                current=window["mean"]
                baseline,pattern=pattern_baseline(now,lambda end:rate_window(db,service,end),adsb_windows if service=="adsb" else windows)
                meta={"latest_sample":sample,"current":current,**pattern,
                      "window_samples":window["count"],"active_samples":window["active"],"valid_samples":window["valid"]}
                if current is None or baseline is None:
                    reasons=[]
                    if current is None:
                        if not 10<=window["count"]<=20:
                            reasons.append(f"Current window: {window['count']} samples (need 10-20)")
                        if window["active"]!=window["count"]:
                            reasons.append(f"Decoder not continuously active ({window['active']}/{window['count']} active)")
                        if window["valid"]<10 or window["valid"]<window["count"]*.8:
                            reasons.append(f"Only {window['valid']} valid rate samples (need >=10 and >=80%)")
                    reasons.append("Historical pattern: "+pattern_label(pattern))
                    checks[key]=result("unknown","; ".join(reasons),baseline=baseline,**meta)
                    continue
                if baseline<1:
                    checks[key]=result("unknown","Baseline below 1 message/sec; "+pattern_label(pattern),baseline=baseline,**meta)
                    continue
                ratio=current/baseline
                detail=f"15-min mean {current:.2f} msg/s; baseline {baseline:.2f} msg/s ({pattern_label(pattern)}); {100*(ratio-1):+.1f}%"
                # Hysteresis remains unchanged: warning <=40%; clear >=60%.
                checks[key]=result("bad" if ratio<=.4 else "ok" if ratio>=.6 else "hold",detail,baseline=baseline,change_pct=round(100*(ratio-1),1),**meta)
            if (adsb_windows is not None and {"adsb_on","adsb_rate","adsb_targets","adsb_range"}<=cols
                    and checks["adsb_rate"]["state"] in ("bad","hold")
                    and checks["adsb_density"]["state"]=="bad"
                    and (checks["adsb_density"].get("change_pct") or 0)<0):
                paired=adsb_traffic_evidence(db,now,adsb_windows)
                if paired is not None:
                    checks["adsb_rate"]["traffic_evidence"]=paired
    except (OSError,sqlite3.Error,ValueError,TypeError):
        return checks
    return checks


# Keep only clearly categorized ordinary cargo/passenger traffic for movement
# observations. Only bounded ordinary-vessel evidence is stored locally for navigation alerts; no coordinates or tracks in alert persistence.
MOTION_PROFILES=frozenset({"cargo","container","tanker","chemical_tanker","powder_tanker","gas_tanker",
                          "passenger","ferry","cruise","convoy_cargo","convoy_tanker","watertaxi","amphibious"})
PASSENGER_SERVICES=frozenset({"passenger","ferry","watertaxi"})
PASSENGER_LABELS={"passenger":"Passenger / Waterbus","ferry":"Ferry","watertaxi":"Water taxi"}
TRAFFIC_PEER_PROFILES=MOTION_PROFILES|{"tug","catamaran"}
MOTION_MAX_AGE=60
MOTION_EVENT_SECONDS=600

# Operator-reviewed Rotterdam tour/event fleet (MMSI, not name patterns).
# Names are normalized for AIS spacing, punctuation and MPS prefixes.
# This is a behavioural classification only; map rendering and speed-drop
# eligibility keep their existing AIS profiles. Amphibious buses and water
# taxis have separate policies. Never infer a tour from AIS passenger type.
SIGHTSEEING_FLEET={
    # Koninklijke Spido
    "244138490":("PRINSESAMALIA",), "244710118":("JAMESCOOK",),
    "244650879":("ABELTASMAN",), "244710114":("MARCOPOLO",),
    "244750111":("HENRYHUDSON","PORTLANTISFERRY"), "244710137":("OSTARA",),
    # River Cruise Rotterdam, tenders and the Pannenkoekenboot
    "244740334":("NEHALENNIA",), "244690405":("BRANDARIS",),
    "244710890":("LIZA",), "244615283":("PANNENKOEKENBOOTII","PANNENKOEKENBOOT2"),
    "244830655":("TENDER15",), "244820053":("TENDER16",),
    "244830654":("TENDER17",), "244820054":("TENDER18",),
    # Historic museum vessels
    "244710457":("DOCKYARDV","DOCKYARD5"), "244710450":("HAVENDIENST2",),
    "244710451":("HAVENDIENST20",), "244710454":("VOLHARDING1","VOLHARDINGI"),
    # Event / charter vessels that also offer round trips
    "244660875":("DEMAJESTEIT",), "244700431":("BOOT3","PARTYBOOT3"),
    "244740616":("BREEVEERTIEN",), "244690612":("SMARAGD1","SMARAGDI"),
    "244690611":("SMARAGD2","SMARAGDII"), "244710703":("GEMINI","GEMINI1","GEMINII"),
    "244710702":("GEMINI2","GEMINIII"), "244041538":("PARELVANDEMAAS",),
    "244750117":("THALASSA",), "244870815":("Z8","ZILVERMEEUWZ8"),
    "244373443":("Z9","ZILVERMEEUWZ9"),
}
SIGHTSEEING_MUSEUM=frozenset({"244710457","244710450","244710451","244710454"})
SIGHTSEEING_PROFILES=frozenset({"passenger","ferry","cruise","catamaran","vessel","pleasure"})
SIGHTSEEING_LABEL="Sightseeing / Tour vessel"


def sightseeing_identity(ident,name,profile):
    known=SIGHTSEEING_FLEET.get(ident)
    if known is None or not (profile in SIGHTSEEING_PROFILES or
            ident in SIGHTSEEING_MUSEUM and profile in ("tug","workboat","port_service")):
        return False
    label=re.sub(r"[^A-Z0-9]","",str(name or "").upper()).removeprefix("MPS")
    # MMSI is sufficient if no static name is available, but a conflicting
    # name or explicit incompatible service/cargo profile defeats the hint.
    return label in ("",ident,*known)


def sightseeing_track(ident,points):
    return bool(points) and all(len(p)>7 and sightseeing_identity(ident,p[5],p[7]) for p in points)


# Regional inland crossing ferries; identity is context, never a whitelist.
# Former/reserve vessels remain identifiable, not asserted to be in service.
CROSSING_FERRY_FLEET={
    "244191618":("BLANKENBURG",), "244615634":("JORINA",),
    "244972020":("STAELDIEP",), "244750694":("VEERWEL",),
    "244740452":("THEQUEENJACQUELINE",), "244750424":("AQUAFERRO",),
    "244660501":("RHOONSCHEVEER",), "244780549":("PUTTER",),
    "244650974":("STANTONIUS",), "244690672":("CHRISTINA",),
    "244660890":("DRECHTSTEDEN2","DRECHTSTEDENII"), "244740887":("KINDERDIJK",),
    "244030699":("VICEVERSA",), "244810665":("ESMERALDA",),
    "244070253":("STADSCHOONHOVEN",), "244130927":("ZILVERSTAD",),
    "244024762":("VEGOMOV","VEGOMO5"), "244183122":("DEBIESBOSCH",),
    "244032344":("ALTENAVI","ALTENA6"), "244750274":("GORINCHEMVI","GORINCHEM6"),
    "244750563":("GORINCHEMXI","GORINCHEM11"), "244393464":("GORINCHEMXII","GORINCHEM12"),
    "244830746":("MRDSTRIKER",), "244750693":("MRDTRANSFER",),
}
CROSSING_FERRY_LABEL="Inland crossing ferry"


def crossing_ferry_identity(vessel,profile):
    ident=vessel["id"]
    length=vessel.get("length_m")
    kind=vessel.get("shiptype")
    if (profile not in ("ferry","passenger","catamaran","vessel","pleasure")
            or length is not None and length>80
            or kind is not None and (70<=kind<=89 or kind in (30,31,32,33,34,35,51,52,55,58))):
        return False
    known=CROSSING_FERRY_FLEET.get(ident)
    if known is not None:
        label=re.sub(r"[^A-Z0-9]","",str(vessel.get("name") or "").upper()).removeprefix("MPS")
        return label in ("",ident,*known)
    # Only the explicit inland ferry code, never just AIS passenger type,
    # name patterns or an inferred map hull. Exclude known tour identities.
    return (ident not in SIGHTSEEING_FLEET and profile=="ferry"
            and vessel.get("inland_type_code")==8441)


def crossing_ferry(point):
    return len(point)>9 and point[9] is True


def ferry_track(*points):
    return bool(points) and all(crossing_ferry(p) for p in points)


def motion_observations(payload, now, *, navigation=False, traffic_context=False):
    from core import traffic_map, receiver_monitor
    from core.local_ai_maritime import finite, MAX_INPUT
    rows=receiver_monitor._extract_list(payload,("ships","vessels","targets","data"))
    if not (isinstance(payload,list) or isinstance(payload,dict) and
            (bool(rows) or any(isinstance(payload.get(k),(list,dict)) for k in ("ships","vessels","targets","data")))):
        return None
    if len(rows)>MAX_INPUT:
        return None
    selected={}
    for row in rows:
        ident=receiver_monitor._valid_mmsi(row.get("mmsi"))
        age=receiver_monitor._first_number(row,("last_signal","last_signal_seconds","age"))
        if not ident or age is None or not 0<=age<=MOTION_MAX_AGE or finite(row.get("validated"))!=1:
            continue
        if ident not in selected or age<selected[ident][0]:
            selected[ident]=(age,row)
    if len(selected)>traffic_map.MAX_TARGETS:
        return None
    observations={}
    for vessel in traffic_map.vessels([row for _,row in selected.values()]):
        ident=vessel["id"]
        speed=vessel.get("speed_knots")
        profile=vessel.get("render_profile")
        # A reported fast catamaran is not necessarily a passenger service.
        # Recognize the explicit Waterbus name as well as AIS passenger types.
        if profile=="catamaran" and str(vessel.get("name") or "").upper().startswith("WATERBUS "):
            profile="passenger"
        profiles=TRAFFIC_PEER_PROFILES if navigation and traffic_context else MOTION_PROFILES
        # Admit known museum/charter craft to navigation monitoring even
        # if their ordinary map profile is normally context-only. Speed
        # observations still require the pre-existing MOTION_PROFILES.
        tour_navigation=navigation and sightseeing_identity(ident,vessel.get("name"),profile)
        is_ferry=crossing_ferry_identity(vessel,profile)
        if ((profile not in profiles and not tour_navigation and not (navigation and is_ferry)) or vessel.get("shipclass") in (9,10,11,12)
                or vessel.get("shiptype") in (35,51,55,8442) or vessel.get("validation_state")!="verified"
                or vessel.get("is_offshore_structure") or ident.startswith("99") or speed is None
                or (vessel["lat"]==0 and vessel["lon"]==0)):
            continue
        stamp=now-selected[ident][0]
        if navigation:
            # COG only: true heading is not a substitute. Report age is the
            # feed's last-signal estimate, not guaranteed position-field age.
            raw=selected[ident][1]
            course=next((v for key in ("cog","course") if (v:=finite(raw.get(key))) is not None),None)
            if course is not None and not 0<=course<360:
                course=None
            name=str(vessel.get("name") or "")
            name=" ".join("".join(c for c in name if 32<=ord(c)<=126).split())[:40]
            heading=finite(raw.get("heading"))
            if heading is not None and not 0<=heading<360:
                heading=None
            # Never reuse illustrative 3D hull dimensions. Only all four
            # directly reported AIS antenna offsets and true heading qualify.
            dims=tuple(finite(raw.get(k)) for k in ("to_bow","to_stern","to_port","to_starboard"))
            if (heading is None or any(v is None or v<0 for v in dims)
                    or not 5<=dims[0]+dims[1]<=450 or not 2<=dims[2]+dims[3]<=90):
                dims=None
            observations[ident]=(stamp,speed,course,vessel["lat"],vessel["lon"],name if name!=ident else "",heading,profile,dims)
            if is_ferry:
                observations[ident]+=(True,)
        else:
            observations[ident]=(stamp,speed)
    return observations


def passenger_service(point):
    return len(point)>7 and point[7] in PASSENGER_SERVICES


STOP_KINDS = frozenset({"Ferry terminal", "Berth"})

def terminal_approach(underway, first_low, geography):
    """Only a measured approach to a mapped terminal or berth, never a location whitelist."""
    if not geography or not passenger_service(underway) or not passenger_service(first_low) or underway[7]!=first_low[7]:
        return False
    terminal=geography.near(first_low, STOP_KINDS)
    if not terminal or terminal["distance_m"]>75:
        return False
    distance,bad=navigation_interval(underway,first_low)
    implied=distance*3600/(1.852*(first_low[0]-underway[0]))
    return not bad and .025<=distance<=.65 and implied<=2*underway[1]+2


def terminal_stop(first_low, point, geography):
    from core.local_ai_maritime import distance_km
    if not geography or not passenger_service(point) or first_low[7]!=point[7]:
        return False
    first=geography.near(first_low, STOP_KINDS)
    last=geography.near(point, STOP_KINDS)
    return (first is not None and last is not None
            and first["kind"]==last["kind"] and first["kind"] in STOP_KINDS
            and first["name"]==last["name"] and max(first["distance_m"],last["distance_m"])<=75
            and distance_km(first_low[3],first_low[4],point[3],point[4])<=.04)


def stable_stop(first, point):
    from core.local_ai_maritime import distance_km
    return (len(first)>7 and len(point)>7 and first[7]==point[7]
            and distance_km(first[3],first[4],point[3],point[4])<=.04)


def water_taxi_observed(*points):
    """Use the verified map profile, not a second vessel-name heuristic."""
    return any(len(p)>7 and p[7]=="watertaxi" for p in points)


def taxi_stop_candidate(old, point):
    """Recognized water taxis can turn or report unchanged COG while docking.

    Require plausible displacement, then let motion_check confirm three
    distinct low-speed reports with stable positions. Course alignment and
    a mapped berth are not required for this informational observation.
    """
    if not (len(old)>7 and len(point)>7 and old[7]==point[7]=="watertaxi"):
        return False
    # Called after validation of the 5–150 second report interval.
    distance,bad=navigation_interval(old,point)
    implied=distance*3600/(1.852*(point[0]-old[0]))
    return not bad and implied<=2*old[1]+2


def ship_pattern_identity(points,name,profile):
    # A portable approval must never mask a conflicting static identity
    # or mixed vessel profile anywhere in the observed manoeuvre.
    return bool(name) and all(len(p)>7 and p[7]==profile and
                              (not p[5] or p[5].casefold()==name.casefold()) for p in points)


def motion_check(previous, pending, observations, now, geography=None, reviewed=None, approved=None, areas=None, traffic_history=None, ferry_routes=None):
    """Compare measured report intervals, not an assumed instantaneous braking event."""
    if not observations:
        return result("unknown","No eligible fresh commercial AIS speed observations"),{},{}
    next_pending={}
    comparable=confirmed=waiting=0
    examples,info,known=[],[],[]
    counts={"possible_passenger_stop":0,"water_taxi_stop":0,"water_taxi_speed_drop":0,"speed_drop_long_interval":0,
            "amphibious_land":0,"amphibious_transition":0,"amphibious_speed_drop":0,
            "ferry_berth_stop":0,"ferry_waiting":0}
    area_budget=hazards.WorkBudget(hazards.MAP_AREA_WORK)
    matched=0
    for ident,point in observations.items():
        stamp,speed=point[:2]
        old=previous.get(ident)
        candidate=pending.get(ident)
        if old is None or not 5<=stamp-old[0]<=150:
            if old is not None and 0<=stamp-old[0]<5 and candidate and now-candidate[0]<=MOTION_EVENT_SECONDS:
                next_pending[ident]=candidate
                waiting+=1
            continue
        comparable+=1
        if speed>.5:
            continue
        if candidate and now-candidate[0]<=MOTION_EVENT_SECONDS:
            first,count,underway,first_low,context,taxi_seen,amphibious_points,ship_points=candidate
            ship_points=ship_points+(point,)
            if amphibious_points and len(point)>7 and point[7]=="amphibious":
                amphibious_points=amphibious_points+(point,)
            else:
                amphibious_points=()
            # Retain recognition within this same-MMSI drop episode even if
            # subsequent AIS reports lose or change their static ship profile.
            taxi_seen=taxi_seen or water_taxi_observed(old,point)
            count=min(3,count+1)
            if context=="possible_passenger_stop" and not terminal_stop(first_low,point,geography):
                # An incomplete berth match must not invalidate an otherwise
                # stable taxi stop. Do not recover a previously unstable stop.
                context="water_taxi_stop" if taxi_stop_candidate(underway,first_low) and stable_stop(first_low,point) else None
            if context=="water_taxi_stop" and not stable_stop(first_low,point):
                context=None
        elif old[1]>=6:
            first,count,underway,first_low=stamp,1,old,point
            taxi_seen=water_taxi_observed(old,point)
            amphibious_points=(old,point) if all(len(p)>7 and p[7]=="amphibious" for p in (old,point)) else ()
            ship_points=(old,point)
            context=None
            if terminal_approach(old,point,geography):
                context="possible_passenger_stop"
            elif taxi_stop_candidate(old,point):
                context="water_taxi_stop"
        else:
            continue
        if reviewed and ("ais_motion",ident,int(underway[0])) in reviewed:
            continue
        next_pending[ident]=(first,count,underway,first_low,context,taxi_seen,amphibious_points,ship_points)
        if count<3 or stamp-first<90:
            waiting+=1
            continue
        elapsed=first_low[0]-underway[0]
        rate=(underway[1]-first_low[1])/elapsed
        reduction=(1-speed/underway[1])*100
        detail=(f"SOG {underway[1]:.1f} -> {first_low[1]:.1f} -> {speed:.1f} kn; "
                f"speed reduction {reduction:.1f}%; {elapsed:.0f} s between reports, {rate:.2f} kn/s average")
        evidence=local_vessel_evidence(ident,underway,point,detail)
        if not evidence["name"]:
            evidence["name"]=next((p[5] for p in (first_low,underway) if len(p)>5 and p[5]),None)
        road_context=hazards.amphibious_context(amphibious_points,areas,area_budget)
        ferry_detail=None
        stop_points=[p for p in (traffic_history or {}).get(ident,()) if first_low[0]<=p[0]<=point[0]]
        if (ferry_track(underway,first_low,point) and stable_stop(first_low,point)
                and all(crossing_ferry(p) and p[1]<=.5 and stable_stop(first_low,p) for p in stop_points)
                and underway[2] is not None and TrafficContext.aligned_leg(underway,first_low,underway[2])):
            near=ferry_terminal(first_low,geography,ferry_routes,ident,underway[0])
            if near and ferry_terminal(point,geography,ferry_routes,ident,underway[0])==near:
                context="ferry_berth_stop"
                ferry_detail="stable stop near "+near
            elif traffic_history:
                ferry_detail=ferry_waiting(ident,underway,first_low,point,traffic_history)
                if ferry_detail:
                    context="ferry_waiting"
        if road_context:
            context=road_context
            evidence["measurement"]=(detail+"; "+hazards.amphibious_detail(context))[:200]
        elif amphibious_points:
            # All reports in this same-vessel drop retain the verified
            # amphibious profile. A speed drop alone is informational; do
            # not invent land/water geometry when the map cannot prove it.
            context="amphibious_speed_drop"
            evidence["measurement"]=(detail+"; amphibious vehicle speed change only; land/water context unconfirmed")[:200]
        elif ferry_detail:
            evidence["measurement"]=(detail+"; "+ferry_detail)[:200]
        elif context=="possible_passenger_stop":
            terminal=geography.near(point,STOP_KINDS)
            evidence["measurement"]=(detail+f"; mapped {terminal['kind'].lower()} ({terminal['distance_m']} m)")[:200]
        elif context=="water_taxi_stop":
            evidence["measurement"]=(detail+"; plausible displacement and stable water taxi stop")[:200]
        elif taxi_seen:
            # Speed change alone is informational for recognized water taxis.
            # Geometry can describe a possible stop, but must never gate
            # this policy. Independent navigation/hazard checks still run.
            context="water_taxi_speed_drop"
            evidence["measurement"]=(detail+"; water taxi speed change only; stop context unconfirmed")[:200]
        elif rate<.06:
            # Sparse observations cannot demonstrate abrupt braking. Keep the
            # measured drop visible as information, not a confirmed anomaly.
            context="speed_drop_long_interval"
        if context:
            counts[context]+=1
            if len(info)<LOCAL_VESSEL_LIMIT:
                item=dict(evidence,classification=context)
                if road_context or context=="amphibious_speed_drop":
                    item["service_type"]="Amphibious vehicle"
                elif context in ("ferry_berth_stop","ferry_waiting"):
                    item["service_type"]=CROSSING_FERRY_LABEL
                elif taxi_seen:
                    item["service_type"]=PASSENGER_LABELS["watertaxi"]
                elif passenger_service(point):
                    item["service_type"]=PASSENGER_LABELS[point[7]]
                info.append(item)
            continue
        # The retained sample uses a coarse cell, observed duration and
        # approach course, not an exact location or track. No cross-vessel
        # speed-drop approvals, and no learning from insufficient evidence.
        if (len(underway)>7 and len(point)>7 and underway[7]==first_low[7]==point[7]
                and underway[2] is not None and stable_stop(first_low,point)):
            distance,bad=navigation_interval(underway,first_low)
            if not bad and distance<=.75:
                evidence["manoeuvre_sample"]=dict(manoeuvre_sample(first_low,0,underway[1]),drop_seconds=round(elapsed))
                evidence["manoeuvre_approach_cog"]=round(underway[2])%360
                if approved:
                    sample=learning.sample_for(evidence)
                    count,source=approved.match(ident,evidence["name"],"ais_motion",sample,
                        ship_allowed=ship_pattern_identity((*ship_points,*stop_points),evidence["name"],sample["profile"]))
                    if learning.is_match(count,source):
                        matched+=1
                        if len(known)<LOCAL_VESSEL_LIMIT:
                            known.append(dict(evidence,approval_count=count,learning_source=source))
                        continue
        confirmed+=1
        if len(examples)<LOCAL_VESSEL_LIMIT:
            examples.append(evidence)
    if confirmed:
        check=result("bad",f"{confirmed} ordinary commercial vessel(s) reported a drop from >=6 kn to <=0.5 kn, confirmed by three distinct fresh reports and report-interval threshold. Manoeuvres or AIS errors may explain this.",
                     confirmed_count=confirmed,pending_count=waiting,local_vessels=examples,local_vessels_omitted=confirmed-len(examples))
    elif waiting:
        check=result("hold",f"{waiting} possible reported speed drop(s); awaiting fresh same-vessel confirmation",pending_count=waiting)
    elif comparable:
        check=result("ok",f"{comparable} comparable fresh commercial vessel reports; no confirmed abrupt speed drop in the recent observation window")
    else:
        check=result("unknown","Waiting for distinct fresh speed reports from the same vessels")
    if comparable or matched:
        check.update(manoeuvre_counts=counts,manoeuvre_examples=info,known_count=matched,known_examples=known)
        if sum(counts.values()) or matched:
            check["detail"]+=f"; {sum(counts.values())} informational speed drop(s), {matched} operator-approved match(es) (information only, not verified normal or safe)"
    return check,observations,next_pending


NAV_RULES=("ais_course","ais_loop","ais_consistency")
VESSEL_EVIDENCE_RULES=("ais_motion",*NAV_RULES,*hazards.RULES)
NAV_WINDOW_SECONDS=1200
NAV_MAX_POINTS=24
NAV_MAX_TRACKS=2000
NAV_EVENT_SECONDS=600


def course_delta(a,b):
    """Signed shortest angular difference, including 359/0 wrap."""
    return (b-a+180)%360-180


def navigation_interval(a,b):
    from core.local_ai_maritime import distance_km
    dt=b[0]-a[0]
    distance=distance_km(a[3],a[4],b[3],b[4])
    implied=distance*3600/(1.852*dt)
    # Large disagreement with BOTH reported speeds; not proof of bad RF or
    # spoofing. Field ages may differ in the compact AIS feed.
    conflict=implied>70 and implied>3*max(a[1],b[1])+20
    return distance,conflict


# Conservative first-stage context. This is not a port map or an inference
# of the master's intention. Keep the existing warning for unknown context.
MANOEUVRE_MAX_SPEED=6.0
MANOEUVRE_CONTEXT_SECONDS=300


def reported_heading(point):
    from core.local_ai_maritime import finite
    value=finite(point[6]) if len(point)>6 else None
    return value if value is not None and 0<=value<360 else None


def position_bearing(a,b):
    """Initial bearing from two distinct reported positions, not hull heading."""
    lat1,lat2=math.radians(a[3]),math.radians(b[3])
    lon_delta=math.radians(b[4]-a[4])
    x=math.sin(lon_delta)*math.cos(lat2)
    y=math.cos(lat1)*math.sin(lat2)-math.sin(lat1)*math.cos(lat2)*math.cos(lon_delta)
    return math.degrees(math.atan2(x,y))%360


def course_context(points,index):
    """Return possible manoeuvre context, never a verified safe/normal label."""
    from core.local_ai_maritime import distance_km
    a,b,c=points[index:index+3]
    if max(p[1] for p in (a,b,c))>MANOEUVRE_MAX_SPEED:
        return None
    if abs(course_delta(position_bearing(b,c),c[2]))>35:
        return None
    hb,hc=reported_heading(b),reported_heading(c)
    if hb is not None and hc is not None and abs(course_delta(hb,hc))<=30:
        if all(abs(course_delta(h,p[2]))>=150 for h,p in ((hb,b),(hc,c))):
            return "possible_reverse"
    # Two distinct consecutive near-stationary reports preceding departure,
    # near the turn itself. No inference of a berth or port.
    for i in range(index-1,0,-1):
        first,last=points[i-1:i+1]
        if a[0]-first[0]>MANOEUVRE_CONTEXT_SECONDS:
            break
        if max(first[1],last[1])>.5:
            continue
        if distance_km(first[3],first[4],last[3],last[4])>.08:
            continue
        if all(distance_km(last[3],last[4],p[3],p[4])<=.5 for p in (a,b,c)):
            return "possible_departure"
    return None


def sightseeing_turn_approach(a,b):
    """Accept a sampled curved leg along the signed turn, not just its start COG."""
    bearing=position_bearing(a,b)
    turn=course_delta(a[2],b[2])
    offset=course_delta(a[2],bearing)
    # Choose the closest course within the reported turning arc; keep the
    # standard distance, speed and 35-degree alignment checks at its edges.
    lo,hi=sorted((0,turn))
    closest=max(lo,min(hi,offset))
    return TrafficContext.aligned_leg(a,b,(a[2]+closest)%360)


def mapped_passenger_turn(a,b,c,geography):
    if not geography or not all(passenger_service(p) and p[7]==a[7] for p in (a,b,c)):
        return None
    if max(p[1] for p in (a,b,c))>8 or not TrafficContext.aligned_leg(a,b,a[2]) or not TrafficContext.aligned_leg(b,c,c[2]):
        return None
    mapped=geography.near(b,STOP_KINDS|{"Turning point","Turning basin"})
    return mapped if mapped and mapped["distance_m"]<=75 else None


def passenger_slow_turn(a,b,c):
    """A fast passenger-service approach followed by a corroborated slow turn.
    No berth, intent, or safe operation is inferred; repeated hazards stay independent.
    """
    if not all(passenger_service(p) and p[7]==a[7] for p in (a,b,c)):
        return False
    if not (a[1]>=12 and 3<=min(b[1],c[1])<=max(b[1],c[1])<=8
            and max(b[1],c[1])<=.5*a[1] and abs(b[1]-c[1])<=3):
        return False
    # Position changes must agree with the reported approach and departure.
    return TrafficContext.aligned_leg(a,b,a[2]) and TrafficContext.aligned_leg(b,c,c[2])


# Spatial/time index of bounded, already-received AIS histories. Only used
# for passenger-service course candidates. No live projection, route planning,
# tracking beyond the existing window, or inference of collision risk.
class TrafficContext:
    def __init__(self, history):
        self.history=history
        self.index={}
        for ident,points in history.items():
            for point in points:
                if len(point)>7 and point[7] in TRAFFIC_PEER_PROFILES and point[1]>=2 and point[2] is not None:
                    key=(math.floor(point[0]/60),math.floor(point[3]*100),math.floor(point[4]*100))
                    self.index.setdefault(key,set()).add(ident)

    @staticmethod
    def aligned_leg(a,b,course):
        distance,bad=navigation_interval(a,b)
        implied=distance*3600/(1.852*(b[0]-a[0]))
        return (not bad and distance>=.02 and .4*min(a[1],b[1])<=implied<=2*max(a[1],b[1])+2
                and abs(course_delta(position_bearing(a,b),course))<=35)

    def avoidance(self, ident, a,b,c):
        from core.local_ai_maritime import distance_km
        if not all(passenger_service(p) and p[7]==a[7] for p in (a,b,c)):
            return None
        if not self.aligned_leg(a,b,a[2]) or not self.aligned_leg(b,c,c[2]):
            return None
        # The local grid is deliberately conservative near polar/antimeridian
        # boundaries; ambiguous or unavailable context leaves the warning on.
        if abs(b[3])>80 or abs(b[4])>179.95:
            return None
        t,y,x=math.floor(b[0]/60),math.floor(b[3]*100),math.floor(b[4]*100)
        width=math.ceil(.35/(1.11*math.cos(math.radians(b[3]))))+1
        nearby=set()
        for dt in (-1,0,1):
            for dy in (-1,0,1):
                for dx in range(-width,width+1):
                    nearby.update(self.index.get((t+dt,y+dy,x+dx),()))
        nearby.discard(ident)
        if len(nearby)>64:
            return None  # crowded/ambiguous observation; never relax the check
        for other in sorted(nearby):
            reports=[min(self.history[other],key=lambda p:abs(p[0]-q[0])) for q in (a,b,c)]
            if (any(abs(p[0]-q[0])>20 or len(p)<=7 or p[7] not in TRAFFIC_PEER_PROFILES
                    or p[1]<2 or p[2] is None for p,q in zip(reports,(a,b,c)))
                    or any(v[0]-u[0]<15 for u,v in zip(reports,reports[1:]))):
                continue
            pa,pb,pc=reports
            if (any(abs(course_delta(u[2],v[2]))>30 for u,v in zip(reports,reports[1:]))
                    or not self.aligned_leg(pa,pb,pa[2]) or not self.aligned_leg(pb,pc,pc[2])):
                continue
            da,db,dc=(distance_km(p[3],p[4],q[3],q[4]) for p,q in zip((a,b,c),reports))
            if not (.04<=db<=.35 and da<=1.0 and da-db>=.05 and dc-db>=.08):
                continue
            if (abs(course_delta(a[2],position_bearing(a,pa)))<=45
                    and abs(course_delta(c[2],position_bearing(b,pb)))>=80):
                return f"nearby moving AIS vessel: separation {da*1000:.0f} -> {db*1000:.0f} -> {dc*1000:.0f} m"
        return None


LOCAL_VESSEL_LIMIT=3
MANOEUVRE_FEEDBACK_RULES=("ais_motion","ais_course","ais_loop")
MANOEUVRE_GRID=200  # 0.005-degree cells; no exact location or track persisted.


def ferry_terminal(point,geography,routes,ident,before):
    if geography:
        mapped=geography.near(point,STOP_KINDS)
        if mapped and mapped["distance_m"]<=75:
            return f"mapped {mapped['kind'].lower()}: {mapped['name']}"
    if routes:
        return routes.near_endpoint(ident,point,before)
    return None


def ferry_turn(ident,a,b,c,geography,routes):
    if (not ferry_track(a,b,c) or max(p[1] for p in (a,b,c))>8
            or not TrafficContext.aligned_leg(a,b,a[2]) or not TrafficContext.aligned_leg(b,c,c[2])):
        return None,None
    headings=[reported_heading(p) for p in (a,b,c)]
    # A two-ended ferry can reverse the ground course without rotating.
    # Require actual heading reports and consistent measured ground legs.
    if (all(h is not None for h in headings)
            and max(abs(course_delta(headings[0],h)) for h in headings[1:])<=25
            and abs(course_delta(a[2],b[2]))>=150
            and (all(abs(course_delta(h,p[2]))>=150 for h,p in zip(headings[1:],(b,c)))
                 and abs(course_delta(headings[0],a[2]))<=30
                 or all(abs(course_delta(h,p[2]))<=30 for h,p in zip(headings[1:],(b,c)))
                 and abs(course_delta(headings[0],a[2]))>=150)):
        return "ferry_reverse","opposite ground course, nearly unchanged reported hull heading"
    near=ferry_terminal(b,geography,routes,ident,a[0])
    if near:
        return "ferry_berth_turn","aligned slow turn near "+near
    return None,None


FERRY_PASSING_PROFILES=frozenset({"cargo","container","tanker","chemical_tanker","powder_tanker","gas_tanker","convoy_cargo","convoy_tanker"})


def ferry_waiting(ident,underway,first_low,last,history):
    from core.local_ai_maritime import distance_km
    # The stop alone does not establish intent. Require a separate moving
    # commercial ship to approach, pass nearby and move away, with distinct
    # aligned reports. Very close contacts remain ordinary alert candidates.
    for other,points in history.items():
        if other==ident or len(points)<3:
            continue
        pa,pb,pc=(min(points,key=lambda p:abs(p[0]-q[0])) for q in (underway,first_low,last))
        if (any(abs(p[0]-q[0])>20 or len(p)<=7 or p[7] not in FERRY_PASSING_PROFILES
                or p[1]<3 or p[2] is None for p,q in zip((pa,pb,pc),(underway,first_low,last)))
                or min(pb[0]-pa[0],pc[0]-pb[0])<15
                or not TrafficContext.aligned_leg(pa,pb,pa[2]) or not TrafficContext.aligned_leg(pb,pc,pc[2])
                or any(abs(course_delta(x[2],y[2]))>30 for x,y in ((pa,pb),(pb,pc)))):
            continue
        da,db,dc=(distance_km(first_low[3],first_low[4],p[3],p[4]) for p in (pa,pb,pc))
        # A nearby parallel vessel is insufficient: require crossing traffic
        # ahead of the observed approach, not an asserted right of way.
        relative=abs(course_delta(underway[2],pb[2]))
        if (.10<=db<=.30 and da<=1.2 and da-db>=.08 and dc-db>=.12
                and 45<=relative<=135 and abs(course_delta(underway[2],position_bearing(first_low,pb)))<=70):
            return f"possible waiting; moving commercial vessel passed nearby ({da*1000:.0f}/{db*1000:.0f}/{dc*1000:.0f} m)"
    return None


class FerryRoutes:
    # Bounded live learning; positions never added to persistent alert or
    # memory storage. Two complete opposite crossings with observed stops
    # are required; an unverified route is never a general alert exemption.
    MAX_TRACKS=64
    MAX_POINTS=240
    WINDOW=7200

    def __init__(self):
        self.tracks={}
        self.routes={}

    @staticmethod
    def distance(a,b):
        from core.local_ai_maritime import distance_km
        return distance_km(a[3],a[4],b[3],b[4])

    def observe(self,observations,now):
        observations=observations or {}
        for ident,route in list(self.routes.items()):
            if (not 0<=now-route[-1][0]<=self.WINDOW
                    or ident in observations and not crossing_ferry(observations[ident])):
                self.routes.pop(ident,None)
        for ident in list(self.tracks):
            points=self.tracks[ident]
            if now-points[-1][0]>150 or ident in observations and not crossing_ferry(observations[ident]):
                self.tracks.pop(ident,None)
        for ident,point in observations.items():
            if not crossing_ferry(point):
                continue
            points=self.tracks.get(ident,[])
            if points and 0<=point[0]-points[-1][0]<15:
                continue
            if points and not hazards.sane_leg(points[-1],point,moving=False):
                points=[]
                self.routes.pop(ident,None)
            if ident not in self.tracks and len(self.tracks)>=self.MAX_TRACKS:
                continue
            points=[p for p in points if now-p[0]<=self.WINDOW]+[point]
            points=points[-self.MAX_POINTS:]
            self.tracks[ident]=points
            # Evaluate only a newly completed stable stop.
            if (len(points)<2 or max(points[-2][1],point[1])>.5
                    or self.distance(points[-2],point)>.04):
                continue
            visits=[]
            stop_start=None
            for i,p in enumerate(points):
                if p[1]>.5:
                    stop_start=None
                    continue
                if stop_start is None or self.distance(points[stop_start],p)>.04:
                    stop_start=i
                if p[0]-points[stop_start][0]<30:
                    continue
                if visits and self.distance(points[visits[-1]],p)<=.04:
                    continue
                visits.append(i)
            if len(visits)<3 or visits[-1]!=len(points)-1:
                continue
            i,j,k=visits[-3:]
            a,b,c=(points[n] for n in (i,j,k))
            if self.distance(a,c)>.04 or not .08<=self.distance(a,b)<=5:
                continue
            if all(self.plausible_crossing(points[start:end+1]) for start,end in ((i,j),(j,k))):
                if ident not in self.routes and len(self.routes)>=self.MAX_TRACKS:
                    self.routes.pop(min(self.routes,key=lambda key:self.routes[key][-1][0]))
                self.routes[ident]=(a,b,c)

    def plausible_crossing(self,points):
        net=self.distance(points[0],points[-1])
        path=sum(self.distance(a,b) for a,b in zip(points,points[1:]))
        return (net>=.08 and path<=2.5*net and any(p[1]>=3 for p in points[1:-1])
                and all(hazards.sane_leg(a,b,moving=False) for a,b in zip(points,points[1:]))
                and all(hazards.sane_leg(a,b) for a,b in zip(points,points[1:]) if min(a[1],b[1])>=3)
                and all(any(p[2] is not None and abs(course_delta(position_bearing(a,b),p[2]))<=55
                            for p in (a,b) if p[1]>=3)
                        for a,b in zip(points,points[1:]) if self.distance(a,b)>=.04))

    def near_endpoint(self,ident,point,before):
        route=self.routes.get(ident)
        if route and route[-1][0]<before:
            for i,end in enumerate(route[:2]):
                if self.distance(point,end)<=.075:
                    return f"observed crossing endpoint {i+1}"
        return None

    def recent_example(self,ident,now):
        route=self.routes.get(ident)
        if route and 0<=now-route[-1][0]<=NAV_EVENT_SECONDS:
            return dict(local_vessel_evidence(ident,route[0],route[-1],
                        "Three stable stops at two endpoints; two plausible opposite crossings observed"),
                        classification="ferry_repeated_crossing",service_type=CROSSING_FERRY_LABEL)
        return None


def manoeuvre_sample(point,turn,speed):
    profile=point[7] if len(point)>7 and point[7] in MOTION_PROFILES else "unknown"
    return {"cell":[math.floor(point[3]*MANOEUVRE_GRID),math.floor(point[4]*MANOEUVRE_GRID)],
            "profile":profile,"turn_deg":round(turn),"max_sog_tenths":round(speed*10)}


def valid_manoeuvre_sample(sample):
    if not isinstance(sample,dict) or set(sample) not in ({"cell","profile","turn_deg","max_sog_tenths"},{"cell","profile","turn_deg","max_sog_tenths","drop_seconds"}):
        return False
    cell=sample["cell"]
    return (isinstance(cell,list) and len(cell)==2 and all(type(v) is int for v in cell)
            and -90*MANOEUVRE_GRID<=cell[0]<=90*MANOEUVRE_GRID
            and -180*MANOEUVRE_GRID<=cell[1]<=180*MANOEUVRE_GRID
            and isinstance(sample["profile"],str) and sample["profile"] in MOTION_PROFILES|{"unknown"}
            and type(sample["turn_deg"]) is int and -2880<=sample["turn_deg"]<=2880
            and type(sample["max_sog_tenths"]) is int and 0<=sample["max_sog_tenths"]<=1023
            and ("drop_seconds" not in sample or (sample["turn_deg"]==0 and 60<=sample["max_sog_tenths"] and type(sample["drop_seconds"]) is int and 5<=sample["drop_seconds"]<=150)))


def manoeuvre_scope_reason(rule,vessel,scope):
    sample=vessel.get("manoeuvre_sample")
    if not sample:
        return "No measured manoeuvre sample was retained."
    if not valid_manoeuvre_sample(sample):
        return "Retained manoeuvre measurements are incomplete or invalid."
    return learning.scope_ineligibility(rule,vessel,scope)


def active_alert_view(event):
    """Derive UI-only eligibility from the immutable opening evidence."""
    view=deepcopy(event)
    if view["rule"] in MANOEUVRE_FEEDBACK_RULES:
        view["learning_unavailable"]=[
            {scope:manoeuvre_scope_reason(view["rule"],vessel,scope) for scope in ("ship","place")}
            for vessel in view.get("local_vessels",[])
        ]
    return view


def store_manoeuvre_feedback(root,event,index,stamp):
    """Durable, idempotent operator note; no identity or exact track in notebook."""
    vessel=event["local_vessels"][index]
    sample=vessel.get("manoeuvre_sample")
    details="Operator classified the retained opening example as a normal manoeuvre. "
    if valid_manoeuvre_sample(sample):
        # Identity-free note remains separate from the local learning database.
        combined=learning.sample_for(vessel)
        combined.pop("geo_cell",None)
        version="v2" if "approach_cog" in combined else "v1"
        details+="Sample "+version+": "+json.dumps(combined,separators=(",",":"),sort_keys=True)+". "
    elif event["rule"]=="ais_motion":
        details+="Speed-drop sample; no turn or location context retained. "
    else:
        details+="Location context unavailable (older alert). "
    details+=vessel["measurement"]
    key="manoeuvre:"+event["id"]+":"+str(index)
    with closing(memory.connect_write(root)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM entries WHERE event_key=?",(key,)).fetchone():
            return
        memory.insert(db,(stamp,"note","Normal manoeuvre: "+event["title"],details[:500],
                          "Operator feedback only; not a verified safe manoeuvre.","operator",key),
                      now=stamp,pinned=True)


def record_information(root, checks, now):
    rows=[]
    for rule in ("ais_motion","ais_course","ais_loop",*hazards.RULES):
        row=checks.get(rule,{})
        for item in row.get("manoeuvre_examples",[])+row.get("known_examples",[]):
            classification=item.get("classification","operator_approved_match")
            key=hashlib.sha256(f"{rule}:{classification}:{item['mmsi']}:{item['first_report_utc']}".encode()).hexdigest()
            stamp=datetime.fromisoformat(item["first_report_utc"]).timestamp()
            rows.append((stamp,"note","Informational AIS manoeuvre: "+classification.replace("_"," "),
                         item["measurement"][:500],"Context only; not verified normal or safe.","anomaly_monitor","manoeuvre-info:"+key))
    if rows:
        with closing(memory.connect_write(root)) as db,db:
            db.execute("BEGIN IMMEDIATE")
            for row in rows:
                if db.execute("SELECT 1 FROM entries WHERE event_key=?",(row[-1],)).fetchone():
                    continue
                count=db.execute("SELECT COUNT(*) FROM entries WHERE event_key LIKE 'manoeuvre-info:%' AND pinned=0").fetchone()[0]
                if count>=100:
                    db.execute("DELETE FROM entries WHERE id=(SELECT id FROM entries WHERE event_key LIKE 'manoeuvre-info:%' AND pinned=0 ORDER BY created,id LIMIT 1)")
                if db.execute("SELECT COUNT(*) FROM entries").fetchone()[0]<memory.MAX_ENTRIES-50:
                    memory.insert(db,row,now=now,pinned=False)


def reviewed_observations(state,now):
    reviewed=set()
    for event in state.get("history",[]):
        if event.get("transition")!="normal_manoeuvre":
            continue
        for vessel in event.get("local_vessels",[]):
            if not vessel.get("normal_manoeuvre_at"):
                continue
            first=int(datetime.fromisoformat(vessel["first_report_utc"]).timestamp())
            last=int(datetime.fromisoformat(vessel["confirm_report_utc"]).timestamp())
            if not 0<=now-last<=NAV_WINDOW_SECONDS:
                continue
            rule=event["rule"]
            reviewed.add((rule,vessel["mmsi"],first) if rule=="ais_motion" else (rule,vessel["mmsi"],first,last))
    return reviewed


def local_vessel_evidence(ident,first,last,detail):
    """Bounded local evidence, separate from model and MQTT summaries."""
    name=last[5] if len(last)>5 else ""
    return {"mmsi":ident,"name":name or None,
            "first_report_utc":reception.utc(int(first[0])),
            "confirm_report_utc":reception.utc(int(last[0])),
            "measurement":detail}


def navigation_checks(previous, observations, now, approved=None, geography=None, reviewed=None, areas=None, ferry_routes=None, structures=None):
    """Bounded in-memory history and limited local evidence for verification."""
    titles={
        "ais_course":"abrupt course change confirmed by a following report",
        "ais_loop":"possible circular movement in recent reported positions",
        "ais_consistency":"two consecutive inconsistent speed/position intervals",
    }
    if ferry_routes is not None:
        ferry_routes.observe(observations,now)
    if not observations:
        return {key:result("unknown","No eligible fresh commercial AIS navigation reports") for key in NAV_RULES},{}
    history={}
    eligible={key:0 for key in NAV_RULES}
    hits={key:0 for key in NAV_RULES}
    examples={key:[] for key in NAV_RULES}
    manoeuvres={"possible_departure":0,"possible_reverse":0,"possible_traffic_avoidance":0,"possible_passenger_slow_turn":0,"water_taxi_course_change":0,"mapped_passenger_turn":0,
                "amphibious_land":0,"amphibious_transition":0,"amphibious_course_change":0,"sightseeing_course_change":0,
                "ferry_berth_turn":0,"ferry_reverse":0,"ferry_repeated_crossing":0,"mapped_waterway_turn":0}
    area_budget=hazards.WorkBudget(hazards.MAP_AREA_WORK)
    waterway_budget=hazards.WorkBudget(hazards.MAP_AREA_WORK)
    road_loops=[]
    sightseeing_loops=[]
    manoeuvre_examples=[]
    known={"ais_course":0,"ais_loop":0}
    known_examples={"ais_course":[],"ais_loop":[]}
    def support(rule,example,point,segment):
        # Keep water taxi approvals vessel-specific.
        if len(point)<=7 or point[7]!="watertaxi":
            example["manoeuvre_geo_cell"]=learning.geo_cell(point[3],point[4])
        if geography:
            context=geography.near(point)
            if context:
                example["map_context"]=context
        sample=learning.sample_for(example)
        return approved.match(example["mmsi"],example["name"],rule,sample,
            ship_allowed=ship_pattern_identity(segment,example["name"],sample["profile"])) if approved else (0,"location")
    advanced=[]
    for ident,point in observations.items():
        old=[p for p in previous.get(ident,[]) if 0<=now-p[0]<=NAV_WINDOW_SECONDS]
        if old:
            delta=point[0]-old[-1][0]
            if delta<0 or delta>150:
                old=[]
            elif delta<15:
                # Duplicate/cached report never advances or replaces evidence.
                history[ident]=old
                continue
        points=(old+[point])[-NAV_MAX_POINTS:]
        history[ident]=points
        advanced.append(ident)
    # A peer may leave reception after a corroborated turn. Preserve only
    # already-observed, time-matched evidence for the existing event window.
    # Absent targets cannot advance any subject check or receive an alert.
    absent=sorted(((ident,points) for ident,points in previous.items()
                   if ident not in history and len(points)>=3
                   and 0<=now-points[-1][0]<=NAV_EVENT_SECONDS),
                  key=lambda item:item[1][-1][0],reverse=True)
    for ident,points in absent[:max(0,NAV_MAX_TRACKS-len(history))]:
        history[ident]=[p for p in points if 0<=now-p[0]<=NAV_WINDOW_SECONDS]
    traffic=None
    for ident in advanced:
        points=history[ident]
        # Context-only tugs/catamarans normally stay peers; explicit
        # tour identities are eligible for navigation checks, not speed-drop policy.
        if (len(points[-1])>7 and points[-1][7] not in MOTION_PROFILES and
                not crossing_ferry(points[-1]) and not sightseeing_track(ident,points[-1:])):
            continue
        if len(points)<3:
            continue
        intervals=[navigation_interval(a,b) for a,b in zip(points,points[1:])]
        # Check recent triples; do not combine different vessels or windows.
        course_possible=consistency_hit=course_hit=False
        course_example=consistency_example=None
        contextual_example=None
        contextual_kind=None
        traffic_example=None
        known_course=None
        for i in range(len(points)-2):
            a,b,c=points[i:i+3]
            if now-c[0]>NAV_EVENT_SECONDS:
                continue
            if intervals[i][1] and intervals[i+1][1]:
                consistency_hit=True
                implied1=intervals[i][0]*3600/(1.852*(b[0]-a[0]))
                implied2=intervals[i+1][0]*3600/(1.852*(c[0]-b[0]))
                consistency_example=local_vessel_evidence(ident,a,c,
                    f"Reported SOG {a[1]:.1f}/{b[1]:.1f}/{c[1]:.1f} kn; position-implied {implied1:.1f}/{implied2:.1f} kn")
            if (min(a[1],b[1],c[1])>=3 and all(p[2] is not None for p in (a,b,c))
                    and not intervals[i][1] and not intervals[i+1][1]
                    and min(intervals[i][0],intervals[i+1][0])>=.02):
                course_possible=True
                if abs(course_delta(a[2],b[2]))>=90 and abs(course_delta(b[2],c[2]))<=30:
                    measurement=f"COG {a[2]:.1f} -> {b[2]:.1f} -> {c[2]:.1f} deg; change {abs(course_delta(a[2],b[2])):.1f} deg; SOG {a[1]:.1f}/{b[1]:.1f}/{c[1]:.1f} kn"
                    if reviewed and ("ais_course",ident,int(a[0]),int(c[0])) in reviewed:
                        continue
                    context=hazards.amphibious_context((a,b,c),areas,area_budget)
                    if context is None and all(len(p)>7 and p[7]=="amphibious" for p in (a,b,c)):
                        # A single sharp turn is ordinary profile context on
                        # land or water; no map is required to avoid an alert.
                        # Positive mapped context retains its distinct label.
                        # A conflicting profile never inherits this exception.
                        context="amphibious_course_change"
                    ferry_detail=None
                    if context is None:
                        context,ferry_detail=ferry_turn(ident,a,b,c,geography,ferry_routes)
                    context=context or course_context(points,i)
                    traffic_evidence=None
                    if context is None and passenger_service(a):
                        if traffic is None:
                            traffic=TrafficContext(history)
                        traffic_evidence=traffic.avoidance(ident,a,b,c)
                        if traffic_evidence:
                            context="possible_traffic_avoidance"
                    berth=mapped_passenger_turn(a,b,c,geography) if context is None else None
                    if berth:
                        context="mapped_passenger_turn"
                    if context is None and passenger_slow_turn(a,b,c):
                        context="possible_passenger_slow_turn"
                    waterway_detail=None
                    if context is None and len(a)>7 and a[7] in MOTION_PROFILES:
                        waterway_detail=hazards.mapped_waterway_turn(a,b,c,areas,structures,waterway_budget,geography=geography)
                        if waterway_detail:
                            context="mapped_waterway_turn"
                    if context is None:
                        example=local_vessel_evidence(ident,a,c,measurement+"; no corroborated manoeuvre context")
                        example["manoeuvre_sample"]=manoeuvre_sample(b,course_delta(a[2],b[2]),max(a[1],b[1],c[1]))
                        # Retain the approach separately from the turn sample.
                        example["manoeuvre_approach_cog"]=round(a[2])%360
                        count,source=support("ais_course",example,b,(a,b,c))
                        if learning.is_match(count,source):
                            known_course=dict(example,approval_count=count,learning_source=source)
                        elif all(len(p)>7 and p[7]=="watertaxi" for p in (a,b,c)):
                            # A single reported sharp turn, at any speed, is
                            # not a useful warning by itself for a recognized
                            # water taxi. This is profile-specific information,
                            # not evidence of intent or a normal/safe passage.
                            contextual_kind="water_taxi_course_change"
                            contextual_example=dict(example,measurement=(measurement+"; course change alone: water taxi information only")[:200],
                                                    service_type=PASSENGER_LABELS["watertaxi"])
                            traffic_example=example
                            # Independent inconsistency can still promote the
                            # original course warning; all hazard checks run.
                        elif (sightseeing_track(ident,(a,b,c)) and
                                sightseeing_turn_approach(a,b) and
                                TrafficContext.aligned_leg(b,c,c[2])):
                            # A curved approach can have a measured chord
                            # between its reported start and end COG. A
                            # corroborated departure still guards against
                            # incompatible straight tracks; hazards stay active.
                            contextual_kind="sightseeing_course_change"
                            contextual_example=dict(example,
                                measurement=(measurement+"; plausible turning approach and aligned departure; sightseeing context only")[:200],
                                service_type=SIGHTSEEING_LABEL)
                            traffic_example=example
                        else:
                            course_hit=True
                            course_example=example
                    else:
                        contextual_kind=context
                        contextual_example=local_vessel_evidence(ident,a,c,measurement)
                        if context in ("amphibious_land","amphibious_transition"):
                            contextual_example["measurement"]=(measurement+"; "+hazards.amphibious_detail(context))[:200]
                            contextual_example["service_type"]="Amphibious vehicle"
                            traffic_example=contextual_example
                        elif context=="amphibious_course_change":
                            contextual_example["measurement"]=(measurement+"; amphibious vehicle turn only; land/water context unconfirmed")[:200]
                            contextual_example["service_type"]="Amphibious vehicle"
                            traffic_example=contextual_example
                        elif waterway_detail:
                            contextual_example["measurement"]=(measurement+"; "+waterway_detail)[:200]
                            traffic_example=contextual_example
                        elif ferry_detail:
                            contextual_example["measurement"]=(measurement+"; "+ferry_detail)[:200]
                            contextual_example["service_type"]=CROSSING_FERRY_LABEL
                            traffic_example=contextual_example
                        elif context=="possible_reverse":
                            contextual_example["measurement"]+=f"; reported heading {reported_heading(b):.1f}/{reported_heading(c):.1f} deg"
                        elif context=="possible_traffic_avoidance":
                            contextual_example["measurement"]+="; "+traffic_evidence
                            contextual_example["service_type"]=PASSENGER_LABELS[a[7]]
                            traffic_example=contextual_example
                        elif context=="mapped_passenger_turn":
                            contextual_example["measurement"]=(measurement+f"; aligned slow turn near mapped {berth['kind'].lower()} ({berth['distance_m']} m)")[:200]
                            contextual_example["service_type"]=PASSENGER_LABELS[a[7]]
                            traffic_example=contextual_example
                        elif context=="possible_passenger_slow_turn":
                            contextual_example["measurement"]+="; measured approach, slowdown and aligned departure"
                            contextual_example["service_type"]=PASSENGER_LABELS[a[7]]
                            traffic_example=contextual_example  # independent AIS inconsistency still wins
                        else:
                            contextual_example["measurement"]+="; two recent nearby stationary reports"
        # An unexplained candidate on the same vessel takes precedence.
        # Never let a matched example mask a different turn or data conflict.
        if known_course is not None and not course_hit and not consistency_hit:
            known["ais_course"]+=1
            if len(known_examples["ais_course"])<LOCAL_VESSEL_LIMIT:
                known_examples["ais_course"].append(known_course)
        elif known_course is not None and consistency_hit and not course_hit:
            course_hit=True
            course_example=known_course
            course_example.pop("approval_count",None)
            course_example.pop("learning_source",None)
        if traffic_example is not None and consistency_hit and not course_hit:
            course_hit=True
            course_example=dict(traffic_example,measurement=(traffic_example["measurement"]+"; independent AIS inconsistency")[:200])
            course_example.pop("service_type",None)
        if contextual_kind and not course_hit:
            manoeuvres[contextual_kind]+=1
            if len(manoeuvre_examples)<LOCAL_VESSEL_LIMIT:
                manoeuvre_examples.append(dict(contextual_example,classification=contextual_kind))
        if ferry_routes is not None and not consistency_hit and crossing_ferry(points[-1]):
            crossing=ferry_routes.recent_example(ident,now)
            if crossing:
                manoeuvres["ferry_repeated_crossing"]+=1
                if len(manoeuvre_examples)<LOCAL_VESSEL_LIMIT:
                    manoeuvre_examples.append(crossing)
        for key,example in (("ais_course",course_example),("ais_consistency",consistency_example)):
            if example is not None and len(examples[key])<LOCAL_VESSEL_LIMIT:
                examples[key].append(example)
        eligible["ais_consistency"]+=1
        hits["ais_consistency"]+=int(consistency_hit)
        eligible["ais_course"]+=int(course_possible)
        hits["ais_course"]+=int(course_hit)
        # Possible loop: contiguous track, at least seven fresh moving COG
        # reports, coherent turn direction, plausible positions, and near
        # return relative to path length. Never claim a completed circle.
        loop_possible=loop_hit=False
        known_loop=None
        sightseeing_loop=None
        from core.local_ai_maritime import distance_km
        for start in range(max(0,len(points)-NAV_MAX_POINTS),len(points)-6):
            segment=points[start:]
            legs=intervals[start:]
            if (segment[-1][0]-segment[0][0]<300 or
                    any(p[1]<3 or p[2] is None for p in segment) or
                    any(bad or dist<.02 for dist,bad in legs)):
                continue
            loop_possible=True
            turns=[course_delta(a[2],b[2]) for a,b in zip(segment,segment[1:])]
            total=sum(turns)
            absolute=sum(abs(v) for v in turns)
            path=sum(dist for dist,_ in legs)
            displacement=distance_km(segment[0][3],segment[0][4],segment[-1][3],segment[-1][4])
            if (abs(total)>=300 and absolute and abs(total)/absolute>=.8 and
                    all(abs(v)<=120 for v in turns) and path>=.5 and displacement<=.35*path):
                if reviewed and ("ais_loop",ident,int(segment[0][0]),int(segment[-1][0])) in reviewed:
                    continue
                example=local_vessel_evidence(ident,segment[0],segment[-1],
                    f"{len(segment)} reports; signed COG turn {total:.1f} deg; sampled path {path:.2f} km; displacement {displacement:.2f} km")
                if hazards.amphibious_context(segment,areas,area_budget)=="amphibious_land" and not consistency_hit:
                    if not any(row["mmsi"]==ident for row in road_loops):
                        road_loops.append(dict(example,classification="amphibious_land",
                            service_type="Amphibious vehicle",measurement=(example["measurement"]+"; mapped land movement")[:200]))
                    continue
                example["manoeuvre_sample"]=manoeuvre_sample(segment[-1],total,max(p[1] for p in segment))
                example["manoeuvre_approach_cog"]=round(segment[0][2])%360
                count,source=support("ais_loop",example,segment[-1],segment)
                if learning.is_match(count,source) and not consistency_hit:
                    known_loop=dict(example,approval_count=count,learning_source=source)
                    continue
                # Just one coherent near-return with ground legs supporting
                # COG and SOG. A longer/repeated or inconsistent track still
                # warns; persistent-turn and erratic-course rules run separately.
                if (not consistency_hit and abs(total)<=450 and sightseeing_track(ident,segment)
                        and all(hazards.sane_leg(a,b) for a,b in zip(segment,segment[1:]))):
                    sightseeing_loop=dict(example,classification="sightseeing_loop",
                        service_type=SIGHTSEEING_LABEL,
                        measurement=(example["measurement"]+"; single plausible sightseeing loop, context only")[:200])
                    continue
                loop_hit=True
                if len(examples["ais_loop"])<LOCAL_VESSEL_LIMIT:
                    examples["ais_loop"].append(example)
                break
        if known_loop is not None and not loop_hit:
            known["ais_loop"]+=1
            if len(known_examples["ais_loop"])<LOCAL_VESSEL_LIMIT:
                known_examples["ais_loop"].append(known_loop)
        if sightseeing_loop is not None and not loop_hit:
            sightseeing_loops.append(sightseeing_loop)
        eligible["ais_loop"]+=int(loop_possible)
        hits["ais_loop"]+=int(loop_hit)
    checks={}
    for key in NAV_RULES:
        if hits[key]:
            checks[key]=result("bad",f"{hits[key]} eligible ordinary vessel(s): {titles[key]}. Normal manoeuvres or AIS data quality may explain this.",
                               confirmed_count=hits[key],comparable_count=eligible[key],
                               local_vessels=examples[key],local_vessels_omitted=hits[key]-len(examples[key]))
        elif eligible[key]:
            checks[key]=result("ok",f"{eligible[key]} comparable vessel observation sequence(s); no confirmed pattern in the retained window",
                               comparable_count=eligible[key])
        else:
            checks[key]=result("unknown","Waiting for sufficient distinct fresh reports and required AIS fields")
    if eligible["ais_course"] or manoeuvres["ferry_repeated_crossing"]:
        course=checks["ais_course"]
        total=sum(manoeuvres.values())
        course["manoeuvre_counts"]=manoeuvres
        course["manoeuvre_examples"]=manoeuvre_examples
        if total:
            if course["state"]=="ok":
                course["detail"]="No course-change warning under the current vessel-type and manoeuvre policy."
            labels={
                "possible_departure":"possible departure / turning",
                "possible_reverse":"possible reverse motion",
                "possible_traffic_avoidance":"possible traffic avoidance",
                "possible_passenger_slow_turn":"possible passenger-service slow turn(s)",
                "water_taxi_course_change":"water taxi sharp-turn observation(s)",
                "mapped_passenger_turn":"mapped passenger turn(s)",
                "amphibious_land":"amphibious land turn(s)",
                "amphibious_transition":"amphibious land/water transition(s)",
                "amphibious_course_change":"amphibious sharp-turn observation(s) (map context unconfirmed)",
                "sightseeing_course_change":"sightseeing sharp-turn observation(s)",
                "ferry_berth_turn":"ferry berth turn(s)",
                "ferry_reverse":"ferry reverse observation(s)",
                "ferry_repeated_crossing":"repeated ferry crossing(s)",
                "mapped_waterway_turn":"possible mapped waterway turn(s)",
            }
            course["detail"]+=" Informational context: "+", ".join(
                f"{count} {labels[key]}" for key,count in manoeuvres.items() if count
            )+" (information only); not verified normal or safe."
    if road_loops or sightseeing_loops:
        checks["ais_loop"]["manoeuvre_examples"]=(road_loops+sightseeing_loops)[:LOCAL_VESSEL_LIMIT]
        checks["ais_loop"]["manoeuvre_counts"]={"amphibious_land":len(road_loops),
                                               "sightseeing_loop":len(sightseeing_loops)}
        if road_loops:
            checks["ais_loop"]["detail"]+=f"; {len(road_loops)} amphibious mapped-land loop observation(s), information only"
        if sightseeing_loops:
            checks["ais_loop"]["detail"]+=f"; {len(sightseeing_loops)} single plausible sightseeing loop observation(s), information only; not verified normal or safe"
    for key in ("ais_course","ais_loop"):
        checks[key]["known_count"]=known[key]
        checks[key]["known_examples"]=known_examples[key]
        if known[key]:
            if checks[key]["state"]=="ok" and not (key=="ais_course" and sum(manoeuvres.values())):
                checks[key]["detail"]="No unexplained confirmed movement pattern in the retained window"
            checks[key]["detail"]+=f"; {known[key]} vessel(s) matched operator-approved behaviour (informational, not a safety assessment)"
    return checks,history


ADSB_WINDOW_RULES=("adsb_samples","adsb_drops")


def adsb_window_checks(window):
    if window.get("status")!="ok":
        return {key:result("unknown",window.get("reason","readsb interval unavailable")) for key in ADSB_WINDOW_RULES}
    processed=window["samples_processed"]
    dropped=window["samples_dropped"]
    lost=window["samples_lost"]
    messages=window["messages"]
    stamp=window["end_utc"]
    counters=(f"{processed:,} processed; dropped {dropped if dropped is not None else 'unavailable'}; "
              f"lost {lost if lost is not None else 'unavailable'}; messages {messages if messages is not None else 'unavailable'}; "
              f"interval end {stamp}")
    metrics={"window_start_epoch":window["start_epoch"],"window_end_epoch":window["end_epoch"],
             "samples_processed":processed,"samples_dropped":dropped,"samples_lost":lost,"messages":messages}
    if processed>0:
        flow=result("ok","Raw samples processing: "+counters,**metrics)
    elif messages==0:
        flow=result("bad","Zero raw samples and zero decoded messages: "+counters,**metrics)
    else:
        flow=result("unknown","Zero processed samples without consistent zero-message evidence: "+counters,**metrics)
    if processed<=0 or dropped is None:
        quality=result("unknown","Drop ratio unavailable: "+counters,**metrics)
    else:
        # Explicit denominator: dropped per processed count, not a fraction
        # of total RF input. Do not combine potentially overlapping counters.
        pct=100*dropped/processed
        quality=result("bad" if pct>=5 else "ok" if pct<=1 else "hold",
                       f"Dropped / processed {pct:.2f}%; "+counters,drop_ratio_pct=round(pct,2),**metrics)
    return {"adsb_samples":flow,"adsb_drops":quality}


def adsb_field_check(data):
    if data.get("status")!="ok":
        return result("unknown",data.get("reason","Fresh aircraft fields unavailable"))
    n=data["comparable"]
    bad=data["outside_rows"]
    detail=f"{bad}/{n} reports outside local diagnostic field bounds; {data['eligible']} eligible reports; station-wide"
    if n<10:
        return result("unknown","Insufficient comparable reports; "+detail,
                      snapshot_epoch=data["snapshot_epoch"],comparable_count=n,outside_count=bad)
    ratio=bad/n
    state="bad" if bad>=5 and ratio>=.2 else "ok" if ratio<=.05 else "hold"
    return result(state,detail,snapshot_epoch=data["snapshot_epoch"],
                  comparable_count=n,outside_count=bad,outside_pct=round(100*ratio,2))


def ais_input_check(previous,current):
    """One distinct interval of raw input, not a received-vessel rate."""
    if not isinstance(current,dict) or current.get("status")!="ok":
        return result("unknown",(current or {}).get("reason","Native AIS diagnostics unavailable"))
    if not previous or previous.get("status")!="ok":
        return result("unknown","Waiting for a second native AIS input counter")
    def same_runtime(x,y):
        a,b=x.get("engine_started_epoch"),y.get("engine_started_epoch")
        return (x["main_pid"]==y["main_pid"] and x["source"]==y["source"]
                and abs(x["started_epoch"]-y["started_epoch"])<=2
                and ((a is None and b is None) or (a is not None and b is not None and abs(a-b)<=5)))
    if not same_runtime(previous,current) or not 45<=current["observed_epoch"]-previous["observed_epoch"]<=150:
        return result("unknown","Waiting for distinct native AIS counters from the same runtime")
    raw=current["raw_bytes"]-previous["raw_bytes"]
    messages=current["messages"]-previous["messages"]
    metrics={"window_start_epoch":previous["observed_epoch"],"window_end_epoch":current["observed_epoch"],
             "input_sample":current,"raw_delta":raw,"message_delta":messages}
    if raw<0 or messages<0:
        return result("unknown","AIS input counters reset; waiting for a new baseline")
    if raw>0:
        return result("ok",f"{raw:,} raw input bytes received; {messages:,} decoded messages",**metrics)
    if messages==0 and current["raw_bytes"]>0:
        return result("bad","Native AIS raw input and decoded-message counters unchanged",**metrics)
    return result("unknown","No verified previous input or inconsistent native AIS counters",**metrics)


def collect(root, now):
    checks=history_checks(root,now)
    checks["_ais_input_sample"]={"status":"unavailable","reason":"AIS not verified active; observation paused"}
    checks["ais_input"]=result("unknown","Native AIS input comparison requires scheduled observations")
    checks["adsb_fields"]=result("unknown","ADS-B not verified active; observation paused")
    checks.update({key:result("unknown","ADS-B not verified active; observation paused") for key in ADSB_WINDOW_RULES})
    from core import receiver_manager
    for label,key in (("AIS","ais"),("ADS-B","adsb")):
        service=health.observe_service(label)
        exhausted=receiver_manager.crash_recovery_exhausted(health.UNITS[label])
        checks[key+"_service"]=result("bad" if exhausted or service["status"]=="attention" else
                                      "ok" if service["state"]=="active" and service["status"]=="ok" else "unknown",
                                      "Recovery budget exhausted" if exhausted else "Service: "+service["state"]+"; idle may be intentional")
        if service["state"]!="active":
            checks[key+"_rate"]=result("unknown","Service not active; reception comparison paused",
                                       latest_sample={"rate":None,"state":"inactive" if service["state"]=="inactive" else "unavailable",
                                                      "reason":"Decoder is not currently verified active"})
            checks[key+"_density"]=result("unknown",label+" not active; traffic comparison paused")
        elif key=="adsb":
            from core import local_ai_aviation, receiver_monitor
            if service["status"]=="ok":
                stats=local_ai_aviation.fresh_json(receiver_monitor.READSB_STATS_FILES,now,15)
                checks.update(adsb_window_checks(local_ai_aviation.decoder_window(stats,now)))
                aircraft=local_ai_aviation.fresh_json(receiver_monitor.READSB_AIRCRAFT_FILES,now,5)
                checks["adsb_fields"]=adsb_field_check(local_ai_aviation.quality_snapshot(aircraft,now))
        elif key=="ais":
            from core import receiver_monitor
            if service["status"]=="ok":
                checks["_ais_input_sample"]=receiver_monitor.ais_input_snapshot(service,now=now)
            try:
                payload,_=receiver_monitor._read_ais_ships()
                navigation=motion_observations(payload,now,navigation=True,traffic_context=True)
                checks["_navigation_observations"]=navigation
                checks["_motion_observations"]=None if navigation is None else {
                    ident:point for ident,point in navigation.items() if point[7] in MOTION_PROFILES or crossing_ferry(point)}
            except (OSError,ValueError,TypeError,KeyError,OverflowError):
                checks["_motion_observations"]=None
                checks["_navigation_observations"]=None
    usb=health.usb_observation()
    checks["usb_identity"]=result({"attention":"bad","ok":"ok"}.get(usb["status"],"unknown"),"Kernel USB identity: "+usb["status"])
    resources=health.resources(root)
    for key,field,bad,clear,low,unit in (
        ("ram","available_ram_gib",2,3,True,"GiB"),
        ("disk","disk_free_gib",5,7,True,"GiB"),
        ("log_storage","log_storage_gib",2,1.5,False,"GiB"),
        ("temperature","cpu_temperature_c",85,78,False,"°C"),
        ("load","load_1m_per_cpu",1.5,1.0,False,""),
    ):
        value=resources.get(field)
        if value is None or not math.isfinite(value):
            checks[key]=result("unknown","Measurement unavailable")
        else:
            alarm=value<bad if low else value>=bad
            normal=value>=clear if low else value<=clear
            if key == "disk":
                used = resources.get("disk_used_percent")
                if used is not None and math.isfinite(used):
                    alarm = alarm or used >= 85
                    normal = normal and used <= 80
                    checks[key] = result("bad" if alarm else "ok" if normal else "hold",
                                         f"{value:g} GiB free · {used:g}% used")
                    continue
            checks[key]=result("bad" if alarm else "ok" if normal else "hold",f"{value:g} {unit}".strip())
    return checks


def defaults():
    return {"enabled":True,"mqtt":False,"active":{},"history":[],"outbox":[],
            "auto_analysis":False,"incident_jobs":[],"incident_last_attempt":0,
            "auto_recovery":False,"recovery_last_id":"","recovery_last_epoch":0,
            "auto_ais_recovery":False,"ais_recovery_last_id":"","ais_recovery_last_epoch":0}


HAZARD_EXTENSION="maritime_hazard_events_v1"


def pack_hazard_events(state):
    packed=dict(state)
    hazard={}
    for key in ("active","history","outbox","incident_jobs"):
        values=state.get(key,{} if key=="active" else [])
        if key=="active":
            hazard[key]={k:v for k,v in values.items() if k in hazards.RULES}
            packed[key]={k:v for k,v in values.items() if k not in hazards.RULES}
        else:
            hazard[key]=[v for v in values if v["rule"] in hazards.RULES]
            packed[key]=[v for v in values if v["rule"] not in hazards.RULES]
    if any(hazard.values()):
        packed[HAZARD_EXTENSION]=hazard
    else:
        packed.pop(HAZARD_EXTENSION,None)
    return packed


def unpack_hazard_events(state):
    if not isinstance(state,dict) or HAZARD_EXTENSION not in state:
        return state
    extension=state.pop(HAZARD_EXTENSION)
    keys=("active","history","outbox","incident_jobs")
    if not isinstance(extension,dict) or set(extension)!=set(keys):
        raise ValueError("Invalid maritime hazard event extension")
    active=extension["active"]
    if (not isinstance(active,dict) or not set(active)<=set(hazards.RULES)
            or not isinstance(state.get("active"),dict)
            or set(active)&set(state["active"])):
        raise ValueError("Invalid maritime hazard active events")
    state["active"].update(active)
    for key,limit,stamp in (("history",HISTORY,"timestamp"),("outbox",MAX_PENDING,"timestamp"),
                            ("incident_jobs",INCIDENT_LIMIT,"opened_utc")):
        ext=extension[key]
        old=state.get(key,[])
        if (not isinstance(ext,list) or len(ext)>limit or not isinstance(old,list) or len(old)>limit
                or any(not isinstance(row,dict) or row.get("rule") not in hazards.RULES for row in ext)
                or any(not isinstance(row,dict) or not isinstance(row.get(stamp),str) for row in old+ext)):
            raise ValueError("Invalid maritime hazard event list")
        # A downgraded release can add ordinary records while preserving the
        # extension. Retain the newest normal bounded history, and preserve
        # any accumulated outbox/jobs until drained or completed.
        combined=sorted(old+ext,key=lambda row:row[stamp],reverse=key!="outbox")
        if key=="history":
            combined=combined[:HISTORY]
        state[key]=combined
    return state


def load(root):
    path=root/SOURCE
    if not path.exists():
        return defaults()
    with path.open("rb") as handle:
        raw=handle.read(256*1024+1)
    if len(raw)>256*1024:
        raise ValueError("Anomaly state exceeds limit")
    decoded=json.loads(raw)
    extension=isinstance(decoded,dict) and HAZARD_EXTENSION in decoded
    state=unpack_hazard_events(decoded)
    if (not isinstance(state,dict) or type(state.get("enabled")) is not bool or type(state.get("mqtt")) is not bool
            or not isinstance(state.get("active"),dict) or not set(state["active"])<=RULES.keys()
            or not isinstance(state.get("history"),list) or len(state["history"])>HISTORY
            or not isinstance(state.get("outbox"),list) or len(state["outbox"])>(2 if extension else 1)*MAX_PENDING):
        raise ValueError("Invalid anomaly state")
    for event in [*state["active"].values(),*state["history"],*state["outbox"]]:
        if (not isinstance(event,dict) or event.get("rule") not in RULES
                or event.get("transition") not in ("opened","cleared","acknowledged","reset","normal_manoeuvre")
                or not all(isinstance(event.get(k),str) for k in ("id","title","timestamp","detail"))):
            raise ValueError("Invalid stored anomaly event")
        datetime.fromisoformat(event["timestamp"])
        if "local_vessels" in event:
            examples=event["local_vessels"]
            if (event["rule"] not in VESSEL_EVIDENCE_RULES or not isinstance(examples,list)
                    or len(examples)>LOCAL_VESSEL_LIMIT
                    or type(event.get("local_vessels_omitted")) is not int
                    or not 0<=event["local_vessels_omitted"]<=2000):
                raise ValueError("Invalid local vessel evidence")
            for item in examples:
                if (not isinstance(item,dict) or not isinstance(item.get("mmsi"),str)
                        or len(item["mmsi"])!=9 or not item["mmsi"].isascii() or not item["mmsi"].isdigit()
                        or (item.get("name") is not None and (not isinstance(item["name"],str) or len(item["name"])>40))
                        or not isinstance(item.get("measurement"),str) or len(item["measurement"])>200
                        or not all(isinstance(item.get(k),str) and len(item[k])<=40
                                   for k in ("first_report_utc","confirm_report_utc"))):
                    raise ValueError("Invalid local vessel evidence row")
                if "manoeuvre_sample" in item and (event["rule"] not in MANOEUVRE_FEEDBACK_RULES or not valid_manoeuvre_sample(item["manoeuvre_sample"]) or ((event["rule"]=="ais_motion") != ("drop_seconds" in item["manoeuvre_sample"]))):
                    raise ValueError("Invalid stored manoeuvre sample")
                if "manoeuvre_approach_cog" in item:
                    cog=item["manoeuvre_approach_cog"]
                    if "manoeuvre_sample" not in item or type(cog) is not int or not 0<=cog<360:
                        raise ValueError("Invalid stored manoeuvre approach course")
                if "manoeuvre_geo_cell" in item and ("manoeuvre_sample" not in item or not learning.valid_geo(item["manoeuvre_geo_cell"])):
                    raise ValueError("Invalid stored geographic manoeuvre cell")
                if "map_context" in item:
                    context=item["map_context"]
                    if (not isinstance(context,dict) or context.get("kind") not in {t[2] for t in zones.TAGS}
                            or not isinstance(context.get("name"),str) or len(context["name"])>100
                            or type(context.get("distance_m")) is not int or not 0<=context["distance_m"]<=250):
                        raise ValueError("Invalid stored geographic map context")
                if "normal_manoeuvre_at" in item:
                    if event["rule"] not in MANOEUVRE_FEEDBACK_RULES or not isinstance(item["normal_manoeuvre_at"],str) or len(item["normal_manoeuvre_at"])>40:
                        raise ValueError("Invalid manoeuvre feedback timestamp")
                    datetime.fromisoformat(item["normal_manoeuvre_at"])
                if "normal_manoeuvre_scope" in item and ("normal_manoeuvre_at" not in item or item["normal_manoeuvre_scope"] not in ("legacy","place","ship")):
                    raise ValueError("Invalid manoeuvre feedback scope")
    if any(e["rule"]!=k or e["transition"]!="opened" for k,e in state["active"].items()):
        raise ValueError("Invalid open anomaly episode")
    state.setdefault("auto_analysis",False)
    state.setdefault("incident_jobs",[])
    state.setdefault("incident_last_attempt",0)
    state.setdefault("auto_recovery",False)
    state.setdefault("recovery_last_id","")
    state.setdefault("recovery_last_epoch",0)
    state.setdefault("auto_ais_recovery",False)
    state.setdefault("ais_recovery_last_id","")
    state.setdefault("ais_recovery_last_epoch",0)
    if (type(state["auto_ais_recovery"]) is not bool
            or not isinstance(state["ais_recovery_last_id"],str) or len(state["ais_recovery_last_id"])>64
            or type(state["ais_recovery_last_epoch"]) not in (int,float)
            or not math.isfinite(state["ais_recovery_last_epoch"]) or state["ais_recovery_last_epoch"]<0):
        raise ValueError("Invalid automatic AIS recovery state")
    if (type(state["auto_recovery"]) is not bool
            or not isinstance(state["recovery_last_id"],str) or len(state["recovery_last_id"])>64
            or type(state["recovery_last_epoch"]) not in (int,float)
            or not math.isfinite(state["recovery_last_epoch"]) or state["recovery_last_epoch"]<0):
        raise ValueError("Invalid automatic receiver recovery state")
    if (type(state["auto_analysis"]) is not bool or not isinstance(state["incident_jobs"],list)
            or len(state["incident_jobs"])>(2 if extension else 1)*INCIDENT_LIMIT
            or type(state["incident_last_attempt"]) not in (int,float)
            or not math.isfinite(state["incident_last_attempt"]) or state["incident_last_attempt"]<0):
        raise ValueError("Invalid automatic analysis settings")
    ids=set()
    for job in state["incident_jobs"]:
        if (not isinstance(job,dict) or job.get("rule") not in RULES
                or job.get("status") not in ("queued","interrupted","completed","failed","expired","cancelled")
                or not all(isinstance(job.get(k),str) and len(job[k])<=n for k,n in
                           (("id",64),("opened_utc",40),("observation",400),("answer",INCIDENT_TEXT_LIMIT)))
                or job["id"] in ids):
            raise ValueError("Invalid automatic analysis record")
        datetime.fromisoformat(job["opened_utc"])
        ids.add(job["id"])
    return state


def save(root,state):
    path=root/SOURCE
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=path.parent,prefix=".anomaly-",delete=False) as f:
        temp=type(path)(f.name)
        try:
            json.dump(pack_hazard_events(state),f,allow_nan=False,separators=(",",":"))
            f.flush()
            os.fsync(f.fileno())
            os.replace(temp,path)
        finally:
            temp.unlink(missing_ok=True)


def advance(state, streak, checks, now):
    """Rate warnings need five bad checks; other alerts and clearing need three."""
    events=[]
    for key,title in RULES.items():
        reading=checks.get(key,result("unknown","Not observed"))
        status=reading["state"]
        old=streak.get(key,("unknown",0))
        count=min(max(confirmation_count(key),CLEAR),old[1]+1) if old[0]==status else 1
        streak[key]=(status,count)
        if status=="bad" and count>=confirmation_count(key) and key not in state["active"]:
            event={"id":uuid4().hex,"rule":key,"title":title,"transition":"opened",
                   "timestamp":reception.utc(int(now)),"detail":reading["detail"]}
            if key in VESSEL_EVIDENCE_RULES and reading.get("local_vessels"):
                event["local_vessels"]=deepcopy(reading["local_vessels"][:LOCAL_VESSEL_LIMIT])
                event["local_vessels_omitted"]=reading.get("local_vessels_omitted",0)
            state["active"][key]=event
            events.append(event)
        elif status=="ok" and count>=CLEAR and key in state["active"]:
            previous=state["active"].pop(key)
            events.append(dict(previous,transition="cleared",timestamp=reception.utc(int(now)),
                               detail=reading["detail"]))
    for event in events:
        record_transition(state,event)
    return events


def queue_incident(state,event):
    # Only new confirmed opening events; no backlog from older releases.
    if not state.get("auto_analysis") or event["transition"]!="opened":
        return
    jobs=state.setdefault("incident_jobs",[])
    if any(job["id"]==event["id"] for job in jobs):
        return
    while len(jobs)>=INCIDENT_LIMIT:
        old=next((i for i in range(len(jobs)-1,-1,-1) if jobs[i]["status"] not in ("queued","interrupted")),None)
        if old is None:
            # All slots reserved: retain alert normally, skip extra AI work.
            state["incident_overflow"]=True
            return
        jobs.pop(old)
    jobs.insert(0,{"id":event["id"],"rule":event["rule"],"opened_utc":event["timestamp"],
                   "observation":event["detail"][:400],"status":"queued","answer":""})


def record_transition(state,event):
    queue_incident(state,event)
    state["history"]=([event]+state["history"])[:HISTORY]
    if len(state["outbox"])<MAX_PENDING:
        # Station Memory and its model context retain aggregate text only.
        state["outbox"].append({k:v for k,v in event.items() if k not in ("local_vessels","local_vessels_omitted")})
    else:
        state["memory_overflow"]=True


def persist_memory(root,event):
    # Same transaction as notebook insertion; deterministic idempotency key.
    key="anomaly:"+event["id"]+":"+event["transition"]
    stamp=datetime.fromisoformat(event["timestamp"]).timestamp()
    with closing(memory.connect_write(root)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM entries WHERE event_key=?",(key,)).fetchone():
            return
        labels={"opened":"Alert: ","cleared":"Cleared: ","acknowledged":"Acknowledged: ","reset":"Operator reset: "}
        outcomes={"cleared":"Threshold cleared; cause and lasting repair not verified.",
                  "acknowledged":"Operator reviewed the alert; condition remains open.",
                  "reset":"Operator reset the alert; no repair or normal measurement inferred."}
        memory.insert(db,(stamp,"incident",labels[event["transition"]]+event["title"],
                          event["detail"],outcomes.get(event["transition"],""),"anomaly_monitor",key))


class Monitor:
    def __init__(self,root):
        self.root=root
        self.lock=threading.RLock()
        self.streak={}
        self.checks={}
        self.last=None
        self.last_epoch=None
        self.error=""
        self.memory_error=""
        self.mqtt_result="Not sent"
        self.running=False
        self.state=None
        self.generation=0
        self.motion_previous={}
        self.motion_pending={}
        self.navigation_history={}
        self.ferry_routes=FerryRoutes()
        self.incident_running=None
        self.adsb_window_end=None
        self.adsb_field_stamp=None
        self.ais_input_previous=None

    def reset_motion(self):
        self.motion_previous={}
        self.motion_pending={}
        self.navigation_history={}
        self.ferry_routes=FerryRoutes()
        self.adsb_window_end=None
        self.adsb_field_stamp=None
        self.ais_input_previous=None

    def get_state(self):
        if self.state is None:
            self.state=load(self.root)
        return self.state

    def configure(self,enabled,mqtt,auto_analysis=None,auto_recovery=None,auto_ais_recovery=None):
        if (type(enabled) is not bool or type(mqtt) is not bool
                or (auto_analysis is not None and type(auto_analysis) is not bool)
                or (auto_recovery is not None and type(auto_recovery) is not bool)
                or (auto_ais_recovery is not None and type(auto_ais_recovery) is not bool)):
            raise ValueError("Invalid monitoring settings")
        with self.lock:
            state=deepcopy(self.get_state())
            state.update(enabled=enabled,mqtt=mqtt)
            if auto_analysis is not None:
                state["auto_analysis"]=auto_analysis
            if auto_recovery is not None:
                state["auto_recovery"]=auto_recovery
            if auto_ais_recovery is not None:
                state["auto_ais_recovery"]=auto_ais_recovery
            if not enabled or not state.get("auto_analysis"):
                for job in state.get("incident_jobs",[]):
                    if job["status"]=="queued" or job["id"]==self.incident_running:
                        job["status"]="cancelled"
            save(self.root,state)
            self.state=state
            self.generation+=1
            self.streak.clear()
            self.reset_motion()
            self.running=False
            return self.snapshot()

    def _recovery_candidate(self,now,plugin="adsb"):
        state=self.get_state()
        if plugin=="ais":
            event=state["active"].get("ais_input")
            reading=self.checks.get("ais_input",{})
            sample=reading.get("input_sample",{})
            start,end=reading.get("window_start_epoch"),reading.get("window_end_epoch")
            if (not self.running or not state["enabled"] or not state.get("auto_ais_recovery")
                    or not event or event["id"]==state.get("ais_recovery_last_id")
                    or now-state.get("ais_recovery_last_epoch",0)<RECOVERY_COOLDOWN
                    or self.streak.get("ais_input",("",0))[0]!="bad"
                    or self.streak.get("ais_input",("",0))[1]<CONFIRM
                    or reading.get("state")!="bad" or reading.get("raw_delta")!=0
                    or reading.get("message_delta")!=0 or start is None or end is None
                    or sample.get("status")!="ok" or not 0<=now-end<=20):
                return None
            return {"id":event["id"],"window_start_epoch":start,"window_end_epoch":end,"input_sample":sample}
        if plugin!="adsb":
            return None
        event=state["active"].get("adsb_samples")
        reading=self.checks.get("adsb_samples",{})
        start,end=reading.get("window_start_epoch"),reading.get("window_end_epoch")
        if (not self.running or not state["enabled"] or not state.get("auto_recovery")
                or not event or event["id"]==state.get("recovery_last_id")
                or now-state.get("recovery_last_epoch",0)<RECOVERY_COOLDOWN
                or self.streak.get("adsb_samples",("",0))[0]!="bad"
                or self.streak.get("adsb_samples",("",0))[1]<CONFIRM
                or reading.get("state")!="bad" or reading.get("samples_processed")!=0
                or reading.get("messages")!=0 or start is None or end is None
                or not 0<=now-end<=20):
            return None
        return {"id":event["id"],"window_start_epoch":start,"window_end_epoch":end}

    def recovery_candidate(self,*,now=None,plugin="adsb"):
        # The manager and observer must not wait on one another.
        if not self.lock.acquire(blocking=False):
            return None
        try:
            return self._recovery_candidate(time.time() if now is None else now,plugin)
        except (OSError,ValueError):
            return None
        finally:
            self.lock.release()

    def claim_recovery(self,event_id,*,now=None,plugin="adsb"):
        """Consume this episode durably before any external service action."""
        now=time.time() if now is None else now
        if not self.lock.acquire(blocking=False):
            return False
        try:
            candidate=self._recovery_candidate(now,plugin)
            if not candidate or candidate["id"]!=event_id:
                return False
            state=deepcopy(self.get_state())
            if plugin=="ais":
                state.update(ais_recovery_last_id=event_id,ais_recovery_last_epoch=now)
            else:
                state.update(recovery_last_id=event_id,recovery_last_epoch=now)
            save(self.root,state)
            self.state=state
            return True
        except (OSError,ValueError):
            return False
        finally:
            self.lock.release()

    def normal_manoeuvre(self,rule,event_id,index,*,now=None,scope="legacy"):
        """Save feedback and close the episode when all examples are reviewed."""
        if rule not in MANOEUVRE_FEEDBACK_RULES or not isinstance(event_id,str) or type(index) is not int or index<0 or scope not in ("legacy","place","ship"):
            raise ValueError("Invalid manoeuvre feedback.")
        now=time.time() if now is None else now
        with self.lock:
            candidate=deepcopy(self.get_state())
            previous=candidate["active"].get(rule)
            if not previous or previous["id"]!=event_id:
                raise ValueError("Alert has changed; refresh before retrying.")
            vessels=previous.get("local_vessels",[])
            if index>=len(vessels):
                raise ValueError("No retained vessel evidence for this selection.")
            stamp=reception.utc(int(now))
            already=bool(vessels[index].get("normal_manoeuvre_at"))
            feedback="already_saved"
            if already and scope!="legacy" and vessels[index].get("normal_manoeuvre_scope","legacy")!=scope:
                raise ValueError("This retained example already has a different learning scope.")
            if not already:
                if scope!="legacy":
                    reason=manoeuvre_scope_reason(rule,vessels[index],scope)
                    if reason:
                        raise ValueError(reason)
                # Persist first. Failed writes are visible and retries cannot
                # duplicate the notebook note or the learning approval.
                store_manoeuvre_feedback(self.root,previous,index,now)
                feedback=learning.record(self.root,previous,index,scope=scope) if valid_manoeuvre_sample(vessels[index].get("manoeuvre_sample")) else "note_only"
                vessels[index]["normal_manoeuvre_at"]=stamp
                if scope!="legacy":
                    vessels[index]["normal_manoeuvre_scope"]=scope
            closed=not previous.get("local_vessels_omitted",0) and all(v.get("normal_manoeuvre_at") for v in vessels)
            if not already or closed:
                if closed:
                    candidate["active"].pop(rule)
                event=dict(previous,transition="normal_manoeuvre",timestamp=stamp,
                           detail=("Operator marked all retained examples as normal manoeuvres; alert closed. Monitoring continues." if closed else
                                   "Operator marked a retained opening vessel example as a normal manoeuvre; unreviewed examples remain. Monitoring continues."))
                candidate["history"]=([event]+candidate["history"])[:HISTORY]
                save(self.root,candidate)
                self.state=candidate
                if closed:
                    self.streak.pop(rule,None)
                    # Do not erase the other vessels' or hazard rules' tracks.
                    self.generation+=1
                    self.checks.pop(rule,None)
            data=self.snapshot()
            data["manoeuvre_feedback"]=feedback
            data["manoeuvre_feedback_scope"]=vessels[index].get("normal_manoeuvre_scope","legacy")
            data["manoeuvre_alert_closed"]=closed
            vessel=vessels[index]
            if feedback in ("saved","duplicate_window","already_saved","already_known"):
                try:
                    learned=learning.load(self.root)
                    sample=learning.sample_for(vessel)
                    if data["manoeuvre_feedback_scope"]=="ship":
                        data["manoeuvre_ship_feedback_count"]=learned.ship_support(vessel["mmsi"],vessel["name"],rule,sample)
                    else:
                        if data["manoeuvre_feedback_scope"]=="legacy":
                            data["manoeuvre_feedback_count"]=learned.support(vessel["mmsi"],vessel["name"],rule,sample)
                        if learning.valid_geo(sample.get("geo_cell")):
                            data["manoeuvre_geo_feedback_count"]=learned.geo_support(rule,sample)
                except (OSError,ValueError,sqlite3.Error):
                    pass
            return data

    def forget_ship_manoeuvre(self,approval_id):
        with self.lock:
            rule=learning.forget_ship(self.root,approval_id)
            # Do not erase tracks, other rules, place learning or history.
            self.generation+=1
            self.checks.pop(rule,None)
            return self.snapshot()

    def clear_manoeuvre_learning(self,confirmation):
        if confirmation!="CLEAR BEHAVIOUR":
            raise ValueError("Type CLEAR BEHAVIOUR to confirm.")
        with self.lock:
            learning.clear(self.root)
            self.reset_motion()
            self.generation+=1
            for key in learning.RULES:
                self.checks.pop(key,None)
                self.streak.pop(key,None)
            return self.snapshot()

    def alert_action(self,action,rule,event_id,*,now=None):
        if action not in ("acknowledge","reset") or rule not in RULES or not isinstance(event_id,str):
            raise ValueError("Invalid alert action.")
        now=time.time() if now is None else now
        with self.lock:
            candidate=deepcopy(self.get_state())
            previous=candidate["active"].get(rule)
            if not previous or previous["id"]!=event_id:
                raise ValueError("Alert has changed; refresh before retrying.")
            if action=="acknowledge" and previous.get("acknowledged_at"):
                return self.snapshot()
            transition="acknowledged" if action=="acknowledge" else "reset"
            stamp=reception.utc(int(now))
            event=dict(previous,transition=transition,timestamp=stamp)
            if action=="acknowledge":
                previous["acknowledged_at"]=stamp
            else:
                candidate["active"].pop(rule)
            record_transition(candidate,event)
            save(self.root,candidate)
            self.state=candidate
            if action=="reset":
                self.streak.pop(rule,None)
                if rule=="ais_motion" or rule in (*NAV_RULES,*hazards.RULES):
                    self.reset_motion()
                self.generation+=1
            return self.snapshot()

    def recheck(self,permitted,*,now=None):
        # A fresh diagnostic sample is not a scheduled confirmation.
        now=time.time() if now is None else now
        with self.lock:
            if not permitted() or not self.get_state()["enabled"]:
                raise ValueError("Monitoring is paused.")
            generation=self.generation
        checks=classify_adsb_traffic(dict(collect(self.root,now)))
        checks.pop("_motion_observations",None)
        checks.pop("_navigation_observations",None)
        checks.pop("_ais_input_sample",None)
        checks["ais_input"]=result("unknown","Raw input confirmation only advances during scheduled observations")
        for key in ("ais_motion",*NAV_RULES,*hazards.RULES):
            checks[key]=result("unknown","Movement confirmation only advances during scheduled observations")
        with self.lock:
            if generation!=self.generation or not permitted():
                raise ValueError("Monitor changed; retry the recheck.")
            data=self.snapshot()
            data["recheck"]={"observed_utc":reception.utc(int(now)),"checks":checks}
            return data

    def snapshot(self, *, history_limit=12):
        with self.lock:
            try:
                state=self.get_state()
            except (OSError,ValueError) as exc:
                return {"kind":"anomaly_detection","status":"unavailable","reason":str(exc)[:160],
                        "enabled":False,"mqtt":False,"active":[],"history":[],"checks":{}}
            monitor_status="monitoring" if self.running and state["enabled"] else "paused"
            checks={key:dict(self.checks.get(key,result("unknown","Not observed")),title=title,
                             consecutive=self.streak.get(key,("",0))[1],
                             confirm_required=confirmation_count(key),clear_required=CLEAR,
                             severity=severity(key),advice=ADVICE[key]) for key,title in RULES.items()}
            for key,row in checks.items():
                row["presentation"]=check_presentation(key,row,checks,monitor_status)
            try:
                behaviour=learning.load(self.root).summary()
            except (OSError,ValueError,sqlite3.Error):
                behaviour={"status":"unavailable","required":learning.REQUIRED,"recent":[]}
            return {"kind":"anomaly_detection","status":monitor_status,
                    "manoeuvre_learning":behaviour,
                    "maritime_geography":dict(zones.status(self.root),hazards=hazard_map.status(self.root),adaptive=adaptive_map.status(self.root)),
                    "enabled":state["enabled"],"mqtt":state["mqtt"],"observed_utc":self.last,
                    "auto_analysis":state.get("auto_analysis",False),
                    "auto_recovery":state.get("auto_recovery",False),
                    "auto_ais_recovery":state.get("auto_ais_recovery",False),
                    "ais_recovery_last_utc":reception.utc(int(state["ais_recovery_last_epoch"])) if state.get("ais_recovery_last_epoch") else None,
                    "recovery_last_utc":reception.utc(int(state["recovery_last_epoch"])) if state.get("recovery_last_epoch") else None,
                    "incident_overflow":state.get("incident_overflow",False),
                    "incident_jobs":[dict(job,title=RULES[job["rule"]],
                        status="running" if job["id"]==self.incident_running and job["status"]=="interrupted" else job["status"])
                        for job in state.get("incident_jobs",[])],
                    "active":[active_alert_view(event) for event in state["active"].values()],"history":state["history"][:history_limit],
                    "checks":checks,
                    "error":self.error,"memory_error":self.memory_error,"memory_pending":len(state["outbox"]),
                    "memory_overflow":state.get("memory_overflow",False),"mqtt_result":self.mqtt_result,
                    "scope":"Advisory only; 5 consecutive minute observations open rate/density warnings, 3 open other technical alerts and 3 normal observations clear an alert. Movement requires 3 distinct fresh reports for the same ordinary commercial vessel after a reported speed drop from >=6 to <=0.5 kn; observation window 10 min. Course check: >=90 degree COG change with following report within 30 degrees; speed >=3 kn. At <=6 kn, corroborated recent nearby stationary reports or opposing stable reported heading plus aligned ground displacement are informational, not proof of normal harbour manoeuvres. Legacy matching operator-approved course and circular movement examples are informational after three independent approvals for the same vessel and cell. Normal place requires three distinct vessels in separated windows in the same fine geographic cell, with matching type, approach, signed turn and similar speed. Normal ship directly approves only a similar measured pattern for the same MMSI, name and profile, independent of location and absolute approach direction. Independent inconsistencies and hazards remain active. Water taxi feedback remains vessel-specific. Passenger services include ferries, passenger vessels / Waterbus and recognized water taxis. A closely time-matched moving nearby vessel ahead before a turn, with closing then increasing separation and aligned ground movement, may provide possible traffic-avoidance context. A measured approach and three stable stopped reports within 75 m of the same mapped ferry terminal or berth may indicate a passenger stop. Confirmed speed drops alone for recognized water taxis are always informational, regardless of position stability, course alignment or mapped berth context. Plausible displacement and stable stationary reports within 40 m provide optional stop context; independent navigation and hazard checks remain active. Mean speed decrease below 0.06 kn/s between observed reports is informational; sparse reports do not establish instantaneous braking. Three independent legacy vessel-specific approvals of a similar speed drop, approach, duration and cell are informational. An explicit Normal ship approval also matches comparable speed and report interval for that vessel across locations and compass directions, not other speed drops. A fast passenger-service approach followed by two low-speed reports with plausible aligned ground legs may indicate a slow turn. A single course-change rule observation for a recognized water taxi is informational at any speed unless an independent AIS inconsistency also occurs; circular, erratic, mapped-land and possible-contact checks remain independent. Recognized sightseeing and event vessels (curated MMSI identities, no name-only match) may have informational course changes when the measured approach lies along the reported turning arc and the departure agrees with reported course, or a single coherent near-return (300–450 degrees) with corroborated ground legs; speed-drop policy, repeated/erratic turning, mapped land, contact and consistency checks remain independent. A sharp turn at low speed may be informational when received approach and departure legs align with COG inside mapped water and a nearby water edge is corroborated by explicit mapped land or quay. Unknown or ambiguous geometry does not qualify; independent hazard and inconsistency checks remain active. These are informational, not verified intent or safety; no route, timetable or collision prediction. Other changes still warn. Possible circle: >=7 moving reports, >=300 degrees coherent turning, near return, within 20 min. Consistency: two consecutive position intervals imply >70 kn and >3x both reported speeds plus 20 kn. Report ages are last-signal estimates, not guaranteed position timestamps. Recognized amphibious vehicles have informational isolated sharp turns and confirmed speed drops even without usable map geometry, provided the same verified profile is present throughout the observation. Positive mapped land movement and land/water transitions retain their specific informational labels; without corroborated geography no road or transition is asserted. Repeated turns and loops are informational only on positively mapped land; AIS consistency and contact observations remain independent. Additional hazard observations require two separately corroborated near-return turns, repeated alternating sharp course changes, repeated actual moving positions within explicit mapped land use, an abrupt stable stop after a measured approach to an explicitly mapped bridge pier, quay, lock boundary or shoreline, or synchronized converging and stopping AIS tracks. Optional regional geometry is incomplete and is never a navigational chart; opt-in adaptive coverage selects bounded additional coarse tiles from seven days of corroborated observation time buckets. No actual impact, grounding, defect, future collision, distress, spoofing or wrongdoing is inferred. ADS-B sample alerts require 3 distinct recent minute intervals of zero processed samples and zero messages, or dropped/processed >=5%; drop ratio clears at <=1%. Missing data is unknown. AIS raw input checks require distinct native byte and message counters from the same runtime; three unchanged intervals after previous input confirm an observation, missing diagnostics never trigger restart. Optional confirmed AIS and ADS-B flow restarts use existing Receiver Manager authority, one attempt per episode and independent 15-minute cooldowns; no model control. ADS-B field quality: 3 distinct fresh snapshots, at least 10 comparable reports, >=5 outside local diagnostic bounds and >=20% affected; clears at <=5%. Not a flight safety assessment. Density is simultaneous received targets, not unique vessels or flights: >=2x or <=0.5x baseline and >=10 target difference. Rates/density compare 15 min with median of at least 3 valid active windows at the same local clock: same weekday in prior 8 weeks, otherwise matching weekday/weekend type in prior 28 days. Ambiguous DST windows excluded; no cross-type fallback. Local station timezone, not browser timezone. Historical min/max descriptive only. Common calendar occasions are labelled and excluded from ordinary ADS-B reference windows; no annual or country-specific public-holiday model. A low received ADS-B rate and density are informational only with paired comparable active windows, proportionate target/message decline, comparable observed range and positive fresh technical diagnostics. No total traffic or proven receiver health is inferred. Independent technical rules are unchanged. Rate drop >=60%, clear at >=60% of baseline. Missing/idle data does not prove recovery. Operator reset is not a repair; optional guarded decoder restarts only."}

    def tick(self, permitted, *, now=None):
        now=time.time() if now is None else now
        with self.lock:
            state=self.get_state()
            if not permitted() or not state["enabled"]:
                self.running=False
                self.streak.clear()
                self.reset_motion()
                return
            generation=self.generation
        checks=dict(collect(self.root,now))
        observations=checks.pop("_motion_observations",None)
        navigation=checks.pop("_navigation_observations",None)
        ais_sample=checks.pop("_ais_input_sample",None)
        with self.lock:
            if generation!=self.generation:
                return
            if not permitted() or not self.get_state()["enabled"]:
                self.running=False
                self.streak.clear()
                self.reset_motion()
                return
            candidate=deepcopy(self.get_state())
            streak=deepcopy(self.streak)
            if self.last_epoch is None or not 0<now-self.last_epoch<=150:
                streak.clear()
                self.reset_motion()
            checks["ais_input"]=ais_input_check(self.ais_input_previous,ais_sample)
            self.ais_input_previous=ais_sample if isinstance(ais_sample,dict) and ais_sample.get("status")=="ok" else None
            geography=zones.Context(zones.cache(self.root).get("points",[])) if navigation else None
            if navigation:
                try:
                    adaptive_map.observe(self.root,self.navigation_history,navigation,now)
                    geography=adaptive_map.extend_points(self.root,now,geography)
                except (OSError,ValueError,TypeError,KeyError,OverflowError) as exc:
                    LOG.warning("Adaptive map observation unavailable: %s",type(exc).__name__)
            reviewed=reviewed_observations(candidate,now)
            approved=None
            if navigation or observations:
                try:
                    approved=learning.load(self.root)
                except (OSError,ValueError,sqlite3.Error) as exc:
                    LOG.warning("Vessel behaviour memory unavailable; ordinary alerts retained: %s",exc)
            # Load the same opt-in geometry before the speed/course observers.
            # Missing/disabled geometry never proves amphibious land or
            # transition context; isolated turn/speed policy uses the profile.
            maps={}
            try:
                if navigation and zones.settings(self.root).get("enabled") is True:
                    maps=hazard_map.active(self.root,now)
                    maps=adaptive_map.extend_geometry(self.root,now,maps)
            except (OSError,ValueError,TypeError,KeyError,OverflowError) as exc:
                LOG.warning("Maritime map context unavailable: %s",type(exc).__name__)
            previous_navigation=self.navigation_history
            nav_checks,self.navigation_history=navigation_checks(previous_navigation,navigation,now,approved,geography,reviewed,areas=maps.get("areas"),ferry_routes=self.ferry_routes,structures=maps.get("structures"))
            checks.update(nav_checks)
            checks["ais_motion"], self.motion_previous, self.motion_pending=motion_check(
                self.motion_previous,self.motion_pending,observations,now,geography,reviewed,approved,areas=maps.get("areas"),
                traffic_history=self.navigation_history,ferry_routes=self.ferry_routes)
            # Independent contact and position consistency observations
            # remain active for amphibious vehicles.
            try:
                checks.update(hazards.checks(previous_navigation,self.navigation_history,navigation,now,maps,geography))
                if zones.settings(self.root).get("enabled") is not True:
                    for key in ("ais_land_track","ais_structure_contact"):
                        checks[key]=result("unknown","Optional hazard geometry is disabled or paused")

            except (OSError,ValueError,TypeError,KeyError,OverflowError) as exc:
                LOG.warning("Maritime hazard observation unavailable: %s",type(exc).__name__)
                checks.update({r:result("unknown","Hazard observation unavailable; existing AIS checks remain active") for r in hazards.RULES})
            # Do not let a cached or overlapping statistics interval count
            # as a new independent scheduled observation.
            row=checks.get("adsb_samples",{})
            end=row.get("window_end_epoch")
            start=row.get("window_start_epoch")
            if end is not None and start is not None:
                if self.adsb_window_end is not None and (end-self.adsb_window_end<45 or start<self.adsb_window_end-10):
                    for key in ADSB_WINDOW_RULES:
                        checks[key]=result("unknown","Waiting for a distinct fresh readsb statistics interval")
                else:
                    self.adsb_window_end=end
            stamp=checks.get("adsb_fields",{}).get("snapshot_epoch")
            if stamp is not None:
                if self.adsb_field_stamp is not None and stamp-self.adsb_field_stamp<30:
                    checks["adsb_fields"]=result("unknown","Waiting for a distinct fresh aircraft snapshot")
                else:
                    self.adsb_field_stamp=stamp
            checks=classify_adsb_traffic(checks)
            try:
                record_information(self.root,checks,now)
            except (OSError,ValueError,sqlite3.Error) as exc:
                LOG.warning("Informational AIS manoeuvre could not be saved: %s",type(exc).__name__)
            events=advance(candidate,streak,checks,now)
            if events:
                save(self.root,candidate)
                self.state=candidate
            self.streak=streak
            self.checks=checks
            self.last=reception.utc(int(now))
            self.last_epoch=now
            self.running=True
            self.error=""
            # Retry durable local memory outbox, bounded work per tick.
            for event in self.get_state()["outbox"][:5]:
                try:
                    persist_memory(self.root,event)
                    candidate=deepcopy(self.get_state())
                    candidate["outbox"].pop(0)
                    save(self.root,candidate)
                    self.state=candidate
                    self.memory_error=""
                except (OSError,sqlite3.Error,ValueError) as exc:
                    self.memory_error=str(exc)[:160]
                    break
            if self.get_state()["mqtt"]:
                from core import emergency_monitor
                for event in events:
                    self.mqtt_result=emergency_monitor.publish_station_anomaly(event)

    def incident_tick(self,permitted,*,now=None):
        """One low-priority job; never hold the monitor lock during model inference."""
        from core import local_ai
        now=time.time() if now is None else now
        with self.lock:
            state=self.get_state()
            if not permitted() or not state["enabled"] or not state.get("auto_analysis") or not self.running:
                return
            candidate=deepcopy(state)
            changed=False
            for job in candidate["incident_jobs"]:
                age=now-datetime.fromisoformat(job["opened_utc"]).timestamp()
                if job["status"]=="queued" and not 0<=age<=INCIDENT_MAX_AGE:
                    job["status"]="expired"
                    changed=True
                elif job["status"]=="interrupted" and job["id"]!=self.incident_running:
                    job["status"]="failed"
                    job["answer"]="Previous automatic analysis was interrupted; not retried."
                    changed=True
            if changed:
                save(self.root,candidate)
                self.state=candidate
            if now-self.get_state()["incident_last_attempt"]<INCIDENT_COOLDOWN or self.incident_running is not None:
                return
            if not any(j["status"]=="queued" for j in self.get_state()["incident_jobs"]):
                return
        # Manual requests already using the shared engine win; no blocking wait.
        if not local_ai.LOCK.acquire(blocking=False):
            return
        try:
            if not permitted():
                return
            try:
                local_ai.preflight()
            except (OSError,RuntimeError):
                return
            with self.lock:
                candidate=deepcopy(self.get_state())
                if (not permitted() or not candidate["enabled"] or not candidate["auto_analysis"]
                        or not self.running or now-candidate["incident_last_attempt"]<INCIDENT_COOLDOWN):
                    return
                queued=[j for j in candidate["incident_jobs"] if j["status"]=="queued"
                        and 0<=now-datetime.fromisoformat(j["opened_utc"]).timestamp()<=INCIDENT_MAX_AGE]
                if not queued:
                    return
                # Critical technical alerts before warnings; oldest first within priority.
                job=min(queued,key=lambda j:(severity(j["rule"])!="critical",j["opened_utc"]))
                job["status"]="interrupted"
                candidate["incident_last_attempt"]=now
                save(self.root,candidate)
                self.state=candidate
                self.incident_running=job["id"]
                evidence={"kind":"incident_analysis","title":RULES[job["rule"]],
                          "opened_utc":job["opened_utc"],"observation":job["observation"],
                          "scope":"Historical alert at opening, not current station status. Aggregate evidence only. AIS movement and map context cannot verify an impact, grounding, steering defect or safety."}
            try:
                answer=local_ai.infer("In two short English sentences, state the observation and uncertainty, then one safe manual check. No headings or lists.",evidence=evidence)
                status="completed"
                if not isinstance(answer,str) or not answer.strip():
                    raise RuntimeError("Empty incident assessment")
                answer=answer.strip()
                if len(answer)>INCIDENT_TEXT_LIMIT or (local_ai._last_inference or {}).get("truncated"):
                    answer=answer[:INCIDENT_TEXT_LIMIT-24]+" [Answer limited]"
            except (OSError,RuntimeError,ValueError,TypeError,KeyError,IndexError) as exc:
                LOG.warning("Automatic incident analysis failed: %s",type(exc).__name__)
                status,answer="failed","Local AI could not complete this assessment. Use Analyze with AI for a manual assessment."
            with self.lock:
                candidate=deepcopy(self.get_state())
                row=next((j for j in candidate["incident_jobs"] if j["id"]==job["id"]),None)
                if row is not None and row["status"]=="interrupted":
                    if permitted() and candidate["enabled"] and candidate["auto_analysis"]:
                        row.update(status=status,answer=answer)
                    else:
                        row.update(status="cancelled",answer="")
                    save(self.root,candidate)
                    self.state=candidate
        finally:
            with self.lock:
                self.incident_running=None
            local_ai._progress=""
            local_ai.LOCK.release()

    def incident_worker(self,permitted):
        while True:
            try:
                self.incident_tick(permitted)
                if permitted():
                    from core.features import intelligence_features
                    if intelligence_features()["ais"]:
                        zones.schedule(self.root)
                        hazard_map.schedule(self.root)
                        adaptive_map.schedule(self.root)
            except Exception as exc:
                LOG.warning("Automatic incident observer failed: %s",type(exc).__name__)
            time.sleep(15)

    def worker(self, permitted):
        while True:
            try:
                self.tick(permitted)
            except Exception as exc:
                with self.lock:
                    self.error=f"{type(exc).__name__}: {exc}"[:160]
                    self.running=False
                    self.streak.clear()
                    self.reset_motion()
                LOG.warning("Anomaly monitor observation failed: %s",exc)
            time.sleep(INTERVAL)


FEED_CATEGORIES=("all","maritime","aviation","station","recovery","open")
FEED_LIMIT=40


def feed_category(rule):
    if rule.startswith("ais_") and rule not in ("ais_service","ais_input"):
        return "maritime"
    if rule.startswith("adsb_") and rule!="adsb_service":
        return "aviation"
    return "station"


def feed_snapshot(root, category="all", *, now=None):
    """Merge existing read-only retained incidents; never start an observer or model."""
    from core import local_ai_recovery as recovery
    if category not in FEED_CATEGORIES:
        raise ValueError("Invalid Intelligence Feed filter.")
    now=time.time() if now is None else now
    observed=instance(root).snapshot(history_limit=HISTORY)
    recovered=recovery.snapshot(root,now=now)
    available=observed["status"]!="unavailable"
    active={e["id"]:e for e in observed.get("active",[])}
    jobs={j["id"]:j for j in observed.get("incident_jobs",[])}
    episodes={}
    for event in observed.get("history",[]):
        episodes.setdefault(event["id"],[]).append(event)
    for ident,event in active.items():
        episodes.setdefault(ident,[event])
    for ident in jobs:
        episodes.setdefault(ident,[])
    entries=[]
    for ident,events in episodes.items():
        current=active.get(ident)
        job=jobs.get(ident)
        latest=events[0] if events else current
        opening=next((e for e in events if e["transition"]=="opened"),None) or current
        rule=(latest or job)["rule"]
        transition=latest["transition"] if latest else "not_retained"
        state=("open" if current else "cleared" if transition=="cleared" else
               "reset" if transition=="reset" else "normal_manoeuvre" if transition=="normal_manoeuvre" else "not_open" if available and latest else "unknown")
        source=opening or latest or {}
        row={"id":ident,"category":feed_category(rule),"source":"Anomaly Detection","rule":rule,
             "title":RULES[rule],"time_utc":latest["timestamp"] if latest else job["opened_utc"],
             "opened_utc":opening["timestamp"] if opening else job["opened_utc"] if job else None,
             "state":state,"severity":severity(rule),"transition":transition,
             "acknowledged":bool(current and current.get("acknowledged_at")),
             "observation":opening["detail"] if opening else job["observation"] if job else latest["detail"],
             "opening_retained":bool(opening or job),
             "latest_detail":latest["detail"] if latest else None,
             "local_vessels":(current or latest or source).get("local_vessels",source.get("local_vessels",[])),
             "local_vessels_omitted":source.get("local_vessels_omitted",0),
             "analysis":({"status":job["status"],"answer":job["answer"]} if job else None)}
        entries.append(row)
    for item in recovered.get("recent",[]):
        outcome=item["outcome"]
        entries.append({"category":"recovery","source":"Receiver recovery history","rule":"receiver_recovery",
                        "title":item["receiver"]+" receiver recovery","time_utc":item["time_utc"],
                        "opened_utc":None,"state":outcome,"severity":None,"transition":outcome,
                        "acknowledged":False,"observation":recovery.outcome_text(outcome),
                        "opening_retained":False,"latest_detail":None,"analysis":None,
                        "service":item.get("service"),"attempts":item.get("attempts"),
                        "duration_seconds":item.get("seconds")})
    entries.sort(key=lambda e:datetime.fromisoformat(e["time_utc"]).timestamp(),reverse=True)
    matched=[e for e in entries if category=="all" or (category=="open" and e["state"]=="open")
             or e["category"]==category]
    shown=matched[:FEED_LIMIT]
    return {"kind":"intelligence_feed","observed_utc":reception.utc(int(now)),
            "status":"ok" if available and recovered["status"]=="observed" else "partial" if available or recovered["status"]!="unavailable" else "unavailable",
            "filter":category,"entries":shown,"matched":len(matched),"retained_total":len(entries),
            "open_alert_count":len(active) if available else None,
            "analysis_count":sum(j["status"]=="completed" for j in jobs.values()) if available else None,
            "monitor_status":observed["status"],"monitor_observed_utc":observed.get("observed_utc"),
            "recovery_status":recovered["status"],"recovery_scan_utc":recovered.get("last_scan_utc"),
            "incident_overflow":observed.get("incident_overflow",False),
            "scope":"Recent retained episodes: up to 40 alert transitions, all open alerts, 10 AI assessments and 10 receiver episodes (last 30 days). One row per alert identity, sorted by latest retained alert transition or receiver episode start, not AI completion time. Filter applies to retained entries only. Missing history does not prove no events. Closed/reset is not proof of repair; receiver verification is not proof of lasting repair. Read-only."}


def feed_model_evidence(data):
    """Bounded aggregate excerpt; local vessel identifiers and generated text stay out."""
    rows=data["entries"][:8]
    return {k:data[k] for k in ("kind","observed_utc","status","filter","matched","open_alert_count",
                                "monitor_status","recovery_status","scope")}|{
        "excerpt_count":len(rows),"entries":[{k:e.get(k) for k in
            ("category","title","time_utc","state","transition","opening_retained","acknowledged")}|
            {"observation":e["observation"][:180],"analysis_status":(e.get("analysis") or {}).get("status")}
            for e in rows]}


_instance=None
_start_lock=threading.Lock()
_started=False


def instance(root):
    global _instance
    with _start_lock:
        if _instance is None or _instance.root!=root:
            _instance=Monitor(root)
        return _instance


def start_worker(root,permitted):
    global _started
    monitor=instance(root)
    with _start_lock:
        if _started:
            return
        _started=True
        threading.Thread(target=monitor.worker,args=(permitted,),name="sdrcc-anomaly-monitor",daemon=True).start()
        threading.Thread(target=monitor.incident_worker,args=(permitted,),name="sdrcc-incident-assessment",daemon=True).start()
