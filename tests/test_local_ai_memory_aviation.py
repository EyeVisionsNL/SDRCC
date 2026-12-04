"""Offline fixtures for aviation and the explicitly managed local notebook."""
import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from core import local_ai_aviation as aviation, local_ai_memory as memory


class AviationTests(unittest.TestCase):
    def test_aggregate_freshness_radius_dedup_and_ground(self):
        now=1770000000
        home={"configured":True,"latitude":51.9,"longitude":4.3}
        def row(ident,**kw):
            return dict({"hex":ident,"lat":51.9,"lon":4.31,"seen":1,"seen_pos":1,"alt_baro":10000,"gs":200,"category":"A3"},**kw)
        rows=[row("123451"),row("123451",seen_pos=10,alt_baro=30000),
              row("123452",category="A7",alt_baro=2000,gs=100),
              row("123453",alt_baro="ground",gs=5),
              row("123454",category="C1"),row("123455",seen_pos=31),
              row("123456",lat=54),row("123457",alt_baro=None,gs=None),
              row("123458",seen=None),row("bad")]
        data=aviation.summarize({"now":now,"aircraft":rows},home,25,now)
        self.assertEqual(data["aircraft"],4)
        self.assertEqual(data["helicopters"],1)
        self.assertEqual(data["ground_aircraft"],1)
        self.assertEqual(data["surface_targets_excluded"],1)
        self.assertEqual(data["altitude_mean_ft"],6000)
        self.assertEqual(data["speed_mean_knots"],150)
        self.assertEqual(data["altitude_bands"]["Unknown"],1)
        self.assertNotIn("123451",json.dumps(data))
        self.assertEqual(aviation.summarize({"now":now-6,"aircraft":rows},home,25,now)["status"],"unavailable")
        self.assertEqual(aviation.summarize({"now":now,"aircraft":[]},home,25,now)["aircraft"],0)
        self.assertEqual(aviation.summarize({"now":now,"aircraft":[]},{},25,now)["status"],"unavailable")

    def test_vertical_rates_and_live_question_routing(self):
        now=1770000000
        home={"configured":True,"latitude":51.9,"longitude":4.3}
        def row(i,**kw):
            return dict({"hex":f"{i:06x}","lat":51.9,"lon":4.31,"seen":1,"seen_pos":1,
                         "category":"A3","alt_baro":10000},**kw)
        data=aviation.summarize({"now":now,"aircraft":[row(1,baro_rate=500,geom_rate=-1000),
            row(2,geom_rate=-500),row(3,baro_rate=499),row(4,baro_rate=99999),
            row(5,alt_baro="ground",baro_rate=1000),row(6,baro_rate=None)]},home,25,now)
        self.assertEqual(data["vertical_motion"],{"Climbing":1,"Descending":1,"Near level":1,"Unknown":2})
        self.assertEqual(data["vertical_rate_sources"],{"Barometric":2,"Geometric":1})
        self.assertNotIn("000001",json.dumps(data))
        for q in ("Hoeveel vliegtuigen ontvang ik nu?","Which aircraft are currently climbing?","Hoeveel helikopters?"):
            self.assertTrue(aviation.is_live_question(q))
        for q in ("ADS-B afgelopen week","Welke schepen en vliegtuigen zie ik nu?","Waar vind ik de ADS-B knop?","How many flights yesterday?"):
            self.assertFalse(aviation.is_live_question(q))

    def test_combined_numeric_filters_reuse_fresh_observer(self):
        now=1770000000
        home={"configured":True,"latitude":51.9,"longitude":4.3}
        def row(i,**kw):
            return dict({"hex":f"{i:06x}","lat":51.9,"lon":4.31,"seen":1,"seen_pos":1,
                         "category":"A3","alt_baro":6000,"gs":210,"baro_rate":600},**kw)
        payload={"now":now,"aircraft":[row(1),row(2,alt_baro=5000,gs=200),row(3,alt_baro=10000,gs=250),
                 row(4,alt_baro=10001),row(5,gs=199),row(6,category="A7",alt_baro=None,alt_geom=7000),
                 row(7,category="A7",gs=None),row(8,alt_baro="ground"),row(9,category="C1"),
                 row(10,seen_pos=31),row(11,lat=54),row(12,baro_rate=-600),
                 row(13,baro_rate=None),row(1,seen_pos=10,gs=1),row(14,alt_baro=999999,gs=210)]}
        q="Hoeveel vliegtuigen stijgen tussen 5000 en 10000 voet en minstens 200 knopen binnen 50 km?"
        plan=aviation.query_plan(q)
        self.assertEqual((plan["radius_km"],plan["motion"]),(50,"Climbing"))
        self.assertEqual(plan["filters"]["min_altitude_ft"],5000)
        self.assertTrue(plan["filters"]["max_altitude_inclusive"])
        result=dict(aviation.summarize(payload,home,50,now,selection=plan),radius_km=50)
        self.assertEqual(result["query_result"]["count"],4)
        self.assertEqual(result["query_result"]["unknown_fields"],{"altitude":1,"speed":1,"motion":1})
        self.assertIn("4 unieke vliegtuigen",aviation.query_answer(result,plan))
        self.assertIn("gemelde grondsnelheid minstens 200 knopen",aviation.query_answer(result,plan))
        self.assertNotIn("000001",json.dumps(result))
        history=[{"question":q,"answer":"999"}]
        q2="En hoeveel daarvan zijn helikopters?"
        follow=aviation.query_plan(q2,history)
        self.assertEqual(follow["filters"],plan["filters"])
        self.assertEqual(follow["target"],"helicopters")
        self.assertEqual(aviation.summarize(payload,home,50,now,selection=follow)["query_result"]["count"],1)
        history.append({"question":q2,"answer":"999"})
        narrower=aviation.query_plan("Hoeveel daarvan vliegen sneller dan 210 knopen?",history)
        self.assertEqual(narrower["filters"]["min_speed_knots"],210)
        self.assertFalse(narrower["filters"]["min_speed_inclusive"])
        self.assertEqual(aviation.summarize(payload,home,50,now,selection=narrower)["query_result"]["count"],0)
        history.append({"question":"Hoeveel daarvan vliegen sneller dan 210 knopen?","answer":"999"})
        radius=aviation.query_plan("En hoeveel binnen 10 km?",history)
        self.assertEqual((radius["radius_km"],radius["filters"],radius["motion"],radius["target"]),(10,narrower["filters"],"Climbing","helicopters"))
        english=aviation.query_plan("How many aircraft within 50 km are flying above 5000 ft and below 250 knots?")
        self.assertEqual((english["filters"]["min_altitude_ft"],english["filters"]["max_speed_knots"]),(5000,250))
        self.assertEqual(english["language"],"en")
        for question in ("Hoeveel vliegtuigen vliegen boven 5000 ft of onder 2000 ft?",
                         "Hoeveel vliegtuigen vliegen niet boven 5000 ft?",
                         "Hoeveel vliegtuigen vliegen boven 5000 ft naar Rotterdam?",
                         "Hoeveel vliegtuigen vliegen precies 5000 ft?",
                         "Hoeveel vliegtuigen vliegen sneller dan 5000 ft?",
                         "Hoeveel vliegtuigen vliegen boven 5000 meter?"):
            self.assertIsNone(aviation.query_plan(question),question)
        for question in ("Hoeveel vliegtuigen vliegen tussen 10000 en 5000 ft?",
                         "Hoeveel vliegtuigen vliegen boven 80000 ft?",
                         "Hoeveel vliegtuigen staan op de grond en sneller dan 5 knopen?",
                         "Hoeveel vliegtuigen vliegen tussen 5 ft en 10 knopen?"):
            with self.assertRaises(ValueError,msg=question):
                aviation.query_plan(question)
        self.assertIn("geen telling van nul",aviation.query_answer({"radius_km":50,"status":"unavailable"},plan))
        self.assertIn("Geen betrouwbare",aviation.query_answer({"radius_km":50,"status":"ok","aircraft":999},plan))

    def test_field_quality_uses_shared_freshness_and_excludes_ground(self):
        now=1770000000
        home={"configured":True,"latitude":51.9,"longitude":4.3}
        def row(i,**kw):
            return dict({"hex":f"{i:06x}","lat":51.9,"lon":4.31,"seen":1,"seen_pos":1,
                         "category":"A3","alt_baro":10000,"gs":200},**kw)
        payload={"now":now,"aircraft":[row(1,alt_geom=16000,baro_rate=1000,geom_rate=-6000),
            row(2,gs=-10,alt_baro=999999),row(3,alt_baro=None,gs=None),
            row(4,alt_baro="ground",gs=-1),row(5,category="C1",gs=-1),
            row(6,seen_pos=40,gs=-1),row(1,seen_pos=10,gs=-1),row(7,lat=54,gs=-1)]}
        local=aviation.summarize(payload,home,25,now)["field_quality"]
        self.assertEqual(local["eligible"],3)
        self.assertEqual(local["comparable"],2)
        self.assertEqual(local["outside_rows"],1)
        self.assertEqual(local["fields"]["gs"],{"usable":1,"missing":1,"outside":1})
        self.assertEqual(local["altitude_disagreements"],1)
        self.assertEqual(local["vertical_rate_disagreements"],1)
        station=aviation.quality_snapshot(payload,now)
        self.assertEqual(station["outside_rows"],2)
        self.assertEqual(station["eligible"],4)
        self.assertNotIn("000001",json.dumps(station))
        self.assertEqual(aviation.quality_snapshot(payload,now+6)["status"],"unavailable")
        self.assertIsNone(aviation.field_quality([])["outside_pct"])

    def test_comparison_adsb_only_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            data=aviation.comparison(root,now=1770000000)
            self.assertEqual(data["kind"],"aviation_comparison")
            self.assertEqual(data["status"],"insufficient")
            self.assertNotIn("ais",data)
            self.assertEqual(list(root.iterdir()),[])
            self.assertIsNone(data["adsb"]["metrics"]["targets"]["change_pct"])

    def test_decoder_window_requires_fresh_local_interval(self):
        now=1770000000
        data={"total":{"local":{"samples_processed":999999}},
              "last1min":{"start":now-60,"end":now,"messages":0,
                          "local":{"samples_processed":0,"samples_dropped":0,"samples_lost":0}}}
        window=aviation.decoder_window(data,now)
        self.assertEqual(window["status"],"ok")
        self.assertEqual(window["samples_processed"],0)
        self.assertEqual(window["messages"],0)
        self.assertEqual(aviation.decoder_window(data,now+21)["status"],"unavailable")
        self.assertEqual(aviation.decoder_window({"total":data["total"]},now)["status"],"unavailable")
        data["last1min"]["local"]["samples_processed"]=True
        self.assertEqual(aviation.decoder_window(data,now)["status"],"unavailable")
        data["last1min"]["local"]["samples_processed"]=100
        del data["last1min"]["local"]["samples_dropped"]
        self.assertIsNone(aviation.decoder_window(data,now)["samples_dropped"])

    def test_stale_file_and_inactive_service(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"aircraft.json"
            path.write_text('{"aircraft":[]}')
            os.utime(path,(100,100))
            self.assertIsNone(aviation.fresh_json([path],106,5))
            self.assertEqual(aviation.fresh_json([path],104,5),{"aircraft":[]})
            with patch("core.local_ai_health.observe_service",return_value={"state":"inactive"}),patch.object(aviation,"fresh_json") as read:
                self.assertEqual(aviation.snapshot(Path(tmp),25,now=100)["status"],"inactive")
                read.assert_not_called()


class MemoryTests(unittest.TestCase):
    def test_notes_search_delete_and_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            self.assertEqual(memory.snapshot(root)["status"],"empty")
            self.assertEqual(list(root.iterdir()),[])
            memory.add(root,{"entry_kind":"hardware","title":"New antenna","details":"Gain test","outcome":"Not measured"},now=100)
            memory.add(root,{"entry_kind":"incident","title":"USB error","details":"Wedged","outcome":"Reset"},now=200)
            path=root/memory.SOURCE
            before=path.read_bytes()
            data=memory.snapshot(root,"antenna")
            self.assertEqual(data["total"],2)
            self.assertEqual(data["matched"],1)
            self.assertEqual(data["entries"][0]["title"],"New antenna")
            self.assertEqual(memory.snapshot(root,"' OR 1=1 --")["matched"],0)
            self.assertEqual(path.read_bytes(),before)
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
            memory.delete(root,data["entries"][0]["id"])
            self.assertEqual(memory.snapshot(root)["total"],1)
            with self.assertRaises(ValueError):
                memory.delete(root,True)
            with self.assertRaises(ValueError):
                memory.add(root,{"entry_kind":"other","title":"bad"})
            with self.assertRaises(ValueError):
                memory.add(root,{"entry_kind":"note","title":"x"*101})
            with patch.object(memory,"MAX_ENTRIES",1):
                with self.assertRaises(ValueError):
                    memory.add(root,{"entry_kind":"note","title":"full"})

    def test_import_dedup_and_no_raw_log_content(self):
        now=1770000000
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            log=root/"logs/sdrcc.log";log.parent.mkdir()
            log.write_text(f"[{datetime.fromtimestamp(now-10):%Y-%m-%d %H:%M:%S}] USB reset OK: SECRET_SERIAL\n")
            journal=json.dumps({"__REALTIME_TIMESTAMP":str(int((now-20)*1e6)),"__CURSOR":"test-cursor","MESSAGE":"SDR wedged SECRET_IDENTIFIER"})
            with patch.object(memory.health,"command",side_effect=["",journal]):
                first=memory.import_events(root,now=now)
            with patch.object(memory.health,"command",side_effect=["",journal]):
                second=memory.import_events(root,now=now)
            self.assertEqual(first["added"],2)
            self.assertEqual(second["added"],0)
            data=memory.snapshot(root)
            self.assertEqual(data["total"],2)
            self.assertNotIn("SECRET",json.dumps(data))
            self.assertEqual(data["counts"]["incident"],2)

    def test_model_excerpt_and_paging(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for i in range(12):
                memory.add(root,{"entry_kind":"note","title":str(i),"details":"d"*500,"outcome":"o"*300},now=i)
            data=memory.snapshot(root)
            self.assertEqual(len(data["entries"]),10)
            self.assertEqual(len(memory.snapshot(root,page=2)["entries"]),2)
            excerpt=memory.model_evidence(data)
            self.assertEqual(len(excerpt["entries"]),6)
            self.assertEqual(len(excerpt["entries"][0]["details"]),240)
            self.assertEqual(len(data["entries"][0]["details"]),500)


    def test_management_migrates_legacy_notes_and_preserves_protection(self):
        import sqlite3
        from contextlib import closing
        now=1770000000
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);path=root/memory.SOURCE;path.parent.mkdir(parents=True)
            with closing(sqlite3.connect(path)) as db,db:
                db.execute("CREATE TABLE entries(id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, details TEXT NOT NULL, outcome TEXT NOT NULL, source TEXT NOT NULL, event_key TEXT UNIQUE)")
                db.executemany("INSERT INTO entries(created,kind,title,details,outcome,source,event_key) VALUES(?,?,?,?,?,?,?)",[
                    (now-100*86400,"note","Legacy note","","","operator",None),
                    (now-100*86400,"incident","Old alert","","","anomaly_monitor","old"),
                    (now-5,"incident","New alert","","","anomaly_monitor","new")])
            before=path.read_bytes()
            self.assertEqual(memory.snapshot(root)["pinned_count"],1)
            self.assertEqual(len(memory.export_entries(root)["entries"]),3)
            self.assertEqual(path.read_bytes(),before)
            self.assertEqual(memory.delete_older(root,90,now=now),1)
            self.assertEqual(memory.snapshot(root)["total"],2)
            memory.set_retention(root,30)
            memory.add(root,{"entry_kind":"note","title":"Old unprotected","pinned":False},now=now-40*86400)
            self.assertEqual(memory.maintain(root,now=now),1)
            self.assertEqual(memory.snapshot(root)["retention_days"],30)
            self.assertEqual(memory.snapshot(root)["pinned_count"],1)
            protected=next(row for row in memory.snapshot(root)["entries"] if row["pinned"])
            memory.set_pinned(root,protected["id"],False)
            self.assertEqual(memory.maintain(root,now=now),1)
            with self.assertRaises(ValueError):
                memory.clear_all(root,"yes",now=now)
            memory.set_pinned(root,memory.snapshot(root)["entries"][0]["id"],True)
            self.assertEqual(memory.clear_all(root,"CLEAR ALL",now=now),1)
            self.assertEqual(memory.snapshot(root)["total"],0)
            self.assertEqual(memory.snapshot(root)["retention_days"],30)
            with closing(memory.connect_write(root)) as db,db:
                db.execute("BEGIN IMMEDIATE")
                self.assertFalse(memory.insert(db,(now-1,"incident","Pending","","","anomaly_monitor","pending"),now=now))
                self.assertFalse(memory.insert(db,(now-1,"incident","Pending recovery","","","recovery_history","pending2"),now=now))
                self.assertTrue(memory.insert(db,(now+1,"incident","New","","","anomaly_monitor","future"),now=now+1))
            self.assertEqual(memory.snapshot(root)["total"],1)
            self.assertEqual(memory.export_entries(root)["entries"][0]["title"],"New")

    def test_management_validation_and_empty_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            self.assertEqual(memory.maintain(root),0)
            self.assertEqual(memory.export_entries(root)["entries"],[])
            self.assertEqual(memory.delete_older(root,30),0)
            self.assertEqual(list(root.iterdir()),[])
            for value in (True,15,-1,"30"):
                with self.assertRaises(ValueError):
                    memory.set_retention(root,value)
                with self.assertRaises(ValueError):
                    memory.delete_older(root,value)
            with self.assertRaises(ValueError):
                memory.add(root,{"entry_kind":"note","title":"bad","pinned":"true"})
