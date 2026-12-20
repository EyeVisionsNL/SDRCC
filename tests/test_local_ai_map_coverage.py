"""Offline adaptive map coverage: opt-in, bounded history, tiles and hazard context."""
import json
import math
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from core import local_ai_map_coverage as coverage
from core import local_ai_zones as zones, local_ai_hazard_map as geometry
from core import local_ai_hazards as hazards

HOME={"configured":True,"latitude":51.91,"longitude":4.34}
REMOTE={"configured":True,"latitude":52.40,"longitude":5.10}
ID="244000123"
KEY=coverage.tile_key(REMOTE["latitude"],REMOTE["longitude"])
LAT,LON=52.40,5.10


def point(stamp,x=0,y=0,speed=8,cog=90):
    return (stamp,speed,cog,LAT+y/geometry.METRES,LON+x/(geometry.METRES*math.cos(math.radians(LAT))),"TEST VESSEL",None,"watertaxi",None)


def observe(root,stamp,x=0,y=0):
    coverage.observe(root,{ID:[point(stamp-60,x-100,y)]},{ID:point(stamp,x,y)},stamp)


def geom_row(kind,coords):
    points=[[point(0,x,y)[3],point(0,x,y)[4]] for x,y in coords]
    return {"kind":kind,"points":points,"ring":len(points)>=4 and points[0]==points[-1]}


def save_tile(root,key,group,rows,now):
    path=coverage.file_for(root,key,group)
    zones.atomic_json(path,{"region":coverage.bounds(key),"updated_epoch":now,
                          "points" if group=="points" else "features":rows})
    os.utime(path,(now,now))


class AdaptiveCoverageTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.now=int(time.time()//600)*600
        self.home=patch.object(zones.config,"get_home_position",return_value=HOME)
        self.mock_home=self.home.start()
        self.addCleanup(self.home.stop)
        zones.configure(self.root,True)

    def enable(self):
        coverage.configure(self.root,True)

    def qualify(self,key=KEY,now=None):
        now=self.now if now is None else now
        zones.atomic_json(self.root/coverage.OBSERVATIONS,{"anchor":zones.home_region(),
                        "cells":{key:[now//600-i for i in (2,1,0)]}})

    def test_opt_in_and_distinct_reports_seven_day_window(self):
        observe(self.root,self.now)
        self.assertFalse((self.root/coverage.OBSERVATIONS).exists())
        self.enable()
        self.assertEqual(coverage.status(self.root,self.now)["state"],"learning")
        observe(self.root,self.now)
        observe(self.root,self.now+30)
        observe(self.root,self.now+60)
        self.assertFalse(coverage.selection(self.root,self.now+60)[0])
        observe(self.root,self.now+600)
        self.assertFalse(coverage.selection(self.root,self.now+600)[0])
        # A duplicate, a huge position jump and stale report cannot add a bucket.
        later=self.now+1200
        coverage.observe(self.root,{ID:[point(later)]},{ID:point(later)},later)
        coverage.observe(self.root,{ID:[point(later-60)]},{ID:point(later,x=10000)},later)
        coverage.observe(self.root,{ID:[point(later-180)]},{ID:point(later-120)},later)
        self.assertFalse(coverage.selection(self.root,later)[0])
        observe(self.root,later)
        self.assertEqual(coverage.selection(self.root,later)[0],[KEY])
        raw=(self.root/coverage.OBSERVATIONS).read_text()
        self.assertNotIn(ID,raw)
        self.assertNotIn("TEST VESSEL",raw)
        self.assertNotIn(str(LAT),raw)
        self.assertNotIn(str(LON),raw)
        self.assertEqual(coverage.selection(self.root,later+7*86400)[0],[])
        self.mock_home.return_value=REMOTE
        self.assertEqual(coverage.selection(self.root,later)[0],[])

    def test_selection_uses_repeated_cells_not_single_far_report_and_cap(self):
        self.enable()
        now=self.now
        keys=[coverage.tile_key(52.5+i*.125,5.1) for i in range(24)]
        b=now//600
        cells={key:list(range(b-4-(i%3),b+1)) for i,key in enumerate(keys)}
        distant=coverage.tile_key(60,12)
        cells[distant]=[b]
        near=coverage.tile_key(51.91,4.34)
        # Entirely covered tiles need no extra geometry; actual selection
        # can retain an edge tile when it extends beyond the base region.
        cells[near]=list(range(b-10,b+1))
        zones.atomic_json(self.root/coverage.OBSERVATIONS,{"anchor":zones.home_region(),"cells":cells})
        selected,observed,qualified=coverage.selection(self.root,now)
        self.assertEqual(len(selected),coverage.MAX_SELECTED)
        self.assertNotIn(distant,selected)
        self.assertEqual(observed,len(cells))
        self.assertGreater(qualified,len(selected))
        for key in selected:
            self.assertTrue(coverage.core_bounds(key))
            self.assertFalse(coverage.inside(coverage.core_bounds(key),geometry.home_region()))
        self.assertNotEqual(coverage.bounds(keys[0]),zones.home_region())

    def test_async_download_fixed_bounds_and_persistent_rate_limit(self):
        self.enable()
        self.qualify()
        # Remote tile is outside both original regions.
        self.assertEqual(coverage.groups_for(KEY,zones.home_region()),coverage.GROUPS)
        now=self.now
        with patch.object(coverage.time,"time",return_value=now),                 patch.object(coverage.threading,"Thread") as thread,                 patch.object(geometry,"download",return_value=[]) as geom_download,                 patch.object(zones,"download",return_value=[]) as points_download:
            coverage.schedule(self.root)
            self.assertEqual(thread.call_count,1)
            self.assertEqual(geom_download.call_count,0) # no HTTP on caller
            thread.call_args.kwargs["target"]()
            self.assertEqual([x.args for x in geom_download.call_args_list],
                             [(coverage.bounds(KEY),"structures"),(coverage.bounds(KEY),"areas")])
            points_download.assert_called_once_with(coverage.bounds(KEY))
            for group in coverage.GROUPS:
                path=coverage.file_for(self.root,KEY,group)
                os.utime(path,(now,now))
                self.assertEqual(json.loads(path.read_text())["region"],coverage.bounds(KEY))
            self.assertEqual(coverage.status(self.root,now)["ready"],1)
            coverage.schedule(self.root)
            self.assertEqual(thread.call_count,1)
            self.assertTrue((self.root/coverage.ATTEMPTS).exists())
            zones.configure(self.root,False)
            self.assertFalse(coverage.extend_geometry(self.root,now,{}))
            self.assertEqual(coverage.status(self.root,now)["state"],"paused")
            self.assertTrue(coverage.file_for(self.root,KEY,"areas").exists())
            coverage.schedule(self.root)
            self.assertEqual(thread.call_count,1)
            zones.configure(self.root,True)
            self.assertEqual(coverage.status(self.root,now)["ready"],1)

    def test_adaptive_partial_area_resume_and_prune(self):
        self.enable()
        self.qualify()
        now=self.now
        target=coverage.file_for(self.root,KEY,"areas")
        water=geom_row("Mapped water",[(-20,-20),(20,-20),(20,20),(-20,20),(-20,-20)])
        with patch.object(coverage.time,"time",return_value=now),patch.object(coverage.threading,"Thread") as thread, \
                patch.object(geometry,"_download_part",side_effect=[[],[water],geometry.GeometryError("Provider failed")]), \
                patch.object(zones,"download",return_value=[]):
            coverage.schedule(self.root)
            thread.call_args.kwargs["target"]()
            for group in ("structures","points"):
                os.utime(coverage.file_for(self.root,KEY,group),(now,now))
            status=coverage.status(self.root,now)
            self.assertEqual(status["areas_pending"],1)
            self.assertEqual(status["ready"],0)
            self.assertFalse(target.exists())
            self.assertNotIn("areas",coverage.extend_geometry(self.root,now,{}))
        later=now+coverage.TILE_RETRY+1
        with patch.object(coverage.time,"time",return_value=later),patch.object(coverage.threading,"Thread") as thread, \
                patch.object(geometry,"_download_part",side_effect=[[],[],[]]) as fetch:
            coverage.schedule(self.root)
            thread.call_args.kwargs["target"]()
            self.assertEqual([x.args[0] for x in fetch.call_args_list],list(geometry.area_parts(coverage.bounds(KEY))[1:]))
            os.utime(target,(later,later))
            self.assertEqual(coverage.status(self.root,later)["ready"],1)
            self.assertEqual(coverage.status(self.root,later)["areas_pending"],0)
            self.assertEqual(hazards.area_class(coverage.tile_data(self.root,KEY,"areas",later),point(later)),"water")
        # Staged-only tiles count towards the same bound as complete tiles;
        # unrelated files are never removed.
        for i in range(coverage.MAX_CACHED+3):
            key=coverage.tile_key(54+i*.125,5.1)
            part=geometry.area_part_path(coverage.file_for(self.root,key,"areas"),0)
            part.write_text("{}")
            os.utime(part,(now-i,now-i))
        directory=self.root/coverage.CACHE
        unrelated=directory/"unrelated.pending.json"
        unrelated.write_text("keep")
        coverage.prune(self.root,[KEY])
        self.assertTrue(unrelated.exists())
        self.assertTrue(target.exists())
        self.assertLessEqual(len(list(directory.glob("*_areas.part-0.json"))),coverage.MAX_CACHED-1)

    def test_dense_adaptive_area_cache_uses_aggregate_limits(self):
        self.enable()
        self.qualify()
        now=self.now
        rows=[geom_row("Mapped water",[(x,-10),(x+5,-10),(x+5,10),(x,10),(x,-10)])
              for x in range(0,160,20)]
        with patch.object(geometry,"MAX_FEATURES",3),patch.object(geometry,"MAX_VERTICES",20), \
                patch.object(geometry,"MAX_BYTES",1000),patch.object(coverage.time,"time",return_value=now), \
                patch.object(coverage.threading,"Thread") as thread, \
                patch.object(geometry,"download",side_effect=lambda box,group,**kw:rows if group=="areas" else []), \
                patch.object(zones,"download",return_value=[]):
            coverage.schedule(self.root)
            thread.call_args.kwargs["target"]()
            path=coverage.file_for(self.root,KEY,"areas")
            for group in coverage.GROUPS:
                os.utime(coverage.file_for(self.root,KEY,group),(now,now))
            self.assertGreater(path.stat().st_size,geometry.MAX_BYTES)
            self.assertIsNotNone(coverage.file_stamp(self.root,KEY,"areas",now))
            geometry._read.cache_clear()
            index=coverage.tile_data(self.root,KEY,"areas",now)
            self.assertEqual(len(index.rows),len(rows))
            self.assertEqual(hazards.area_class(index,point(now,2,0)),"water")
            self.assertEqual(coverage.status(self.root,now)["ready"],1)
            self.assertEqual(coverage.status(self.root,now)["failed"],0)

    def test_remote_geometry_detects_land_and_bridge_and_water_veto(self):
        self.enable()
        self.qualify()
        now=self.now
        # Actual three moving reports in a remote mapped land polygon.
        rows=[point(now-120,-200,0),point(now-60,0,0),point(now,200,0)]
        land=geom_row("Mapped land use",[(-500,-500),(500,-500),(500,500),(-500,500),(-500,-500)])
        save_tile(self.root,KEY,"areas",[land],now)
        maps=coverage.extend_geometry(self.root,now,{})
        self.assertTrue(hazards.land_track(rows,maps["areas"])[0])
        # A known overlapping water area vetoes mapped land, even with tiles.
        water=geom_row("Mapped water",[(-500,-500),(500,-500),(500,500),(-500,500),(-500,-500)])
        save_tile(self.root,KEY,"areas",[land,water],now)
        # Reopen the tile file cache (different inode and size).
        maps=coverage.extend_geometry(self.root,now,{})
        self.assertFalse(hazards.land_track(rows,maps["areas"])[0])
        seq=[point(now-240,-400,0),point(now-180,-200,0),point(now-120,0,0,.2),
             point(now-60,0,0,.2),point(now,0,0,.2)]
        save_tile(self.root,KEY,"structures",[geom_row("Bridge pier",[(5,0)])],now)
        maps=coverage.extend_geometry(self.root,now,{})
        match,comparable=hazards.structure(seq,maps,None)
        self.assertTrue(match)
        self.assertTrue(comparable)
        self.assertIn("bridge pier",match[2])
        # Outside an actually cached tile, nothing is invented.
        self.assertEqual(maps["areas"].near(point(now,50000,50000),65),[])
        self.assertFalse(coverage.extend_geometry(self.root,now+7*86400,{}))
        coverage.configure(self.root,False)
        self.assertFalse(coverage.extend_geometry(self.root,now,{}))

    def test_monitor_learns_then_uses_remote_tile_for_real_alert(self):
        from core import local_ai_anomaly as anomaly
        self.enable()
        monitor=anomaly.Monitor(self.root)
        def tick(p):
            with patch.object(anomaly,"collect",return_value={
                "_navigation_observations":{ID:p},"_motion_observations":{ID:p}}):
                monitor.tick(lambda:True,now=p[0])
        # Fresh stationary reports are eligible coverage observations, not
        # an inferred track. The three distinct time buckets arrive normally.
        start=self.now-1260
        for t in range(start,self.now+1,60):
            tick(point(t,speed=0))
        self.assertIn(KEY,coverage.selection(self.root,self.now)[0])
        land=geom_row("Mapped land use",[(-500,-500),(500,-500),(500,500),(-500,500),(-500,-500)])
        save_tile(self.root,KEY,"areas",[land],self.now)
        for i,x in enumerate((-200,0,200),1):
            tick(point(self.now+60*i,x,0))
        data=monitor.snapshot()
        self.assertEqual(data["checks"]["ais_land_track"]["state"],"bad")
        self.assertTrue(any(event["rule"]=="ais_land_track" for event in data["active"]))
        self.assertNotIn(ID,str(data["maritime_geography"]["adaptive"]))

    def test_context_and_overlay_outside_original_region(self):
        self.enable()
        self.qualify()
        rows=[{"lat":LAT,"lon":LON,"kind":"Ferry terminal","name":"Remote terminal"}]
        save_tile(self.root,KEY,"points",rows,self.now)
        context=coverage.extend_points(self.root,self.now,zones.Context([]))
        self.assertEqual(context.near(point(self.now))["name"],"Remote terminal")
        self.assertEqual(coverage.overlay_points(self.root,self.now),rows)
        overlay=zones.overlay(self.root)
        self.assertEqual(overlay["features"][0]["properties"]["name"],"Remote terminal")
        coverage.configure(self.root,False)
        self.assertFalse(coverage.overlay_points(self.root,self.now))
        self.assertTrue(coverage.file_for(self.root,KEY,"points").exists())

    def test_cache_failure_retains_existing_geometry_and_prunes_only_own_tiles(self):
        self.enable()
        self.qualify()
        now=self.now
        row=geom_row("Bridge pier",[(5,0)])
        save_tile(self.root,KEY,"structures",[row],now-8*86400)
        before=coverage.file_for(self.root,KEY,"structures").read_bytes()
        with patch.object(coverage.time,"time",return_value=now),                 patch.object(coverage.threading,"Thread") as thread,                 patch.object(geometry,"download",side_effect=ValueError("provider")),                 patch.object(zones,"download",side_effect=OSError("provider")):
            coverage.schedule(self.root)
            thread.call_args.kwargs["target"]()
            self.assertEqual(before,coverage.file_for(self.root,KEY,"structures").read_bytes())
            self.assertEqual(coverage.status(self.root,now)["failed"],1)
            coverage.schedule(self.root)
            self.assertEqual(thread.call_count,1)
        directory=self.root/coverage.CACHE
        (directory/"unrelated.json").write_text("do not remove")
        for i in range(coverage.MAX_CACHED+3):
            key=coverage.tile_key(54+i*.125,5.1)
            save_tile(self.root,key,"structures",[],now-i)
        coverage.prune(self.root,[KEY])
        self.assertTrue((directory/"unrelated.json").exists())
        self.assertLessEqual(len([p for p in directory.iterdir() if p.name.endswith("_structures.json")]),coverage.MAX_CACHED)
        self.assertTrue(coverage.file_for(self.root,KEY,"structures").exists())


if __name__=="__main__":
    unittest.main()
