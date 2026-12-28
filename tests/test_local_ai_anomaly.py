"""Offline anomaly tests. No radio, subprocess, network or model inference."""
import os
import time
from datetime import datetime
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import local_ai_anomaly as anomaly, local_ai_memory as memory, local_ai_manoeuvres as learning


class AnomalyTests(unittest.TestCase):
    def test_check_presentation_never_hides_unknown_as_normal(self):
        normal={"state":"ok","detail":"received"}
        checks={"ais_service":normal,"adsb_service":{"state":"unknown","detail":"Service: inactive; idle may be intentional"}}
        cases=[
            ("ais_loop",{"state":"unknown","detail":"Waiting for sufficient distinct fresh reports and required AIS fields"},"collecting"),
            ("ais_density",{"state":"unknown","current":None,"window_samples":15,"active_samples":4,"valid_samples":4},"collecting"),
            ("ais_density",{"state":"unknown","current":None,"window_samples":15,"active_samples":15,"valid_samples":3},"unavailable"),
            ("ais_rate",{"state":"unknown","current":10,"baseline_mode":"insufficient"},"learning"),
            ("ais_rate",{"state":"unknown","detail":"Baseline below 1 message/sec"},"insufficient"),
            ("ais_input",{"state":"unknown","detail":"Native AIS diagnostics unavailable"},"unavailable"),
            ("adsb_samples",{"state":"unknown","detail":"ADS-B not verified active; observation paused"},"standby"),
            ("temperature",{"state":"unknown","detail":"Measurement unavailable"},"unavailable"),
            ("ram",{"state":"bad","detail":"1 GiB"},"threshold"),
            ("ram",normal,"normal"),
        ]
        for key,row,expected in cases:
            with self.subTest(key=key,row=row):
                before=dict(row)
                self.assertEqual(anomaly.check_presentation(key,row,checks),expected)
                self.assertEqual(row,before)
        self.assertEqual(anomaly.check_presentation("ram",normal,checks,"paused"),"standby")
        self.assertEqual(anomaly.check_presentation("ram",normal,checks,"unavailable"),"unavailable")
        broken={"ais_service":{"state":"bad","detail":"Recovery budget exhausted"}}
        self.assertEqual(anomaly.check_presentation("ais_loop",cases[0][1],broken),"unavailable")

    def test_compact_evidence_distinguishes_alerts_and_checks(self):
        data = {"status": "monitoring", "active": [],
                "checks": {"ais_rate": {"state": "ok", "detail": "+16.3%", "severity": "warning"},
                           "adsb_rate": {"state": "unknown", "detail": "Insufficient samples", "severity": "warning"},
                           "temperature": {"state": "hold", "detail": "80 C", "severity": "warning"},
                           "ram": {"state": "bad", "detail": "1 GiB", "consecutive": 1, "confirm_required": 3}},
                "history": [{"rule": "adsb_rate", "transition": "cleared", "detail": "old"}] * 12}
        compact = anomaly.model_evidence(data)
        self.assertEqual(compact["open_alert_count"], 0)
        self.assertEqual(compact["checks_by_state"]["ok"][0]["observation"], "+16.3%")
        self.assertNotIn("severity", compact["checks_by_state"]["ok"][0])
        self.assertEqual(compact["checks_by_state"]["hold"][0]["observation"], "80 C")
        self.assertEqual(len(compact["recent_past_events"]), 4)
        self.assertEqual(len(data["history"]), 12)
        data["active"] = [{"rule": "ram", "timestamp": "2026-11-30T12:00:00+00:00", "acknowledged_at": "2026-11-30T12:01:00+00:00"}]
        compact = anomaly.model_evidence(data)
        self.assertEqual(compact["open_alert_count"], 1)
        self.assertEqual(compact["open_alerts"][0]["severity"], "warning")
        self.assertEqual(compact["open_alerts"][0]["current_state"], "bad")
        self.assertTrue(compact["open_alerts"][0]["acknowledged"])
        self.assertIsNone(anomaly.model_evidence({"status": "unavailable"})["open_alert_count"])

    def test_feed_groups_alerts_assessments_and_recovery(self):
        from core import local_ai_recovery as recovery
        now=1770000000
        stamp=anomaly.reception.utc
        first={"id":"episode","rule":"ais_course","title":"Course","transition":"opened","timestamp":stamp(now-180),"detail":"Course change",
               "local_vessels":[{"name":"TEST CARGO","mmsi":"123456789","measurement":"100 deg"}]}
        cleared=dict(first,transition="cleared",timestamp=stamp(now-60),detail="Normal observation")
        open_event={"id":"other","rule":"adsb_samples","title":"Samples","transition":"opened","timestamp":stamp(now-120),"detail":"Zero samples"}
        job={"id":"episode","rule":"ais_course","opened_utc":first["timestamp"],"observation":first["detail"],"status":"completed","answer":"Generated assessment"}
        source={"status":"monitoring","active":[open_event],"history":[cleared,open_event,first],"incident_jobs":[job],"observed_utc":stamp(now)}
        rec={"status":"observed","recent":[{"receiver":"RX02","outcome":"verified","time_utc":stamp(now-30),"attempts":1,"seconds":10}],"last_scan_utc":stamp(now)}
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with patch.object(anomaly,"instance") as monitor,patch.object(recovery,"snapshot",return_value=rec):
                monitor.return_value.snapshot.return_value=source
                data=anomaly.feed_snapshot(root,now=now)
                self.assertEqual(data["matched"],3)
                self.assertEqual(data["open_alert_count"],1)
                self.assertEqual(data["analysis_count"],1)
                self.assertEqual([e["state"] for e in data["entries"]],["verified","cleared","open"])
                row=data["entries"][1]
                self.assertEqual(row["id"],"episode")
                self.assertEqual(row["observation"],"Course change")
                self.assertEqual(row["latest_detail"],"Normal observation")
                self.assertEqual(row["analysis"]["answer"],"Generated assessment")
                self.assertEqual(row["local_vessels"][0]["mmsi"],"123456789")
                compact=anomaly.feed_model_evidence(data)
                self.assertNotIn("123456789",str(compact))
                self.assertNotIn("Generated assessment",str(compact))
                self.assertTrue(all("id" not in entry for entry in compact["entries"]))
                self.assertEqual(anomaly.feed_snapshot(root,"open",now=now)["matched"],1)
                self.assertEqual(anomaly.feed_snapshot(root,"maritime",now=now)["matched"],1)
                self.assertEqual(anomaly.feed_snapshot(root,"station",now=now)["matched"],0)
                self.assertEqual(list(root.iterdir()),[])
                monitor.return_value.snapshot.return_value={"status":"unavailable"}
                data=anomaly.feed_snapshot(root,now=now)
                self.assertEqual(data["status"],"partial")
                self.assertIsNone(data["open_alert_count"])
                self.assertEqual(data["matched"],1)

    def test_history_comparison_and_active_coverage(self):
        now=1770000000
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); path=root/anomaly.reception.SOURCE; path.parent.mkdir(parents=True)
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE samples(ts INTEGER PRIMARY KEY,ais_on INTEGER,ais_fresh INTEGER,ais_rate REAL,adsb_on INTEGER,adsb_rate REAL)")
                for day in (0,7,14,21):
                    db.executemany("INSERT INTO samples VALUES(?,?,?,?,?,?)",
                        [(now-day*86400-i*60,1,50,20 if day==0 else 100,1,100) for i in range(15)])
            before=path.read_bytes()
            checks=anomaly.history_checks(root,now)
            self.assertEqual(checks["analytics"]["state"],"ok")
            self.assertEqual(checks["ais_rate"]["state"],"bad")
            self.assertEqual(checks["adsb_rate"]["state"],"ok")
            self.assertEqual(path.read_bytes(),before)
            with sqlite3.connect(path) as db:
                db.execute("UPDATE samples SET ais_on=0 WHERE ts>? AND ts<=?",(now-900,now))
            self.assertEqual(anomaly.history_checks(root,now)["ais_rate"]["state"],"unknown")
            self.assertEqual(anomaly.history_checks(root,now+600)["analytics"]["state"],"bad")

    def test_pattern_weekday_preference_and_daytype_fallback(self):
        # Sunday, quiet weekend reception. Different weekday samples must
        # never raise the learned baseline for this Sunday.
        old=os.environ.get("TZ")
        try:
            os.environ["TZ"]="UTC"
            time.tzset()
            now=int(datetime(2026,11,29,12,30).timestamp())
            known={now-d*86400:100 for d in range(1,57)}
            for d in range(1,57):
                if datetime.fromtimestamp(now-d*86400).weekday()>=5:
                    known[now-d*86400]=20
            for d in (7,14,21,28,35,42,49,56):
                known[now-d*86400]=15
            baseline,meta=anomaly.pattern_baseline(now,known.get)
            self.assertEqual(baseline,15)
            self.assertEqual(meta["baseline_mode"],"same_weekday")
            self.assertEqual(meta["prior_days"],8)
            self.assertEqual(meta["local_weekday"],"Sunday")
            for d in (7,14,21,28,35,42,49,56):
                known.pop(now-d*86400)
            baseline,meta=anomaly.pattern_baseline(now,known.get)
            self.assertEqual(baseline,20)
            self.assertEqual(meta["baseline_mode"],"same_daytype")
            self.assertEqual(meta["prior_days"],4)
            self.assertEqual(meta["baseline_min"],20)
            self.assertEqual(meta["baseline_max"],20)
            for d in (1,8,15,22):
                known.pop(now-d*86400)
            baseline,meta=anomaly.pattern_baseline(now,known.get)
            self.assertIsNone(baseline)
            self.assertEqual(meta["baseline_mode"],"insufficient")
            self.assertEqual(meta["prior_days"],0)
        finally:
            if old is None:
                os.environ.pop("TZ",None)
            else:
                os.environ["TZ"]=old
            time.tzset()

    def test_pattern_uses_local_clock_and_skips_dst_ambiguity(self):
        old=os.environ.get("TZ")
        try:
            os.environ["TZ"]="Europe/Amsterdam"
            time.tzset()
            now=int(datetime(2026,11,1,12,30).timestamp())
            context,weekday,daytype=anomaly.comparable_windows(now)
            self.assertEqual(context["local_time"],"12:30")
            # Two weeks earlier is CEST; same local time, not same UTC time.
            prior=int(datetime(2026,10,18,12,30).timestamp())
            self.assertIn(prior,weekday)
            self.assertNotEqual(now-prior,14*86400)
            ambiguous=int(datetime(2026,10,25,2,30,fold=0).timestamp())
            _,weekday,daytype=anomaly.comparable_windows(ambiguous)
            self.assertEqual(weekday,[])
            self.assertEqual(daytype,[])
            normal=int(datetime(2026,11,1,2,30).timestamp())
            _,weekday,daytype=anomaly.comparable_windows(normal)
            self.assertFalse(any(datetime.fromtimestamp(x).date()==datetime(2026,10,25).date() for x in weekday+daytype))
            self.assertIsNone(anomaly._unambiguous_epoch(datetime(2026,3,29,2,30)))
        finally:
            if old is None:
                os.environ.pop("TZ",None)
            else:
                os.environ["TZ"]=old
            time.tzset()

    def test_density_comparison_and_coverage(self):
        now=1770000000
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE samples(ts INTEGER PRIMARY KEY, ais_on INTEGER, ais_fresh INTEGER)")
            for day in (0,7,14,21):
                db.executemany("INSERT INTO samples VALUES(?,?,?)",
                    [(now-day*86400-i*60,1,25 if day==0 else 60) for i in range(15)])
            self.assertEqual(anomaly.density_check(db,now)["state"],"bad")
            db.execute("UPDATE samples SET ais_fresh=130 WHERE ts>? AND ts<=?",(now-900,now))
            self.assertEqual(anomaly.density_check(db,now)["state"],"bad")
            db.execute("UPDATE samples SET ais_fresh=60 WHERE ts>? AND ts<=?",(now-900,now))
            self.assertEqual(anomaly.density_check(db,now)["state"],"ok")
            db.execute("UPDATE samples SET ais_on=0 WHERE ts=?",(now-60,))
            row=anomaly.density_check(db,now)
            self.assertEqual(row["state"],"unknown")
            self.assertEqual((row["window_samples"],row["active_samples"],row["valid_samples"]),(15,14,14))
            self.assertIn("15 samples, 14 active, 14 valid",row["detail"])

    def test_adsb_density_comparison_and_coverage(self):
        now=1770000000
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE samples(ts INTEGER PRIMARY KEY, adsb_on INTEGER, adsb_targets INTEGER)")
            for day in (0,7,14,21):
                db.executemany("INSERT INTO samples VALUES(?,?,?)",
                    [(now-day*86400-i*60,1,5 if day==0 else 20) for i in range(15)])
            self.assertEqual(anomaly.density_check(db,now,"adsb")["state"],"bad")
            db.execute("UPDATE samples SET adsb_targets=20 WHERE ts>? AND ts<=?",(now-900,now))
            self.assertEqual(anomaly.density_check(db,now,"adsb")["state"],"ok")
            db.execute("UPDATE samples SET adsb_on=0 WHERE ts=?",(now-60,))
            self.assertEqual(anomaly.density_check(db,now,"adsb")["state"],"unknown")

    def test_adsb_quiet_traffic_context_and_independent_faults(self):
        # Reproduce the operator's 70.1% Christmas rate decline with
        # synthetic received counts and range; actual station values unknown.
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); path=root/anomaly.reception.SOURCE; path.parent.mkdir(parents=True)
            now=int(datetime(2026,12,25,16,6).timestamp())
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE samples(ts INTEGER PRIMARY KEY, adsb_on INTEGER, adsb_targets INTEGER, adsb_rate REAL, adsb_range REAL)")
                for day in (0,7,14,21,28,35,42):
                    db.executemany("INSERT INTO samples VALUES(?,?,?,?,?)",
                        [(now-day*86400-i*60,1,9 if day==0 else 30,
                          18.51 if day==0 else 61.86,90 if day==0 else 95) for i in range(15)])
            def observe():
                checks=anomaly.history_checks(root,now)
                checks.update(adsb_service=anomaly.result("ok","active"),usb_identity=anomaly.result("ok","present"))
                checks.update(anomaly.adsb_window_checks({"status":"ok","samples_processed":100000,
                    "samples_dropped":0,"samples_lost":0,"messages":1110,
                    "end_utc":anomaly.reception.utc(now),"start_epoch":now-60,"end_epoch":now}))
                checks["adsb_fields"]=anomaly.adsb_field_check({"status":"ok","snapshot_epoch":now,
                    "comparable":5,"outside_rows":0,"eligible":5})
                return checks
            original=observe()
            self.assertEqual(original["adsb_rate"]["state"],"bad")
            self.assertEqual(original["adsb_density"]["state"],"bad")
            self.assertEqual(original["adsb_rate"]["calendar_context"],"Christmas Day")
            checks=anomaly.classify_adsb_traffic(original)
            for key in ("adsb_rate","adsb_density"):
                row=checks[key]
                self.assertEqual(row["state"],"ok")
                self.assertEqual(row["traffic_classification"],"reduced_traffic")
                self.assertEqual(anomaly.check_presentation(key,row,checks),"information")
                self.assertIn("Christmas Day",row["detail"])
                self.assertIn("observed range",row["detail"])
            self.assertEqual(original["adsb_rate"]["state"],"bad")
            weekday=dict(original,adsb_rate=dict(original["adsb_rate"],calendar_context=None))
            self.assertEqual(anomaly.classify_adsb_traffic(weekday)["adsb_rate"]["traffic_classification"],"reduced_traffic")
            # Exercise the actual scheduled monitor after its fresh/duplicate
            # readsb interval guard. No repeated window can grant the downgrade.
            monitor=anomaly.Monitor(root)
            with patch.object(anomaly,"collect",return_value=original):
                monitor.tick(lambda:True,now=now)
                self.assertEqual(monitor.snapshot()["checks"]["adsb_rate"]["presentation"],"information")
                monitor.tick(lambda:True,now=now+60)
                self.assertEqual(monitor.snapshot()["checks"]["adsb_rate"]["state"],"bad")
                self.assertEqual(monitor.snapshot()["checks"]["adsb_samples"]["state"],"unknown")
            for key,state in (("adsb_service","bad"),("usb_identity","bad"),("adsb_samples","bad"),
                              ("adsb_samples","unknown"),("adsb_drops","hold"),("adsb_drops","bad"),
                              ("adsb_drops","unknown"),("adsb_fields","bad"),("adsb_fields","unknown")):
                with self.subTest(key=key,state=state):
                    changed=dict(original,**{key:anomaly.result(state,"diagnostic")})
                    result=anomaly.classify_adsb_traffic(changed)
                    self.assertEqual(result["adsb_rate"]["state"],"bad")
                    self.assertEqual(result["adsb_density"]["state"],"bad")
                    self.assertEqual(result[key]["state"],state)
            for rate,targets,range_nm in ((18.51,9,30),(3,9,95),(18.51,9,None),
                                           (0,0,0),(18.51,30,95),(18.51,2,95)):
                with self.subTest(rate=rate,targets=targets,range=range_nm):
                    with sqlite3.connect(path) as db:
                        db.execute("UPDATE samples SET adsb_rate=?,adsb_targets=?,adsb_range=? WHERE ts>? AND ts<=?",
                                   (rate,targets,range_nm,now-900,now))
                    changed=anomaly.classify_adsb_traffic(observe())
                    self.assertNotEqual(changed["adsb_rate"].get("traffic_classification"),"reduced_traffic")
                    self.assertEqual(changed["adsb_rate"]["state"],"bad")
            # A retained rate alert closes only after the normal three
            # consecutive independently supported checks; faults still alert.
            state=anomaly.defaults(); streak={}
            for i in range(5):
                anomaly.advance(state,streak,original,now+i*60)
            self.assertIn("adsb_rate",state["active"])
            for i in range(2):
                anomaly.advance(state,streak,checks,now+300+i*60)
                self.assertIn("adsb_rate",state["active"])
            anomaly.advance(state,streak,checks,now+420)
            self.assertNotIn("adsb_rate",state["active"])
            self.assertNotIn("adsb_density",state["active"])
            fault=dict(original,adsb_samples=anomaly.result("bad","Zero raw samples"))
            for i in range(5):
                anomaly.advance(state,streak,anomaly.classify_adsb_traffic(fault),now+480+i*60)
            self.assertIn("adsb_samples",state["active"])
            self.assertIn("adsb_rate",state["active"])

    def test_adsb_calendar_context_does_not_replace_ordinary_baseline(self):
        now=int(datetime(2027,1,8,16,6).timestamp())
        normal=anomaly.comparable_windows(now)
        calendar=anomaly.adsb_comparable_windows(now,normal)
        self.assertIn(int(datetime(2026,12,25,16,6).timestamp()),normal[1])
        self.assertNotIn(int(datetime(2026,12,25,16,6).timestamp()),calendar[1])
        self.assertNotIn(int(datetime(2027,1,1,16,6).timestamp()),calendar[1])
        self.assertIn(int(datetime(2026,12,18,16,6).timestamp()),calendar[1])
        self.assertIsNone(calendar[0]["calendar_context"])
        self.assertEqual(anomaly.calendar_event(datetime(2026,4,5)),"Easter Sunday")
        self.assertEqual(anomaly.calendar_event(datetime(2026,4,6)),"Easter Monday")

    def test_adsb_field_quality_confirmation_and_unknown(self):
        now=1770000000
        def reading(stamp,n,bad):
            return {"adsb_fields":anomaly.adsb_field_check({"status":"ok","snapshot_epoch":stamp,
                        "comparable":n,"outside_rows":bad,"eligible":n})}
        self.assertEqual(reading(now,9,9)["adsb_fields"]["state"],"unknown")
        self.assertEqual(reading(now,20,4)["adsb_fields"]["state"],"hold")
        self.assertEqual(reading(now,20,5)["adsb_fields"]["state"],"bad")
        self.assertEqual(reading(now,20,1)["adsb_fields"]["state"],"ok")
        with tempfile.TemporaryDirectory() as tmp:
            monitor=anomaly.Monitor(Path(tmp))
            with patch.object(anomaly,"collect",side_effect=[
                reading(now,20,5),reading(now,20,5),reading(now+120,20,5),
                reading(now+180,20,5),reading(now+240,20,5),
                reading(now+300,0,0),reading(now+360,20,0),
                reading(now+420,20,0),reading(now+480,20,0)]):
                for i in range(4):
                    monitor.tick(lambda:True,now=now+i*60)
                    self.assertFalse(monitor.snapshot()["active"])
                monitor.tick(lambda:True,now=now+240)
                self.assertEqual(monitor.snapshot()["active"][0]["rule"],"adsb_fields")
                monitor.tick(lambda:True,now=now+300)
                self.assertEqual(len(monitor.snapshot()["active"]),1)
                for i in (6,7,8):
                    monitor.tick(lambda:True,now=now+i*60)
                self.assertFalse(monitor.snapshot()["active"])

    def test_adsb_sample_flow_and_drop_ratio(self):
        from core import local_ai_aviation as aviation
        now=1770000000
        def readings(processed,dropped,messages):
            data={"last1min":{"start":now-60,"end":now,"messages":messages,
                              "local":{"samples_processed":processed,"samples_dropped":dropped}}}
            return anomaly.adsb_window_checks(aviation.decoder_window(data,now))
        self.assertEqual(readings(100000,0,0)["adsb_samples"]["state"],"ok")
        self.assertEqual(readings(0,0,0)["adsb_samples"]["state"],"bad")
        self.assertEqual(readings(0,0,1)["adsb_samples"]["state"],"unknown")
        self.assertEqual(readings(0,0,None)["adsb_samples"]["state"],"unknown")
        self.assertEqual(readings(100000,5000,10)["adsb_drops"]["state"],"bad")
        self.assertEqual(readings(100000,2000,10)["adsb_drops"]["state"],"hold")
        self.assertEqual(readings(100000,1000,10)["adsb_drops"]["state"],"ok")
        self.assertEqual(readings(100000,None,10)["adsb_drops"]["state"],"unknown")
        self.assertEqual(anomaly.adsb_window_checks({"status":"unavailable"})["adsb_samples"]["state"],"unknown")

    def test_adsb_distinct_windows_and_recovery(self):
        from core import local_ai_aviation as aviation
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); monitor=anomaly.Monitor(root)
            now=1770000000
            def readings(end,processed):
                return anomaly.adsb_window_checks(aviation.decoder_window(
                    {"last1min":{"start":end-60,"end":end,"messages":0,
                                  "local":{"samples_processed":processed,"samples_dropped":0}}},end))
            with patch.object(anomaly,"collect",side_effect=[
                    readings(now,0),readings(now,0),readings(now+120,0),
                    readings(now+180,0),readings(now+240,0),
                    anomaly.adsb_window_checks({"status":"unavailable"}),
                    readings(now+360,1000),readings(now+420,1000),readings(now+480,1000)]):
                for i in range(4):
                    monitor.tick(lambda:True,now=now+i*60)
                    self.assertFalse(monitor.snapshot()["active"])
                monitor.tick(lambda:True,now=now+240)
                self.assertEqual(monitor.snapshot()["active"][0]["rule"],"adsb_samples")
                monitor.tick(lambda:True,now=now+300)
                self.assertEqual(len(monitor.snapshot()["active"]),1)
                for i in (6,7,8):
                    monitor.tick(lambda:True,now=now+i*60)
                self.assertFalse(monitor.snapshot()["active"])
                self.assertEqual(monitor.snapshot()["history"][0]["transition"],"cleared")

    def test_motion_requires_distinct_same_vessel_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); monitor=anomaly.Monitor(root)
            ident="123456781"
            # One underway sample, then three distinct stopped reports.
            samples=[(100,8),(160,.2),(160,.2),(280,.2),(340,.2)]
            with patch.object(anomaly,"collect",side_effect=[{"_motion_observations":{ident:(stamp,speed)}} for stamp,speed in samples]):
                for i in range(4):
                    monitor.tick(lambda:True,now=100+i*60)
                    self.assertFalse(monitor.snapshot()["active"])
                monitor.tick(lambda:True,now=340)
            data=monitor.snapshot()
            self.assertEqual(data["active"][0]["rule"],"ais_motion")
            evidence=data["active"][0]["local_vessels"][0]
            self.assertEqual(evidence["mmsi"],ident)
            self.assertEqual(evidence["measurement"],"SOG 8.0 -> 0.2 -> 0.2 kn; speed reduction 97.5%; 60 s between reports, 0.13 kn/s average")
            self.assertEqual(evidence["first_report_utc"],anomaly.reception.utc(100))
            self.assertEqual(evidence["confirm_report_utc"],anomaly.reception.utc(340))
            self.assertEqual(anomaly.Monitor(root).snapshot()["active"][0]["local_vessels"][0],evidence)
            self.assertNotIn(ident,str(anomaly.model_evidence(data)))
            self.assertNotIn(ident,str(memory.snapshot(root)))
            self.assertNotIn(ident,str(anomaly.load(root)["outbox"]))
            self.assertEqual(memory.snapshot(root)["total"],1)
            with patch.object(anomaly,"collect",return_value={"_motion_observations":None}):
                monitor.tick(lambda:True,now=400)
            self.assertEqual(monitor.snapshot()["checks"]["ais_motion"]["state"],"unknown")
            self.assertEqual(len(monitor.snapshot()["active"]),1)

    def test_speed_drop_evidence_bounded_and_feedback_local(self):
        identities=[str(244000000+i) for i in range(5)]
        def points(stamp,speed):
            return {ident:(stamp,speed,None,51.9,4.3,"TEST CARGO",None,"cargo") for ident in identities}
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); monitor=anomaly.Monitor(root)
            reports=[{"_motion_observations":points(stamp,speed)}
                     for stamp,speed in ((100,8.4),(160,.3),(220,.2),(280,.3))]
            with patch.object(anomaly,"collect",side_effect=reports):
                for stamp in (100,160,220,280):
                    monitor.tick(lambda:True,now=stamp)
            event=monitor.snapshot()["active"][0]
            self.assertEqual(event["rule"],"ais_motion")
            self.assertEqual(len(event["local_vessels"]),3)
            self.assertEqual(event["local_vessels_omitted"],2)
            evidence=event["local_vessels"][0]
            self.assertEqual(evidence["name"],"TEST CARGO")
            self.assertEqual(evidence["measurement"],"SOG 8.4 -> 0.3 -> 0.3 kn; speed reduction 96.4%; 60 s between reports, 0.13 kn/s average")
            self.assertNotIn("manoeuvre_sample",evidence)
            with patch.object(anomaly,"instance",return_value=monitor):
                feed=anomaly.feed_snapshot(root,"maritime",now=280)
            row=next(row for row in feed["entries"] if row["rule"]=="ais_motion")
            self.assertEqual(row["local_vessels"],event["local_vessels"])
            self.assertNotIn(identities[0],str(anomaly.feed_model_evidence(feed)))
            monitor.normal_manoeuvre("ais_motion",event["id"],0,now=281)
            self.assertTrue(anomaly.Monitor(root).snapshot()["active"][0]["local_vessels"][0]["normal_manoeuvre_at"])
            self.assertNotIn(identities[0],str(memory.snapshot(root)))
            monitor.alert_action("reset","ais_motion",event["id"],now=282)
            with patch.object(anomaly,"instance",return_value=monitor):
                feed=anomaly.feed_snapshot(root,"maritime",now=283)
            row=next(row for row in feed["entries"] if row["rule"]=="ais_motion")
            self.assertEqual(row["state"],"reset")
            self.assertEqual(row["local_vessels"][0]["mmsi"],identities[0])

    def test_speed_drop_interval_learning_and_information(self):
        ident="244123456"
        def reports(start,gap=60,profile="cargo",name="TEST CARGO"):
            return [(start,8.0,90,51.9,4.297,name,None,profile),
                    (start+gap,.2,90,51.9,4.3,name,None,profile),
                    (start+gap+60,.2,90,51.9,4.3,name,None,profile),
                    (start+gap+120,.2,90,51.9,4.3,name,None,profile)]
        def observe(start,root,**kw):
            old,pending={},{}
            for point in reports(start,**kw):
                result,old,pending=anomaly.motion_check(old,pending,{ident:point},point[0],approved=learning.load(root))
            return result
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            slow=observe(100,root,gap=150)
            self.assertEqual(slow["state"],"ok")
            self.assertEqual(slow["manoeuvre_counts"]["speed_drop_long_interval"],1)
            for start in (1000,2500,4000):
                monitor=anomaly.Monitor(root)
                for point in reports(start):
                    with patch.object(anomaly,"collect",return_value={"_motion_observations":{ident:point}}):
                        monitor.tick(lambda:True,now=point[0])
                event=monitor.snapshot()["active"][0]
                self.assertEqual(event["rule"],"ais_motion")
                self.assertEqual(event["local_vessels"][0]["manoeuvre_sample"]["drop_seconds"],60)
                feedback=monitor.normal_manoeuvre("ais_motion",event["id"],0,now=start+181)
                self.assertEqual(feedback["manoeuvre_feedback"],"saved")
            self.assertEqual(learning.load(root).summary()["approvals"],3)
            known=observe(5500,root)
            self.assertEqual(known["state"],"ok")
            self.assertEqual(known["known_count"],1)
            self.assertEqual(observe(7000,root,gap=90)["state"],"bad")
            self.assertEqual(observe(8500,root,name="RENAMED")["state"],"bad")
            before=memory.snapshot(root)["total"]
            anomaly.record_information(root,{"ais_motion":known},5680)
            anomaly.record_information(root,{"ais_motion":known},5740)
            self.assertEqual(memory.snapshot(root)["total"],before+1)
            self.assertNotIn(ident,str(memory.snapshot(root)))
            self.assertEqual(learning.load(root).summary()["recent"][0]["drop_seconds"],60)

    def test_explicit_ship_speed_drop_and_selective_removal(self):
        ident="244123456"
        def reports(start,lat=51.9,course=90,gap=60,name="WATER SUPPLY",speed=8.0,conflict=False):
            return [(start,speed,course,lat,4.297,name,None,"cargo"),
                    (start+gap,.2,course,lat,4.3,name,None,"cargo"),
                    (start+gap+60,.2,course,lat,4.3,"CONFLICT" if conflict else name,None,"cargo"),
                    (start+gap+120,.2,course,lat,4.3,name,None,"cargo")]
        def observe(root,start,**kwargs):
            old,pending={},{}
            for point in reports(start,**kwargs):
                check,old,pending=anomaly.motion_check(old,pending,{ident:point},point[0],approved=learning.load(root))
            return check
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);monitor=anomaly.Monitor(root)
            for point in reports(100):
                with patch.object(anomaly,"collect",return_value={"_motion_observations":{ident:point}}):
                    monitor.tick(lambda:True,now=point[0])
            event=monitor.snapshot()["active"][0]
            with self.assertRaises(ValueError):
                monitor.normal_manoeuvre("ais_motion",event["id"],0,scope="place",now=281)
            data=monitor.normal_manoeuvre("ais_motion",event["id"],0,scope="ship",now=282)
            self.assertEqual(data["manoeuvre_feedback_scope"],"ship")
            self.assertEqual(data["manoeuvre_ship_feedback_count"],1)
            self.assertEqual(data["history"][0]["local_vessels"][0]["normal_manoeuvre_scope"],"ship")
            self.assertFalse(data["active"])
            self.assertFalse(learning.load(root).geographic_zones())
            self.assertEqual(data["manoeuvre_learning"]["ship_approval_count"],1)
            check=observe(root,2000,lat=52.0,course=270)
            self.assertEqual(check["state"],"ok")
            self.assertEqual(check["known_examples"][0]["learning_source"],"ship")
            for changes in ({"gap":90},{"speed":11},{"name":"OTHER"},{"conflict":True}):
                self.assertEqual(observe(root,4000,**changes)["state"],"bad",changes)
            approval=data["manoeuvre_learning"]["ship_approvals"][0]
            monitor=anomaly.Monitor(root)
            self.assertEqual(monitor.forget_ship_manoeuvre(approval["id"])["manoeuvre_learning"]["ship_approval_count"],0)
            self.assertEqual(observe(root,6000,lat=52.0,course=270)["state"],"bad")
            self.assertTrue(monitor.snapshot()["history"])
            with self.assertRaises(ValueError):
                monitor.forget_ship_manoeuvre(approval["id"])

    def test_motion_ordinary_validated_only(self):
        now=1770000000
        def row(ident,kind,**extra):
            return dict({"mmsi":ident,"shipname":"TEST","lat":51.9,"lon":4.3,"speed":8,
                         "shiptype":kind,"validated":1,"last_signal":10},**extra)
        rows=[row("123456781",70),row("123456782",55),row("123456783",51),
              row("123456784",70,validated=0),row("123456785",70,last_signal=61),
              row("123456786",52)]
        obs=anomaly.motion_observations({"ships":rows},now)
        self.assertEqual(set(obs),{"123456781"})
        self.assertEqual(obs["123456781"],(now-10,8))
        self.assertIsNone(anomaly.motion_observations(None,now))

    def test_navigation_course_wrap_confirmation_and_missing_cog(self):
        ident="123456781"
        history={}
        for i,course in enumerate((350,10,15,120,125)):
            now=100+i*60
            checks,history=anomaly.navigation_checks(history,{ident:(now,8,course,51.9,4.3+i*.001)},now)
            if i<4:
                self.assertNotEqual(checks["ais_course"]["state"],"bad")
        self.assertEqual(checks["ais_course"]["state"],"bad")
        evidence=checks["ais_course"]["local_vessels"][0]
        self.assertEqual(evidence["mmsi"],ident)
        self.assertIn("105.0 deg",evidence["measurement"])
        checks,history=anomaly.navigation_checks(history,{ident:history[ident][-1]},now+1)
        self.assertEqual(checks["ais_course"]["state"],"unknown")
        self.assertEqual(len(history[ident]),5)
        checks,history=anomaly.navigation_checks(history,None,now+60)
        self.assertFalse(history)
        self.assertEqual(checks["ais_course"]["state"],"unknown")
        raw={"mmsi":ident,"shipname":"CARGO","lat":51.9,"lon":4.3,"speed":8,
             "heading":120,"shiptype":70,"validated":1,"last_signal":10}
        obs=anomaly.motion_observations([raw],now,navigation=True)
        self.assertIsNone(obs[ident][2])
        self.assertEqual(obs[ident][5],"CARGO")
        self.assertEqual(obs[ident][6],120)
        self.assertIsNone(anomaly.motion_observations([dict(raw,heading=511)],now,navigation=True)[ident][6])

    def test_navigation_context_slow_reverse_departure_and_unknown(self):
        ident="123456781"
        def points(speeds, courses, lats, headings):
            return [(100+60*i,s,c,lat,4.3,"CARGO",h) for i,(s,c,lat,h) in enumerate(zip(speeds,courses,lats,headings))]
        def evaluate(rows):
            history={}
            for point in rows:
                checks,history=anomaly.navigation_checks(history,{ident:point},point[0])
            return checks
        reverse=points([4,4,4],[0,180,180],[51.902,51.901,51.900],[0,0,0])
        checks=evaluate(reverse)
        self.assertEqual(checks["ais_course"]["state"],"ok")
        self.assertEqual(checks["ais_course"]["manoeuvre_counts"]["possible_reverse"],1)
        self.assertIn("heading",checks["ais_course"]["manoeuvre_examples"][0]["measurement"])
        self.assertEqual(checks["ais_consistency"]["state"],"ok")
        # No heading, invalid heading, inconsistent ground displacement,
        # or higher speed must not qualify as a reverse manoeuvre.
        for rows in (
            [p[:6]+(None,) for p in reverse],
            [p[:6]+(511,) for p in reverse],
            [p[:1]+(8,)+p[2:] for p in reverse],
            points([4,4,4],[0,180,180],[51.900,51.901,51.902],[0,0,0]),
        ):
            self.assertEqual(evaluate(rows)["ais_course"]["state"],"bad")
        departure=points([.2,.1,4,4,4],[0,0,0,180,180],[51.900,51.900,51.901,51.900,51.899],[None]*5)
        checks=evaluate(departure)
        self.assertEqual(checks["ais_course"]["state"],"ok")
        self.assertEqual(checks["ais_course"]["manoeuvre_counts"]["possible_departure"],1)
        self.assertEqual(evaluate(departure[1:])["ais_course"]["state"],"bad")
        self.assertEqual(evaluate(departure[2:])["ais_course"]["state"],"bad")
        # A separate unexplained candidate still generates a warning.
        other="123456782"
        unknown=[p[:6]+(None,) for p in reverse]
        history={}
        for a,b in zip(reverse,unknown):
            checks,history=anomaly.navigation_checks(history,{ident:a,other:b},a[0])
        self.assertEqual(checks["ais_course"]["state"],"bad")
        self.assertEqual(checks["ais_course"]["confirmed_count"],1)
        self.assertEqual(checks["ais_course"]["manoeuvre_counts"]["possible_reverse"],1)
        self.assertEqual(checks["ais_course"]["local_vessels"][0]["mmsi"],other)
        self.assertNotIn(ident,str(anomaly.model_evidence({"checks":checks,"active":[]})))

    @staticmethod
    def passenger_points(profile="ferry"):
        # Local test coordinates, metres east/north relative to a point;
        # 200 m in 60 sec is about 6.5 kn, the peer travels 100 m/60 sec.
        import math
        def point(stamp,speed,cog,x,y,name,kind):
            return (stamp,speed,cog,51.9+y/111195,4.3+x/(111195*math.cos(math.radians(51.9))),name,None,kind)
        subject=[point(100,6.5,90,0,0,"SERVICE",profile),point(160,6.5,180,200,0,"SERVICE",profile),
                 point(220,6.5,180,200,-200,"SERVICE",profile)]
        peer=[point(100,3.2,270,400,0,"NEARBY", "tug"),point(160,3.2,270,300,0,"NEARBY","tug"),
              point(220,3.2,270,200,0,"NEARBY","tug")]
        return subject,peer

    def test_passenger_traffic_avoidance_requires_corroborating_reports(self):
        ident,other="123456781","123456782"
        def evaluate(subject,peer,additional=None):
            history={}
            for i,a in enumerate(subject):
                obs={ident:a}
                if peer:
                    obs[other]=peer[i]
                if additional:
                    obs["123456783"]=additional[i]
                checks,history=anomaly.navigation_checks(history,obs,a[0])
            return checks
        for profile in ("ferry","passenger","watertaxi"):
            with self.subTest(profile=profile):
                subject,peer=self.passenger_points(profile)
                checks=evaluate(subject,peer)
                course=checks["ais_course"]
                self.assertEqual(course["state"],"ok")
                self.assertEqual(course["manoeuvre_counts"]["possible_traffic_avoidance"],1)
                self.assertIn("separation",course["manoeuvre_examples"][0]["measurement"])
                self.assertNotIn(other,str(course))
                self.assertNotIn(ident,str(anomaly.model_evidence({"checks":checks,"active":[]})))
                self.assertEqual(checks["ais_consistency"]["comparable_count"],1)
                # Missing or contradictory peer data cannot establish
                # traffic avoidance. Recognized taxis now retain a separate
                # informational sharp-turn observation instead of a warning.
                for unavailable in (None,[p[:1]+(0,)+p[2:] for p in peer],
                    [(p[0]-21,)+p[1:] for p in peer],[peer[0]]*3,
                    [p[:2]+(90,)+p[3:] for p in peer],
                    [p[:2]+(None,)+p[3:] for p in peer],
                    [p[:4]+(p[4]-.012,)+p[5:] for p in peer],
                    [p[:4]+(p[4]+.03,)+p[5:] for p in peer]):
                    course=evaluate(subject,unavailable)["ais_course"]
                    self.assertEqual(course["state"],"ok" if profile=="watertaxi" else "bad")
                    self.assertEqual(course["manoeuvre_counts"]["possible_traffic_avoidance"],0)
                    self.assertEqual(course["manoeuvre_counts"]["water_taxi_course_change"],int(profile=="watertaxi"))
        cargo,_=self.passenger_points("cargo")
        self.assertEqual(evaluate(cargo,peer)["ais_course"]["state"],"bad")
        subject,peer=self.passenger_points("ferry")
        self.assertEqual(evaluate(subject,peer,cargo)["ais_course"]["confirmed_count"],1)
        # Peer exits coverage: earlier corroborated measurements remain usable
        # only within the existing bounded observation window.
        history={}
        for a,b in zip(subject,peer):
            checks,history=anomaly.navigation_checks(history,{ident:a,other:b},a[0])
        continued=(280,6.5,180,subject[-1][3]-.0018,subject[-1][4],"SERVICE",None,"ferry")
        checks,history=anomaly.navigation_checks(history,{ident:continued},280)
        self.assertEqual(checks["ais_course"]["manoeuvre_counts"]["possible_traffic_avoidance"],1)
        self.assertEqual(checks["ais_course"]["state"],"ok")
        self.assertEqual(checks["ais_consistency"]["comparable_count"],1)
        # Another unexplained turn on the same vessel still takes precedence.
        second=[(280,6.5,270,subject[-1][3],subject[-1][4]-.0029,"SERVICE",None,"ferry"),
                (340,6.5,270,subject[-1][3],subject[-1][4]-.0058,"SERVICE",None,"ferry")]
        self.assertEqual(evaluate(subject+second,None)["ais_course"]["state"],"bad")
        history={}
        for i,a in enumerate(subject+second):
            obs={ident:a}
            if i<3:
                obs[other]=peer[i]
            checks,history=anomaly.navigation_checks(history,obs,a[0])
        self.assertEqual(checks["ais_course"]["state"],"bad")

    def test_passenger_stop_requires_stable_reports_at_mapped_terminal(self):
        ident="123456781"
        from core import local_ai_zones as zones
        mapped=zones.Context([{"kind":"Ferry terminal","name":"TEST TERMINAL","lat":51.9,"lon":4.3}])
        dock=zones.Context([{"kind":"Dock","name":"TEST DOCK","lat":51.9,"lon":4.3}])
        def evaluate(profile,geography,move=False,only_two=False):
            rows=[(100,8,90,51.9,4.297,"SERVICE",None,profile),
                  (160,.2,90,51.9,4.3,"SERVICE",None,profile),
                  (220,.2,90,51.9,4.301 if move else 4.3,"SERVICE",None,profile),
                  (280,.2,90,51.9,4.3,"SERVICE",None,profile)]
            old,pending={},{}
            for point in rows[:3] if only_two else rows:
                check,old,pending=anomaly.motion_check(old,pending,{ident:point},point[0],geography)
            return check
        for profile in ("ferry","passenger","watertaxi"):
            check=evaluate(profile,mapped)
            self.assertEqual(check["state"],"ok")
            self.assertEqual(check["manoeuvre_counts"]["possible_passenger_stop"],1)
            self.assertIn("mapped ferry terminal",check["manoeuvre_examples"][0]["measurement"])
            self.assertEqual(evaluate(profile,None)["state"],"ok" if profile=="watertaxi" else "bad")
            self.assertEqual(evaluate(profile,dock)["state"],"ok" if profile=="watertaxi" else "bad")
            if profile=="watertaxi":
                self.assertEqual(evaluate(profile,None)["manoeuvre_counts"]["water_taxi_stop"],1)
                self.assertEqual(evaluate(profile,None,move=True)["manoeuvre_counts"]["water_taxi_speed_drop"],1)
                self.assertEqual(evaluate(profile,mapped,move=True)["manoeuvre_counts"]["water_taxi_speed_drop"],1)
            self.assertEqual(evaluate(profile,mapped,move=True)["state"],"ok" if profile=="watertaxi" else "bad")
            self.assertEqual(evaluate(profile,mapped,only_two=True)["state"],"hold")
        self.assertEqual(evaluate("cargo",mapped)["state"],"bad")
        berth=zones.Context([{"kind":"Berth","name":"TEST BERTH","lat":51.9,"lon":4.3},{"kind":"Dock","name":"OTHER","lat":51.9,"lon":4.3}])
        self.assertEqual(evaluate("ferry",berth)["manoeuvre_counts"]["possible_passenger_stop"],1)
        # Informational stop cannot hide a separate genuine speed-drop alert.
        old,pending={},{}
        cargo="123456782"
        for stamp,speed,lon in ((100,8,4.297),(160,.2,4.3),(220,.2,4.3),(280,.2,4.3)):
            obs={ident:(stamp,speed,90,51.9,lon,"FERRY",None,"ferry"),
                 cargo:(stamp,speed,90,51.9,lon,"CARGO",None,"cargo")}
            check,old,pending=anomaly.motion_check(old,pending,obs,stamp,mapped)
        self.assertEqual(check["state"],"bad")
        self.assertEqual(check["confirmed_count"],1)
        self.assertEqual(check["local_vessels"][0]["mmsi"],cargo)
        self.assertEqual(check["manoeuvre_counts"]["possible_passenger_stop"],1)
        self.assertNotIn(ident,str(anomaly.model_evidence({"checks":{"ais_motion":check},"active":[]})))

    def test_water_taxi_stop_mstx9_turning_approach_is_information(self):
        # Reported speeds and interval from the MSTX 9 alert; positions and
        # COG are synthetic because the screenshot contains no track.
        ident="244860670"
        observed=anomaly.motion_observations([
            {"mmsi":ident,"shipname":"MSTX 9","shiptype":40,"speed":8.9,
             "cog":180,"lat":51.9,"lon":4.297,"validated":1,"last_signal":0}
        ],100,navigation=True)
        self.assertEqual(observed[ident][7],"watertaxi")
        def reports(profile="watertaxi",course=180,old_lon=4.297,lows=(4.3,4.3,4.3)):
            return [(100,8.9,course,51.9,old_lon,"MSTX 9",None,profile),
                    (161,0,90,51.9,lows[0],"MSTX 9",None,profile),
                    (220,0,90,51.9,lows[1],"MSTX 9",None,profile),
                    (340,0,90,51.9,lows[2],"MSTX 9",None,profile)]
        def observe(rows,geography=None,peer=False):
            old,pending={},{}
            for point in rows:
                obs={ident:point}
                if peer:
                    obs["244000002"]=(*point[:5],"CARGO",None,"cargo")
                check,old,pending=anomaly.motion_check(old,pending,obs,point[0],geography)
            return check
        for course in (180,270,None):
            with self.subTest(course=course):
                check=observe(reports(course=course))
                self.assertEqual(check["state"],"ok")
                self.assertEqual(check["manoeuvre_counts"]["water_taxi_stop"],1)
                item=check["manoeuvre_examples"][0]
                self.assertEqual(item["mmsi"],ident)
                self.assertEqual(item["name"],"MSTX 9")
                self.assertEqual(item["service_type"],"Water taxi")
                self.assertIn("SOG 8.9 -> 0.0 -> 0.0 kn",item["measurement"])
                self.assertIn("61 s between reports",item["measurement"])
        # A nearby approach and a same-position stop do not require a minimum
        # displacement or a plausible COG at zero reported speed.
        self.assertEqual(observe(reports(old_lon=4.3))["manoeuvre_counts"]["water_taxi_stop"],1)
        self.assertEqual(observe(reports(lows=(4.3,4.3002,4.3001)))["state"],"ok")
        # Other profiles still warn. For water taxis, imperfect geometry
        # removes the possible-stop context, not the information-only policy.
        self.assertEqual(observe(reports(profile="cargo"))["state"],"bad")
        self.assertEqual(observe(reports(profile="ferry"))["state"],"bad")
        for rows in (reports(old_lon=4.28),reports(lows=(4.3,4.302,4.3))):
            check=observe(rows)
            self.assertEqual(check["state"],"ok")
            self.assertEqual(check["manoeuvre_counts"]["water_taxi_speed_drop"],1)
            self.assertEqual(check["manoeuvre_counts"]["water_taxi_stop"],0)
            self.assertIn("stop context unconfirmed",check["manoeuvre_examples"][0]["measurement"])
            mixed=observe(rows,peer=True)
            self.assertEqual(mixed["state"],"bad")
            self.assertEqual(mixed["confirmed_count"],1)
            self.assertEqual(mixed["local_vessels"][0]["mmsi"],"244000002")
            self.assertEqual(mixed["manoeuvre_counts"]["water_taxi_speed_drop"],1)
        self.assertEqual(observe(reports()[:3])["state"],"hold")
        duplicate=reports()[:3]+[reports()[2]]
        self.assertNotEqual(observe(duplicate)["state"],"ok")
        mixed=observe(reports(),peer=True)
        self.assertEqual(mixed["state"],"bad")
        self.assertEqual(mixed["confirmed_count"],1)
        self.assertEqual(mixed["local_vessels"][0]["mmsi"],"244000002")
        self.assertEqual(mixed["manoeuvre_counts"]["water_taxi_stop"],1)
        # When a stable stop drifts outside the mapped-berth radius,
        # the water-taxi context remains valid without the map.
        terminal=anomaly.zones.Context([{"kind":"Berth","name":"TEST BERTH","lat":51.9,"lon":4.299}])
        fallback=observe(reports(lows=(4.3,4.3003,4.3003)),terminal)
        self.assertEqual(fallback["state"],"ok")
        self.assertEqual(fallback["manoeuvre_counts"]["water_taxi_stop"],1)

    def test_water_taxi_speed_drop_recognition_survives_profile_changes(self):
        # MSTX 8 reported 7.9 -> 0.0 -> 0.0 in 69 s. Use synthetic
        # tracks with deliberately inconsistent low-speed positions and
        # intermittently missing static vessel identity.
        ident="244830800"
        times=(100,169,199,229,290)
        positions=(4.492965,4.493140,4.494140,4.494140,4.493140)
        for recognized_at in range(len(times)):
            with self.subTest(recognized_at=recognized_at):
                old,pending={},{}
                for i,(stamp,lon) in enumerate(zip(times,positions)):
                    rows=[{"mmsi":ident,"shipname":"MSTX 8" if i==recognized_at else "",
                           "shiptype":60,"speed":7.9 if i==0 else 0,
                           "cog":214.2 if i==0 else 0,"lat":51.909,"lon":lon,
                           "validated":1,"last_signal":0}]
                    obs=anomaly.motion_observations(rows,stamp,navigation=True)
                    self.assertIn(ident,obs)
                    check,old,pending=anomaly.motion_check(old,pending,obs,stamp)
                self.assertEqual(check["state"],"ok")
                self.assertEqual(check["manoeuvre_counts"]["water_taxi_speed_drop"],1)
                item=check["manoeuvre_examples"][0]
                self.assertEqual(item["service_type"],"Water taxi")
                self.assertIn("69 s between reports",item["measurement"])
                self.assertIn("stop context unconfirmed",item["measurement"])
                # No remembered exemption for a later unrelated speed
                # change that contains no recognized water taxi report.
                for stamp,speed in ((350,8),(410,0),(470,0),(530,0)):
                    point=(stamp,speed,90,51.909,4.49314,"OTHER",None,"passenger")
                    check,old,pending=anomaly.motion_check(old,pending,{ident:point},stamp)
                self.assertEqual(check["state"],"bad")

    def test_passenger_observation_types_and_taxi_learning_stay_compatible(self):
        def row(ident,name,shiptype,**extra):
            return dict({"mmsi":ident,"shipname":name,"lat":51.9,"lon":4.3,"speed":8,
                         "shiptype":shiptype,"validated":1,"last_signal":10},**extra)
        rows=[row("123456781","MSTX 01",40),row("123456782","WATERBUS 1",1920),
              row("123456783","FERRY",8441),row("123456784","TUG",52),
              row("123456785","MSTX 02",40,validated=0),row("123456786","FAST CAT",1920)]
        observations=anomaly.motion_observations(rows,100,navigation=True)
        self.assertEqual({i:p[7] for i,p in observations.items()},
                         {"123456781":"watertaxi","123456782":"passenger","123456783":"ferry"})
        peer=anomaly.motion_observations(rows,100,navigation=True,traffic_context=True)
        self.assertEqual(peer["123456784"][7],"tug")
        self.assertEqual(peer["123456786"][7],"catamaran")
        self.assertNotIn("123456785",peer)
        subject,_=self.passenger_points("watertaxi")
        history={}
        for point in subject:
            checks,history=anomaly.navigation_checks(history,{"123456781":point},point[0])
        example=checks["ais_course"]["manoeuvre_examples"][0]
        self.assertEqual(example["classification"],"water_taxi_course_change")
        self.assertIn("1 water taxi sharp-turn observation(s)",checks["ais_course"]["detail"])
        self.assertNotIn("0 possible",checks["ais_course"]["detail"])
        self.assertEqual(checks["ais_course"]["manoeuvre_counts"]["possible_reverse"],0)
        self.assertEqual(example["manoeuvre_sample"]["profile"],"watertaxi")
        self.assertNotIn("manoeuvre_geo_cell",example)
        self.assertTrue(anomaly.valid_manoeuvre_sample(example["manoeuvre_sample"]))

    def test_navigation_possible_loop_and_consistency(self):
        import math
        ident="123456781"
        history={}
        for i in range(7):
            angle=math.radians(i*60)
            now=100+i*60
            point=(now,8,(i*60)%360,51.9+.0015*math.sin(angle),4.3+.0024*math.cos(angle))
            checks,history=anomaly.navigation_checks(history,{ident:point},now)
            if i<6:
                self.assertNotEqual(checks["ais_loop"]["state"],"bad")
        self.assertEqual(checks["ais_loop"]["state"],"bad")
        self.assertEqual(checks["ais_consistency"]["state"],"ok")
        history={}
        for i in range(3):
            now=100+i*60
            checks,history=anomaly.navigation_checks(history,{ident:(now,5,90,51.9,4.3+i*.1)},now)
        self.assertEqual(checks["ais_consistency"]["state"],"bad")
        self.assertNotEqual(checks["ais_course"]["state"],"bad")
        self.assertEqual(checks["ais_consistency"]["local_vessels"][0]["mmsi"],ident)

    def test_navigation_worker_persists_local_evidence_and_resets_on_gap(self):
        ident="123456781"
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); monitor=anomaly.Monitor(root)
            with patch.object(anomaly,"collect",side_effect=[
                {"_navigation_observations":{ident:(100,8,0,51.9,4.3,"TEST CARGO")}},
                {"_navigation_observations":{ident:(160,8,100,51.9,4.301,"TEST CARGO")}},
                {"_navigation_observations":{ident:(220,8,105,51.9,4.302,"TEST CARGO")}},
                {"_navigation_observations":{ident:(500,8,105,51.9,4.303)}},
            ]):
                for now in (100,160,220):
                    monitor.tick(lambda:True,now=now)
                snapshot=monitor.snapshot()
                self.assertEqual(snapshot["active"][0]["rule"],"ais_course")
                evidence=snapshot["active"][0]["local_vessels"][0]
                self.assertEqual(evidence["mmsi"],ident)
                self.assertEqual(evidence["name"],"TEST CARGO")
                self.assertIn("100.0 deg",evidence["measurement"])
                self.assertEqual(anomaly.Monitor(root).snapshot()["active"][0]["local_vessels"][0],evidence)
                self.assertNotIn(ident,str(anomaly.model_evidence(snapshot)))
                self.assertNotIn(ident,str(memory.snapshot(root)))
                self.assertEqual(memory.snapshot(root)["total"],1)
                monitor.tick(lambda:True,now=500)
                self.assertEqual(monitor.snapshot()["checks"]["ais_course"]["state"],"unknown")
                self.assertEqual(len(monitor.navigation_history[ident]),1)
                self.assertEqual(len(monitor.snapshot()["active"]),1)
                event=monitor.snapshot()["active"][0]
                monitor.alert_action("reset","ais_course",event["id"],now=501)
                self.assertEqual(anomaly.Monitor(root).snapshot()["history"][0]["local_vessels"][0],evidence)
                self.assertNotIn(ident,str(anomaly.load(root)["outbox"]))

    def test_scoped_learning_explains_missing_fields_and_ship_needs_no_approach(self):
        vessel={
            "name":"TEST CARGO","mmsi":"244123456",
            "first_report_utc":anomaly.reception.utc(100),
            "confirm_report_utc":anomaly.reception.utc(220),
            "measurement":"COG 27.3 -> 187.3 -> 170.2 deg; change 160.0 deg; SOG 4.9/7.2/8.0 kn",
            "manoeuvre_sample":{"cell":[10380,860],"profile":"cargo","turn_deg":160,"max_sog_tenths":80},
            "manoeuvre_geo_cell":[51901,4301],
        }
        event={"rule":"ais_course","id":"course-test","local_vessels":[vessel]}
        self.assertEqual(anomaly.active_alert_view(event)["learning_unavailable"],[
            {"ship":None,"place":"Approach course was not retained."}])
        self.assertNotIn("learning_unavailable",event)
        complete=dict(vessel,manoeuvre_approach_cog=27)
        self.assertEqual(anomaly.active_alert_view(dict(event,local_vessels=[complete]))["learning_unavailable"],[
            {"ship":None,"place":None}])
        unknown=dict(vessel,manoeuvre_sample=dict(vessel["manoeuvre_sample"],profile="unknown"))
        self.assertEqual(anomaly.active_alert_view(dict(event,local_vessels=[unknown]))["learning_unavailable"],[
            {"ship":"Vessel profile was not confirmed.","place":"Vessel profile was not confirmed."}])
        missing={k:v for k,v in vessel.items() if k!="manoeuvre_sample"}
        self.assertEqual(anomaly.active_alert_view(dict(event,local_vessels=[missing]))["learning_unavailable"],[
            {"ship":"No measured manoeuvre sample was retained.","place":"No measured manoeuvre sample was retained."}])
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with self.assertRaises(ValueError):
                learning.record(root,event,0,scope="place")
            self.assertEqual(learning.record(root,event,0,scope="ship"),"saved")
            future=dict(complete,manoeuvre_approach_cog=200,manoeuvre_geo_cell=[52001,4401],
                        manoeuvre_sample=dict(vessel["manoeuvre_sample"],cell=[10400,880]))
            self.assertEqual(learning.load(root).match(vessel["mmsi"],vessel["name"],"ais_course",learning.sample_for(future)),(1,"ship"))

    def test_normal_manoeuvre_feedback_closes_after_all_retained_vessels(self):
        from contextlib import closing
        import sqlite3
        ident,other="123456781","123456782"
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);monitor=anomaly.Monitor(root)
            reports=[{"_navigation_observations":{ident:(stamp,8,course,51.9,4.3+i*.001,"TEST CARGO",None,"cargo"),
                       other:(stamp,8,course,51.91,4.4+i*.001,"OTHER",None,"tanker")}}
                     for i,(stamp,course) in enumerate(((100,0),(160,100),(220,105)))]
            with patch.object(anomaly,"collect",side_effect=reports):
                for now in (100,160,220):
                    monitor.tick(lambda:True,now=now)
            event=monitor.snapshot()["active"][0]
            self.assertEqual(len(event["local_vessels"]),2)
            self.assertEqual(event["local_vessels"][0]["manoeuvre_sample"]["profile"],"cargo")
            history_before=monitor.navigation_history.copy()
            with self.assertRaises(ValueError):
                monitor.normal_manoeuvre("ais_consistency",event["id"],0,now=221)
            with self.assertRaises(ValueError):
                monitor.normal_manoeuvre("ais_course",event["id"],True,now=221)
            with self.assertRaises(ValueError):
                monitor.normal_manoeuvre("ais_course","stale",0,now=221)
            with self.assertRaises(ValueError):
                monitor.normal_manoeuvre("ais_course",event["id"],2,now=221)
            data=monitor.normal_manoeuvre("ais_course",event["id"],0,now=222)
            self.assertEqual(data["active"][0]["id"],event["id"])
            self.assertEqual(data["history"][0]["transition"],"normal_manoeuvre")
            self.assertTrue(data["active"][0]["local_vessels"][0]["normal_manoeuvre_at"])
            self.assertNotIn("normal_manoeuvre_at",data["active"][0]["local_vessels"][1])
            self.assertEqual(history_before,monitor.navigation_history)
            self.assertNotIn(ident,str(anomaly.model_evidence(data)))
            again=anomaly.Monitor(root)
            again.normal_manoeuvre("ais_course",event["id"],0,now=223)
            notebook=memory.snapshot(root)
            self.assertEqual(notebook["total"],2)
            note=notebook["entries"][0]
            self.assertTrue(note["pinned"])
            self.assertIn("Sample v2:",note["details"])
            self.assertNotIn(ident,str(note))
            self.assertNotIn("TEST CARGO",str(note))
            self.assertEqual(again.snapshot()["active"][0]["id"],event["id"])
            again.normal_manoeuvre("ais_course",event["id"],1,now=224)
            self.assertEqual(memory.snapshot(root)["total"],3)
            self.assertEqual(len(again.snapshot()["active"]),0)
            self.assertEqual(again.snapshot()["history"][0]["transition"],"normal_manoeuvre")
            self.assertFalse(anomaly.Monitor(root).snapshot()["active"])
            with patch.object(anomaly,"instance",return_value=again):
                row=next(e for e in anomaly.feed_snapshot(root,"maritime",now=225)["entries"] if e["id"]==event["id"])
            self.assertEqual(row["state"],"normal_manoeuvre")

    def test_reviewed_course_closes_without_erasing_other_tracks_or_hazards(self):
        ident="244123456"
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); monitor=anomaly.Monitor(root)
            def tick(stamp,course,lon):
                point=(stamp,8,course,51.9,lon,"TEST CARGO",None,"cargo")
                with patch.object(anomaly,"collect",return_value={"_navigation_observations":{ident:point}}):
                    monitor.tick(lambda:True,now=stamp)
            for i,course in enumerate((0,100,105)):
                tick(100+60*i,course,4.3+.001*i)
            event=next(e for e in monitor.snapshot()["active"] if e["rule"]=="ais_course")
            history=monitor.navigation_history.copy()
            data=monitor.normal_manoeuvre("ais_course",event["id"],0,now=221)
            self.assertTrue(data["manoeuvre_alert_closed"])
            self.assertFalse(data["active"])
            self.assertEqual(history,monitor.navigation_history)
            tick(280,105,4.303)
            self.assertFalse(monitor.snapshot()["active"])
            self.assertEqual(monitor.snapshot()["checks"]["ais_course"]["state"],"ok")
            tick(340,245,4.304)
            tick(400,250,4.305)
            self.assertEqual(monitor.snapshot()["active"][0]["rule"],"ais_course")
            self.assertNotEqual(monitor.snapshot()["active"][0]["id"],event["id"])

    def test_fast_passenger_slow_turn_requires_aligned_ground_legs(self):
        import math
        ident="244123456"
        def pt(stamp,speed,cog,east,north,profile="ferry"):
            return (stamp,speed,cog,51.9+north/111195,4.3+east/(111195*math.cos(math.radians(51.9))),"SERVICE",None,profile)
        # 25.9 -> 6.4 -> 5.8, a sampled initial eastbound leg and a stable northbound turn.
        rows=[pt(100,25.9,90,0,0),pt(160,6.4,0,260,0),pt(220,5.8,0,260,180)]
        def check(sequence):
            history={}
            for point in sequence:
                checks,history=anomaly.navigation_checks(history,{ident:point},point[0])
            return checks["ais_course"]
        for profile in ("watertaxi","passenger","ferry"):
            result=check([p[:7]+(profile,) for p in rows])
            self.assertEqual(result["state"],"ok")
            self.assertEqual(result["manoeuvre_counts"]["possible_passenger_slow_turn"],1)
        self.assertEqual(check([p[:7]+("cargo",) for p in rows])["state"],"bad")
        self.assertEqual(check(rows[:2]+[pt(220,5.8,0,440,0)])["state"],"bad")
        self.assertEqual(check(rows[:1]+[pt(160,14,0,260,0),pt(220,14,0,260,400)])["state"],"bad")
        # A later sharp turn lacking corroborated slowing is still a warning.
        self.assertEqual(check(rows+[pt(280,6,90,440,180),pt(340,6,90,620,180)])["state"],"bad")

    def test_mapped_passenger_turn_needs_alignment_and_proximity(self):
        from core import local_ai_zones as zones
        import math
        ident="244000123"
        def pt(t,cog,east,north,profile="ferry"):
            return (t,7,cog,51.9+north/111195,4.3+east/(111195*math.cos(math.radians(51.9))),"FERRY",None,profile)
        rows=[pt(100,90,0,0),pt(160,0,180,0),pt(220,0,180,180)]
        mapped=zones.Context([{"kind":"Berth","name":"BERTH","lat":rows[1][3],"lon":rows[1][4]}])
        def run(points,geo):
            history={}
            for point in points:
                checks,history=anomaly.navigation_checks(history,{ident:point},point[0],geography=geo)
            return checks["ais_course"]
        self.assertEqual(run(rows,mapped)["manoeuvre_counts"]["mapped_passenger_turn"],1)
        self.assertEqual(run(rows,None)["state"],"bad")
        self.assertEqual(run(rows[:2]+[pt(220,0,360,0)],mapped)["state"],"bad")
        self.assertEqual(run([p[:7]+("cargo",) for p in rows],mapped)["state"],"bad")

    def test_taxi_course_examples_from_operator_report_are_informational(self):
        # COG and SOG copied from the five reported examples. Positions are
        # synthetic because the screenshot contains no actual AIS positions.
        samples=[
            ("MSTX 12",(234.5,75.8,71.9),(5.9,20.3,27.0)),
            ("MSTX6",(218.7,347.4,354.2),(8.3,6.2,5.5)),
            ("MSTX 8",(159.2,19.3,22.4),(4.8,11.5,9.5)),
            ("MSTX 33",(235.8,348.9,11.6),(6.0,5.8,6.2)),
            ("MSTX 31",(225.8,41.8,61.1),(3.6,5.6,6.2)),
            ("MSTX 15",(165.9,352.3,338.0),(8.5,7.0,7.0))]
        taxi,cargo="244000123","244000124"
        for name,courses,speeds in samples:
            with self.subTest(vessel=name):
                rows=[(100+i*60,speeds[i],courses[i],51.9,4.3+i*.001,name,None,"watertaxi")
                      for i in range(3)]
                history={}
                for p in rows:
                    checks,history=anomaly.navigation_checks(history,{taxi:p,cargo:p[:5]+("CARGO",None,"cargo")},p[0])
                course=checks["ais_course"]
                self.assertEqual(course["confirmed_count"],1)
                self.assertEqual([v["mmsi"] for v in course["local_vessels"]],[cargo])
                self.assertEqual(course["manoeuvre_counts"]["water_taxi_course_change"],1)
                self.assertEqual(course["manoeuvre_examples"][0]["mmsi"],taxi)
                self.assertNotIn(taxi,str(anomaly.model_evidence({"checks":checks,"active":[]})))
                # Two independently inconsistent legs on the same taxi are
                # still reported by the speed/position consistency rule.
                history={}
                for p in rows+[(280,5,90,52.5,4.9,name,None,"watertaxi"),
                               (340,5,90,53.0,5.3,name,None,"watertaxi")]:
                    checks,history=anomaly.navigation_checks(history,{taxi:p},p[0])
                self.assertEqual(checks["ais_consistency"]["state"],"bad")
                self.assertEqual(checks["ais_course"]["state"],"bad")

    def test_reported_rotterdam_tour_turns_are_informational(self):
        # Actual COG/SOG from the operator report, synthetic positions:
        # the sampled chord of a curved approach lies between the two COGs.
        import math
        samples=[
            ("244650879","ABEL TASMAN",(308.9,45.0,61.5),(6.2,4.6,9.6),356.95),
            ("244615283","PANNENKOEKENBOOT II",(91.4,355.7,344.8),(5.2,3.8,5.6),43.55),
            ("244710890","LIZA",(343.9,213.6,207.9),(5.7,5.5,6.5),278.75),
        ]
        for ident,name,courses,speeds,chord in samples:
            with self.subTest(vessel=name):
                def observe(mmsi,shipname,shiptype=60):
                    history={}
                    lat,lon=51.9,4.3
                    for i,(cog,speed) in enumerate(zip(courses,speeds)):
                        stamp=100+i*60
                        payload=[dict(mmsi=mmsi,shipname=shipname,shiptype=shiptype,
                                      lat=lat,lon=lon,speed=speed,cog=cog,validated=1,last_signal=0)]
                        obs=anomaly.motion_observations(payload,stamp,navigation=True,traffic_context=True)
                        checks,history=anomaly.navigation_checks(history,obs,stamp)
                        bearing=math.radians(chord if i==0 else courses[-1])
                        lat+=130*math.cos(bearing)/111195
                        lon+=130*math.sin(bearing)/(111195*math.cos(math.radians(lat)))
                    return checks
                self.assertEqual(observe("244000001",name)["ais_course"]["state"],"bad")
                self.assertEqual(observe(ident,"OTHER VESSEL")["ais_course"]["state"],"bad")
                self.assertEqual(observe(ident,name,70)["ais_course"]["state"],"bad")
                checks=observe(ident,name)
                self.assertEqual(checks["ais_course"]["state"],"ok")
                self.assertEqual(checks["ais_course"]["manoeuvre_counts"]["sightseeing_course_change"],1)
                self.assertEqual(checks["ais_course"]["manoeuvre_examples"][0]["mmsi"],ident)

    def test_sightseeing_identified_fleet_course_context_only(self):
        # Feed actual AIS-shaped observations; verified identity alone must
        # not hide a course change without supporting measured ground legs.
        fleet={
            "244138490":"PRINSES AMALIA", "244710118":"JAMES COOK",
            "244650879":"ABEL TASMAN", "244710114":"MARCO POLO",
            "244750111":"HENRY HUDSON", "244710137":"OSTARA",
            "244740334":"MPS NEHALENNIA", "244690405":"BRANDARIS",
            "244710890":"LIZA", "244615283":"PANNENKOEKENBOOT II",
            "244830655":"TENDER 15", "244820053":"TENDER 16",
            "244830654":"TENDER 17", "244820054":"TENDER 18",
            "244710457":"DOCKYARD V", "244710450":"HAVENDIENST 2",
            "244710451":"HAVENDIENST 20", "244710454":"VOLHARDING 1",
            "244660875":"DE MAJESTEIT", "244700431":"BOOT 3",
            "244740616":"BREEVEERTIEN", "244690612":"SMARAGD 1",
            "244690611":"SMARAGD 2", "244710703":"GEMINI",
            "244710702":"GEMINI 2", "244041538":"PAREL VAN DE MAAS",
            "244750117":"THALASSA", "244870815":"Z8", "244373443":"Z9",
        }
        turn,_=self.passenger_points("passenger")
        def observe(ident,name,shiptype=60,rows=turn):
            history={}
            for stamp,speed,cog,lat,lon,*_ in rows:
                payload=[dict(mmsi=ident,shipname=name,shiptype=shiptype,
                              lat=lat,lon=lon,speed=speed,cog=cog,validated=1,last_signal=0)]
                obs=anomaly.motion_observations(payload,stamp,navigation=True,traffic_context=True)
                checks,history=anomaly.navigation_checks(history,obs,stamp)
            return checks
        for ident,name in fleet.items():
            with self.subTest(vessel=name):
                # Museum vessels may report a historical tug type.
                kind=52 if ident=="244710457" else 60
                result=observe(ident,name,kind)["ais_course"]
                self.assertEqual(result["state"],"ok")
                self.assertEqual(result["manoeuvre_counts"]["sightseeing_course_change"],1)
                self.assertEqual(result["manoeuvre_examples"][0]["mmsi"],ident)
        self.assertEqual(observe("244138490","")["ais_course"]["state"],"ok")
        for ident,name,kind in (("244000001","PRINSES AMALIA",60),
                                ("244138490","OTHER VESSEL",60),
                                ("244138490","PRINSES AMALIA",70)):
            self.assertEqual(observe(ident,name,kind)["ais_course"]["state"],"bad")
        # A reported U-turn with straight, incompatible ground movement.
        invalid=[turn[0],turn[1],(turn[2][0],*turn[2][1:3],turn[1][3],
                                     turn[1][4]+.003,*turn[2][5:])]
        self.assertEqual(observe("244138490","PRINSES AMALIA",rows=invalid)["ais_course"]["state"],"bad")
        # A nearby ordinary passenger ship with the same movement still
        # warns, and an independent AIS conflict takes precedence.
        history={}
        for p in turn:
            tour=(*p[:5],"PRINSES AMALIA",*p[6:])
            checks,history=anomaly.navigation_checks(history,{"244138490":tour,"244000001":p},p[0])
        self.assertEqual(checks["ais_course"]["confirmed_count"],1)
        self.assertEqual(checks["ais_course"]["local_vessels"][0]["mmsi"],"244000001")
        for p in [(280,5,90,52.5,4.9,"PRINSES AMALIA",None,"passenger"),
                  (340,5,90,53.0,5.3,"PRINSES AMALIA",None,"passenger")]:
            checks,history=anomaly.navigation_checks(history,{"244138490":p},p[0])
        self.assertEqual(checks["ais_course"]["state"],"bad")
        self.assertEqual(checks["ais_consistency"]["state"],"bad")

    def test_sightseeing_single_coherent_loop_and_independent_warnings(self):
        import math
        ident="244710118"
        other="244000123"
        name="JAMES COOK"
        circles=[]
        for i in range(13):
            angle=math.radians(i*60)
            circles.append((100+i*60,3.3,(90+i*60)%360,
                            51.9+100*math.cos(angle)/111195,
                            4.3+100*math.sin(angle)/(111195*math.cos(math.radians(51.9))),
                            name,None,"passenger",None))
        def evaluate(rows,identity=ident,areas=None):
            history={}
            for p in rows:
                old=history
                obs={identity:p}
                checks,history=anomaly.navigation_checks(old,obs,p[0])
                hazards=anomaly.hazards.checks(old,history,obs,p[0],{"areas":areas} if areas else {})
            return checks,hazards
        checks,_=evaluate(circles[:7])
        self.assertEqual(checks["ais_loop"]["state"],"ok")
        self.assertEqual(checks["ais_loop"]["manoeuvre_counts"]["sightseeing_loop"],1)
        self.assertEqual(evaluate(circles[:7],other)[0]["ais_loop"]["state"],"bad")
        self.assertEqual(evaluate(circles)[1]["ais_persistent_turn"]["state"],"bad")
        zigzag=[]; x=y=0
        for i,cog in enumerate((0,90,0,90,0,90)):
            zigzag.append((100+i*60,8,cog,51.9+y/111195,
                           4.3+x/(111195*math.cos(math.radians(51.9))),name,None,"passenger",None))
            x+=200*math.sin(math.radians(cog)); y+=200*math.cos(math.radians(cog))
        self.assertEqual(evaluate(zigzag)[1]["ais_erratic_course"]["state"],"bad")
        # Same positions but incompatible COG: not a corroborated sightseeing loop.
        invalid=[(*p[:2],(p[2]+180)%360,*p[3:]) for p in circles[:7]]
        self.assertEqual(evaluate(invalid)[0]["ais_loop"]["state"],"bad")
        self.assertEqual(evaluate(circles[:7]+[
            (520,5,90,52.5,4.9,name,None,"passenger",None),
            (580,5,90,53.0,5.3,name,None,"passenger",None)])[0]["ais_consistency"]["state"],"bad")
        # Existing speed drop policy remains identical for passenger ships.
        previous,pending={},{}
        for stamp,speed in ((100,8),(160,.1),(220,.1),(280,.1)):
            p=(stamp,speed,90,51.9,4.3,name,None,"passenger",None)
            result,previous,pending=anomaly.motion_check(previous,pending,{ident:p},stamp)
        self.assertEqual(result["state"],"bad")
        # Sightseeing never permits movement across explicitly mapped land.
        geom=anomaly.hazards.geom
        area=geom.Index([dict(kind="Mapped land use",ring=True,points=[
            [51.89,4.29],[51.89,4.31],[51.91,4.31],[51.91,4.29],[51.89,4.29]])])
        straight=[(100+i*60,8,90,51.9,4.3+i*.003,name,None,"passenger",None) for i in range(3)]
        self.assertEqual(evaluate(straight,areas=area)[1]["ais_land_track"]["state"],"bad")
        # No exemption from independently measured approach-and-stop
        # observations near structures or another vessel.
        def stop(east,offset,other_name):
            sign=1 if east else -1
            course=90 if east else 270
            return [(100+i*60,8 if i<2 else .2,course,51.9,
                     4.3+(offset-sign*max(0,400-i*200))/(111195*math.cos(math.radians(51.9))),
                     other_name,None,"passenger",None) for i in range(5)]
        pier=geom.Index([dict(kind="Bridge pier",ring=False,points=[[51.9,4.3]])])
        history={}
        for p,q in zip(stop(True,0,name),stop(False,15,"NEARBY")):
            old=history
            obs={ident:p,other:q}
            _,history=anomaly.navigation_checks(old,obs,p[0])
            hazards=anomaly.hazards.checks(old,history,obs,p[0],{"structures":pier})
        self.assertEqual(hazards["ais_structure_contact"]["state"],"bad")
        self.assertEqual(hazards["ais_vessel_contact"]["state"],"bad")
        self.assertIn(ident,{v["mmsi"] for v in hazards["ais_structure_contact"]["local_vessels"]})

    def test_adaptive_behaviour_independent_feedback_persists_and_preserves_alerts(self):
        ident="244123456"
        other="244123457"
        def reports(start, mmsi=ident, name="TEST TOUR", profile="passenger",
                    lat=51.901, lon=4.301, speed=8, courses=(0,100,105)):
            return [(start+i*60,speed,course,lat,lon+i*.0005,name,None,profile)
                    for i,course in enumerate(courses)]
        def observe(monitor, rows, other_rows=None):
            for i,point in enumerate(rows):
                observations={ident:point}
                if other_rows:
                    observations[other]=other_rows[i]
                with patch.object(anomaly,"collect",return_value={"_navigation_observations":observations}):
                    monitor.tick(lambda:True,now=point[0])
            return monitor.snapshot()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); monitor=anomaly.Monitor(root)
            self.assertFalse((root/learning.SOURCE).exists())
            for start, expected in ((100,"saved"),(500,"duplicate_window"),(1500,"saved"),(2900,"saved")):
                data=observe(monitor,reports(start))
                event=next(e for e in data["active"] if e["rule"]=="ais_course")
                data=monitor.normal_manoeuvre("ais_course",event["id"],0,now=start+121)
                self.assertEqual(data["manoeuvre_feedback"],expected)
                self.assertTrue(data["manoeuvre_alert_closed"])
                self.assertFalse(data["active"])
            self.assertEqual(learning.load(root).summary()["approvals"],3)
            self.assertEqual((root/learning.SOURCE).stat().st_mode & 0o777,0o600)
            # Pinned notebook notes survive age cleanup; even Clear All does
            # not affect the separate behaviour database.
            memory.set_retention(root,30)
            memory.maintain(root,now=40*86400)
            self.assertGreater(memory.snapshot(root)["total"],0)
            memory.clear_all(root,"CLEAR ALL",now=40*86400)
            self.assertEqual(memory.snapshot(root)["total"],0)
            monitor=anomaly.Monitor(root)
            data=observe(monitor,reports(41*86400))
            self.assertEqual(data["checks"]["ais_course"]["state"],"ok")
            self.assertEqual(data["checks"]["ais_course"]["known_count"],1)
            self.assertEqual(data["checks"]["ais_course"]["known_examples"][0]["approval_count"],3)
            self.assertFalse(data["active"])
            self.assertNotIn(ident,str(anomaly.model_evidence(data)))
            self.assertNotIn("TEST TOUR",str(anomaly.model_evidence(data)))
            # The matched ship does not mask a different vessel.
            data=observe(monitor,reports(41*86400+1800),reports(41*86400+1800,mmsi=other,name="OTHER TOUR"))
            self.assertEqual(data["checks"]["ais_course"]["state"],"bad")
            self.assertEqual(data["checks"]["ais_course"]["known_count"],1)
            event=next(e for e in data["active"] if e["rule"]=="ais_course")
            self.assertEqual([v["mmsi"] for v in event["local_vessels"]],[other])
            monitor.alert_action("reset","ais_course",event["id"],now=41*86400+1922)
            for i,changes in enumerate(({"lat":51.921},{"speed":11},{"profile":"cargo"},
                                       {"courses":(40,140,145)},{"courses":(0,260,255)},
                                       {"name":"RENAMED"})):
                start=42*86400+i*1800
                data=observe(monitor,reports(start,**changes))
                self.assertEqual(data["checks"]["ais_course"]["state"],"bad",changes)
                self.assertEqual(data["checks"]["ais_course"]["known_count"],0)
                event=next(e for e in data["active"] if e["rule"]=="ais_course")
                monitor.alert_action("reset","ais_course",event["id"],now=start+122)
            # A different turn by the same vessel, even in the same window,
            # wins over an earlier learned manoeuvre.
            start=43*86400
            rows=reports(start,courses=(0,100,105,240,245))
            data=observe(monitor,rows)
            self.assertEqual(data["checks"]["ais_course"]["state"],"bad")
            self.assertEqual(data["checks"]["ais_course"]["known_count"],0)
            event=next(e for e in data["active"] if e["rule"]=="ais_course")
            monitor.alert_action("reset","ais_course",event["id"],now=start+242)
            with self.assertRaises(ValueError):
                monitor.clear_manoeuvre_learning("wrong")
            self.assertEqual(learning.load(root).summary()["approvals"],3)
            self.assertEqual(monitor.clear_manoeuvre_learning("CLEAR BEHAVIOUR")["manoeuvre_learning"]["approvals"],0)
            data=observe(monitor,reports(44*86400))
            self.assertEqual(data["checks"]["ais_course"]["state"],"bad")

    def test_adaptive_loop_and_read_failure_leave_independent_checks_enabled(self):
        import math
        ident="244123456"
        def run(root,start,approved):
            history={}
            for i in range(7):
                angle=math.radians(i*60)
                now=start+i*60
                point=(now,8,(i*60)%360,51.9+.0015*math.sin(angle),4.3+.0024*math.cos(angle),"TOUR",None,"passenger")
                checks,history=anomaly.navigation_checks(history,{ident:point},now,approved)
            return checks
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for start in (100,1600,3100):
                checks=run(root,start,learning.load(root))
                self.assertEqual(checks["ais_loop"]["state"],"bad")
                vessel=checks["ais_loop"]["local_vessels"][0]
                self.assertEqual(learning.record(root,{"id":str(start),"rule":"ais_loop","local_vessels":[vessel]},0),"saved")
            checks=run(root,4600,learning.load(root))
            self.assertEqual(checks["ais_loop"]["state"],"ok")
            self.assertEqual(checks["ais_loop"]["known_count"],1)
            self.assertEqual(checks["ais_consistency"]["state"],"ok")
            self.assertEqual(run(root,6000,None)["ais_loop"]["state"],"bad")
            # An independently corrupted learning database never stops
            # ordinary alerts or invalidates the other station state.
            (root/learning.SOURCE).write_text("invalid database")
            monitor=anomaly.Monitor(root)
            for i,course in enumerate((0,100,105)):
                now=8000+i*60
                point=(now,8,course,51.901,4.301+i*.0005,"TOUR",None,"passenger")
                with patch.object(anomaly,"collect",return_value={"_navigation_observations":{ident:point}}):
                    monitor.tick(lambda:True,now=now)
            data=monitor.snapshot()
            self.assertEqual(data["manoeuvre_learning"]["status"],"unavailable")
            self.assertEqual(data["checks"]["ais_course"]["state"],"bad")
            self.assertTrue(data["active"])

    def test_normal_manoeuvre_legacy_alert_and_failed_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);monitor=anomaly.Monitor(root)
            evidence={"mmsi":"123456781","name":None,"first_report_utc":anomaly.reception.utc(100),
                      "confirm_report_utc":anomaly.reception.utc(160),"measurement":"COG example"}
            bad={"ais_course":anomaly.result("bad","Course change",local_vessels=[evidence],local_vessels_omitted=0)}
            with patch.object(anomaly,"collect",return_value=bad),patch.object(anomaly,"navigation_checks",return_value=(bad,{})):
                monitor.tick(lambda:True,now=160)
            event=monitor.snapshot()["active"][0]
            with patch.object(anomaly.memory,"insert",side_effect=ValueError("full")):
                with self.assertRaises(ValueError):
                    monitor.normal_manoeuvre("ais_course",event["id"],0,now=161)
            self.assertNotIn("normal_manoeuvre_at",monitor.snapshot()["active"][0]["local_vessels"][0])
            with patch.object(anomaly,"save",side_effect=OSError("disk")):
                with self.assertRaises(OSError):
                    monitor.normal_manoeuvre("ais_course",event["id"],0,now=162)
            monitor.normal_manoeuvre("ais_course",event["id"],0,now=163)
            notes=[r for r in memory.snapshot(root)["entries"] if r["kind"]=="note"]
            self.assertEqual(len(notes),1)
            self.assertIn("Location context unavailable",notes[0]["details"])

    def test_native_ais_input_and_independent_recovery(self):
        from core import receiver_monitor as rx
        now=1770000000
        service={"state":"active","sub_state":"running","main_pid":10,"started_epoch":now-600}
        system={"uptime_s":600,"received_bytes":2000,"engine":{"running":True,"uptime_s":590,"receivers":1}}
        rows={"data":[{"input":"RTLSDR","state":"streaming","messages":10}]}
        with patch.object(rx,"_read_json_url",side_effect=[(system,None),(rows,None)]):
            sample=rx.ais_input_snapshot(service,now=now)
        self.assertEqual(sample["raw_bytes"],2000)
        self.assertEqual(sample["messages"],10)
        self.assertIsNone(rx._ais_native_input(dict(system,engine={"running":False,"receivers":1}),rows,now,now-600))
        self.assertIsNone(rx._ais_native_input(system,{"data":rows["data"]*2},now,now-600))
        self.assertIsNotNone(rx._ais_native_input(dict(system,uptime_s=5,engine={"running":True,"uptime_s":4,"receivers":1}),rows,now,now-5,0))
        label='{input="1",type="RTLSDR",description="receiver"}'
        metrics="\n".join(["ais_input_bytes_in"+label+" 2000","ais_input_count"+label+" 0","ais_input_up"+label+" 1"])
        self.assertEqual(rx._ais_prometheus_input(metrics)["raw_bytes"],2000)
        self.assertIsNone(rx._ais_prometheus_input(metrics.replace(" 1"," 0")))
        self.assertIsNone(rx._ais_prometheus_input(metrics+"\nais_input_up"+label+" 1"))
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); monitor=anomaly.Monitor(root)
            self.assertFalse(monitor.snapshot()["auto_ais_recovery"])
            monitor.configure(True,False,False,True,True)
            def reading(i,**kw):
                return {"_ais_input_sample":dict(sample,observed_epoch=now+i*60,**kw)}
            with patch.object(anomaly,"collect",side_effect=[reading(0),reading(1,raw_bytes=3000),reading(2,raw_bytes=3000),
                    reading(3,raw_bytes=3000),reading(4,raw_bytes=3000)]):
                for i in range(5):
                    monitor.tick(lambda:True,now=now+i*60)
                    if i<4:self.assertIsNone(monitor.recovery_candidate(now=now+i*60,plugin="ais"))
                candidate=monitor.recovery_candidate(now=now+240,plugin="ais")
                self.assertIsNotNone(candidate)
                self.assertIsNone(monitor.recovery_candidate(now=now+261,plugin="ais"))
                self.assertTrue(monitor.claim_recovery(candidate["id"],now=now+240,plugin="ais"))
                self.assertFalse(monitor.claim_recovery(candidate["id"],now=now+240,plugin="ais"))
            again=anomaly.Monitor(root)
            self.assertTrue(again.snapshot()["auto_ais_recovery"])
            self.assertEqual(again.get_state()["ais_recovery_last_epoch"],now+240)
            self.assertEqual(again.get_state()["recovery_last_epoch"],0)
            self.assertEqual(anomaly.ais_input_check(sample,dict(sample,observed_epoch=now+60,raw_bytes=3000,messages=10))["state"],"ok")
            self.assertEqual(anomaly.ais_input_check(sample,dict(sample,observed_epoch=now+60,main_pid=11))["state"],"unknown")
            self.assertEqual(anomaly.ais_input_check(sample,dict(sample,observed_epoch=now+10))["state"],"unknown")
            self.assertEqual(anomaly.ais_input_check(sample,{"status":"unavailable"})["state"],"unknown")

    def test_v071_prometheus_usb_product_label_and_large_response(self):
        from io import BytesIO
        from core import receiver_monitor as rx
        now=1770000000
        service={"state":"active","sub_state":"running","main_pid":10,"started_epoch":now-600}
        label='{input="1",type="NESDR SMArt v5",description="RTL-SDR #1"}'
        rows="\n".join(["ais_input_count"+label+" 10138",
                        "ais_input_bytes_in"+label+" 1327497216",
                        "ais_input_up"+label+" 1",
                        "ais_input_errors"+label[:-1]+',error="checksum"} 0'])
        # Real v0.71 format: product name in type; unrelated per-message
        # metrics can make the complete response larger than 256 KiB.
        unrelated="# HELP ais_msg_ppm Frequency error\n"+"ais_msg_ppm{type=\"1\"} 0\n"*12000
        payload=(unrelated+rows+"\n").encode()
        self.assertGreater(len(payload),256*1024)
        self.assertEqual(rx._ais_prometheus_input(rows)["raw_bytes"],1327497216)
        self.assertIsNone(rx._ais_prometheus_input(rows.replace("RTL-SDR #1","Network input")))
        self.assertIsNone(rx._ais_prometheus_input(rows.replace("ais_input_up"+label+" 1","ais_input_up"+label+" 0")))
        self.assertIsNone(rx._ais_prometheus_input(rows+"\nais_input_count"+label.replace('input="1"','input="2"')+" 1"))
        self.assertIsNone(rx._ais_prometheus_input("ais_stat_count 10138"))
        class Response(BytesIO):
            def geturl(self):
                return "http://127.0.0.1:8119/metrics"
        with patch.object(rx,"_read_json_url",return_value=(None,None)),patch.object(rx,"urlopen",return_value=Response(payload)):
            snapshot=rx.ais_input_snapshot(service,now=now)
        self.assertEqual(snapshot["status"],"ok")
        self.assertEqual(snapshot["messages"],10138)
        self.assertEqual(snapshot["raw_bytes"],1327497216)
        for data,reason in ((b"x"*(rx.AIS_METRICS_MAX_BYTES+1),"2 MiB"),(b"ais_stat_count 10138","missing or invalid")):
            with patch.object(rx,"_read_json_url",return_value=(None,None)),patch.object(rx,"urlopen",return_value=Response(data)):
                sample=rx.ais_input_snapshot(service,now=now)
            self.assertEqual(sample["status"],"unavailable")
            self.assertIn(reason,sample["reason"])

    def test_confirmed_sample_recovery_claim_is_opt_in_durable_and_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); monitor=anomaly.Monitor(root); now=1770000000
            def reading(end):
                return {"adsb_samples":anomaly.result("bad","Zero samples and messages",samples_processed=0,
                    messages=0,window_start_epoch=end-60,window_end_epoch=end)}
            with patch.object(anomaly,"collect",side_effect=[reading(now+i*60) for i in range(6)]):
                for i in range(3):
                    monitor.tick(lambda:True,now=now+i*60)
                self.assertIsNone(monitor.recovery_candidate(now=now+120))
                monitor.configure(True,False,False,True)
                for i in range(3,6):
                    monitor.tick(lambda:True,now=now+i*60)
                self.assertIsNone(monitor.recovery_candidate(now=now+321))
                candidate=monitor.recovery_candidate(now=now+300)
                self.assertIsNotNone(candidate)
                self.assertFalse(monitor.claim_recovery("wrong",now=now+300))
                self.assertTrue(monitor.claim_recovery(candidate["id"],now=now+300))
                self.assertFalse(monitor.claim_recovery(candidate["id"],now=now+300))
                self.assertIsNone(monitor.recovery_candidate(now=now+300))
            again=anomaly.Monitor(root)
            self.assertTrue(again.snapshot()["auto_recovery"])
            self.assertEqual(again.get_state()["recovery_last_id"],candidate["id"])
            self.assertEqual(again.get_state()["recovery_last_epoch"],now+300)

    def test_automatic_incident_opt_in_persistence_and_cooldown(self):
        from core import local_ai
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); monitor=anomaly.Monitor(root)
            now=1770000000
            bad={"ram":anomaly.result("bad","1 GiB"),"disk":anomaly.result("bad","1 GiB")}
            with patch.object(anomaly,"collect",return_value=bad):
                for i in range(3):
                    monitor.tick(lambda:True,now=now+i*60)
                self.assertEqual(monitor.snapshot()["incident_jobs"],[])
                for event in monitor.snapshot()["active"]:
                    monitor.alert_action("reset",event["rule"],event["id"],now=now+121)
                monitor.configure(True,False,True)
                for i in range(3):
                    monitor.tick(lambda:True,now=now+180+i*60)
            self.assertEqual(len(monitor.snapshot()["incident_jobs"]),2)
            self.assertEqual(len(anomaly.Monitor(root).snapshot()["incident_jobs"]),2)
            with patch.object(local_ai,"preflight"),patch.object(local_ai,"infer",return_value="Advisory assessment") as infer:
                self.assertTrue(local_ai.LOCK.acquire(blocking=False))
                try:
                    monitor.incident_tick(lambda:True,now=now+301)
                    infer.assert_not_called()
                finally:
                    local_ai.LOCK.release()
                monitor.incident_tick(lambda:True,now=now+301)
                infer.assert_called_once()
                self.assertEqual(infer.call_args.kwargs["evidence"]["kind"],"incident_analysis")
                self.assertFalse(local_ai.LOCK.locked())
                monitor.incident_tick(lambda:True,now=now+400)
                infer.assert_called_once()
                monitor.incident_tick(lambda:True,now=now+1202)
                self.assertEqual(infer.call_count,2)
            again=anomaly.Monitor(root)
            self.assertEqual({j["status"] for j in again.snapshot()["incident_jobs"]},{"completed"})
            self.assertEqual(again.snapshot()["incident_jobs"][0]["answer"],"Advisory assessment")

    def test_automatic_incident_preflight_cancel_and_failure(self):
        from core import local_ai
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); monitor=anomaly.Monitor(root)
            now=1770000000
            monitor.configure(True,False,True)
            with patch.object(anomaly,"collect",return_value={"ram":anomaly.result("bad","low RAM")}):
                for i in range(3):
                    monitor.tick(lambda:True,now=now+i*60)
            with patch.object(local_ai,"preflight",side_effect=RuntimeError("busy")),patch.object(local_ai,"infer") as infer:
                monitor.incident_tick(lambda:True,now=now+121)
                infer.assert_not_called()
                self.assertEqual(monitor.snapshot()["incident_jobs"][0]["status"],"queued")
            with patch.object(local_ai,"preflight"),patch.object(local_ai,"infer",side_effect=RuntimeError("failed")) as infer:
                monitor.incident_tick(lambda:True,now=now+122)
                self.assertEqual(monitor.snapshot()["incident_jobs"][0]["status"],"failed")
                monitor.incident_tick(lambda:True,now=now+2000)
                infer.assert_called_once()
            self.assertFalse(local_ai.LOCK.locked())
            monitor.configure(True,False,False)
            self.assertFalse(monitor.snapshot()["auto_analysis"])

    def test_latest_rate_independent_of_comparison(self):
        now=1770000000
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); path=root/anomaly.reception.SOURCE; path.parent.mkdir(parents=True)
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE samples(ts INTEGER PRIMARY KEY,ais_on INTEGER,ais_fresh INTEGER,ais_rate REAL,adsb_on INTEGER,adsb_rate REAL)")
                db.executemany("INSERT INTO samples VALUES(?,?,?,?,?,?)",
                               [(now-i*60,1,50,12,1,4.95 if i==0 else 8) for i in range(15)])
                db.execute("UPDATE samples SET adsb_on=0 WHERE ts=?",(now-60,))
            checks=anomaly.history_checks(root,now)
            row=checks["adsb_rate"]
            self.assertEqual(row["state"],"unknown")
            self.assertEqual(row["latest_sample"]["rate"],4.95)
            self.assertEqual(row["latest_sample"]["state"],"receiving")
            self.assertIn("14/15 active",row["detail"])
            self.assertIn("0/3 required",row["detail"])
            compact=anomaly.model_evidence({"checks":checks,"status":"monitoring"})
            self.assertEqual(compact["reception"]["adsb"]["latest_sample"]["rate"],4.95)
            with sqlite3.connect(path) as db:
                db.execute("UPDATE samples SET adsb_rate=0 WHERE ts=?",(now,))
            row=anomaly.history_checks(root,now)["adsb_rate"]
            self.assertEqual(row["latest_sample"]["rate"],0)
            self.assertEqual(row["latest_sample"]["state"],"zero")
            with sqlite3.connect(path) as db:
                db.execute("UPDATE samples SET adsb_rate=NULL WHERE ts=?",(now,))
            self.assertIsNone(anomaly.history_checks(root,now)["adsb_rate"]["latest_sample"]["rate"])
            self.assertEqual(anomaly.history_checks(root,now+181)["adsb_rate"]["latest_sample"]["state"],"stale")

    def test_episode_confirmation_unknown_hysteresis_clear(self):
        state=anomaly.defaults()
        streak={}
        for i in range(2):
            self.assertEqual(anomaly.advance(state,streak,{"ram":anomaly.result("bad","1 GiB")},100+i),[])
        events=anomaly.advance(state,streak,{"ram":anomaly.result("bad","1 GiB")},102)
        self.assertEqual(len(events),1)
        self.assertEqual(events[0]["transition"],"opened")
        first=events[0]["id"]
        for i in range(6):
            self.assertEqual(anomaly.advance(state,streak,{},103+i),[])
        self.assertIn("ram",state["active"])
        for i in range(2):
            self.assertEqual(anomaly.advance(state,streak,{"ram":anomaly.result("ok","4 GiB")},110+i),[])
        self.assertEqual(anomaly.advance(state,streak,{"ram":anomaly.result("hold","2.5 GiB")},112),[])
        for i in range(2):
            self.assertEqual(anomaly.advance(state,streak,{"ram":anomaly.result("ok","4 GiB")},120+i),[])
        event=anomaly.advance(state,streak,{"ram":anomaly.result("ok","4 GiB")},122)[0]
        self.assertEqual(event["transition"],"cleared")
        self.assertEqual(event["id"],first)
        self.assertNotIn("ram",state["active"])
        self.assertEqual(len(state["outbox"]),2)

    def test_worker_persistence_memory_and_pause(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); monitor=anomaly.Monitor(root)
            bad={"ram":anomaly.result("bad","1 GiB")}
            with patch.object(anomaly,"collect",return_value=bad) as collect:
                monitor.tick(lambda:False,now=100)
                collect.assert_not_called()
                self.assertEqual(list(root.iterdir()),[])
                for i in range(5):
                    monitor.tick(lambda:True,now=100+i*60)
            self.assertEqual(len(monitor.snapshot()["active"]),1)
            self.assertEqual(memory.snapshot(root)["total"],1)
            self.assertEqual(monitor.snapshot()["memory_pending"],0)
            again=anomaly.Monitor(root)
            with patch.object(anomaly,"collect",return_value=bad):
                for i in range(3):
                    again.tick(lambda:True,now=500+i*60)
            self.assertEqual(memory.snapshot(root)["total"],1)
            again.configure(False,False)
            with patch.object(anomaly,"collect") as collect:
                again.tick(lambda:True,now=800)
                collect.assert_not_called()
            self.assertEqual(again.snapshot()["status"],"paused")
            self.assertEqual(len(again.snapshot()["active"]),1)
            again.configure(True,False)
            with patch.object(anomaly,"collect",return_value={"ram":anomaly.result("ok","4 GiB")}):
                for i in range(3):
                    again.tick(lambda:True,now=900+i*60)
            self.assertEqual(again.snapshot()["active"],[])
            self.assertEqual(memory.snapshot(root)["total"],2)

    def test_outbox_retries_and_gap_resets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); monitor=anomaly.Monitor(root)
            with patch.object(anomaly,"collect",return_value={"ram":anomaly.result("bad","1 GiB")}):
                monitor.tick(lambda:True,now=100)
                monitor.tick(lambda:True,now=160)
                monitor.tick(lambda:True,now=400)
                self.assertFalse(monitor.snapshot()["active"])
                monitor.tick(lambda:True,now=460)
                with patch.object(anomaly,"persist_memory",side_effect=ValueError("full")):
                    monitor.tick(lambda:True,now=520)
                self.assertEqual(monitor.snapshot()["memory_pending"],1)
                self.assertEqual(monitor.snapshot()["memory_error"],"full")
                again=anomaly.Monitor(root)
                again.tick(lambda:True,now=580)
                self.assertEqual(again.snapshot()["memory_pending"],0)
                self.assertEqual(memory.snapshot(root)["total"],1)
                self.assertEqual(len(again.snapshot()["active"]),1)

    def test_mqtt_only_opted_in_and_only_transitions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); monitor=anomaly.Monitor(root)
            with patch.object(anomaly,"collect",return_value={"ram":anomaly.result("bad","1 GiB")}),patch("core.emergency_monitor.publish_station_anomaly",return_value="Queued") as send:
                monitor.configure(True,True)
                for i in range(6):
                    monitor.tick(lambda:True,now=100+i*60)
                send.assert_called_once()
                self.assertEqual(send.call_args.args[0]["transition"],"opened")
                self.assertEqual(monitor.snapshot()["mqtt_result"],"Queued")

    def test_rate_requires_five_and_reset_preserves_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); monitor=anomaly.Monitor(root)
            bad={"adsb_rate":anomaly.result("bad","Rate low")}
            with patch.object(anomaly,"collect",return_value=bad):
                for i in range(4):
                    monitor.tick(lambda:True,now=100+i*60)
                self.assertFalse(monitor.snapshot()["active"])
                monitor.tick(lambda:True,now=340)
                event=monitor.snapshot()["active"][0]
                monitor.alert_action("acknowledge","adsb_rate",event["id"],now=341)
                self.assertTrue(monitor.snapshot()["active"][0]["acknowledged_at"])
                again=anomaly.Monitor(root)
                self.assertTrue(again.snapshot()["active"][0]["acknowledged_at"])
                with self.assertRaises(ValueError):
                    monitor.alert_action("reset","adsb_rate","wrong",now=342)
                monitor.alert_action("reset","adsb_rate",event["id"],now=342)
                self.assertFalse(monitor.snapshot()["active"])
                self.assertEqual(monitor.snapshot()["history"][0]["transition"],"reset")
                for i in range(4):
                    monitor.tick(lambda:True,now=400+i*60)
                self.assertFalse(monitor.snapshot()["active"])
                monitor.tick(lambda:True,now=640)
                self.assertNotEqual(monitor.snapshot()["active"][0]["id"],event["id"])
                self.assertEqual(memory.snapshot(root)["total"],4)

    def test_recheck_does_not_advance_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            monitor=anomaly.Monitor(Path(tmp))
            with patch.object(anomaly,"collect",return_value={"ram":anomaly.result("bad","1 GiB")}):
                monitor.tick(lambda:True,now=100)
                data=monitor.recheck(lambda:True,now=101)
                self.assertEqual(data["checks"]["ram"]["consecutive"],1)
                self.assertEqual(data["recheck"]["checks"]["ram"]["state"],"bad")
                self.assertFalse(data["active"])

    def test_mqtt_separate_topic(self):
        from core import emergency_monitor
        from unittest.mock import MagicMock
        client=MagicMock()
        client.publish.return_value.rc=0
        event={"id":"123","rule":"ram","title":"RAM","transition":"opened","timestamp":"2026-01-01T00:00:00+00:00","detail":"1 GiB"}
        with patch.object(emergency_monitor,"_mqtt_client",client),patch.object(emergency_monitor,"_mqtt_ha_active",True),patch.dict(emergency_monitor._runtime,{"mqtt":"CONNECTED"}):
            self.assertIn("Queued",emergency_monitor.publish_station_anomaly(event))
            self.assertEqual(client.publish.call_args.args[0],"sdrcc/intelligence/anomalies")
            self.assertFalse(client.publish.call_args.kwargs["retain"])

    def test_crossing_ferry_identity_and_guardrails(self):
        def observe(mmsi,name,kind=60,length=52,**extra):
            row=dict(mmsi=mmsi,shipname=name,shiptype=kind,length=length,
                     lat=51.9,lon=4.3,speed=6,cog=90,validated=1,last_signal=0)
            row.update(extra)
            points=anomaly.motion_observations([row],100,navigation=True,traffic_context=True)
            return anomaly.crossing_ferry(points.get(mmsi,()))
        self.assertEqual(len(anomaly.CROSSING_FERRY_FLEET),24)
        for ident,names in anomaly.CROSSING_FERRY_FLEET.items():
            self.assertTrue(observe(ident,names[0]))
        self.assertTrue(observe("244191618","BLANKENBURG"))
        self.assertTrue(observe("244000001","LOCAL FERRY",8441))
        self.assertTrue(observe("244000001","LOCAL FERRY",60,inland_shiptype=8441))
        self.assertFalse(observe("244000001","BLANKENBURG"))
        self.assertFalse(observe("244191618","OTHER VESSEL"))
        self.assertFalse(observe("244191618","BLANKENBURG",70))
        self.assertFalse(observe("244000001","LARGE FERRY",8441,length=180))
        self.assertFalse(observe("244191618","BLANKENBURG",validated=0))

    @staticmethod
    def ferry_point(t,sog,cog,x,y=0,heading=90,profile="ferry",marked=True):
        import math
        return (t,sog,cog,51.9+y/111195,4.3+x/(111195*math.cos(math.radians(51.9))),
                "BLANKENBURG",heading,profile,None,marked)

    def test_crossing_ferry_turn_requires_observed_context(self):
        from core import local_ai_zones as zones
        p=self.ferry_point
        ident="244191618"
        def run(rows,geo=None):
            h={}
            for point in rows:
                checks,h=anomaly.navigation_checks(h,{ident:point},point[0],geography=geo)
            return checks
        turn=[p(100,7,90,0),p(160,7,0,180),p(220,7,0,180,180)]
        mapped=zones.Context([{"kind":"Ferry terminal","name":"Landing","lat":turn[1][3],"lon":turn[1][4]}])
        self.assertEqual(run(turn,mapped)["ais_course"]["manoeuvre_counts"]["ferry_berth_turn"],1)
        self.assertEqual(run(turn)["ais_course"]["state"],"bad")
        self.assertEqual(run(turn[:2]+[p(220,7,0,360)],mapped)["ais_course"]["state"],"bad")
        reverse=[p(100,7,90,0),p(160,7,270,180),p(220,7,270,0)]
        self.assertEqual(run(reverse)["ais_course"]["manoeuvre_counts"]["ferry_reverse"],1)
        no_heading=[q[:6]+(None,)+q[7:] for q in reverse]
        self.assertEqual(run(no_heading)["ais_course"]["state"],"bad")
        broken=reverse+[p(280,5,90,40000),p(340,5,90,80000)]
        checks=run(broken)
        self.assertEqual(checks["ais_consistency"]["state"],"bad")
        self.assertEqual(checks["ais_course"]["state"],"bad")

    def test_crossing_ferry_waiting_requires_passing_traffic(self):
        p=self.ferry_point
        ident,other="244191618","244000001"
        subject=[p(100,8,90,0),p(145,0,90,130),p(190,0,90,130),p(235,0,90,130)]
        peer=[p(100,12,0,230,-390,profile="cargo",marked=False),
              p(145,12,0,230,-112,profile="cargo",marked=False),
              p(190,12,0,230,166,profile="cargo",marked=False),
              p(235,12,0,230,444,profile="cargo",marked=False)]
        def run(peers,rows=subject):
            previous,pending,nav={},{},{}
            for i,point in enumerate(rows):
                obs={ident:point}
                if peers: obs[other]=peers[i]
                _,nav=anomaly.navigation_checks(nav,obs,point[0])
                check,previous,pending=anomaly.motion_check(previous,pending,{ident:point},point[0],traffic_history=nav)
            return check
        self.assertEqual(run(peer)["manoeuvre_counts"]["ferry_waiting"],1)
        self.assertEqual(run([])["state"],"bad")
        self.assertEqual(run(peer,subject[:-1]+[p(235,0,90,250)])["state"],"bad")
        self.assertEqual(run([q[:7]+("passenger",)+q[8:] for q in peer])["state"],"bad")

    def test_crossing_ferry_observed_round_trip(self):
        p=self.ferry_point
        ident="244191618"
        rows=[p(100,0,90,0),p(160,0,90,0),p(220,4,90,100),
              p(280,0,90,200),p(340,0,90,200),p(400,4,270,100),
              p(460,0,270,0),p(520,0,270,0)]
        def run(sequence):
            route=anomaly.FerryRoutes()
            h={}
            for point in sequence:
                checks,h=anomaly.navigation_checks(h,{ident:point},point[0],ferry_routes=route)
            return checks
        self.assertEqual(run(rows)["ais_course"]["manoeuvre_counts"]["ferry_repeated_crossing"],1)
        self.assertEqual(run(rows[:5])["ais_course"].get("manoeuvre_counts",{}).get("ferry_repeated_crossing",0),0)
        self.assertEqual(run(rows[:-2]+[p(460,0,270,500),p(520,0,270,500)])["ais_course"].get("manoeuvre_counts",{}).get("ferry_repeated_crossing",0),0)
        self.assertEqual(run([q[:9]+(False,) for q in rows])["ais_course"].get("manoeuvre_counts",{}).get("ferry_repeated_crossing",0),0)

    def test_crossing_route_endpoint_expires_and_never_uses_future_evidence(self):
        p=self.ferry_point
        ident="244191618"
        routes=anomaly.FerryRoutes()
        rows=[p(100,0,90,0),p(160,0,90,0),p(220,4,90,100),
              p(280,0,90,200),p(340,0,90,200),p(400,4,270,100),
              p(460,0,270,0),p(520,0,270,0)]
        for row in rows:
            routes.observe({ident:row},row[0])
        self.assertIsNone(routes.near_endpoint(ident,rows[-1],500))
        self.assertEqual(routes.near_endpoint(ident,rows[-1],600),"observed crossing endpoint 1")
        routes.observe({},800)
        self.assertEqual(routes.near_endpoint(ident,rows[-1],800),"observed crossing endpoint 1")
        # A conflicting identity immediately removes context.
        routes.observe({ident:p(900,0,90,0,marked=False)},900)
        self.assertIsNone(routes.near_endpoint(ident,rows[-1],900))
        for row in rows:
            routes.observe({ident:row},row[0])
        routes.observe({},8000)
        self.assertIsNone(routes.near_endpoint(ident,rows[-1],8000))
