"""Low-cost observer: persistent alert episodes, no model or receiver actions."""
from contextlib import closing
from copy import deepcopy
from datetime import datetime
import json
import logging
import math
import os
import sqlite3
import statistics
import tempfile
import threading
import time
from uuid import uuid4

from core import local_ai_health as health, local_ai_reception as reception, local_ai_memory as memory

INTERVAL=60
CONFIRM=3
RATE_CONFIRM=5
CLEAR=3
HISTORY=40
MAX_PENDING=80
SOURCE="data/state/anomaly_monitor.json"
UPDATE="data/state/update_service_state.json"
LOG=logging.getLogger(__name__)
RULES={
    "ais_service":"AIS service failure / recovery exhausted",
    "adsb_service":"ADS-B service failure / recovery exhausted",
    "usb_identity":"Configured USB identity",
    "analytics":"Reception history freshness",
    "ais_rate":"AIS message rate",
    "adsb_rate":"ADS-B message rate",
    "ram":"Available RAM",
    "disk":"Free disk space",
    "temperature":"CPU temperature",
    "load":"CPU load per logical CPU",
}


def result(state, detail, **metrics):
    return {"state":state,"detail":detail,**metrics}


def confirmation_count(key):
    return RATE_CONFIRM if key in ("ais_rate","adsb_rate") else CONFIRM


def severity(key):
    return "critical" if key in ("ais_service","adsb_service","usb_identity") else "warning"


ADVICE = {
    "ais_rate":"Compare vessel activity and reception statistics; check antenna and RF path if the decrease persists.",
    "adsb_rate":"Compare aircraft activity and reception statistics; check antenna and RF path if the decrease persists.",
    "ais_service":"Check AIS service logs and receiver recovery history. Use existing recovery controls only when safe.",
    "adsb_service":"Check ADS-B service logs and receiver recovery history. Use existing recovery controls only when safe.",
    "usb_identity":"Check receiver presence, USB connection and binding; do not change bindings during a mission.",
    "analytics":"Check Reception Analytics sample freshness and the collector.",
    "ram":"Check memory usage and whether other workloads are active.",
    "disk":"Check free storage and recording retention.",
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
        item = {"check": row.get("title", RULES.get(rule, rule)), "observation": row.get("detail")}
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


def history_checks(root, now):
    checks={key:result("unknown","Reception history unavailable") for key in ("analytics","ais_rate","adsb_rate")}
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
                prior=[v for d in range(1,8) if (v:=rate_window(db,service,now-d*86400)) is not None]
                meta={"latest_sample":sample,"current":current,"prior_days":len(prior),
                      "window_samples":window["count"],"active_samples":window["active"],"valid_samples":window["valid"]}
                if current is None or len(prior)<3:
                    reasons=[]
                    if current is None:
                        if not 10<=window["count"]<=20:
                            reasons.append(f"Current window: {window['count']} samples (need 10-20)")
                        if window["active"]!=window["count"]:
                            reasons.append(f"Decoder not continuously active ({window['active']}/{window['count']} active)")
                        if window["valid"]<10 or window["valid"]<window["count"]*.8:
                            reasons.append(f"Only {window['valid']} valid rate samples (need >=10 and >=80%)")
                    if len(prior)<3:
                        reasons.append(f"Comparable prior days: {len(prior)}/3 required")
                    checks[key]=result("unknown","; ".join(reasons),**meta)
                    continue
                baseline=statistics.median(prior)
                if baseline<1:
                    checks[key]=result("unknown","Baseline below 1 message/sec",baseline=baseline,**meta)
                    continue
                ratio=current/baseline
                detail=f"15-min mean {current:.2f} msg/s; baseline {baseline:.2f} msg/s ({len(prior)} prior days); {100*(ratio-1):+.1f}%"
                # Hysteresis remains unchanged: warning <=40%; clear >=60%.
                checks[key]=result("bad" if ratio<=.4 else "ok" if ratio>=.6 else "hold",detail,baseline=baseline,change_pct=round(100*(ratio-1),1),**meta)
    except (OSError,sqlite3.Error,ValueError,TypeError):
        return checks
    return checks


def collect(root, now):
    checks=history_checks(root,now)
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
    usb=health.usb_observation()
    checks["usb_identity"]=result({"attention":"bad","ok":"ok"}.get(usb["status"],"unknown"),"Kernel USB identity: "+usb["status"])
    resources=health.resources(root)
    for key,field,bad,clear,low,unit in (
        ("ram","available_ram_gib",2,3,True,"GiB"),
        ("disk","disk_free_gib",2,3,True,"GiB"),
        ("temperature","cpu_temperature_c",85,78,False,"°C"),
        ("load","load_1m_per_cpu",1.5,1.0,False,""),
    ):
        value=resources.get(field)
        if value is None or not math.isfinite(value):
            checks[key]=result("unknown","Measurement unavailable")
        else:
            alarm=value<bad if low else value>=bad
            normal=value>=clear if low else value<=clear
            checks[key]=result("bad" if alarm else "ok" if normal else "hold",f"{value:g} {unit}".strip())
    return checks


def defaults():
    return {"enabled":True,"mqtt":False,"active":{},"history":[],"outbox":[]}


def load(root):
    path=root/SOURCE
    if not path.exists():
        return defaults()
    with path.open("rb") as handle:
        raw=handle.read(256*1024+1)
    if len(raw)>256*1024:
        raise ValueError("Anomaly state exceeds limit")
    state=json.loads(raw)
    if (not isinstance(state,dict) or type(state.get("enabled")) is not bool or type(state.get("mqtt")) is not bool
            or not isinstance(state.get("active"),dict) or not set(state["active"])<=RULES.keys()
            or not isinstance(state.get("history"),list) or len(state["history"])>HISTORY
            or not isinstance(state.get("outbox"),list) or len(state["outbox"])>MAX_PENDING):
        raise ValueError("Invalid anomaly state")
    for event in [*state["active"].values(),*state["history"],*state["outbox"]]:
        if (not isinstance(event,dict) or event.get("rule") not in RULES
                or event.get("transition") not in ("opened","cleared","acknowledged","reset")
                or not all(isinstance(event.get(k),str) for k in ("id","title","timestamp","detail"))):
            raise ValueError("Invalid stored anomaly event")
        datetime.fromisoformat(event["timestamp"])
    if any(e["rule"]!=k or e["transition"]!="opened" for k,e in state["active"].items()):
        raise ValueError("Invalid open anomaly episode")
    return state


def save(root,state):
    path=root/SOURCE
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=path.parent,prefix=".anomaly-",delete=False) as f:
        temp=type(path)(f.name)
        try:
            json.dump(state,f,allow_nan=False,separators=(",",":"))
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
            state["active"][key]=event
            events.append(event)
        elif status=="ok" and count>=CLEAR and key in state["active"]:
            previous=state["active"].pop(key)
            events.append(dict(previous,transition="cleared",timestamp=reception.utc(int(now)),
                               detail=reading["detail"]))
    for event in events:
        record_transition(state,event)
    return events


def record_transition(state,event):
    state["history"]=([event]+state["history"])[:HISTORY]
    if len(state["outbox"])<MAX_PENDING:
        state["outbox"].append(event)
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

    def get_state(self):
        if self.state is None:
            self.state=load(self.root)
        return self.state

    def configure(self,enabled,mqtt):
        if type(enabled) is not bool or type(mqtt) is not bool:
            raise ValueError("Invalid monitoring settings")
        with self.lock:
            state=deepcopy(self.get_state())
            state.update(enabled=enabled,mqtt=mqtt)
            save(self.root,state)
            self.state=state
            self.generation+=1
            self.streak.clear()
            self.running=False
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
                self.generation+=1
            return self.snapshot()

    def recheck(self,permitted,*,now=None):
        # A fresh diagnostic sample is not a scheduled confirmation.
        now=time.time() if now is None else now
        with self.lock:
            if not permitted() or not self.get_state()["enabled"]:
                raise ValueError("Monitoring is paused.")
            generation=self.generation
        checks=collect(self.root,now)
        with self.lock:
            if generation!=self.generation or not permitted():
                raise ValueError("Monitor changed; retry the recheck.")
            data=self.snapshot()
            data["recheck"]={"observed_utc":reception.utc(int(now)),"checks":checks}
            return data

    def snapshot(self):
        with self.lock:
            try:
                state=self.get_state()
            except (OSError,ValueError) as exc:
                return {"kind":"anomaly_detection","status":"unavailable","reason":str(exc)[:160],
                        "enabled":False,"mqtt":False,"active":[],"history":[],"checks":{}}
            return {"kind":"anomaly_detection","status":"monitoring" if self.running and state["enabled"] else "paused",
                    "enabled":state["enabled"],"mqtt":state["mqtt"],"observed_utc":self.last,
                    "active":list(state["active"].values()),"history":state["history"][:12],
                    "checks":{key:dict(self.checks.get(key,result("unknown","Not observed")),title=title,
                                       consecutive=self.streak.get(key,("",0))[1],
                                       confirm_required=confirmation_count(key),clear_required=CLEAR,
                                       severity=severity(key),advice=ADVICE[key]) for key,title in RULES.items()},
                    "error":self.error,"memory_error":self.memory_error,"memory_pending":len(state["outbox"]),
                    "memory_overflow":state.get("memory_overflow",False),"mqtt_result":self.mqtt_result,
                    "scope":"Advisory only; 5 consecutive minute observations open reception-rate warnings, 3 open other alerts and 3 normal observations clear any alert. Operator reset is not a repair. Missing/idle data does not prove recovery. Rates compare 15 min with median of same UTC time windows on at least 3 of previous 7 days. Drop >=60%, clear when current rate reaches >=60% of baseline. Traffic, schedules and RF conditions vary. No automatic repair."}

    def tick(self, permitted, *, now=None):
        now=time.time() if now is None else now
        with self.lock:
            state=self.get_state()
            if not permitted() or not state["enabled"]:
                self.running=False
                self.streak.clear()
                return
            generation=self.generation
        checks=collect(self.root,now)
        with self.lock:
            if generation!=self.generation:
                return
            if not permitted() or not self.get_state()["enabled"]:
                self.running=False
                self.streak.clear()
                return
            candidate=deepcopy(self.get_state())
            streak=deepcopy(self.streak)
            if self.last_epoch is None or not 0<now-self.last_epoch<=150:
                streak.clear()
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

    def worker(self, permitted):
        while True:
            try:
                self.tick(permitted)
            except Exception as exc:
                with self.lock:
                    self.error=f"{type(exc).__name__}: {exc}"[:160]
                    self.running=False
                    self.streak.clear()
                LOG.warning("Anomaly monitor observation failed: %s",exc)
            time.sleep(INTERVAL)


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
