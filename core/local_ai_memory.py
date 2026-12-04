"""Local operator-owned station notebook; AI has read-only access.

The database lives outside the model assets directory. Only operator actions and the enabled anomaly monitor may write;
no raw log copying, cloud services, or receiver control.
"""
from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
import re
import sqlite3
import time

from core import local_ai_health as health, local_ai_reception as reception

SOURCE="data/state/station_memory.sqlite3"
KINDS=("incident","hardware","configuration","note")
MAX_ENTRIES=1000
PAGE=10
EVENT_LIMIT=200
LOG_BYTES=65536
RETENTION_DAYS=(0,30,60,90)


def validated_text(value, limit, required=False):
    if not isinstance(value,str):
        raise ValueError("Expected text.")
    value=value.strip()
    if len(value)>limit or (required and not value) or "\x00" in value:
        raise ValueError(f"Text must fit within {limit} characters.")
    return value


def connect_write(root):
    path=root/SOURCE
    path.parent.mkdir(parents=True,exist_ok=True)
    try:
        fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    db=sqlite3.connect(path,timeout=.5)
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS entries(
            id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL NOT NULL,
            kind TEXT NOT NULL, title TEXT NOT NULL, details TEXT NOT NULL,
            outcome TEXT NOT NULL, source TEXT NOT NULL, event_key TEXT UNIQUE)""")
        # Backwards-compatible, transactional migration. Existing operator
        # notes are protected by default; automatic entries stay unprotected.
        if not has_pinned(db):
            db.execute("ALTER TABLE entries ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")
            db.execute("UPDATE entries SET pinned=1 WHERE source='operator'")
        db.execute("CREATE TABLE IF NOT EXISTS memory_settings(id INTEGER PRIMARY KEY CHECK(id=1), retention_days INTEGER NOT NULL, clear_before REAL NOT NULL)")
        db.execute("INSERT OR IGNORE INTO memory_settings VALUES(1,0,0)")
        db.commit()
        return db
    except Exception:
        db.close()
        raise


def has_pinned(db):
    return any(row[1]=="pinned" for row in db.execute("PRAGMA table_info(entries)"))


def settings(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_settings'").fetchone():
        return 0,0
    days,cutoff=db.execute("SELECT retention_days,clear_before FROM memory_settings WHERE id=1").fetchone()
    if type(days) is not int or days not in RETENTION_DAYS:
        raise ValueError("Invalid Station Memory retention setting.")
    return days,cutoff


def prune(db,days,now):
    if not days:
        return 0
    return db.execute("DELETE FROM entries WHERE pinned=0 AND created<?",(now-days*86400,)).rowcount


def insert(db, entry, *, now=None, pinned=None):
    now=time.time() if now is None else now
    days,cutoff=settings(db)
    protected=entry[5]=="operator" if pinned is None else pinned
    # Do not refill a cleared notebook with pending automatic history.
    if entry[5] in ("anomaly_monitor","recovery_history") and cutoff and entry[0]<=cutoff:
        return False
    if days:
        prune(db,days,now)
        if not protected and entry[0]<now-days*86400:
            return False
    if db.execute("SELECT COUNT(*) FROM entries").fetchone()[0]>=MAX_ENTRIES:
        raise ValueError("Station Memory is full; delete old entries before adding more.")
    db.execute("INSERT INTO entries(created,kind,title,details,outcome,source,event_key,pinned) VALUES(?,?,?,?,?,?,?,?)",(*entry,int(protected)))
    return True


def set_pinned(root,entry_id,pinned):
    if type(entry_id) is not int or entry_id<1 or type(pinned) is not bool:
        raise ValueError("Invalid protection setting.")
    if not (root/SOURCE).is_file():
        raise ValueError("Station Memory does not exist.")
    with closing(connect_write(root)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("UPDATE entries SET pinned=? WHERE id=?",(int(pinned),entry_id)).rowcount!=1:
            raise ValueError("Memory entry not found.")


def clear_all(root,confirmation,*,now=None):
    if confirmation!="CLEAR ALL":
        raise ValueError("Type CLEAR ALL to confirm removal of all entries, including protected entries.")
    now=time.time() if now is None else now
    with closing(connect_write(root)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        deleted=db.execute("DELETE FROM entries").rowcount
        db.execute("UPDATE memory_settings SET clear_before=MAX(clear_before,?) WHERE id=1",(now,))
        return deleted


def delete_older(root,days,*,now=None):
    if type(days) is not int or days not in RETENTION_DAYS[1:]:
        raise ValueError("Select 30, 60 or 90 days.")
    if not (root/SOURCE).is_file():
        return 0
    now=time.time() if now is None else now
    with closing(connect_write(root)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        return prune(db,days,now)


def set_retention(root,days):
    if type(days) is not int or days not in RETENTION_DAYS:
        raise ValueError("Select Off, 30, 60 or 90 days.")
    with closing(connect_write(root)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE memory_settings SET retention_days=? WHERE id=1",(days,))


def maintain(root,*,now=None):
    """Reuse the existing recovery worker; never create a database on a read."""
    path=root/SOURCE
    if not path.is_file():
        return 0
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=.3)) as db:
        days,_=settings(db)
    if not days:
        return 0
    now=time.time() if now is None else now
    with closing(connect_write(root)) as db,db:
        db.execute("BEGIN IMMEDIATE")
        days,_=settings(db)
        return prune(db,days,now)


def entry_rows(db,query="",limit=MAX_ENTRIES,offset=0):
    pinned_sql="pinned" if has_pinned(db) else "(source='operator')"
    clause="WHERE instr(lower(title||' '||details||' '||outcome||' '||kind||' '||source),lower(?))>0" if query else ""
    rows=db.execute("SELECT id,created,kind,title,details,outcome,source,"+pinned_sql+" FROM entries "+clause+" ORDER BY created DESC,id DESC LIMIT ? OFFSET ?",(*([query] if query else []),limit,offset)).fetchall()
    return [dict(zip(("id","created_utc","kind","title","details","outcome","source","pinned"),(row[0],reception.utc(row[1]),*row[2:-1],bool(row[-1])))) for row in rows]


def export_entries(root,*,now=None):
    now=time.time() if now is None else now
    path=root/SOURCE
    payload={"format":"SDRCC Station Memory","schema_version":1,"exported_utc":reception.utc(now),"retention_days":0,"entries":[]}
    if not path.is_file():
        return payload
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=.5)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        payload["retention_days"]=settings(db)[0]
        if db.execute("SELECT COUNT(*) FROM entries").fetchone()[0]>MAX_ENTRIES:
            raise ValueError("Station Memory exceeds export capacity.")
        payload["entries"]=entry_rows(db,limit=MAX_ENTRIES)
    return payload


def add(root, body, *, now=None):
    kind=body.get("entry_kind")
    if kind not in KINDS:
        raise ValueError("Invalid entry category.")
    title=validated_text(body.get("title"),100,True)
    details=validated_text(body.get("details",""),500)
    outcome=validated_text(body.get("outcome",""),300)
    pinned=body.get("pinned",True)
    if type(pinned) is not bool:
        raise ValueError("Invalid protection setting.")
    now=time.time() if now is None else now
    with closing(connect_write(root)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        insert(db,(now,kind,title,details,outcome,"operator",None),now=now,pinned=pinned)


def delete(root, entry_id):
    if type(entry_id) is not int or entry_id<1:
        raise ValueError("Invalid entry ID.")
    path=root/SOURCE
    if not path.is_file():
        raise ValueError("Station Memory does not exist.")
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=rw",uri=True,timeout=.5)) as db,db:
        if db.execute("DELETE FROM entries WHERE id=?",(entry_id,)).rowcount!=1:
            raise ValueError("Memory entry not found.")


def classified(source, stamp, message, identity):
    # Store only fixed classifications, not raw messages or identifiers.
    for kind,pattern in health.PATTERNS.items():
        if pattern.search(message):
            key=hashlib.sha256((source+"|"+identity+"|"+kind).encode("utf-8")).hexdigest()
            title=kind.replace("_"," ").capitalize()
            yield (stamp,"incident",title,"Matching log entry from "+source,
                   "Reset reported successful; long-term stability unverified." if kind=="usb_reset_ok" else "",
                   source,key)


def recent_events(root,now):
    entries=[]
    sources={}
    try:
        with (root/"logs/sdrcc.log").open("rb") as handle:
            handle.seek(0,2)
            handle.seek(max(0,handle.tell()-LOG_BYTES))
            raw=handle.read(LOG_BYTES).decode("utf-8","replace")
        sources["SDRCC"]="observed"
        for line in raw.splitlines():
            match=re.match(r"\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (.*)",line)
            if not match:
                continue
            try:
                stamp=datetime.strptime(match[1],"%Y-%m-%d %H:%M:%S").timestamp()
            except ValueError:
                continue
            if now-86400<=stamp<=now:
                entries.extend(classified("SDRCC",stamp,match[2],line))
    except OSError:
        sources["SDRCC"]="unavailable"
    for label,unit in health.UNITS.items():
        raw=health.command(["journalctl","-u",unit,"--since=-24h","-n",str(EVENT_LIMIT),"--no-pager","-o","json"])
        sources[label]="observed" if raw else "no_visible_entries" if raw=="" else "unavailable"
        for line in (raw or "").splitlines()[-EVENT_LIMIT:]:
            try:
                row=json.loads(line)
                stamp=int(row["__REALTIME_TIMESTAMP"])/1e6
                cursor=row["__CURSOR"]
                message=row["MESSAGE"]
                if isinstance(cursor,str) and isinstance(message,str) and now-86400<=stamp<=now:
                    entries.extend(classified(label,stamp,message,cursor))
            except (ValueError,TypeError,KeyError):
                continue
    # Repeat scans of the same entries are idempotent. Multiple distinct log
    # messages may describe the same incident; this is not an incident count.
    unique={row[-1]:row for row in entries}
    ordered=sorted(unique.values(),key=lambda row:(row[0],row[-1]),reverse=True)
    return ordered[:EVENT_LIMIT],sources,len(ordered)>EVENT_LIMIT


def import_events(root, *, now=None):
    now=time.time() if now is None else now
    events,sources,truncated=recent_events(root,now)
    added=0
    if events:
        with closing(connect_write(root)) as db,db:
            db.execute("BEGIN IMMEDIATE")
            for entry in events:
                if db.execute("SELECT 1 FROM entries WHERE event_key=?",(entry[-1],)).fetchone():
                    continue
                added+=int(insert(db,entry,now=now))
    return {"added":added,"matched":len(events),"sources":sources,"truncated":truncated}


def snapshot(root, query="", page=1, *, now=None):
    query=validated_text(query,100)
    if type(page) is not int or not 1<=page<=100:
        raise ValueError("Invalid memory page.")
    now=time.time() if now is None else now
    base={"kind":"station_memory","source":SOURCE,"observed_utc":reception.utc(int(now)),
          "query":query,"page":page,"page_size":PAGE,"capacity":MAX_ENTRIES,"retention_days":0,"pinned_count":0,
          "scope":"Local operator notes, explicitly imported classified log entries, recorded recovery outcomes and automatic anomaly transitions while monitoring is enabled. Log entries are not unique incidents. No verified causality. AI receives only a bounded excerpt of the displayed page."}
    path=root/SOURCE
    if not path.is_file():
        return dict(base,status="empty",total=0,matched=0,counts={},entries=[])
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=.3)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            total=db.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
            counts=dict(db.execute("SELECT kind,COUNT(*) FROM entries GROUP BY kind"))
            clause="WHERE instr(lower(title||' '||details||' '||outcome||' '||kind||' '||source),lower(?))>0"
            matched=db.execute("SELECT COUNT(*) FROM entries "+clause,(query,)).fetchone()[0] if query else total
            days,_=settings(db)
            pinned_sql="pinned" if has_pinned(db) else "(source='operator')"
            pinned_count=db.execute("SELECT COUNT(*) FROM entries WHERE "+pinned_sql+"=1").fetchone()[0]
            entries=entry_rows(db,query,PAGE,(page-1)*PAGE)
        return dict(base,status="ok" if total else "empty",total=total,matched=matched,counts=counts,entries=entries,retention_days=days,pinned_count=pinned_count)
    except (OSError,sqlite3.Error,ValueError,OverflowError):
        return dict(base,status="unavailable",total=None,matched=None,counts={},entries=[],reason="Station Memory could not be read.")


def model_evidence(data):
    """Keep prompt bounded; UI receives the full selected page separately."""
    result=dict(data)
    result["entries"]=[dict(row,details=row["details"][:240],outcome=row["outcome"][:160]) for row in data["entries"][:6]]
    result["model_excerpt_count"]=len(result["entries"])
    result["model_excerpt_limits"]="At most six entries from the selected page; details limited to 240 and outcomes to 160 characters."
    return result
