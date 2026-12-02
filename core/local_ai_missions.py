"""Read-only aggregate of atomically published Mission History records."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
import math
import time

from core import local_ai_reception as reception

SOURCE = "data/state/mission_history.json"
MAX_BYTES = 8 * 1024 * 1024
MAX_RECORDS = 500
MAX_GROUPS = 8
COMPLETED = {"SUCCESS", "NO IMAGES", "NO SYNC", "NO SIGNAL", "FAILED"}
PERIODS = {"all": None, "30d": 30*86400, "7d": 7*86400, "24h": 86400}


def numeric(value, low, high):
    if isinstance(value,bool):
        return None
    try:
        value=float(value)
        return value if math.isfinite(value) and low<=value<=high else None
    except (TypeError,ValueError,OverflowError):
        return None


def safe_label(value):
    return " ".join(str(value or "Unknown").split())[:64]


def timestamp(value):
    if not isinstance(value,str):
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except (ValueError,OverflowError,OSError):
        return None


def simulated(row):
    return (str(row.get("pipeline") or "").lower().startswith("simulation_")
            or "/simulations/" in str(row.get("output_path") or "").replace("\\","/").lower()
            or row.get("simulated") is True or row.get("virtual") is True)


def summary(rows):
    counts=Counter(str(r.get("result") or "").strip().upper() for r in rows)
    known=sum(counts[k] for k in COMPLETED)
    snr=[v for r in rows if (v:=numeric(r.get("peak_snr_db"),-100,100)) is not None]
    images=[v for r in rows if (v:=numeric(r.get("image_count"),0,1e7)) is not None and v.is_integer()]
    frames=[v for r in rows if (v:=numeric(r.get("frames"),0,1e12)) is not None and v.is_integer()]
    quality=[v for r in rows if (v:=numeric(r.get("quality_score"),0,100)) is not None]
    duration=[v for r in rows if (v:=numeric(r.get("duration_seconds"),0,86400*7)) is not None]
    return {"missions":len(rows),"completed":known,"success":counts["SUCCESS"],
            "success_pct":round(100*counts["SUCCESS"]/known,1) if known else None,
            "cancelled":counts["CANCELLED"],"unknown_result":len(rows)-known-counts["CANCELLED"],
            "results":{k:counts[k] for k in sorted(COMPLETED|{"CANCELLED"}) if counts[k]},
            "peak_snr_mean_db":round(sum(snr)/len(snr),2) if snr else None,
            "peak_snr_best_db":max(snr) if snr else None,"snr_samples":len(snr),
            "images":int(sum(images)) if images else None,"image_samples":len(images),
            "frames":int(sum(frames)) if frames else None,"frame_samples":len(frames),
            "quality_mean_pct":round(sum(quality)/len(quality),1) if quality else None,"quality_samples":len(quality),
            "duration_mean_s":round(sum(duration)/len(duration),1) if duration else None}


def group_summary(rows, key):
    groups=defaultdict(list)
    for row in rows:
        groups[safe_label(row.get(key))].append(row)
    ordered=sorted(groups.items(),key=lambda item:(-len(item[1]),item[0]))
    # Compact evidence; counts for omitted groups explicitly reported.
    return {"groups":[{"name":name,**{k:v for k,v in summary(items).items() if k in (
        "missions","completed","success","success_pct","peak_snr_mean_db","peak_snr_best_db","snr_samples","images","image_samples")}}
        for name,items in ordered[:MAX_GROUPS]],
        "omitted_groups":max(0,len(ordered)-MAX_GROUPS)}


def elevation_band(elevation):
    return 0 if elevation<30 else 1 if elevation<60 else 2


ELEVATION_LABELS=("0–29°","30–59°","60–90°")
TREND_LIMIT=6
TREND_MIN=3
TREND_SCOPE=("Two equal non-overlapping windows within the selected period (All: last 60 days). "
             "Only dated known completed missions, no known simulations. Match exact recorded satellite, pipeline, physical receiver serial and maximum elevation band. "
             "Receiver serial is used locally for matching, never returned. At least 3 completed missions in each window for success comparison and 3 measured values in each for SNR/quality. "
             "SNR change is dB, success and recorded quality score changes are percentage points. "
             "No controlled test of antenna, gain, receiver, weather or propagation; no causal conclusions. Missing data is unknown.")


def matched_trends(rows, period, now):
    span=PERIODS[period] or 60*86400
    middle=now-span/2
    start=now-span
    base={"scope":TREND_SCOPE,"prior_start_utc":reception.utc(int(start)),
          "current_start_utc":reception.utc(int(middle)),"end_utc":reception.utc(int(now)),
          "min_samples":TREND_MIN}
    cohorts=defaultdict(lambda:[[],[]])
    excluded=0
    eligible=0
    for row in rows:
        stamp=timestamp(row.get("ended_at"))
        if (simulated(row) or stamp is None or not start<stamp<=now
                or str(row.get("result") or "").strip().upper() not in COMPLETED):
            continue
        satellite,pipeline,serial=(str(row.get(k) or "").strip() for k in ("satellite","pipeline","receiver_serial"))
        elev=numeric(row.get("max_elevation"),0,90)
        if (not all(v and v.casefold() not in ("unknown","-","none","n/a") and len(v)<=128 for v in (satellite,pipeline,serial))
                or elev is None):
            excluded+=1
            continue
        eligible+=1
        cohorts[(satellite,pipeline,serial,elevation_band(elev))][int(stamp>middle)].append(row)
    result=[]
    for (satellite,pipeline,serial,band),(prior,current) in cohorts.items():
        p,c=summary(prior),summary(current)
        enough=p["completed"]>=TREND_MIN and c["completed"]>=TREND_MIN
        def delta(field,count):
            return round(c[field]-p[field],2) if enough and c[count]>=TREND_MIN and p[count]>=TREND_MIN and c[field] is not None and p[field] is not None else None
        # A label change must not split a known physical receiver; a serial
        # must not be used as a display label. Number cohorts independently.
        labels={safe_label(r.get("receiver")) for r in prior+current if r.get("receiver") and serial not in str(r["receiver"])}
        result.append({"satellite":safe_label(satellite),"pipeline":safe_label(pipeline),
            "receiver":", ".join(sorted(labels))[:64] if labels else "Recorded hardware",
            "elevation":ELEVATION_LABELS[band],
            "prior_completed":p["completed"],"current_completed":c["completed"],
            "prior_success_pct":p["success_pct"],"current_success_pct":c["success_pct"],
            "success_change_pp":delta("success_pct","completed"),
            "prior_snr_db":p["peak_snr_mean_db"],"current_snr_db":c["peak_snr_mean_db"],
            "prior_snr_samples":p["snr_samples"],"current_snr_samples":c["snr_samples"],
            "snr_change_db":delta("peak_snr_mean_db","snr_samples"),
            "prior_quality_pct":p["quality_mean_pct"],"current_quality_pct":c["quality_mean_pct"],
            "prior_quality_samples":p["quality_samples"],"current_quality_samples":c["quality_samples"],
            "quality_change_pp":delta("quality_mean_pct","quality_samples"),
            "status":"comparable" if enough else "insufficient"})
    result.sort(key=lambda r:(-min(r["prior_completed"],r["current_completed"]),
                             -(r["prior_completed"]+r["current_completed"]),r["satellite"],r["pipeline"],r["receiver"],r["elevation"]))
    for index,row in enumerate(result[:TREND_LIMIT],1):
        row["cohort"]=index
    return dict(base,status="ok" if any(r["status"]=="comparable" for r in result) else "insufficient",
                eligible_missions=eligible,missing_match_fields=excluded,total_cohorts=len(result),
                omitted_cohorts=max(0,len(result)-TREND_LIMIT),cohorts=result[:TREND_LIMIT])


def elevation_summary(rows):
    groups={"0–29°":[],"30–59°":[],"60–90°":[],"Unknown":[]}
    for row in rows:
        v=numeric(row.get("max_elevation"),0,90)
        key="Unknown" if v is None else ELEVATION_LABELS[elevation_band(v)]
        groups[key].append(row)
    return [{"name":key,**{k:v for k,v in summary(items).items() if k in (
        "missions","completed","success_pct","peak_snr_mean_db","snr_samples")}}
        for key,items in groups.items() if items]


def snapshot(root, period="all", *, now=None):
    if period not in PERIODS:
        raise ValueError("Invalid mission history period")
    now=time.time() if now is None else now
    span=PERIODS[period]
    base={"kind":"mission_analyst","observed_utc":reception.utc(int(now)),"source":SOURCE,"period":period,
          "scope":"Stored completed/cancelled mission records only (up to 500 retained). Known simulation records excluded. Success denominator excludes cancelled and unknown outcomes. SNR is peak SNR per mission; not a controlled comparison of satellite, receiver or antenna. No future pass predictions."}
    path=root/SOURCE
    try:
        # Writer uses atomic replacement. Reading a single file descriptor
        # provides a consistent old or new snapshot, without creating locks.
        with path.open("rb") as handle:
            raw=handle.read(MAX_BYTES+1)
        if len(raw)>MAX_BYTES:
            raise ValueError("History exceeds byte limit")
        rows=json.loads(raw)
        if not isinstance(rows,list) or len(rows)>MAX_RECORDS or any(not isinstance(r,dict) for r in rows):
            raise ValueError("Unexpected mission history schema")
    except (OSError,ValueError,UnicodeError):
        return dict(base,status="unavailable",reason="Mission History missing, unreadable or exceeds safety limits.")
    selected=[]
    excluded=0
    undated=0
    for row in rows:
        if simulated(row):
            excluded+=1
            continue
        stamp=timestamp(row.get("ended_at")) 
        if stamp is None:
            undated+=1
        if span is not None and (stamp is None or not now-span<stamp<=now):
            continue
        selected.append(row)
    return dict(base,status="ok" if selected else "no_missions",retained_records=len(rows),
                excluded_simulations=excluded,undated_records=undated,
                summary=summary(selected),satellites=group_summary(selected,"satellite"),
                receivers=group_summary(selected,"receiver"),elevation=elevation_summary(selected),
                satellite_performance=matched_trends(selected,period,now) if period!="24h" else None)


def model_evidence(data):
    trends=data.get("satellite_performance")
    if not trends:
        return data
    # Compact row encoding, leaving the full evidence in the browser.
    columns=("cohort","satellite","pipeline","receiver","elevation","status",
             "prior_completed","current_completed","prior_success_pct","current_success_pct","success_change_pp",
             "prior_snr_db","current_snr_db","prior_snr_samples","current_snr_samples","snr_change_db",
             "prior_quality_pct","current_quality_pct","prior_quality_samples","current_quality_samples","quality_change_pp")
    compact={k:v for k,v in trends.items() if k!="cohorts"}
    compact["columns"]=list(columns)
    compact["rows"]=[[row[k] for k in columns] for row in trends["cohorts"]]
    return dict(data,satellite_performance=compact)
