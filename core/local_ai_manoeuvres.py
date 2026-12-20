"""Local operator-approved AIS manoeuvre examples, separate from Station Memory.

No model training, exact tracks, remote data or blanket vessel exemptions.
Three separated approvals are required; geographic matches also require distinct vessels.
"""
from contextlib import closing
from datetime import datetime, timezone
import math
import os
import sqlite3

SOURCE = "data/state/vessel_manoeuvre_learning.sqlite3"
RULES = ("ais_course", "ais_loop", "ais_motion")
REQUIRED = 3
MIN_SEPARATION = 1200  # one full navigation window; resets do not create independent examples
MAX_APPROVALS = 5000
RECENT_LIMIT = 25
TURN_TOLERANCE = 20  # signed degrees
COURSE_TOLERANCE = 20
SPEED_TOLERANCE = 10  # tenths of a knot


def _write(root):
    path = root / SOURCE
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    db = sqlite3.connect(path, timeout=.5)
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS approvals (
            event_key TEXT PRIMARY KEY, mmsi TEXT NOT NULL, name TEXT NOT NULL,
            rule TEXT NOT NULL, profile TEXT NOT NULL,
            cell_lat INTEGER NOT NULL, cell_lon INTEGER NOT NULL,
            turn_deg INTEGER NOT NULL, max_sog_tenths INTEGER NOT NULL,
            approach_cog INTEGER NOT NULL, first_epoch REAL NOT NULL,
            confirm_epoch REAL NOT NULL)""")
        if not any(row[1]=="drop_seconds" for row in db.execute("PRAGMA table_info(approvals)")):
            db.execute("ALTER TABLE approvals ADD COLUMN drop_seconds INTEGER")
        db.execute("CREATE INDEX IF NOT EXISTS approval_vessel ON approvals(mmsi,rule,confirm_epoch)")
        db.execute("CREATE TABLE IF NOT EXISTS geo_cells (event_key TEXT PRIMARY KEY, zone_lat INTEGER NOT NULL, zone_lon INTEGER NOT NULL)")
        db.commit()
        return db
    except Exception:
        db.close()
        raise


def _read(root):
    path = root / SOURCE
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.3)) as db:
        db.row_factory = sqlite3.Row
        has_geo = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='geo_cells'").fetchone()
        query = ("SELECT approvals.*,geo_cells.zone_lat,geo_cells.zone_lon FROM approvals LEFT JOIN geo_cells USING(event_key)"
                 if has_geo else "SELECT * FROM approvals")
        rows = [dict(row) for row in db.execute(query + " ORDER BY confirm_epoch DESC LIMIT ?", (MAX_APPROVALS + 1,))]
    if len(rows) > MAX_APPROVALS:
        raise ValueError("Vessel behaviour memory exceeds capacity.")
    return rows


def _key(mmsi, rule, sample):
    return (mmsi, rule, sample["profile"], *sample["cell"])


def _row_sample(row):
    sample={"profile": row["profile"], "cell": [row["cell_lat"], row["cell_lon"]],
            "turn_deg": row["turn_deg"], "max_sog_tenths": row["max_sog_tenths"],
            "approach_cog": row["approach_cog"]}
    if row.get("drop_seconds") is not None:
        sample["drop_seconds"]=row["drop_seconds"]
    return sample


def valid_geo(cell):
    return (isinstance(cell, list) and len(cell) == 2 and
            all(type(v) is int for v in cell) and
            -90000 <= cell[0] < 90000 and -180000 <= cell[1] < 180000)


def geo_cell(lat, lon):
    return [min(89999, math.floor(lat * 1000)), min(179999, math.floor(lon * 1000))]


def similar(row, sample):
    if row["rule"]=="ais_motion":
        return ("drop_seconds" in sample and abs(row["drop_seconds"]-sample["drop_seconds"])<=15
                and abs(row["max_sog_tenths"]-sample["max_sog_tenths"])<=SPEED_TOLERANCE
                and abs((row["approach_cog"]-sample["approach_cog"]+180)%360-180)<=COURSE_TOLERANCE)
    return ((row["turn_deg"] < 0) == (sample["turn_deg"] < 0)
            and abs(row["turn_deg"] - sample["turn_deg"]) <= TURN_TOLERANCE
            and abs((row["approach_cog"] - sample["approach_cog"] + 180) % 360 - 180) <= COURSE_TOLERANCE
            and abs(row["max_sog_tenths"] - sample["max_sog_tenths"]) <= SPEED_TOLERANCE)


def sample_for(vessel):
    """Combine the old sample format with its separately retained approach."""
    sample = vessel.get("manoeuvre_sample")
    if not isinstance(sample, dict):
        return {}
    combined = dict(sample)
    if "manoeuvre_approach_cog" in vessel:
        combined["approach_cog"] = vessel["manoeuvre_approach_cog"]
    if valid_geo(vessel.get("manoeuvre_geo_cell")):
        combined["geo_cell"] = vessel["manoeuvre_geo_cell"]
    return combined


def _sample_eligible(sample):
    return (isinstance(sample, dict) and sample.get("profile") not in (None, "unknown")
            and type(sample.get("approach_cog")) is int and 0 <= sample["approach_cog"] < 360)


class Learning:
    def __init__(self, rows=()):
        self.rows = rows
        self.index = {}
        self.geo_index = {}
        for row in rows:
            sample = _row_sample(row)
            if (not isinstance(row["mmsi"], str) or len(row["mmsi"]) != 9 or not row["mmsi"].isascii()
                    or not row["mmsi"].isdigit() or not isinstance(row["name"], str) or not 1 <= len(row["name"]) <= 40
                    or row["rule"] not in RULES or not isinstance(sample["profile"], str)
                    or not _sample_eligible(sample) or type(sample["turn_deg"]) is not int
                    or (row["rule"]=="ais_motion" and (sample["turn_deg"]!=0 or type(sample.get("drop_seconds")) is not int or not 5<=sample["drop_seconds"]<=150 or sample["max_sog_tenths"]<60))
                    or (row["rule"]!="ais_motion" and (not 90 <= abs(sample["turn_deg"]) <= 2880 or "drop_seconds" in sample))
                    or type(sample["max_sog_tenths"]) is not int or not 30 <= sample["max_sog_tenths"] <= 1023
                    or any(type(v) is not int for v in sample["cell"])
                    or not -18000 <= sample["cell"][0] <= 18000 or not -36000 <= sample["cell"][1] <= 36000
                    or not all(type(row[k]) in (int,float) and math.isfinite(row[k]) for k in ("first_epoch","confirm_epoch"))
                    or not 0 <= row["first_epoch"] < row["confirm_epoch"] <= row["first_epoch"] + MIN_SEPARATION):
                raise ValueError("Invalid stored vessel behaviour example.")
            self.index.setdefault(_key(row["mmsi"], row["rule"], sample), []).append(row)

            cell = [row.get("zone_lat"), row.get("zone_lon")]
            if row["rule"]!="ais_motion" and sample["profile"]!="watertaxi" and valid_geo(cell):
                self.geo_index.setdefault((row["rule"], row["profile"], *cell), []).append(row)

    def geo_support(self, rule, sample):
        if rule not in ("ais_course","ais_loop") or not _sample_eligible(sample) or sample.get("profile")=="watertaxi" or not valid_geo(sample.get("geo_cell")):
            return 0
        rows = self.geo_index.get((rule, sample["profile"], *sample["geo_cell"]), ())
        # Distinct vessels AND time windows; similar motion, not a blanket zone exemption.
        seen = set()
        last = -math.inf
        for row in reversed(rows):
            if row["mmsi"] not in seen and row["confirm_epoch"] - last >= MIN_SEPARATION and similar(row, sample):
                seen.add(row["mmsi"])
                last = row["confirm_epoch"]
        return len(seen)

    def match(self, mmsi, name, rule, sample):
        count = self.support(mmsi, name, rule, sample)
        if count >= REQUIRED:
            return count, "vessel"
        count = self.geo_support(rule, sample)
        return count, "location"

    def geographic_zones(self):
        zones = {}
        for (rule, profile, lat, lon), rows in self.geo_index.items():
            key = (lat, lon)
            zone = zones.setdefault(key, {"cell": [lat, lon], "status": "learning", "approvals": 0, "support": 0})
            zone["approvals"] += len(rows)
            if len({r["mmsi"] for r in rows}) >= REQUIRED:
                # A cell is green only if at least one actual pattern qualifies.
                patterns = {(r["turn_deg"],r["approach_cog"],r["max_sog_tenths"]): r for r in rows}
                for row in patterns.values():
                    sample = dict(_row_sample(row), geo_cell=[lat, lon])
                    count = self.geo_support(rule, sample)
                    zone["support"] = max(zone["support"], count)
                    if count >= REQUIRED:
                        zone["status"] = "learned"
                        break
        return list(zones.values())

    def support(self, mmsi, name, rule, sample):
        if rule not in RULES or not name or not _sample_eligible(sample):
            return 0
        # Exact identity, reported vessel profile and small geographic cell.
        # Vessel-specific match; geographic matching uses a separate fine-cell index.
        rows = self.index.get(_key(mmsi, rule, sample), ())
        return sum(row["name"].casefold()==name.casefold() and similar(row,sample) for row in rows)

    def summary(self):
        recent = []
        for row in self.rows[:RECENT_LIMIT]:
            sample = _row_sample(row)
            recent.append({"mmsi": row["mmsi"], "name": row["name"], "rule": row["rule"],
                           "profile": row["profile"], "turn_deg": sample["turn_deg"],
                           "max_sog_knots": sample["max_sog_tenths"] / 10,
                           "drop_seconds": sample.get("drop_seconds"),
                           "confirm_utc": datetime.fromtimestamp(row["confirm_epoch"], timezone.utc).isoformat(),
                           "support": self.support(row["mmsi"], row["name"], row["rule"], sample)})
        zones = self.geographic_zones()
        return {"geographic_zones": len(zones), "learned_zones": sum(z["status"] == "learned" for z in zones),
                "status": "ok", "approvals": len(self.rows), "required": REQUIRED,
                "capacity": MAX_APPROVALS, "recent": recent}


def load(root):
    return Learning(_read(root))


def record(root, event, index):
    """Retained opening evidence only; idempotent and separated in report time."""
    rule = event["rule"]
    vessel = event["local_vessels"][index]
    sample = sample_for(vessel)
    if rule not in RULES or not vessel.get("name") or not _sample_eligible(sample):
        return "note_only"
    first = datetime.fromisoformat(vessel["first_report_utc"]).timestamp()
    confirmed = datetime.fromisoformat(vessel["confirm_report_utc"]).timestamp()
    if not 0 <= first < confirmed or confirmed-first > MIN_SEPARATION:
        return "note_only"
    key = f'{event["id"]}:{index}'
    with closing(_write(root)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM approvals WHERE event_key=?", (key,)).fetchone():
            return "saved"
        # Overlapping/reopened observations cannot accumulate trust, even if
        # a later reset produces another episode ID or a nearby cell.
        if db.execute("""SELECT 1 FROM approvals WHERE mmsi=? AND rule=?
                AND ABS(confirm_epoch-?) < ? LIMIT 1""",
                (vessel["mmsi"], rule, confirmed, MIN_SEPARATION)).fetchone():
            return "duplicate_window"
        if db.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] >= MAX_APPROVALS:
            raise ValueError("Vessel behaviour memory is full; clear it before adding examples.")
        db.execute("INSERT INTO approvals(event_key,mmsi,name,rule,profile,cell_lat,cell_lon,turn_deg,max_sog_tenths,approach_cog,first_epoch,confirm_epoch,drop_seconds) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (key, vessel["mmsi"], vessel["name"], rule, sample["profile"], *sample["cell"],
                    sample["turn_deg"], sample["max_sog_tenths"], sample["approach_cog"], first, confirmed,sample.get("drop_seconds")))
        if rule!="ais_motion" and sample["profile"]!="watertaxi" and valid_geo(sample.get("geo_cell")):
            db.execute("INSERT OR REPLACE INTO geo_cells VALUES(?,?,?)", (key, *sample["geo_cell"]))
    return "saved"


def clear(root):
    """Explicit independent reset. Never called by Station Memory maintenance."""
    if not (root / SOURCE).is_file():
        return 0
    with closing(_write(root)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM geo_cells")
        return db.execute("DELETE FROM approvals").rowcount
