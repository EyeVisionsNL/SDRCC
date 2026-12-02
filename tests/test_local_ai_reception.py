"""Temporary SQLite fixtures only; no station data or radio services."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import local_ai_reception as reception


class ReceptionEvidence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / reception.SOURCE
        self.now = 1770000000

    def create(self, legacy=False):
        self.path.parent.mkdir(parents=True)
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE samples(ts INTEGER PRIMARY KEY, ais_on INTEGER, ais_targets INTEGER, ais_rate REAL, ais_range REAL, adsb_on INTEGER, adsb_targets INTEGER, adsb_rate REAL, adsb_range REAL" + ("" if legacy else ", ais_fresh INTEGER, ais_valid_range REAL") + ")")
            if legacy:
                db.execute("INSERT INTO samples VALUES(?,?,?,?,?,?,?,?,?)", (self.now-60,1,999,30,800,1,12,4,80))
                return
            for row in [
                (self.now-300,1,999,12,999,1,4,5,100,10,60),
                (self.now-240,1,999,8,999,1,0,0,None,0,None),
                (self.now-180,1,777,100,999,0,99,99,999,None,None),
                (self.now-120,0,900,200,999,1,8,10,600,900,280),
                (self.now-60,1,None,None,None,1,None,None,None,None,None),
                (self.now-86401,1,888,999,999,1,20,7,90,100,100),
                (self.now+1,1,999,999,999,1,99,99,90,99,99),
            ]:
                db.execute("INSERT INTO samples VALUES(?,?,?,?,?,?,?,?,?,?,?)", row)

    def read(self, period="24h"):
        return reception.read_evidence(self.root, period, now=self.now)

    def test_missing_does_not_create_database(self):
        self.assertEqual(self.read()["status"], "unavailable")
        self.assertFalse(self.path.parent.exists())

    def test_aggregates_are_read_only_and_distinguish_null_zero_legacy_inactive(self):
        self.create()
        before = self.path.read_bytes()
        r = self.read()
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["samples"], 5)
        self.assertEqual(r["ais"]["targets"], {"valid_samples":2,"mean":5.0,"peak":10})
        self.assertEqual(r["ais"]["rate"], {"valid_samples":2,"mean":10.0,"peak":12})
        self.assertEqual(r["ais"]["range_nm"]["valid_samples"], 1)
        self.assertEqual(r["ais"]["active_samples"], 4)
        self.assertEqual(r["adsb"]["targets"], {"valid_samples":3,"mean":4.0,"peak":8})
        self.assertEqual(r["adsb"]["range_nm"]["peak"], 100)
        self.assertEqual(r["latest_sample_age_seconds"],60)
        self.assertEqual(r["scope"], "whole station; simultaneous sampled targets, not unique totals")
        self.assertEqual(self.read("7d")["samples"], 6)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(set(p.name for p in self.path.parent.iterdir()), {self.path.name})

    def test_stale_history_is_not_live_status(self):
        self.create()
        r = reception.read_evidence(self.root,"24h",now=self.now+3600)
        self.assertTrue(r["latest_sample_stale"])
        self.assertEqual(r["status"],"ok")
        self.assertEqual(r["latest_sample_age_seconds"],3599)

    def test_legacy_schema_ais_is_not_invented_or_migrated(self):
        self.create(legacy=True)
        before = self.path.read_bytes()
        r = self.read()
        self.assertEqual(r["ais"]["targets"]["valid_samples"],0)
        self.assertIsNone(r["ais"]["targets"]["mean"])
        self.assertIsNone(r["ais"]["range_nm"]["peak"])
        self.assertEqual(r["adsb"]["targets"]["mean"],12)
        self.assertEqual(self.path.read_bytes(),before)

    def test_empty_window_and_row_cap(self):
        self.create()
        self.assertEqual(reception.read_evidence(self.root,"24h",now=self.now+86401)["status"],"no_samples")
        with patch.object(reception,"MAX_ROWS",2):
            self.assertEqual(self.read()["status"],"unavailable")

    def test_corrupt_database_and_timeout_are_unavailable(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b"not sqlite")
        self.assertEqual(self.read()["status"],"unavailable")
        self.path.unlink()
        self.path.parent.rmdir()
        self.create()
        with patch.object(reception,"QUERY_SECONDS",-1):
            # Expand enough for the SQLite VM progress callback to fire.
            with sqlite3.connect(self.path) as db:
                db.executemany("INSERT INTO samples(ts,ais_on,ais_fresh) VALUES(?,1,1)", [(self.now-i,) for i in range(1000,2000)])
            self.assertEqual(self.read()["status"],"unavailable")

    def test_directional_sector_sample_aggregates_without_positions(self):
        home=(51.9,4.3)
        points=[(52.0,4.3),(52.1,4.3),(52.2,4.3),(51.9,4.5),(51.9,4.3)]
        data=reception.sector_sample(home,points,300)
        self.assertEqual(len(data),8)
        self.assertEqual(data[0][0],3)
        self.assertAlmostEqual(data[0][1],18,places=0)
        self.assertEqual(data[2],[1,None])
        self.assertEqual(data[4],[0,None])
        self.assertIsNone(reception.sector_sample(None,points,300))
        self.assertIsNone(reception._decode_sectors(json.dumps([[1,100]]*8),300))

    def test_directional_history_coverage_origin_and_missing(self):
        self.create()
        home=(51.9,4.3)
        self.assertEqual(reception.directional_comparison(self.root,now=self.now,home=home)["status"],"unavailable")
        origin=reception.coverage_origin(home)
        with sqlite3.connect(self.path) as db:
            for col in ("coverage_origin","ais_coverage","adsb_coverage"):
                db.execute("ALTER TABLE samples ADD COLUMN "+col+" TEXT")
            db.execute("DELETE FROM samples")
            def packed(r):
                return json.dumps([[4,r]]+[[0,None]]*7)
            db.executemany("INSERT INTO samples(ts,ais_on,adsb_on,coverage_origin,ais_coverage,adsb_coverage) VALUES(?,1,0,?,?,NULL)",
                [(self.now-i*60,origin,packed(60 if i<1440 else 40)) for i in range(11520)])
        before=self.path.read_bytes()
        data=reception.directional_comparison(self.root,now=self.now,home=home)
        self.assertEqual(data["status"],"ok")
        a=data["services"]["ais"]
        self.assertEqual(a["current_minutes"],1440)
        self.assertEqual(a["prior_minutes"],10080)
        self.assertEqual(a["sectors"][0]["range_change_pct"],50)
        self.assertEqual(a["sectors"][0]["target_change_pct"],0)
        from core import local_ai_performance
        compact=local_ai_performance.model_evidence({"coverage":data})
        self.assertEqual(compact["coverage"]["services"]["ais"]["rows"][0],["N",4,4,0,60,40,50,1440,10080])
        self.assertNotIn("sectors",compact["coverage"]["services"]["ais"])
        self.assertIsNone(a["sectors"][1]["range_change_pct"])
        self.assertIsNone(data["services"]["adsb"]["sectors"][0]["target_change_pct"])
        self.assertEqual(reception.directional_comparison(self.root,now=self.now,home=(52.0,4.3))["status"],"insufficient")
        self.assertEqual(self.path.read_bytes(),before)
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE samples SET ais_on=0 WHERE ts>? AND ts<=?",(self.now-86400,self.now))
        self.assertIsNone(reception.directional_comparison(self.root,now=self.now,home=home)["services"]["ais"]["sectors"][0]["range_change_pct"])

    def test_collector_writes_aggregates_into_existing_schema(self):
        # Execute an isolated collector module with the unused HF backend
        # stubbed; offline CI does not install its NumPy/DSP dependencies.
        import importlib.util
        import sys
        from types import ModuleType
        import core
        spec=importlib.util.find_spec("core.reception_analytics")
        collector=importlib.util.module_from_spec(spec)
        stub=ModuleType("core.hf_monitor_backend")
        with patch.dict(sys.modules,{"core.hf_monitor_backend":stub}),patch.object(core,"hf_monitor_backend",stub,create=True):
            spec.loader.exec_module(collector)
        home=(51.9,4.3)
        rows=[{"mmsi":str(123456780+i),"validated":1,"last_signal":5,"lat":52+i*.1,"lon":4.3} for i in range(3)]
        aircraft={"now":self.now,"aircraft":[{"hex":f"{i:06x}","lat":52+i*.1,"lon":4.3,"seen":1,"seen_pos":1,"alt_baro":10000} for i in range(1,4)]}
        with patch.object(collector,"DB",self.path),patch.object(collector.config,"get_home_position",return_value={"configured":True,"latitude":home[0],"longitude":home[1]}),patch.object(collector.receiver_monitor,"_read_ais_ships",return_value=(rows,None)),patch.object(collector.receiver_monitor,"get_ais_metrics",return_value={"available":True,"targets":3,"messages_per_second":10}),patch.object(collector.receiver_monitor,"_read_json_file",side_effect=[(aircraft,"aircraft"),({}, "stats")]),patch.object(collector.receiver_monitor,"_runtime_file_observation",return_value={"fresh":True}),patch.object(collector.time,"time",return_value=self.now):
            collector.sample_once(True,True,mission_on=False,marine_on=False,airband_on=False,radio_receiver_on=False)
        with sqlite3.connect(self.path) as db:
            origin,ais,adsb,count=db.execute("SELECT coverage_origin,ais_coverage,adsb_coverage,ais_fresh FROM samples").fetchone()
        self.assertEqual(origin,reception.coverage_origin(home))
        self.assertEqual(count,3)
        self.assertEqual(json.loads(ais)[0][0],3)
        self.assertEqual(json.loads(adsb)[0][0],3)
        self.assertNotIn("123456780",ais)
        self.assertNotIn("000001",adsb)

    def test_period_selection_is_allowlisted(self):
        for question, expected in [
            ("Hoeveel schepen gemiddeld afgelopen week?", "7d"),
            ("ADS-B last month", "30d"),
            ("AIS ontvangst afgelopen dag", "24h"),
            ("Hallo", None),
            ("AIS 24h versus 7d", None),
        ]:
            self.assertEqual(reception.select_period(question,"auto"), expected)
        self.assertEqual(reception.select_period("hello","7d"),"7d")
        self.assertIsNone(reception.select_period("AIS last week","none"))
        for mode in ("SELECT * FROM samples", "../database", [], None):
            with self.assertRaises(ValueError):
                reception.select_period("AIS",mode)
