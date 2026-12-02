"""SDRCC passive reception history, with 90-day retention and activity context.

Historical pre-0.69.16 AIS totals were not freshness-checked. They remain stored
but are deliberately excluded from validated vessel and distance charts.
"""
from __future__ import annotations
from contextlib import closing
import json
import logging
import math
import sqlite3
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from core import config, hf_monitor_backend, mission_engine, receiver_monitor

DB = Path(__file__).resolve().parent.parent / "data" / "analytics" / "reception.sqlite3"
_lock = threading.Lock()
_started = False
_last_sample_error = None


def connect():
    DB.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB, timeout=6)
    db.execute("PRAGMA busy_timeout=6000")
    db.execute("""CREATE TABLE IF NOT EXISTS samples
       (ts INTEGER PRIMARY KEY, ais_on INTEGER, ais_targets INTEGER, ais_rate REAL,
        ais_range REAL, adsb_on INTEGER, adsb_targets INTEGER, adsb_rate REAL,
        adsb_range REAL)""")
    columns = {c[1] for c in db.execute("PRAGMA table_info(samples)")}
    for col, kind in (("ais_fresh", "INTEGER"), ("ais_valid_range", "REAL"),
                      ("mission_on", "INTEGER"), ("marine_on", "INTEGER"),
                      ("airband_on", "INTEGER"), ("ais_catcher_total", "INTEGER"),
                      ("radio_receiver_on", "INTEGER"), ("coverage_origin", "TEXT"),
                      ("ais_coverage", "TEXT"), ("adsb_coverage", "TEXT")):
        if col not in columns:
            db.execute(f"ALTER TABLE samples ADD COLUMN {col} {kind}")
    db.execute("""CREATE TABLE IF NOT EXISTS stats_meta (
        key TEXT PRIMARY KEY, value REAL NOT NULL)""")
    return db


def active(service):
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", service],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=3, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def num(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (ValueError, TypeError):
        return None


def fresh_ais(*, coverage_home=None, coverage_out=None):
    """Count distinct, validated, positioned MMSIs seen <=5 min ago.

    Compute range from station coordinates (great circle in NM) instead of
    trusting feed 'distance', whose units and stale outliers can be misleading.
    """
    raw, _source = receiver_monitor._read_ais_ships()
    if raw is None:
        return None, None
    rows = receiver_monitor._extract_list(raw, ("ships", "vessels", "targets", "data"))
    position = None
    try:
        home = config.get_home_position()
        if home.get("configured"):
            lat, lon = num(home.get("latitude")), num(home.get("longitude"))
            if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
                position = (lat, lon)
    except (OSError, ValueError, TypeError, KeyError):
        pass
    found, ranges = set(), []
    positioned={}
    for ship in rows:
        if not isinstance(ship, dict):
            continue
        mmsi = receiver_monitor._valid_mmsi(ship.get("mmsi"))
        age = receiver_monitor._first_number(ship, ("last_signal", "last_signal_seconds", "age"))
        lat = receiver_monitor._first_number(ship, ("lat", "latitude"))
        lon = receiver_monitor._first_number(ship, ("lon", "longitude"))
        if (not mmsi or age is None or not 0 <= age <= 300 or
                lat is None or lon is None or not -90 <= lat <= 90 or
                not -180 <= lon <= 180 or (lat == 0 and lon == 0) or
                receiver_monitor._safe_number(ship.get("validated")) != 1):
            continue
        if position is not None:
            a1, a2 = math.radians(position[0]), math.radians(lat)
            dlat = a2-a1
            dlon = math.radians(lon-position[1])
            h = math.sin(dlat/2)**2+math.cos(a1)*math.cos(a2)*math.sin(dlon/2)**2
            range_nm = 3440.065*2*math.asin(math.sqrt(min(1.0,max(0.0,h))))
            if range_nm > 300:
                continue
            ranges.append(range_nm)
        found.add(mmsi)
        if coverage_out is not None and coverage_home is not None:
            previous=positioned.get(mmsi)
            if previous is None or age<previous[0]:
                positioned[mmsi]=(age,lat,lon)
    if coverage_out is not None and coverage_home is not None and position==coverage_home and len(rows)<=20000:
        from core.local_ai_reception import sector_sample
        if isinstance(raw,list) or isinstance(raw,dict) and any(isinstance(raw.get(k),(list,dict)) for k in ("ships","vessels","targets","data")):
            coverage_out["sectors"]=sector_sample(coverage_home,((lat,lon) for _,lat,lon in positioned.values()),300)
    return len(found), round(max(ranges),1) if ranges else None


def service_activity():
    try:
        m = mission_engine.get_mission_status()
        mission = int(bool(m.get("active_job")) or
                      str(m.get("phase") or "").upper() not in ("READY", "IDLE"))
    except Exception:
        mission = None
    if not active("sdrcc-traffic-voice.service"):
        marine = 0
        airband = 0
    else:
        try:
            voice_mode = str(config.get_traffic_voice_config().get("selected_mode") or "")
            marine = int(voice_mode == "marine_ais")
            airband = int(voice_mode == "airband_adsb")
        except Exception:
            # Service is active but mode could not be observed: mark unknown,
            # not inactive. Never infer Airband from the ADS-B decoder.
            marine = None
            airband = None
    try:
        # Inspect SDRCC's live HF receiver backend rather than a saved preset
        # or a service name. A session without recent IQ is not "active".
        radio_receiver = int(hf_monitor_backend.get_reception_activity())
    except Exception:
        # Unknown is different from stopped: preserve nullable timeline state.
        radio_receiver = None
    return mission, marine, airband, radio_receiver


def sample_once(ais_on=None, adsb_on=None, *, mission_on=None, marine_on=None, airband_on=None, radio_receiver_on=None):
    ais_on = active("ais-catcher.service") if ais_on is None else bool(ais_on)
    adsb_on = active("readsb.service") if adsb_on is None else bool(adsb_on)
    from core import local_ai_reception as coverage
    home=coverage.coverage_home()
    a = receiver_monitor.get_ais_metrics(ais_on)
    b = receiver_monitor.get_adsb_metrics(adsb_on,coverage_home=home)
    ais_direction={}
    ais_count, ais_range = fresh_ais(coverage_home=home,coverage_out=ais_direction) if a.get("available") else (None,None)
    def packed(value):
        return json.dumps(value,separators=(",",":"),allow_nan=False) if value is not None else None
    # Unfiltered AIS-Catcher ships.json count, matching its viewer.
    catcher_total = a.get("targets") if a.get("available") else None
    if mission_on is None or marine_on is None or airband_on is None or radio_receiver_on is None:
        mission_status, marine_status, airband_status, radio_receiver_status = service_activity()
        if mission_on is None: mission_on = mission_status
        if marine_on is None: marine_on = marine_status
        if airband_on is None: airband_on = airband_status
        if radio_receiver_on is None: radio_receiver_on = radio_receiver_status
    ts = int(time.time())
    with connect() as con:
        cutoff=con.execute("SELECT value FROM stats_meta WHERE key='reset_epoch'").fetchone()
        if cutoff and ts <= cutoff[0]:
            return  # An old in-flight sample must not repopulate reset history.
        con.execute("""INSERT OR REPLACE INTO samples
            (ts,ais_on,ais_targets,ais_rate,ais_range,adsb_on,adsb_targets,
            adsb_rate,adsb_range,ais_fresh,ais_valid_range,mission_on,marine_on,airband_on,ais_catcher_total,radio_receiver_on,coverage_origin,ais_coverage,adsb_coverage)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
            ts, int(ais_on), ais_count,
            num(a.get("messages_per_second")) if a.get("available") else None,
            ais_range, int(adsb_on),
            b.get("targets") if b.get("available") else None,
            num(b.get("messages_per_second")) if b.get("available") else None,
            num(b.get("max_range_nm")) if b.get("available") else None,
            ais_count, ais_range,
            int(bool(mission_on)) if mission_on is not None else None,
            int(bool(marine_on)) if marine_on is not None else None,
            int(bool(airband_on)) if airband_on is not None else None,
            catcher_total,
            int(bool(radio_receiver_on)) if radio_receiver_on is not None else None,
            coverage.coverage_origin(home),packed(ais_direction.get("sectors")) if ais_on else None,
            packed(b.get("directional_coverage")) if adsb_on else None))
        con.execute("DELETE FROM samples WHERE ts < ?", (ts-90*86400,))


def worker():
    global _last_sample_error
    logger = logging.getLogger(__name__)
    while True:
        try:
            sample_once()
            _last_sample_error = None
        except Exception as exc:
            # The collector must not stop RF reception, but failures must be
            # visible rather than silently displaying stale graphs forever.
            _last_sample_error = f"{type(exc).__name__}: {exc}"[:250]
            logger.exception("Reception Analytics sampling failed")
        time.sleep(60)


def start_worker():
    global _started
    with _lock:
        if _started: return
        _started = True
        threading.Thread(target=worker,name="sdrcc-reception-analytics",daemon=True).start()


def report(period="24h"):
    windows = {"24h":(86400,300), "7d":(604800,3600), "30d":(2592000,10800)}
    if period not in windows: raise ValueError("Invalid analytics period")
    span, bucket = windows[period]
    now = int(time.time())
    since = now-span
    with connect() as con:
        con.row_factory=sqlite3.Row
        rows=con.execute("""SELECT (ts / ?) * ? AS ts,
            ROUND(AVG(ais_fresh),1) ais_targets,
            ROUND(AVG(COALESCE(ais_catcher_total,
                CASE WHEN ais_fresh IS NULL THEN ais_targets END)),1) ais_total,
            ROUND(AVG(ais_rate),2) ais_rate,
            MAX(CASE WHEN ais_valid_range BETWEEN 0 AND 300 THEN ais_valid_range END) ais_range,
            ROUND(AVG(adsb_targets),1) adsb_targets, ROUND(AVG(adsb_rate),2) adsb_rate,
            MAX(CASE WHEN adsb_range BETWEEN 0 AND 500 THEN adsb_range END) adsb_range,
            MAX(ais_on) ais_on, MAX(adsb_on) adsb_on,
            MAX(mission_on) mission_on, MAX(marine_on) marine_on,
            MAX(airband_on) airband_on,
            MAX(radio_receiver_on) radio_receiver_on
            FROM samples WHERE ts >= ? GROUP BY (ts / ?) ORDER BY ts""",
            (bucket,bucket,since,bucket)).fetchall()
        summary=con.execute("""SELECT COUNT(*) samples, MAX(ais_fresh) ais_peak,
            MAX(COALESCE(ais_catcher_total,
                CASE WHEN ais_fresh IS NULL THEN ais_targets END)) ais_total_peak,
            MIN(CASE WHEN ais_fresh IS NOT NULL THEN ts END) first_fresh_ais,
            MIN(CASE WHEN ais_catcher_total IS NOT NULL THEN ts END) first_new_total,
            MAX(CASE WHEN ais_fresh IS NULL AND ais_targets IS NOT NULL THEN ts END) last_legacy_total,
            MIN(CASE WHEN COALESCE(ais_catcher_total,
                CASE WHEN ais_fresh IS NULL THEN ais_targets END) IS NOT NULL
                THEN ts END) first_total_ais,
            MAX(adsb_targets) adsb_peak,
            MAX(CASE WHEN ais_valid_range BETWEEN 0 AND 300 THEN ais_valid_range END) ais_range,
            MAX(CASE WHEN adsb_range BETWEEN 0 AND 500 THEN adsb_range END) adsb_range,
            ROUND(AVG(ais_rate),2) ais_avg, ROUND(AVG(adsb_rate),2) adsb_avg,
            SUM(CASE WHEN mission_on=1 THEN 1 ELSE 0 END) mission_minutes,
            SUM(CASE WHEN marine_on=1 THEN 1 ELSE 0 END) marine_minutes,
            SUM(CASE WHEN airband_on=1 THEN 1 ELSE 0 END) airband_minutes,
            SUM(CASE WHEN radio_receiver_on=1 THEN 1 ELSE 0 END) radio_receiver_minutes,
            COUNT(radio_receiver_on) radio_receiver_samples,
            COUNT(ais_fresh) fresh_ais_samples
            FROM samples WHERE ts >= ?""",(since,)).fetchone()
        # Report a current comparison only for samples no more than 180 sec old.
        latest=con.execute("""SELECT ts,ais_catcher_total,ais_fresh
            FROM samples WHERE ts >= ? ORDER BY ts DESC LIMIT 1""",
            (now-180,)).fetchone()
        newest=con.execute("SELECT MAX(ts) FROM samples").fetchone()[0]
    info=dict(summary)
    info["current_catcher_total"] = latest["ais_catcher_total"] if latest else None
    info["current_ais_fresh"] = latest["ais_fresh"] if latest else None
    info["last_sample_ts"] = newest
    from core import atis_statistics
    try:
        atis=atis_statistics.report(since,now)
    except (OSError,sqlite3.Error) as exc:
        atis={"candidates":None,"decoded":None,"photos":None,"error":str(exc)}
    return {"ok":True,"read_only":True,"period":period,"summary":info,
            "atis":atis,
            "series":[dict(row) for row in rows],"bucket_seconds":bucket,
            "window_start":since,"window_end":now,"period_seconds":span,
            "sampling_error":_last_sample_error,
            "retention_days":90,"sample_interval_seconds":60,
            "updated_at":datetime.now(timezone.utc).isoformat()}


def reset_all_stats():
    """Clear only the two Reception Analytics stats datasets.

    The persistent reset cutoff also rejects delayed samples/ATIS events from
    before the reset. RF services, settings, photographs and Mission History
    are untouched. Both DELETEs and both cutoffs use one SQLite transaction.
    """
    global _last_sample_error
    from core import atis_statistics

    # Ensure older installed DBs have completed their schema migrations.
    with closing(atis_statistics._connect()):
        pass
    with closing(connect()) as db:
        db.execute("ATTACH DATABASE ? AS marine_atis", (str(atis_statistics.DB),))
        try:
            with db:
                epoch = time.time()
                reception_rows = db.execute("SELECT COUNT(*) FROM main.samples").fetchone()[0]
                atis_rows = db.execute("SELECT COUNT(*) FROM marine_atis.atis_events").fetchone()[0]
                db.execute("DELETE FROM main.samples")
                db.execute("DELETE FROM marine_atis.atis_events")
                db.execute("""INSERT INTO main.stats_meta(key,value)
                    VALUES ('reset_epoch',?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value""",(epoch,))
                db.execute("""INSERT INTO marine_atis.stats_meta(key,value)
                    VALUES ('reset_epoch',?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value""",(epoch,))
        finally:
            db.execute("DETACH DATABASE marine_atis")
    atis_statistics.reset_runtime_counters()
    _last_sample_error=None
    return {
        "ok":True,
        "reset_at":datetime.fromtimestamp(epoch,timezone.utc).isoformat(),
        "deleted_reception_samples":reception_rows,
        "deleted_atis_events":atis_rows,
        "scope":"reception_analytics",
        "receivers_unchanged":True,
    }
