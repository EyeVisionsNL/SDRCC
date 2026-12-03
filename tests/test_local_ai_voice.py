"""Offline fixed-phrase voice alert projection; no real receivers or audio device."""
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from core import local_ai_voice as voice, local_ai_recovery as recovery

class VoiceTests(unittest.TestCase):
    def test_confirmed_technical_events_only_and_no_new_storage(self):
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

    def test_synthesis_allowlist_and_no_cloud_or_shell(self):
        voice.audio.cache_clear()
        self.addCleanup(voice.audio.cache_clear)
        from subprocess import CompletedProcess
        with patch.object(voice.shutil,"which",return_value="/usr/bin/ffmpeg"),patch.object(voice.subprocess,"run",return_value=CompletedProcess([],0,b"audio"*100)) as run:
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
