"""Offline spoken technical alerts projected from existing incident history.

Read-only; no detector, worker, receiver control, cloud request or model.
Only fixed phrases are synthesized. Raw logs and user text are never spoken.
"""
from contextlib import closing
from datetime import datetime
from functools import lru_cache
import math
import re
import shutil
import sqlite3
import subprocess
import threading
import time

from core import local_ai_recovery as recovery

FRESH_SECONDS = 120
LIMIT = 20
_RULE_LABELS = {
    "usb_identity": "Configured USB receiver identity",
    "ais_service": "A I S service",
    "adsb_service": "A D S B service",
    "ais_input": "A I S raw input flow",
    "adsb_samples": "A D S B raw sample flow",
    "adsb_drops": "A D S B dropped sample threshold",
    "ram": "Available memory",
    "disk": "Free disk space",
    "temperature": "CPU temperature",
}
PHRASES = {
    "test": "S D R Control Center voice alerts are active.",
    "usb_identity_opened": "Warning. A configured USB receiver is missing or its identity needs attention.",
    "ais_service_opened": "Warning. A I S service failure or recovery budget exhausted.",
    "adsb_service_opened": "Warning. A D S B service failure or recovery budget exhausted.",
    "ais_input_opened": "Warning. A I S raw input flow has stalled.",
    "adsb_samples_opened": "Warning. A D S B raw sample flow has stalled.",
    "adsb_drops_opened": "Warning. A D S B dropped sample threshold exceeded.",
    "ram_opened": "Warning. Available memory is low.",
    "disk_opened": "Warning. Free disk space is low.",
    "temperature_opened": "Warning. CPU temperature threshold exceeded.",
}
for _rule, _label in _RULE_LABELS.items():
    PHRASES[_rule+"_cleared"] = _label+" check has returned to normal."
for _prefix,_label in (("ais","A I S receiver"),("adsb","A D S B receiver"),("receiver","Receiver")):
    PHRASES[_prefix+"_attempt"] = _label+" automatic recovery started."
    PHRASES[_prefix+"_verified"] = _label+" automatic recovery completed. Decoder runtime verified."
    PHRASES[_prefix+"_failed"] = "Warning. "+_label+" automatic recovery unsuccessful."
    PHRASES[_prefix+"_attention"] = "Warning. "+_label+" runtime verification requires attention."

def _available(code,caps):
    return not ((code.startswith("ais_") and not caps.get("ais",False)) or
                (code.startswith("adsb_") and not caps.get("adsb",False)))

def _event(identifier,code,stamp,now,caps):
    if (code not in PHRASES or not _available(code,caps) or
            not isinstance(identifier,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}",identifier)
            or not math.isfinite(stamp) or not 0<=now-stamp<=FRESH_SECONDS):
        return None
    return {"id":identifier,"code":code,"epoch":stamp}

def recovery_events(root,now,caps):
    """Reuse the classified recovery table; a missing or stale DB stays silent."""
    path=root/recovery.SOURCE
    if not path.is_file():
        return []
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=.3)) as db:
            meta=dict(db.execute("SELECT key,value FROM meta"))
            if not 0<=now-float(meta["last_scan"])<=recovery.INTERVAL*3:
                return []
            rows=db.execute(
                "SELECT id,ts,receiver,service,kind,attempt FROM events WHERE ts BETWEEN ? AND ? ORDER BY ts DESC,rowid DESC LIMIT 200",
                (now-FRESH_SECONDS-300,now)).fetchall()
        active={}
        events=[]
        for key,stamp,receiver,service,kind,attempt in reversed(rows):
            if kind=="attempt":
                active[receiver]=(service,stamp)
                if attempt!=1:
                    continue
            elif kind in ("verified","failed","attention"):
                prior=active.pop(receiver,None)
                if not service and prior and 0<=stamp-prior[1]<=300:
                    service=prior[0]
            else:
                continue
            # Unknown receiver service has a generic message, not an inferred identity.
            prefix={"ais-catcher":"ais","readsb":"adsb"}.get(service,"receiver")
            if prefix=="receiver" and not (caps.get("ais") or caps.get("adsb")):
                continue
            event=_event("recovery-"+key,prefix+"_"+kind,stamp,now,caps)
            if event:
                events.append(event)
        return events
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,OverflowError):
        return []

def snapshot(root,anomaly,caps,*,now=None):
    now=time.time() if now is None else now
    events=[]
    if anomaly.get("enabled") and anomaly.get("status")=="monitoring":
        for row in anomaly.get("history",[]):
            rule,transition=row.get("rule"),row.get("transition")
            if rule not in _RULE_LABELS or transition not in ("opened","cleared"):
                continue
            try:
                stamp=datetime.fromisoformat(row["timestamp"]).timestamp()
                event=_event("alert-"+row["id"]+"-"+transition,rule+"_"+transition,stamp,now,caps)
            except (ValueError,TypeError,KeyError,OverflowError):
                continue
            if event:
                events.append(event)
        events.extend(recovery_events(root,now,caps))
    return {"epoch":now,"events":sorted(events,key=lambda e:(e["epoch"],e["id"]))[-LIMIT:]}

_SYNTH_LOCK=threading.Lock()

@lru_cache(maxsize=32)
def audio(code):
    """Return bounded, locally rendered fixed speech; no shell or arbitrary text."""
    text=PHRASES.get(code)
    if text is None:
        raise ValueError("Unknown voice alert.")
    with _SYNTH_LOCK:
        ffmpeg=shutil.which("ffmpeg")
        if ffmpeg:
            try:
                result=subprocess.run([ffmpeg,"-nostdin","-hide_banner","-loglevel","error",
                    "-threads","1","-filter_threads","1","-f","lavfi","-i",
                    "flite=text="+text+":voice=slt","-t","12","-ar","16000","-ac","1",
                    "-b:a","48k","-f","mp3","pipe:1"],stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,timeout=8,check=True)
                if 100<len(result.stdout)<=128*1024:
                    return result.stdout,"audio/mpeg"
            except (OSError,subprocess.SubprocessError):
                pass
        engine=shutil.which("espeak-ng") or shutil.which("espeak")
        if engine:
            try:
                result=subprocess.run([engine,"--stdout","-v","en-us","-s","155",text],
                    stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=8,check=True)
                if 44<len(result.stdout)<=1024*1024 and result.stdout.startswith(b"RIFF"):
                    return result.stdout,"audio/wav"
            except (OSError,subprocess.SubprocessError):
                pass
        raise RuntimeError("Local voice synthesis unavailable. FFmpeg with flite or eSpeak is required.")
