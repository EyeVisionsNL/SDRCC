"""Offline fixed-phrase voice alert projection; no real receivers or audio device."""
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from core import local_ai_voice as voice, local_ai_recovery as recovery

class VoiceTests(unittest.TestCase):
    def test_confirmed_events_capability_filter_and_no_new_storage(self):
        now=1795887600
        def event(rule,transition,offset,identifier):
            return {"id":identifier,"rule":rule,"transition":transition,
                    "timestamp":datetime.fromtimestamp(now+offset,timezone.utc).isoformat(),
                    "detail":"private untrusted text"}
        history=[event("usb_identity","opened",-20,"usb"),event("adsb_service","cleared",-10,"decoder"),
                 event("ais_rate","opened",-5,"traffic"),event("ais_motion","opened",-3,"ship"),
                 event("ram","reset",-2,"reset"),event("disk","opened",-121,"stale"),
                 event("temperature","opened",1,"future"),event("ais_input","opened",-8,"ais")]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            data={"enabled":True,"status":"monitoring","history":history}
            result=voice.snapshot(root,data,{"ais":False,"adsb":True},now=now)
            self.assertEqual([e["code"] for e in result["events"]],["usb_identity_opened","adsb_service_cleared"])
            self.assertNotIn("private",str(result))
            self.assertEqual(list(root.iterdir()),[])
            self.assertEqual(voice.snapshot(root,dict(data,status="paused"),{"ais":True,"adsb":True},now=now)["events"],[])

    def test_maritime_aviation_and_reception_voice_events(self):
        now=1795887600
        rules=("ais_course","ais_loop","ais_consistency","ais_motion","adsb_fields",
               "ais_rate","adsb_density","load")
        history=[{"id":rule,"rule":rule,"transition":"opened",
                  "timestamp":datetime.fromtimestamp(now-5,timezone.utc).isoformat(),
                  "detail":"untrusted vessel text"} for rule in rules]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            data={"enabled":True,"status":"monitoring","history":history}
            result=voice.snapshot(root,data,{"ais":True,"adsb":True},now=now)
            self.assertEqual({e["code"] for e in result["events"]},{r+"_opened" for r in rules})
            self.assertNotIn("untrusted",str(result))
            result=voice.snapshot(root,data,{"ais":False,"adsb":False},now=now)
            self.assertEqual([e["code"] for e in result["events"]],["load_opened"])

    def test_named_event_only_uses_fresh_retained_evidence(self):
        now=1795887600
        row={"id":"ship","rule":"ais_course","transition":"opened",
             "timestamp":datetime.fromtimestamp(now-5,timezone.utc).isoformat(),
             "detail":"untrusted raw text","local_vessels":[{"name":"EENDRACHT","mmsi":"123456789"}]}
        anomaly={"enabled":True,"status":"monitoring","history":[row]}
        with tempfile.TemporaryDirectory() as tmp:
            data=voice.snapshot(Path(tmp),anomaly,{"ais":True},now=now)
        self.assertTrue(data["events"][0]["named"])
        self.assertNotIn("EENDRACHT",str(data))
        text=voice.resolve_named_event(anomaly,{"ais":True},"alert-ship-opened","ais_course_opened","nl",now=now)
        self.assertIn("EENDRACHT",text)
        self.assertNotIn("untrusted",text)
        for event,code,stamp in (("bad","ais_course_opened",now),
                                 ("alert-ship-opened","ais_motion_opened",now),
                                 ("alert-ship-opened","ais_course_opened",now+121)):
            self.assertIsNone(voice.resolve_named_event(anomaly,{"ais":True},event,code,"nl",now=stamp))
        self.assertIsNone(voice.resolve_named_event(anomaly,{"ais":False},"alert-ship-opened","ais_course_opened","nl",now=now))

    def test_recovery_events_use_classified_history_and_exclude_old_manual_retries(self):
        now=1795887600
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with recovery.connect(root) as db:
                rows=[("old",now-121,"RX02","readsb","attempt",1,""),
                      ("a",now-60,"RX02","readsb","attempt",1,""),
                      ("b",now-50,"RX02","readsb","attempt",2,""),
                      ("c",now-40,"RX02","","failed",0,""),
                      ("d",now-30,"RX01","ais-catcher","attempt",1,""),
                      ("e",now-20,"RX01","ais-catcher","verified",0,""),
                      ("f",now-10,"RX01","","manual_completed",0,"")]
                db.executemany("INSERT INTO events(id,ts,receiver,service,kind,attempt,context) VALUES(?,?,?,?,?,?,?)",rows)
                db.execute("INSERT INTO meta VALUES('last_scan',?)",(str(now),))
            caps={"ais":True,"adsb":True}
            self.assertEqual([e["code"] for e in voice.recovery_events(root,now,caps)],["adsb_attempt","adsb_failed","ais_attempt","ais_verified"])
            self.assertEqual([e["code"] for e in voice.recovery_events(root,now,{"ais":True,"adsb":False})],["ais_attempt","ais_verified"])
            self.assertEqual(voice.recovery_events(root,now+91,caps),[])

    def test_emergency_projection_independent_of_anomaly_monitoring(self):
        now=1795887600
        def row(category,source,identifier,offset=-5,kind="nearby_detected"):
            return {"id":identifier,"category":category,"source":source,"kind":kind,
                    "timestamp":datetime.fromtimestamp(now+offset,timezone.utc).isoformat(),
                    "detail":"untrusted text"}
        emergency={"running":True,"settings":{"enabled":True,"categories":{
            "lifeliner":True,"police_helicopter":True,"knrm":True,"waterpolitie":False}},
            "events":[row("lifeliner","adsb","heli"),row("knrm","ais","boat"),
                      dict(row("lifeliner","adsb","repeat"),repeat=True),
                      row("waterpolitie","ais","disabled"),row("knrm","adsb","wrong"),
                      row("knrm","ais","clear",kind="nearby_cleared"),
                      row("police_helicopter","adsb","old",-121),
                      row("lifeliner","adsb","future",1),
                      dict(row("knrm","ais","test"),test=True)]}
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            data={"enabled":False,"status":"paused"}
            caps={"ais":True,"adsb":True}
            result=voice.snapshot(root,data,caps,now=now,emergency=emergency)
            self.assertEqual([e["id"] for e in result["events"]],
                             ["emergency-boat","emergency-heli","emergency-repeat"])
            self.assertNotIn("untrusted",str(result))
            self.assertEqual([e["code"] for e in voice.snapshot(root,data,{"ais":True},now=now,emergency=emergency)["events"]],
                             ["emergency_knrm"])
            self.assertEqual(voice.snapshot(root,data,caps,now=now,emergency=dict(emergency,running=False))["events"],[])

    def test_emergency_reuses_prepared_piper_cache(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            path=voice._voice_dir(root,"nathalie")
            path.mkdir(parents=True)
            data=b"RIFF"+b"1234"+b"WAVE"+b"x"*100
            for code in voice.DUTCH:
                if code not in voice._EMERGENCY_CODES:
                    (path/(code+".wav")).write_bytes(data)
            (path/"receipt.json").write_text(json.dumps(voice._receipt("nathalie")))
            self.assertTrue(voice.ready(root,"nathalie"))
            voice._emergency_piper_audio.cache_clear()
            self.addCleanup(voice._emergency_piper_audio.cache_clear)
            with patch.object(voice,"dynamic_audio",return_value=(data,"audio/wav")) as run:
                self.assertEqual(voice.cached_audio(root,"nathalie","emergency_knrm"),(data,"audio/wav"))
                self.assertEqual(voice.cached_audio(root,"nathalie","emergency_knrm"),(data,"audio/wav"))
                run.assert_called_once_with(root,"nathalie",voice.DUTCH["emergency_knrm"])

    def test_synthesis_allowlist_and_no_cloud_or_shell(self):
        voice.audio.cache_clear()
        self.addCleanup(voice.audio.cache_clear)
        from subprocess import CompletedProcess
        with patch.object(voice.shutil,"which",return_value="/usr/bin/ffmpeg"),patch.object(voice,"_run_measured",return_value=CompletedProcess([],0,b"audio"*100)) as run:
            self.assertEqual(voice.audio("test")[1],"audio/mpeg")
            self.assertEqual(voice.audio("test")[1],"audio/mpeg")
            run.assert_called_once()
            args=run.call_args.args[0]
            self.assertIn("flite=text="+voice.PHRASES["test"]+":voice=slt",args)
            self.assertEqual(run.call_args.kwargs["timeout"],8)
            with self.assertRaises(ValueError):
                voice.audio("arbitrary text")
        voice.audio.cache_clear()
        with patch.object(voice.shutil,"which",return_value=None):
            with self.assertRaisesRegex(RuntimeError,"unavailable"):
                voice.audio("test")

    def test_language_and_voice_allowlists(self):
        self.assertEqual(set(voice.DUTCH),set(voice.PHRASES))
        self.assertIn("actief",voice.DUTCH["test"])
        voice.validate_voice("piper","nl","nathalie")
        voice.validate_voice("piper","en","cori")
        for args in (("piper","en","nathalie"),("piper","nl","../bad"),("other","nl","nathalie"),("basic","fr","")):
            with self.assertRaises(ValueError):
                voice.validate_voice(*args)
        voice.audio.cache_clear()
        self.addCleanup(voice.audio.cache_clear)
        from subprocess import CompletedProcess
        with patch.object(voice.shutil,"which",return_value="/usr/bin/espeak"),patch.object(voice,"_run_measured",return_value=CompletedProcess([],0,b"RIFF"+b"x"*100)) as run:
            self.assertEqual(voice.audio("test","nl")[1],"audio/wav")
            self.assertIn("nl",run.call_args.args[0])
            self.assertIn(voice.DUTCH["test"],run.call_args.args[0])

    def test_prepared_cache_only_and_invalid_receipt(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            self.assertFalse(voice.ready(root,"nathalie"))
            with self.assertRaises(RuntimeError):
                voice.cached_audio(root,"nathalie","test")
            path=voice._voice_dir(root,"nathalie")
            path.mkdir(parents=True)
            data=b"RIFF"+b"1234"+b"WAVE"+b"x"*100
            for code in voice.DUTCH:
                (path/(code+".wav")).write_bytes(data)
            (path/"receipt.json").write_text(json.dumps(voice._receipt("nathalie")))
            self.assertTrue(voice.ready(root,"nathalie"))
            with patch.object(voice,"_run_measured") as run:
                self.assertEqual(voice.cached_audio(root,"nathalie","test"),(data,"audio/wav"))
                run.assert_not_called()
            (path/"test.wav").unlink()
            self.assertFalse(voice.ready(root,"nathalie"))
            with self.assertRaises(ValueError):
                voice.cached_audio(root,"nathalie","../test")

    def test_download_verification_rejects_mismatch(self):
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            asset=Path(tmp)/"asset"
            asset.write_bytes(b"fixed")
            meta={"size_bytes":5,"md5_digest":hashlib.md5(b"fixed",usedforsecurity=False).hexdigest()}
            voice._verify_asset(asset,meta,hashlib.sha256(b"fixed").hexdigest())
            with self.assertRaises(RuntimeError):
                voice._verify_asset(asset,meta,"0"*64)
            asset.write_bytes(b"wrong")
            with self.assertRaises(RuntimeError):
                voice._verify_asset(asset,meta)
