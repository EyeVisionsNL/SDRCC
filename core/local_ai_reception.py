"""Fixed, read-only Reception Analytics evidence for optional Local AI.

No model-controlled SQL, paths or execution. Never use the collector's
connect/report helpers: those may create or migrate the live database.
"""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import math
import re
import sqlite3
import time

WINDOWS = {"24h": 86400, "7d": 604800, "30d": 2592000}
MODES = {"auto", "none", *WINDOWS}
SOURCE = "data/analytics/reception.sqlite3"
MAX_ROWS = 60000
QUERY_SECONDS = 1.5

# Auto mode is deliberately conservative; explicit selection always wins.
RECEPTION = re.compile(r"\b(?:ais|ads[- ]?b|reception|ontvangst|schepen|scheepvaart|schip|vaartuig\w*|vessel\w*|ship\w*|aircraft|airplanes?|vliegtuig\w*|vliegtuigen|bereik|range|targets?)\b", re.I)
PERIODS = (
    ("30d", r"\b(?:30\s*(?:d|days?|dagen)|(?:last|past|afgelopen|laatste)\s+(?:month|maand))\b"),
    ("7d", r"\b(?:7\s*(?:d|days?|dagen)|(?:last|past|afgelopen|laatste)\s+week)\b"),
    ("24h", r"\b(?:24\s*(?:h|hours?|uur)|(?:last|past|afgelopen|laatste)\s+(?:day|dag))\b"),
)


def select_period(question, mode):
    if not isinstance(mode, str) or mode not in MODES:
        raise ValueError("Invalid reception data period.")
    if mode == "none":
        return None
    if mode != "auto":
        return mode
    if not RECEPTION.search(question):
        return None
    found = [period for period, pattern in PERIODS if re.search(pattern, question, re.I)]
    return found[0] if len(found) == 1 else "24h" if not found else None


def utc(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds") if epoch is not None else None


def read_evidence(root, period, *, now=None):
    if period not in WINDOWS:
        raise ValueError("Unsupported analytics period.")
    end = int(time.time() if now is None else now)
    start = end - WINDOWS[period]
    result = {"source": SOURCE, "period": period, "window_start_utc": utc(start),
              "window_end_utc": utc(end), "scope": "whole station; simultaneous sampled targets, not unique totals",
              "sample_interval_seconds": 60, "expected_samples": WINDOWS[period] // 60}
    path = root / SOURCE
    if not path.is_file():
        return dict(result, status="unavailable", reason="Reception database missing.")
    deadline = time.monotonic() + QUERY_SECONDS
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.3)) as db:
            db.execute("PRAGMA query_only=ON")
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            # One consistent snapshot, no write transaction or migration.
            db.execute("BEGIN")
            columns = {row[1] for row in db.execute("PRAGMA table_info(samples)")}
            if "ts" not in columns:
                return dict(result, status="unavailable", reason="Reception samples schema missing.")
            n, first, last = db.execute(
                "SELECT COUNT(*), MIN(ts), MAX(ts) FROM (SELECT ts FROM samples WHERE ts > ? AND ts <= ? LIMIT ?)",
                (start, end, MAX_ROWS + 1)).fetchone()
            if n > MAX_ROWS:
                return dict(result, status="unavailable", reason="Reception query row limit exceeded.")
            result.update(samples=n, first_sample_utc=utc(first), last_sample_utc=utc(last),
                          coverage_pct=round(min(100, 100*n/result["expected_samples"]), 1),
                          latest_sample_age_seconds=end-last if last is not None else None,
                          latest_sample_stale=(end-last > 180) if last is not None else None)
            if not n:
                return dict(result, status="no_samples", reason="No samples in selected period.")
            for service, fields in (
                ("ais", (("targets", "ais_fresh", 1e9), ("rate", "ais_rate", 1e12), ("range_nm", "ais_valid_range", 300))),
                ("adsb", (("targets", "adsb_targets", 1e9), ("rate", "adsb_rate", 1e12), ("range_nm", "adsb_range", 500))),
            ):
                on = service + "_on"
                item = {"active_samples": None, "inactive_samples": None, "unknown_activity_samples": None}
                if on in columns:
                    active, inactive = db.execute(
                        f"SELECT COUNT(CASE WHEN {on}=1 THEN 1 END), COUNT(CASE WHEN {on}=0 THEN 1 END) FROM samples WHERE ts > ? AND ts <= ?",
                        (start, end)).fetchone()
                    item.update(active_samples=active, inactive_samples=inactive, unknown_activity_samples=n-active-inactive)
                for key, col, upper in fields:
                    metric = {"valid_samples": 0, "mean": None, "peak": None}
                    # No legacy AIS total or range fallback. Rate is only taken
                    # from active, validated-era AIS samples, not legacy rows.
                    if on in columns and col in columns and (service != "ais" or "ais_fresh" in columns):
                        validated = " AND typeof(ais_fresh) IN ('integer','real') AND ais_fresh >= 0" if service == "ais" else ""
                        count, mean, peak = db.execute(
                            f"SELECT COUNT({col}), ROUND(AVG({col}),2), MAX({col}) FROM samples "
                            f"WHERE ts > ? AND ts <= ? AND {on}=1 AND typeof({col}) IN ('integer','real') "
                            f"AND {col} BETWEEN 0 AND ?{validated}", (start, end, upper)).fetchone()
                        metric.update(valid_samples=count, mean=mean, peak=peak)
                    item[key] = metric
                result[service] = item
            return dict(result, status="ok")
    except (OSError, sqlite3.Error, ValueError, OverflowError):
        return dict(result, status="unavailable", reason="Reception database could not be read within safety limits.")


# Coarse, aggregate reception diagnostics. Never persist identities or positions.
DIRECTIONS=("N","NE","E","SE","S","SW","W","NW")
COVERAGE_MIN_TARGETS=3
COVERAGE_MIN_MINUTES=60
COVERAGE_SCOPE=("Eight 45-degree true-bearing sectors, observed horizontal range in NM. "
                "Mean simultaneous positioned targets and mean of sampled sector maxima, not unique traffic or RF coverage limits. "
                "Range requires at least three eligible targets in the sector in a minute. "
                "No identities, positions or paths stored. Last 24h vs preceding 7d; "
                "minimum 50% nominal valid minute coverage, and 60 qualifying range minutes in each window for range comparisons. "
                "Same configured station origin only. Missing history is unknown. Traffic, scheduling, altitude and propagation can change results; no causal or fault inference.")


def coverage_home():
    from core import config
    try:
        home=config.get_home_position()
        if not home.get("configured"):
            return None
        lat,lon=float(home["latitude"]),float(home["longitude"])
        if not math.isfinite(lat) or not math.isfinite(lon) or not -90<lat<90 or not -180<=lon<=180:
            return None
        return lat,lon
    except (OSError,ValueError,TypeError,KeyError):
        return None


def coverage_origin(home):
    return hashlib.sha256(("coverage-v1:"+repr(tuple(home))).encode()).hexdigest() if home is not None else None


def sector_sample(home,points,max_nm):
    """Only coarse counts and sector maxima; fewer than 3 targets has no range."""
    if home is None:
        return None
    bins=[[] for _ in DIRECTIONS]
    a1=math.radians(home[0])
    for lat,lon in points:
        if not math.isfinite(lat) or not math.isfinite(lon) or abs(lat)>90 or abs(lon)>180 or (lat==0 and lon==0):
            continue
        a2=math.radians(lat)
        dlon=math.radians(lon-home[1])
        h=math.sin((a2-a1)/2)**2+math.cos(a1)*math.cos(a2)*math.sin(dlon/2)**2
        distance=3440.065*2*math.asin(math.sqrt(min(1,max(0,h))))
        if not 0.1<=distance<=max_nm:
            continue
        bearing=math.degrees(math.atan2(math.sin(dlon)*math.cos(a2),
            math.cos(a1)*math.sin(a2)-math.sin(a1)*math.cos(a2)*math.cos(dlon)))%360
        bins[int((bearing+22.5)//45)%8].append(distance)
    return [[len(values),round(max(values),1) if len(values)>=COVERAGE_MIN_TARGETS else None] for values in bins]


def _decode_sectors(raw,upper):
    if not isinstance(raw,str) or len(raw)>1024:
        return None
    try:
        data=json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data,list) or len(data)!=8:
        return None
    for row in data:
        if (not isinstance(row,list) or len(row)!=2 or type(row[0]) is not int or not 0<=row[0]<=20000
                or (row[0]<COVERAGE_MIN_TARGETS and row[1] is not None)
                or (row[0]>=COVERAGE_MIN_TARGETS and (type(row[1]) not in (int,float) or not math.isfinite(row[1]) or not .1<=row[1]<=upper))):
            return None
    return data


def directional_comparison(root,*,now=None,home=None):
    """Bounded read-only comparison from the existing samples table."""
    end=int(time.time() if now is None else now)
    origin=coverage_origin(coverage_home() if home is None else home)
    base={"status":"unavailable","scope":COVERAGE_SCOPE,"services":{}}
    path=root/SOURCE
    if not origin or not path.is_file():
        return dict(base,reason="Station position or reception history unavailable.")
    deadline=time.monotonic()+QUERY_SECONDS
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=.3)) as db:
            db.execute("PRAGMA query_only=ON")
            db.set_progress_handler(lambda:int(time.monotonic()>=deadline),1000)
            db.execute("BEGIN")
            cols={r[1] for r in db.execute("PRAGMA table_info(samples)")}
            if not {"coverage_origin","ais_coverage","adsb_coverage","ais_on","adsb_on"}<=cols:
                return dict(base,reason="Directional samples are not collected yet.")
            rows=db.execute("SELECT ts,ais_on,adsb_on,ais_coverage,adsb_coverage FROM samples WHERE ts>? AND ts<=? AND coverage_origin=? ORDER BY ts LIMIT ?",(end-8*86400,end,origin,MAX_ROWS+1)).fetchall()
            if len(rows)>MAX_ROWS:
                return dict(base,reason="Directional history row limit exceeded.")
        groups={service:[[],[]] for service in ("ais","adsb")}
        for ts,ais_on,adsb_on,ais_raw,adsb_raw in rows:
            if time.monotonic()>=deadline:
                return dict(base,reason="Directional history time limit exceeded.")
            idx=0 if ts>end-86400 else 1
            for service,on,raw,upper in (("ais",ais_on,ais_raw,300),("adsb",adsb_on,adsb_raw,500)):
                if on==1:
                    decoded=_decode_sectors(raw,upper)
                    if decoded is not None:
                        groups[service][idx].append((ts,decoded))
        result={}
        for service,(current,prior) in groups.items():
            n,m=len(current),len(prior)
            eligible=n>=720 and m>=5040 and current[-1][0]>=end-180
            sectors=[]
            for i,label in enumerate(DIRECTIONS):
                def metric(group,j):
                    values=[sample[i][j] for _,sample in group if sample[i][j] is not None]
                    return len(values),round(sum(values)/len(values),2) if values else None
                _,ct=metric(current,0); _,pt=metric(prior,0)
                crn,cr=metric(current,1); prn,pr=metric(prior,1)
                def delta(a,b,allowed):
                    return round(100*(a-b)/b,1) if allowed and a is not None and b is not None and b>0 else None
                sectors.append({"direction":label,"current_targets":ct,"prior_targets":pt,
                    "target_change_pct":delta(ct,pt,eligible),"current_range_nm":cr,"prior_range_nm":pr,
                    "current_range_minutes":crn,"prior_range_minutes":prn,
                    "range_change_pct":delta(cr,pr,eligible and crn>=COVERAGE_MIN_MINUTES and prn>=COVERAGE_MIN_MINUTES)})
            result[service]={"current_minutes":n,"prior_minutes":m,
                "status":"ok" if eligible else "insufficient","sectors":sectors}
        return dict(base,status="ok" if any(v["status"]=="ok" for v in result.values()) else "insufficient",
                    services=result,current_start_utc=utc(end-86400),prior_start_utc=utc(end-8*86400),
                    end_utc=utc(end))
    except (OSError,sqlite3.Error,ValueError,TypeError,OverflowError):
        return dict(base,reason="Directional history could not be read.")
