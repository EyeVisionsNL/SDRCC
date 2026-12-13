"""Observer fixtures: no live station, service control, writes or AI engine."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import local_ai_health as health, local_ai_maritime as maritime


class StationHealthTests(unittest.TestCase):
    def test_log_storage_counts_allocated_blocks_without_following_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "journal").mkdir()
            entry = root / "journal" / "system.journal"
            entry.write_bytes(b"x" * 8192)
            (root / "link").symlink_to(entry)
            self.assertEqual(health.allocated_log_bytes(root, nested=True), entry.stat().st_blocks * 512)
            self.assertEqual(health.allocated_log_bytes(root, prefix="syslog"), 0)
            self.assertEqual(health.allocated_log_bytes(root / "missing"), 0)

    def test_station_log_rotation_and_http_poll_filter(self):
        import logging
        from core import logger
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "sdrcc.log"
            with patch.object(logger, "LOG_MAX_BYTES", 128):
                for index in range(20):
                    logger.write("sample " + str(index), log)
            self.assertIn("sample 19", log.read_text())
            self.assertTrue(log.with_name("sdrcc.log.1").exists())
            self.assertTrue(log.with_name("sdrcc.log.3").exists())
            self.assertFalse(log.with_name("sdrcc.log.4").exists())
            self.assertTrue(all(path.stat().st_size <= 128 for path in log.parent.glob("sdrcc.log*")))
        poll = logger.QuietHTTPFilter()
        for method, status, level, allowed in (
            ("GET", 200, logging.INFO, False), ("HEAD", 204, logging.INFO, False),
            ("GET", 500, logging.INFO, True), ("POST", 200, logging.INFO, True),
            ("GET", 200, logging.WARNING, True),
        ):
            record = logging.LogRecord("werkzeug", level, "", 0, '"%s /api/status HTTP/1.1" %s -', (method, status), None)
            self.assertEqual(poll.filter(record), allowed)

    def test_service_state_and_log_classification(self):
        with patch.object(health,"command",return_value="LoadState=loaded\nActiveState=activating\nSubState=auto-restart\nNRestarts=3\n") as command:
            service=health.observe_service("ADS-B")
            self.assertEqual(service["status"],"attention")
            self.assertEqual(service["restart_count"],3)
            self.assertEqual(command.call_args.args[0][:3],["systemctl","show","readsb.service"])
        counts=health.count_events(["SDR wedged, exiting!", "FATAL: no device matching '123' found", "rtlsdr_demod_write_reg failed with -1", "USB reset OK: 123", "retry budget exhausted"])
        for key in ("sdr_wedged","device_not_found","usb_io_errors","usb_reset_ok","recovery_exhausted"):
            self.assertEqual(counts[key],1)

    def test_idle_is_not_failure_and_missing_checks_are_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with patch.object(health,"observe_service",return_value={"state":"inactive","status":"idle"}), patch.object(health,"usb_observation",return_value={"status":"ok","receivers":[]}), patch.object(health,"resources",return_value={"available_ram_gib":9,"disk_free_gib":10,"load_1m_per_cpu":.2,"cpu_temperature_c":None}), patch.object(health.local_ai_reception,"read_evidence",return_value={"status":"ok","latest_sample_stale":False}), patch.object(health,"service_events",return_value={"status":"unavailable"}), patch.object(health,"station_events",return_value={"status":"no_visible_entries"}):
                data=health.snapshot(root,now=1770000000)
            self.assertEqual(data["status"],"partial")
            self.assertEqual(data["findings"],[])
            self.assertEqual(data["services"]["AIS"]["reception"]["status"],"idle")
            self.assertEqual(list(root.iterdir()),[])

    def test_model_evidence_compact_but_keeps_recovery_counts(self):
        import json
        data = {"kind":"station_health","status":"ok","services":{"ADS-B":{"state":"active","reception":{"status":"ok","scope":"x"*5000}}},
                "recovery_history":{"status":"observed","windows":{"24h":{"automatic":8,"verified":1}},
                                    "recent":[{"receiver":"RX02","outcome":"failed","context":["update"],"raw":"x"*5000} for _ in range(10)]}}
        evidence = health.model_evidence(data)
        self.assertEqual(evidence["recovery_history"]["windows"]["24h"]["automatic"],8)
        self.assertEqual(len(evidence["recovery_history"]["recent"]),4)
        self.assertEqual(evidence["services"]["ADS-B"]["decoder_status"],"ok")
        self.assertLess(len(json.dumps(evidence)),2000)
        self.assertEqual(len(data["recovery_history"]["recent"]),10)

    def test_recent_station_log_only_and_bounded(self):
        from datetime import datetime
        now=1770000000
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            log=root/"logs/sdrcc.log"
            log.parent.mkdir()
            log.write_text(f"[{datetime.fromtimestamp(now-7200):%Y-%m-%d %H:%M:%S}] SDR wedged\n[{datetime.fromtimestamp(now-10):%Y-%m-%d %H:%M:%S}] USB reset OK: 123\n")
            before=log.read_bytes()
            events=health.station_events(root,now)
            self.assertEqual(events["counts"]["sdr_wedged"],0)
            self.assertEqual(events["counts"]["usb_reset_ok"],1)
            self.assertEqual(log.read_bytes(),before)


class MaritimeTests(unittest.TestCase):
    def row(self,mmsi,**kwargs):
        return dict({"mmsi":mmsi,"lat":51.9,"lon":4.31,"validated":1,"last_signal":20,"speed":5,"shiptype":70,"shipname":"CARGO"},**kwargs)

    def test_radius_freshness_identity_fixed_targets_and_zero(self):
        home={"configured":True,"latitude":51.9,"longitude":4.3}
        rows=[self.row("123456781"),self.row("123456781",last_signal=90),
              self.row("123456782",last_signal=301), self.row("123456783",validated=0),
              self.row("123456784",lat=53), self.row("123456785",shipclass=12),
              self.row("123456786",speed=0,shiptype=52,shipname="TUG"),
              self.row("123456787",shiptype=55,shipname="POLICE")]
        data=maritime.summarize({"ships":rows},home,10)
        self.assertEqual(data["status"],"ok")
        self.assertEqual(data["validated_targets"],3)
        self.assertEqual(data["moving"],2)
        self.assertEqual(data["stationary_or_slow"],1)
        self.assertEqual(data["by_profile"]["tug"],1)
        self.assertNotIn("POLICE",[r["name"] for r in data["nearest_examples"]])
        self.assertEqual(maritime.summarize({"ships":[]},home,10)["validated_targets"],0)
        self.assertEqual(maritime.summarize(None,home,10)["status"],"unavailable")
        self.assertEqual(maritime.summarize({"ships":[]},{},10)["status"],"unavailable")

    def test_chat_radius_reuses_observer_and_filters_counts(self):
        from core import config,receiver_monitor,local_ai_health
        home={"configured":True,"latitude":51.9,"longitude":4.3}
        rows=[self.row("123456781"),self.row("123456782",lat=52.25),
              self.row("123456783",lat=52.6),self.row("123456784",lat=53.2)]
        with patch.object(config,"get_home_position",return_value=home),patch.object(local_ai_health,"observe_service",return_value={"state":"active"}),patch.object(receiver_monitor,"_read_ais_ships",return_value=(rows,None)),patch.object(maritime,"atis_history",return_value={"status":"ok","candidates":12}):
            for radius,count in ((10,1),(25,1),(50,2),(100,3)):
                data=maritime.chat_snapshot(Path("/unused"),"AIS overview",radius)
                self.assertEqual(data["kind"],"maritime_chat")
                self.assertEqual(data["radius_km"],radius)
                self.assertEqual(data["ais"]["validated_targets"],count)
                self.assertEqual(data["atis"]["candidates"],12)
            self.assertEqual(maritime.chat_snapshot(Path("/unused"),"AIS overview")["radius_km"],25)
            for invalid in (True,25.0,"25",200,[],None):
                with self.assertRaises(ValueError):
                    maritime.chat_snapshot(Path("/unused"),"AIS overview",invalid)

    def test_exact_live_selection_filters_and_missing_feed(self):
        home={"configured":True,"latitude":51.9,"longitude":4.3}
        q="Hoeveel schepen binnen 50 km?"
        prior=[{"question":q,"answer":"Do not trust old counts"}]
        plan=maritime.query_plan("En hoeveel daarvan zijn sleepboten?",prior)
        self.assertEqual(plan["radius_km"],50)
        self.assertEqual(plan["profile"],"tug")
        self.assertIsNone(maritime.query_plan("Hoeveel schepen afgelopen week?",prior))
        self.assertIsNone(maritime.query_plan("Hoeveel AIS berichten?",prior))
        rows=[self.row("123456781",shiptype=52,shipname="TUG",speed=12),
              self.row("123456781",shiptype=52,last_signal=50),
              self.row("123456782",shiptype=70,speed=14),
              self.row("123456783",shiptype=52,last_signal=301)]
        result=maritime.summarize({"ships":rows},home,50,selection=plan)["query_result"]
        self.assertEqual(result["count"],1)
        self.assertEqual(result["examples"][0]["name"],"TUG")
        self.assertIn("niet beschikbaar",maritime.query_answer({"query_plan":plan,"ais":{"status":"inactive"}}))
        empty=maritime.summarize({"ships":[]},home,50,selection=plan)
        self.assertIn("0 unieke sleepboten",maritime.query_answer({"query_plan":plan,"ais":empty}))

    def test_combined_speed_bounds_and_subset_followups(self):
        home={"configured":True,"latitude":51.9,"longitude":4.3}
        rows=[self.row(f"12345678{i}",shiptype=52,shipname=f"TUG {i}",speed=speed)
              for i,speed in enumerate((0,5,7,10,12,None),1)]
        rows += [self.row("123456787",shiptype=70,speed=7),
                 self.row("123456788",shiptype=52,speed=7,lat=52.4),
                 self.row("123456789",shiptype=52,speed=7,last_signal=301)]
        q="Hoeveel sleepboten varen tussen 5 en 10 knopen binnen 10 km?"
        plan=maritime.query_plan(q)
        self.assertEqual((plan["radius_km"],plan["profile"],plan["min_speed_knots"],plan["max_speed_knots"]),(10,"tug",5,10))
        self.assertTrue(plan["min_speed_inclusive"] and plan["max_speed_inclusive"])
        result=maritime.summarize(rows,home,10,selection=plan)
        self.assertEqual(result["query_result"]["count"],3)
        self.assertEqual(result["query_result"]["speed_unknown"],1)
        self.assertIn("minstens 5 en hoogstens 10 knopen",maritime.query_answer({"query_plan":plan,"ais":result}))
        history=[{"question":q,"answer":"999"}]
        q2="En hoeveel daarvan varen langzamer dan 10 knopen?"
        subset=maritime.query_plan(q2,history)
        self.assertFalse(subset["max_speed_inclusive"])
        self.assertEqual(maritime.summarize(rows,home,10,selection=subset)["query_result"]["count"],2)
        history.append({"question":q2,"answer":"999"})
        nearest=maritime.query_plan("Welke ligt dichtstbij?",history)
        self.assertEqual((nearest["min_speed_knots"],nearest["max_speed_knots"],nearest["radius_km"],nearest["profile"]),(5,10,10,"tug"))
        widened=maritime.query_plan("En hoeveel daarvan varen sneller dan 2 knopen?",history)
        self.assertEqual(widened["min_speed_knots"],5)
        self.assertTrue(widened["min_speed_inclusive"])
        for question in ("Hoeveel sleepboten varen niet sneller dan 5 knopen?",
                         "Hoeveel sleepboten varen sneller dan 5 knopen of langzamer dan 2 knopen?",
                         "Hoeveel sleepboten varen sneller dan 5 knopen richting Rotterdam?",
                         "Hoeveel sleepboten varen precies 5 knopen?"):
            self.assertIsNone(maritime.query_plan(question),question)
        self.assertIsNone(maritime.query_plan("En hoeveel daarvan zijn tankers?",history))
        with self.assertRaises(ValueError):
            maritime.query_plan("Hoeveel sleepboten tussen 12 en 5 knopen?")
        with self.assertRaises(ValueError):
            maritime.query_plan("En hoeveel daarvan varen sneller dan 12 knopen?",history)
        english=maritime.query_plan("How many tugs with reported speed between 5 and 10 knots within 25 km?")
        self.assertEqual((english["language"],english["min_speed_knots"],english["max_speed_knots"]),("en",5,10))

    def test_followup_variants_keep_scope_without_reusing_old_answers(self):
        history=[{"question":"Hoeveel schepen ontvang ik binnen 10km","answer":"580"},
                 {"question":"En hoeveel ervan zijn sleepboten","answer":"69 within 25 km"}]
        for question in ("kan je degene die dichtsbij is noemen","Welke ligt dichtstbij?","Welke is het dichtst bij?"):
            plan=maritime.query_plan(question,history)
            self.assertEqual((plan["radius_km"],plan["profile"],plan["operation"],plan["language"]),(10,"tug","nearest","nl"))
        plan=maritime.query_plan("En hoeveel binnen 50 km?",history)
        self.assertEqual((plan["radius_km"],plan["profile"],plan["operation"]),(50,"tug","count"))
        plan=maritime.query_plan("Hoeveel tankers ontvang ik?",history)
        self.assertEqual((plan["radius_km"],plan["profile"]),(25,"tanker"))
        self.assertIsNone(maritime.query_plan("kan je degene die dichtsbij is noemen"))
        self.assertIsNone(maritime.query_plan("En hoeveel ervan waren er gisteren?",history))

    def test_live_chat_selection_and_explicit_history(self):
        self.assertTrue(maritime.is_live_question("Welke sleepboten zijn nu actief?"))
        self.assertTrue(maritime.is_live_question("Which ships are currently active?"))
        self.assertFalse(maritime.is_live_question("Welke schepen afgelopen week?"))
        self.assertFalse(maritime.is_live_question("AIS last week"))
        self.assertFalse(maritime.is_live_question("Current AIS and ADS-B"))
        home={"configured":True,"latitude":51.9,"longitude":4.3}
        rows=[self.row("123456781",shipname="CARGO ONE"),
              self.row("123456786",shiptype=52,shipname="TUG",destination="ROTTERDAM"),
              self.row("123456787",shiptype=55,shipname="POLICE")]
        data=maritime.summarize({"ships":rows},home,10,question="Welke sleepboten zijn nu actief?")
        self.assertEqual(data["validated_targets"],3)
        self.assertEqual(data["example_selection"],"question_text_matches")
        self.assertEqual(data["text_match_count"],1)
        self.assertEqual([r["name"] for r in data["vessel_examples"]],["TUG"])
        self.assertEqual(data["vessel_examples"][0]["reported_destination"],"ROTTERDAM")
        data=maritime.summarize({"ships":rows},home,10,question="POLICE")
        self.assertNotIn("POLICE",[r["name"] for r in data["vessel_examples"]])

    def test_vessel_lookup_exact_ambiguity_and_exclusions(self):
        rows = [self.row("123456781", shipname="CARGO ONE"),
                self.row("123456782", shipname="CARGO TWO"),
                self.row("123456783", shipname="CARGO ONE", last_signal=90),
                self.row("123456784", shipname="POLICE", shiptype=55),
                self.row("123456785", shipname="CARGO OLD", last_signal=86401),
                self.row("123456786", shipname="CARGO INVALID", validated=0)]
        result = maritime.search_vessels({"ships": rows}, "cargo")
        self.assertEqual(result["status"], "ambiguous")
        self.assertEqual(result["match_count"], 3)
        result = maritime.search_vessels(rows, "cargo one")
        self.assertEqual(result["match_count"], 2)
        result = maritime.search_vessels(rows, "123456782")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["matches"][0]["name"], "CARGO TWO")
        self.assertEqual(maritime.search_vessels(rows, "POLICE")["status"], "report_not_eligible")
        self.assertEqual(maritime.search_vessels(None, "cargo")["status"], "unavailable")

    def test_vessel_other_profile_and_ineligible_exact_match(self):
        rows = [self.row("123456781", shipname="RIGEL", shiptype=99, speed=0, last_signal=11),
                self.row("123456782", shipname="RIGEL STAR", shiptype=70),
                self.row("123456783", shipname="STALE", last_signal=86401),
                self.row("123456784", shipname="UNVERIFIED", validated=0)]
        result = maritime.search_vessels(rows, "rigel")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["matches"][0]["mmsi"], "123456781")
        self.assertEqual(result["matches"][0]["speed_knots"], 0)
        self.assertEqual(result["matches"][0]["profile"], "vessel")
        rows[0]["validated"] = 0
        result = maritime.search_vessels(rows, "RIGEL")
        self.assertEqual(result["status"], "report_not_eligible")
        self.assertEqual(result["matches"], [])
        self.assertEqual(maritime.search_vessels(rows, "STALE")["status"], "report_not_eligible")
        self.assertEqual(maritime.search_vessels(rows, "UNVERIFIED")["status"], "report_not_eligible")
        self.assertEqual(maritime.search_vessels(rows, "UNKNOWN")["status"], "not_found")
        rows[0]["validated"] = 1
        rows.append(self.row("123456785", shipname="RIGEL", shiptype=99, validated=0))
        self.assertEqual(maritime.search_vessels(rows, "RIGEL")["status"], "ambiguous")

    def test_vessel_native_history_bounds_and_no_ambiguous_request(self):
        now = 1770000000
        ident = "123456781"
        payload = {"type":"Feature","properties":{"mmsi":ident,"timestamps_start":[now-3700,now-1000,now-990,now-20,now+1]},
                   "geometry":{"type":"LineString","coordinates":[[4.3,51.9],[4.3,51.9],[4.31,51.9],[4.32,51.9],[4.33,51.9]]}}
        data = maritime.summarize_track(payload, ident, now)
        self.assertEqual(data["point_count"], 3)
        self.assertEqual(data["excluded_gaps"], 1)
        self.assertGreater(data["observed_distance_km"], 0)
        self.assertEqual(maritime.summarize_track(payload,"123456782",now)["status"],"unavailable")
        rows=[self.row(ident,shipname="CARGO ONE"),self.row("123456782",shipname="CARGO TWO")]
        with patch.object(health,"observe_service",return_value={"state":"active"}), patch("core.receiver_monitor._read_ais_ships",return_value=(rows,None)), patch("core.receiver_monitor._read_json_url",return_value=(payload,None)) as track:
            self.assertEqual(maritime.vessel_snapshot("cargo",now=now)["status"],"ambiguous")
            track.assert_not_called()
            self.assertEqual(maritime.vessel_snapshot(ident,now=now)["history"]["point_count"],3)
            track.assert_called_once()
        with patch.object(health,"observe_service",return_value={"state":"inactive"}), patch("core.receiver_monitor._read_ais_ships") as feed:
            self.assertEqual(maritime.vessel_snapshot(ident,now=now)["status"],"inactive")
            feed.assert_not_called()

    def test_extended_native_history_uses_requested_window_not_retention_claim(self):
        now=1770000000
        ident="123456781"
        payload={"type":"Feature","properties":{"mmsi":ident,"timestamps_start":[now-8*86400,now-2*86400,now-2*86400+60,now-7200,now-60,now+1]},
                 "geometry":{"type":"LineString","coordinates":[[4.3,51.9],[4.3,51.9],[4.31,51.9],[4.32,51.9],[4.33,51.9],[4.34,51.9]]}}
        self.assertEqual(maritime.summarize_track(payload,ident,now)["point_count"],1)
        self.assertEqual(maritime.summarize_track(payload,ident,now,"6h")["point_count"],2)
        data=maritime.summarize_track(payload,ident,now,"7d")
        self.assertEqual(data["point_count"],4)
        self.assertEqual(data["excluded_gaps"],2)
        self.assertEqual(data["observation_groups"],3)
        self.assertEqual(data["connected_interval_seconds"],60)
        self.assertEqual(sum(data["points_by_utc_day"].values()),4)
        self.assertEqual(data["coverage"],"unknown")
        self.assertEqual(data["native_first_utc"],maritime.local_ai_reception.utc(now-8*86400))
        self.assertNotIn("coordinates",str(data))
        with self.assertRaises(ValueError):
            maritime.summarize_track(payload,ident,now,"90d")
        rows=[self.row(ident,shipname="CARGO ONE")]
        with patch.object(health,"observe_service",return_value={"state":"active"}),patch("core.receiver_monitor._read_ais_ships",return_value=(rows,None)),patch("core.receiver_monitor._read_json_url",return_value=(payload,None)) as track:
            result=maritime.vessel_snapshot(ident,now=now,period="7d")
            self.assertEqual(result["history"]["point_count"],4)
            self.assertEqual(result["history_period"],"7d")
            track.assert_called_once()

    def test_atis_read_only_legacy_missing_disabled(self):
        now=1770000000
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with patch.object(maritime.features,"feature_enabled",return_value=True):
                self.assertEqual(maritime.atis_history(root,now)["status"],"unavailable")
                self.assertEqual(list(root.iterdir()),[])
                path=root/"data/analytics/atis_statistics.sqlite3"
                path.parent.mkdir(parents=True)
                with sqlite3.connect(path) as db:
                    db.execute("CREATE TABLE atis_events(ts REAL,decoded INTEGER)")
                    db.executemany("INSERT INTO atis_events VALUES(?,?)",[(now-20,1),(now-10,0),(now-90000,1),(now+1,1)])
                before=path.read_bytes()
                data=maritime.atis_history(root,now)
                self.assertEqual(data["candidates"],2)
                self.assertEqual(data["decoded"],1)
                self.assertIsNone(data["ais_matched"])
                self.assertEqual(path.read_bytes(),before)
            with patch.object(maritime.features,"feature_enabled",return_value=False):
                self.assertEqual(maritime.atis_history(root,now)["status"],"disabled")

    def test_atis_periods_ratios_and_missing_fields(self):
        now=1770000000
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); path=root/"data/analytics/atis_statistics.sqlite3"
            path.parent.mkdir(parents=True)
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE atis_events(ts REAL,decoded INTEGER,ais_matched INTEGER,photo_found INTEGER)")
                db.executemany("INSERT INTO atis_events VALUES(?,?,?,?)",[
                    (now-10,1,1,1),(now-20,1,0,0),(now-30,0,0,0),
                    (now-2*86400,1,1,0),(now-10*86400,1,0,0),(now+1,1,1,1)])
            before=path.read_bytes()
            with patch.object(maritime.features,"feature_enabled",return_value=True):
                a=maritime.atis_snapshot(root,"24h",now=now)
                self.assertEqual(a["kind"],"atis_analysis")
                self.assertEqual(a["candidates"],3)
                self.assertEqual(a["decode_pct"],66.7)
                self.assertEqual(a["ais_match_pct"],50)
                self.assertEqual(a["photo_pct"],50)
                self.assertEqual(a["decoded_without_match"],1)
                self.assertEqual(maritime.atis_history(root,now,"7d")["candidates"],4)
                self.assertEqual(maritime.atis_history(root,now,"30d")["candidates"],5)
                self.assertIsNone(maritime.atis_history(root,now-31*86400)["decode_pct"])
                self.assertEqual(maritime.atis_history(root,now-31*86400)["status"],"no_events")
                self.assertEqual(path.read_bytes(),before)
            with self.assertRaises(ValueError):
                maritime.atis_history(root,now,"invalid")
        self.assertEqual(maritime.atis_question_period("Hoeveel ATIS matches afgelopen week?"),"7d")
        self.assertEqual(maritime.atis_question_period("ATIS decode percentage"),"24h")
        self.assertIsNone(maritime.atis_question_period("Hoe werkt de ATIS knop?"))
        self.assertIsNone(maritime.atis_question_period("Hoeveel ATIS gisteren?"))
        self.assertIsNone(maritime.atis_question_period("Hoeveel ATIS en ADS-B?"))
        self.assertIsNone(maritime._ratio(2,1))
        self.assertIsNone(maritime._ratio(None,1))

    def test_stopped_ais_does_not_read_feed(self):
        with patch.object(health,"observe_service",return_value={"state":"inactive"}), patch("core.receiver_monitor._read_ais_ships") as feed, patch.object(maritime,"atis_history",return_value={"status":"unavailable"}):
            data=maritime.snapshot(Path("/unused"),25,now=1770000000)
            self.assertEqual(data["ais"]["status"],"inactive")
            feed.assert_not_called()
