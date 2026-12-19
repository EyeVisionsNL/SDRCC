"""Offline geographic context, independent cross-vessel learning, cache lifecycle."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

from core import local_ai_anomaly as anomaly
from core import local_ai_manoeuvres as learning
from core import local_ai_zones as zones


def turn(mmsi, now, approved=None, profile="passenger", lat=51.9012, courses=(0,100,105), speed=8, geography=None):
    history = {}
    for i, course in enumerate(courses):
        stamp = now + i*60
        point = (stamp, speed, course, lat, 4.3011+i*.0005, "TOUR "+mmsi, None, profile)
        checks, history = anomaly.navigation_checks(history, {mmsi:point}, stamp, approved, geography)
    return checks


def approve(root, mmsi, now, **kwargs):
    checks = turn(mmsi, now, **kwargs)
    sample = checks["ais_course"]["local_vessels"][0]
    return learning.record(root, {"id":mmsi+str(now),"rule":"ais_course","local_vessels":[sample]},0)


class GeographicLearningTests(unittest.TestCase):
    def test_geographic_match_requires_distinct_vessels_and_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for ident, t in (("244000001",1000),("244000001",3000),("244000002",3050)):
                self.assertEqual(approve(root, ident, t), "saved")
            l = learning.load(root)
            self.assertEqual(l.geographic_zones()[0]["status"],"learning")
            self.assertEqual(turn("244000004",5000,l)["ais_course"]["state"],"bad")
            approve(root,"244000003",5000)
            l = learning.load(root)
            self.assertEqual(l.geographic_zones()[0]["status"],"learned")
            check = turn("244000004",7000,l)["ais_course"]
            self.assertEqual(check["state"],"ok")
            self.assertEqual(check["known_examples"][0]["learning_source"],"location")
            for changes in ({"lat":51.9022},{"profile":"cargo"},{"speed":11},{"courses":(40,140,145)},{"courses":(0,260,255)}):
                self.assertEqual(turn("244000004",8000,l,**changes)["ais_course"]["state"],"bad",changes)
            overlay = zones.overlay(root)
            self.assertEqual(overlay["features"][0]["properties"]["status"],"learned")
            self.assertNotIn("244000001",json.dumps(overlay))
            learning.clear(root)
            self.assertFalse(zones.overlay(root)["features"])

    def test_map_feature_is_context_not_approval(self):
        geography=zones.Context([{"lat":51.9012,"lon":4.3016,"kind":"Turning point","name":"Example"}])
        check=turn("244000005",2000,geography=geography)["ais_course"]
        self.assertEqual(check["state"],"bad")
        self.assertEqual(check["local_vessels"][0]["map_context"]["kind"],"Turning point")

    def test_same_time_three_vessels_not_enough(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for i,t in enumerate((1000,1030,1060)):
                approve(root,f"24400000{i}",t)
            l=learning.load(root)
            self.assertEqual(l.geographic_zones()[0]["status"],"learning")
            self.assertEqual(turn("244000004",5000,l)["ais_course"]["state"],"bad")


class MapCacheTests(unittest.TestCase):
    def test_region_and_parse(self):
        rot=zones.region({"configured":True,"latitude":51.91,"longitude":4.34})
        ams=zones.region({"configured":True,"latitude":52.37,"longitude":4.9})
        self.assertNotEqual(rot,ams)
        self.assertIsNone(zones.region({"configured":False}))
        response={"elements":[{"lat":51.9,"lon":4.3,"tags":{"waterway":"turning_point","name":"Example"}},
                             {"lat":0,"lon":0,"tags":{"waterway":"turning_point"}},
                             {"center":{"lat":51.9,"lon":4.4},"tags":{"seamark:type":"berth"}}]}
        with patch.object(zones,"urlopen",return_value=io.BytesIO(json.dumps(response).encode())) as open_:
            points=zones.download(rot)
            self.assertEqual(len(points),2)
            query=parse_qs(open_.call_args.args[0].data.decode())["data"][0]
            self.assertIn('["waterway"="turning_point"]',query)
            self.assertNotIn("51.91,",query)
            self.assertNotIn("4.34,",query)
        with patch.object(zones,"urlopen",return_value=io.BytesIO(b'{"remark":"timeout","elements":[]}')):
            with self.assertRaises(ValueError):
                zones.download(rot)

    def test_overlay_explains_empty_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            bbox=[51,3,53,5]
            with patch.object(zones,"home_region",return_value=bbox):
                self.assertEqual(zones.overlay(root)["geography"]["status"],"off")
                zones.configure(root,True)
                self.assertEqual(zones.overlay(root)["geography"]["status"],"waiting")
                with patch.dict(zones._errors,{root:"Provider failed"}):
                    self.assertEqual(zones.overlay(root)["geography"]["status"],"failed")
                zones.atomic_json(root/zones.CACHE,{"region":bbox,"updated_epoch":2000,"points":[]})
                self.assertEqual(zones.overlay(root)["geography"]["status"],"cached")

    def test_pause_resume_reuses_matching_cache_and_preserves_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            bbox=[51,3,53,5]
            now=1800000000
            points=[{"lat":51.9,"lon":4.3,"kind":"Turning point","name":""}]
            with patch.object(zones,"home_region",return_value=bbox), patch.object(zones,"download") as download, \
                    patch.object(zones.threading,"Thread") as thread, patch.object(zones.time,"time",return_value=now), \
                    patch.dict(zones._attempts,{root:now-600}):
                zones.schedule(root,force=True)
                thread.assert_not_called()
                zones.configure(root,True)
                zones.atomic_json(root/zones.CACHE,{"region":bbox,"updated_epoch":now-600,"points":points})
                original=(root/zones.CACHE).read_bytes()
                self.assertEqual(zones.status(root)["points"],1)
                self.assertEqual(len(zones.overlay(root)["features"]),1)
                zones.configure(root,False)
                self.assertEqual((root/zones.CACHE).read_bytes(),original)
                self.assertFalse(zones.cache(root))
                self.assertFalse(zones.overlay(root)["features"])
                self.assertEqual(zones.status(root)["saved_points"],1)
                self.assertTrue(zones.status(root)["cache_available"])
                self.assertEqual(zones.status(root)["status"],"off")
                zones.schedule(root,force=True)
                thread.assert_not_called()
                # Switching regions must never activate the wrong cache.
                with patch.object(zones,"home_region",return_value=[52,4,54,6]):
                    self.assertFalse(zones.status(root)["cache_available"])
                zones.configure(root,True)
                zones.schedule(root)
                self.assertEqual(zones.status(root)["status"],"cached")
                self.assertEqual(zones.status(root)["retry_seconds"],3000)
                self.assertEqual(zones.cache(root)["points"],points)
                self.assertEqual(len(zones.overlay(root)["features"]),1)
                zones.schedule(root,force=True)
                thread.assert_not_called()
                # A fresh cache stays valid even after the retry cooldown expires.
                zones._attempts[root]=now-7200
                zones.schedule(root)
                thread.assert_not_called()
                self.assertEqual((root/zones.CACHE).read_bytes(),original)
                download.assert_not_called()

    def test_inflight_download_finishes_into_paused_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            bbox=[51,3,53,5]
            now=1800000000
            points=[{"lat":51.9,"lon":4.3,"kind":"Turning point","name":"Example"}]
            with patch.object(zones,"home_region",return_value=bbox), patch.object(zones,"download",return_value=points) as download, \
                    patch.object(zones.threading,"Thread") as thread, patch.object(zones.time,"time",return_value=now), \
                    patch.dict(zones._attempts,{},clear=True):
                zones.configure(root,True)
                zones.schedule(root)
                self.assertEqual(zones.status(root)["status"],"downloading")
                worker=thread.call_args.kwargs["target"]
                zones.configure(root,False)
                worker()
                download.assert_called_once_with(bbox)
                self.assertEqual(zones.status(root)["status"],"off")
                self.assertEqual(zones.status(root)["saved_points"],1)
                self.assertFalse(zones.cache(root))
                zones.configure(root,True)
                zones.schedule(root)
                self.assertEqual(thread.call_count,1)
                self.assertEqual(zones.status(root)["status"],"cached")
                self.assertEqual(zones.cache(root)["points"],points)

    def test_stale_cache_remains_active_during_due_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            bbox=[51,3,53,5]
            now=1800000000
            with patch.object(zones,"home_region",return_value=bbox), patch.object(zones,"download",side_effect=OSError("test")), \
                    patch.object(zones.threading,"Thread") as thread, patch.object(zones.time,"time",return_value=now), \
                    patch.dict(zones._attempts,{},clear=True), patch.dict(zones._errors,{},clear=True):
                zones.configure(root,True)
                zones.atomic_json(root/zones.CACHE,{"region":bbox,"updated_epoch":now-zones.REFRESH-1,"points":[]})
                zones.configure(root,False)
                zones.configure(root,True)
                zones.schedule(root)
                self.assertEqual(zones.status(root)["status"],"downloading")
                self.assertTrue(zones.status(root)["cache_available"])
                thread.call_args.kwargs["target"]()
                self.assertEqual(zones.status(root)["status"],"cached")
                self.assertTrue(zones.status(root)["error"])
                self.assertEqual(zones.cache(root)["updated_epoch"],now-zones.REFRESH-1)


if __name__=="__main__":
    unittest.main()
