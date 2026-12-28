"""Local operator-approved AIS manoeuvre examples, separate from Station Memory.

No model training, exact tracks, remote data or blanket vessel exemptions.
Legacy and location examples require three separated approvals. Explicit ship
patterns are operator-approved individually, without geographical restrictions.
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
MAX_SHIP_APPROVALS = 250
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
        # Separate table: an older release will not reinterpret an explicit
        # place or ship approval as a legacy combined learning example.
        db.execute("""CREATE TABLE IF NOT EXISTS scoped_approvals (
            event_key TEXT PRIMARY KEY, scope TEXT NOT NULL CHECK(scope IN ('place','ship')),
            mmsi TEXT NOT NULL, name TEXT NOT NULL, rule TEXT NOT NULL, profile TEXT NOT NULL,
            turn_deg INTEGER NOT NULL, max_sog_tenths INTEGER NOT NULL, drop_seconds INTEGER,
            zone_lat INTEGER, zone_lon INTEGER, approach_cog INTEGER,
            first_epoch REAL NOT NULL, confirm_epoch REAL NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS scoped_vessel ON scoped_approvals(scope,mmsi,rule,confirm_epoch)")
        db.commit()
        return db
    except Exception:
        db.close()
        raise


def _read(root):
    path = root / SOURCE
    if not path.is_file():
        return [], []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.3)) as db:
        db.row_factory = sqlite3.Row
        has_geo = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='geo_cells'").fetchone()
        query = ("SELECT approvals.*,geo_cells.zone_lat,geo_cells.zone_lon FROM approvals LEFT JOIN geo_cells USING(event_key)"
                 if has_geo else "SELECT * FROM approvals")
        rows = [dict(row) for row in db.execute(query + " ORDER BY confirm_epoch DESC LIMIT ?", (MAX_APPROVALS + 1,))]
        has_scoped = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scoped_approvals'").fetchone()
        scoped = [dict(row) for row in db.execute("SELECT * FROM scoped_approvals ORDER BY confirm_epoch DESC LIMIT ?",
                  (MAX_APPROVALS + MAX_SHIP_APPROVALS + 1,))] if has_scoped else []
    if (len(rows) + sum(r["scope"]=="place" for r in scoped) > MAX_APPROVALS
            or len(scoped)>MAX_APPROVALS+MAX_SHIP_APPROVALS
            or sum(r["scope"]=="ship" for r in scoped)>MAX_SHIP_APPROVALS):
        raise ValueError("Vessel behaviour memory exceeds capacity.")
    return rows, scoped


def _key(mmsi, rule, sample):
    return (mmsi, rule, sample["profile"], *sample["cell"])


def _row_sample(row):
    sample={"profile": row["profile"], "turn_deg": row["turn_deg"],
            "max_sog_tenths": row["max_sog_tenths"], "approach_cog": row["approach_cog"]}
    if "cell_lat" in row:
        sample["cell"]=[row["cell_lat"], row["cell_lon"]]
    if row.get("drop_seconds") is not None:
        sample["drop_seconds"]=row["drop_seconds"]
    return sample


def valid_geo(cell):
    return (isinstance(cell, list) and len(cell) == 2 and
            all(type(v) is int for v in cell) and
            -90000 <= cell[0] < 90000 and -180000 <= cell[1] < 180000)


def geo_cell(lat, lon):
    return [min(89999, math.floor(lat * 1000)), min(179999, math.floor(lon * 1000))]


def similar(row, sample, *, relative=False):
    if abs(row["max_sog_tenths"]-sample["max_sog_tenths"])>SPEED_TOLERANCE:
        return False
    if not relative and abs((row["approach_cog"]-sample["approach_cog"]+180)%360-180)>COURSE_TOLERANCE:
        return False
    if row["rule"]=="ais_motion":
        return ("drop_seconds" in sample and abs(row["drop_seconds"]-sample["drop_seconds"])<=15)
    return ((row["turn_deg"] < 0) == (sample["turn_deg"] < 0)
            and abs(row["turn_deg"] - sample["turn_deg"]) <= TURN_TOLERANCE)


def is_match(count, source):
    return count >= (1 if source=="ship" else REQUIRED)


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


def scope_ineligibility(rule, vessel, scope):
    """Explain unavailable explicit learning, using only retained evidence."""
    sample=sample_for(vessel)
    if scope not in ("ship","place") or rule not in RULES:
        return "This alert type does not support manoeuvre learning."
    if not sample:
        return "No measured manoeuvre sample was retained."
    if not vessel.get("name"):
        return "Vessel name was not retained."
    if sample.get("profile") in (None,"unknown"):
        return "Vessel profile was not confirmed."
    # A portable ship pattern compares relative turn/speed/duration, never
    # absolute approach direction or geographic position.
    if scope=="place":
        if rule=="ais_motion":
            return "Speed-drop learning is ship-specific."
        if sample["profile"]=="watertaxi":
            return "Water taxi learning is ship-specific."
        if not _sample_eligible(sample):
            return "Approach course was not retained."
        if not valid_geo(sample.get("geo_cell")):
            return "Precise manoeuvre location was not retained."
    speed=sample.get("max_sog_tenths")
    turn=sample.get("turn_deg")
    if type(speed) is not int or not 30<=speed<=1023 or type(turn) is not int:
        return "Retained manoeuvre measurements are incomplete or invalid."
    if rule=="ais_motion":
        seconds=sample.get("drop_seconds")
        if type(seconds) is not int or not 5<=seconds<=150:
            return "Speed-drop report interval was not retained or is invalid."
        if turn!=0 or speed<60:
            return "Retained speed-drop measurements are invalid."
    elif not 90<=abs(turn)<=2880 or "drop_seconds" in sample:
        return "Retained turn measurements are invalid."
    try:
        first=datetime.fromisoformat(vessel["first_report_utc"]).timestamp()
        confirmed=datetime.fromisoformat(vessel["confirm_report_utc"]).timestamp()
    except (KeyError,TypeError,ValueError,OverflowError,OSError):
        return "Report timestamps were not retained."
    if not 0<=first<confirmed<=first+MIN_SEPARATION:
        return "Report interval is outside the learning window."
    return None


def scope_eligible(rule, vessel, scope):
    return scope_ineligibility(rule,vessel,scope) is None


def _valid_scoped(row):
    # Fail closed on malformed persisted approvals. Ship patterns never
    # retain a cell or absolute approach course.
    sample=_row_sample(row)
    scope=row["scope"]
    return (scope in ("ship","place")
            and isinstance(row["event_key"],str) and 1<=len(row["event_key"])<=96
            and isinstance(row["mmsi"],str) and len(row["mmsi"])==9 and row["mmsi"].isascii() and row["mmsi"].isdigit()
            and isinstance(row["name"],str) and 1<=len(row["name"])<=40
            and row["rule"] in RULES and isinstance(row["profile"],str) and row["profile"]!="unknown"
            and type(row["turn_deg"]) is int and type(row["max_sog_tenths"]) is int
            and 30<=row["max_sog_tenths"]<=1023
            and (row["rule"]=="ais_motion" and row["turn_deg"]==0 and row["max_sog_tenths"]>=60
                 and type(row["drop_seconds"]) is int and 5<=row["drop_seconds"]<=150
                 or row["rule"]!="ais_motion" and 90<=abs(row["turn_deg"])<=2880 and row["drop_seconds"] is None)
            and all(type(row[k]) in (int,float) and math.isfinite(row[k]) for k in ("first_epoch","confirm_epoch"))
            and 0<=row["first_epoch"]<row["confirm_epoch"]<=row["first_epoch"]+MIN_SEPARATION
            and (scope=="ship" and row["approach_cog"] is None and row["zone_lat"] is None and row["zone_lon"] is None
                 or scope=="place" and row["rule"] in ("ais_course","ais_loop") and row["profile"]!="watertaxi"
                 and _sample_eligible(sample) and valid_geo([row["zone_lat"],row["zone_lon"]])))


class Learning:
    def __init__(self, rows=(), scoped=()):
        self.rows = rows
        self.scoped = scoped
        self.index = {}
        self.geo_index = {}
        self.ship_index = {}
        self.ship_rows = []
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

        for row in scoped:
            if not _valid_scoped(row):
                raise ValueError("Invalid stored scoped manoeuvre approval.")
            if row["scope"]=="ship":
                self.ship_rows.append(row)
                self.ship_index.setdefault((row["mmsi"],row["rule"],row["profile"]),[]).append(row)
            else:
                self.geo_index.setdefault((row["rule"],row["profile"],row["zone_lat"],row["zone_lon"]),[]).append(row)
        # Combining the independently read legacy and scoped rows must
        # preserve chronological order for the 20-minute separation test.
        for rows_at_place in self.geo_index.values():
            rows_at_place.sort(key=lambda r:r["confirm_epoch"],reverse=True)

    def ship_support(self, mmsi, name, rule, sample):
        if rule not in RULES or not name or not _sample_eligible(sample):
            return 0
        rows=self.ship_index.get((mmsi,rule,sample["profile"]),())
        return sum(row["name"].casefold()==name.casefold() and similar(row,sample,relative=True) for row in rows)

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

    def match(self, mmsi, name, rule, sample, *, ship_allowed=True):
        if ship_allowed:
            count=self.ship_support(mmsi,name,rule,sample)
            if count:
                return count,"ship"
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
        def display(row):
            return {"mmsi":row["mmsi"],"name":row["name"],"rule":row["rule"],"profile":row["profile"],
                    "turn_deg":row["turn_deg"],"max_sog_knots":row["max_sog_tenths"]/10,
                    "drop_seconds":row.get("drop_seconds"),
                    "confirm_utc":datetime.fromtimestamp(row["confirm_epoch"],timezone.utc).isoformat()}
        for row in sorted([*self.rows,*(r for r in self.scoped if r["scope"]=="place")],
                          key=lambda r:r["confirm_epoch"],reverse=True)[:RECENT_LIMIT]:
            sample = _row_sample(row)
            place=row.get("scope")=="place"
            support=(self.geo_support(row["rule"],dict(sample,geo_cell=[row["zone_lat"],row["zone_lon"]]))
                     if place else self.support(row["mmsi"],row["name"],row["rule"],sample))
            recent.append(dict(display(row),scope="place" if place else "legacy",support=support))
        zones = self.geographic_zones()
        return {"geographic_zones": len(zones), "learned_zones": sum(z["status"] == "learned" for z in zones),
                "status": "ok", "approvals": len(self.rows)+len(self.scoped), "required": REQUIRED,
                "capacity": MAX_APPROVALS+MAX_SHIP_APPROVALS, "recent": recent,
                "ship_approval_count":len(self.ship_rows),"ship_capacity":MAX_SHIP_APPROVALS,
                "ship_approvals":[dict(display(row),id=row["event_key"]) for row in self.ship_rows]}


def load(root):
    return Learning(*_read(root))


def record(root, event, index, *, scope="legacy"):
    """Retained opening evidence only; idempotent and separated in report time."""
    rule = event["rule"]
    vessel = event["local_vessels"][index]
    sample = sample_for(vessel)
    if scope not in ("legacy","place","ship"):
        raise ValueError("Invalid manoeuvre learning scope.")
    if scope!="legacy":
        if not scope_eligible(rule,vessel,scope):
            raise ValueError("This retained observation is not eligible for the selected learning scope.")
        return _record_scoped(root,event,index,scope)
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
        if db.execute("SELECT 1 FROM scoped_approvals WHERE event_key=?",(key,)).fetchone():
            raise ValueError("This observation already has an explicit learning scope.")
        # Overlapping/reopened observations cannot accumulate trust, even if
        # a later reset produces another episode ID or a nearby cell.
        if db.execute("""SELECT 1 FROM approvals WHERE mmsi=? AND rule=?
                AND ABS(confirm_epoch-?) < ? LIMIT 1""",
                (vessel["mmsi"], rule, confirmed, MIN_SEPARATION)).fetchone():
            return "duplicate_window"
        if (db.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
                + db.execute("SELECT COUNT(*) FROM scoped_approvals WHERE scope='place'").fetchone()[0] >= MAX_APPROVALS):
            raise ValueError("Vessel behaviour memory is full; clear it before adding examples.")
        db.execute("INSERT INTO approvals(event_key,mmsi,name,rule,profile,cell_lat,cell_lon,turn_deg,max_sog_tenths,approach_cog,first_epoch,confirm_epoch,drop_seconds) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (key, vessel["mmsi"], vessel["name"], rule, sample["profile"], *sample["cell"],
                    sample["turn_deg"], sample["max_sog_tenths"], sample["approach_cog"], first, confirmed,sample.get("drop_seconds")))
        if rule!="ais_motion" and sample["profile"]!="watertaxi" and valid_geo(sample.get("geo_cell")):
            db.execute("INSERT OR REPLACE INTO geo_cells VALUES(?,?,?)", (key, *sample["geo_cell"]))
    return "saved"


def _record_scoped(root,event,index,scope):
    vessel=event["local_vessels"][index]
    sample=sample_for(vessel)
    place=scope=="place"
    cell=sample["geo_cell"] if place else (None,None)
    row=dict(event_key=f'{event["id"]}:{index}',scope=scope,mmsi=vessel["mmsi"],name=vessel["name"],
             rule=event["rule"],profile=sample["profile"],turn_deg=sample["turn_deg"],
             max_sog_tenths=sample["max_sog_tenths"],drop_seconds=sample.get("drop_seconds"),
             zone_lat=cell[0],zone_lon=cell[1],approach_cog=sample["approach_cog"] if place else None,
             first_epoch=datetime.fromisoformat(vessel["first_report_utc"]).timestamp(),
             confirm_epoch=datetime.fromisoformat(vessel["confirm_report_utc"]).timestamp())
    if not _valid_scoped(row):
        raise ValueError("Invalid retained manoeuvre learning sample.")
    with closing(_write(root)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        existing=db.execute("SELECT scope FROM scoped_approvals WHERE event_key=?",(row["event_key"],)).fetchone()
        if existing:
            if existing[0]!=scope:
                raise ValueError("This observation already has a different learning scope.")
            return "saved"
        if db.execute("SELECT 1 FROM approvals WHERE event_key=?",(row["event_key"],)).fetchone():
            raise ValueError("This observation already has a legacy learning approval.")
        if place:
            # One independent observation of a comparable place per vessel
            # and 20-minute window, including old combined approvals.
            args=(row["mmsi"],row["rule"],row["confirm_epoch"])
            if (db.execute("SELECT 1 FROM approvals WHERE mmsi=? AND rule=? AND ABS(confirm_epoch-?)<?",(*args,MIN_SEPARATION)).fetchone()
                    or db.execute("SELECT 1 FROM scoped_approvals WHERE scope='place' AND mmsi=? AND rule=? AND ABS(confirm_epoch-?)<?",(*args,MIN_SEPARATION)).fetchone()):
                return "duplicate_window"
            count=db.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]+db.execute("SELECT COUNT(*) FROM scoped_approvals WHERE scope='place'").fetchone()[0]
            if count>=MAX_APPROVALS:
                raise ValueError("Location learning memory is full.")
        else:
            db.row_factory=sqlite3.Row
            candidates=db.execute("SELECT * FROM scoped_approvals WHERE scope='ship' AND mmsi=? AND rule=? AND profile=?",
                                  (row["mmsi"],row["rule"],row["profile"]))
            for existing_row in candidates:
                existing_row=dict(existing_row)
                if _valid_scoped(existing_row) and existing_row["name"].casefold()==row["name"].casefold() and similar(existing_row,sample,relative=True):
                    return "already_known"
            if db.execute("SELECT COUNT(*) FROM scoped_approvals WHERE scope='ship'").fetchone()[0]>=MAX_SHIP_APPROVALS:
                raise ValueError("Ship manoeuvre approval list is full; remove an existing pattern.")
        columns=("event_key","scope","mmsi","name","rule","profile","turn_deg","max_sog_tenths","drop_seconds",
                 "zone_lat","zone_lon","approach_cog","first_epoch","confirm_epoch")
        db.execute("INSERT INTO scoped_approvals("+",".join(columns)+") VALUES ("+",".join("?" for _ in columns)+")",
                   tuple(row[k] for k in columns))
    return "saved"


def forget_ship(root,approval_id):
    """Remove just one explicitly approved ship pattern, never a place."""
    if not isinstance(approval_id,str) or not 1<=len(approval_id)<=96 or not (root/SOURCE).is_file():
        raise ValueError("Unknown ship manoeuvre approval.")
    with closing(_write(root)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT rule FROM scoped_approvals WHERE scope='ship' AND event_key=?",(approval_id,)).fetchone()
        if not row:
            raise ValueError("Unknown ship manoeuvre approval; refresh before retrying.")
        db.execute("DELETE FROM scoped_approvals WHERE scope='ship' AND event_key=?",(approval_id,))
        return row[0]


def clear(root):
    """Explicit independent reset. Never called by Station Memory maintenance."""
    if not (root / SOURCE).is_file():
        return 0
    with closing(_write(root)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM geo_cells")
        count=db.execute("DELETE FROM approvals").rowcount
        return count+db.execute("DELETE FROM scoped_approvals").rowcount
