"""Offline geometry, distinct-report maritime hazard and rollback regressions."""
import io
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core import local_ai_anomaly as anomaly
from core import local_ai_hazards as hazards
from core import local_ai_hazard_map as geom
from core import local_ai_zones as zones
from core import local_ai_voice as voice

LAT,LON=51.9,4.3
ID="244000001"
OTHER="244000002"
BBOX=[51.8,4.1,52.0,4.5]

def coord(x,y):
    return [LAT+y/geom.METRES,LON+x/(geom.METRES*math.cos(math.radians(LAT)))]

def point(t,x,y,speed=8,cog=90,name="EXAMPLE",profile="cargo",heading=None,dims=None):
    lat,lon=coord(x,y)
    return (t,speed,cog,lat,lon,name,heading,profile,dims)

def shape(kind,xy):
    points=[coord(x,y) for x,y in xy]
    return {"kind":kind,"points":points,"ring":len(points)>=4 and points[0]==points[-1]}

def rectangle(kind,x1,y1,x2,y2):
    return shape(kind,[(x1,y1),(x2,y1),(x2,y2),(x1,y2),(x1,y1)])

def stop(name="EXAMPLE",east=True,offset=0,t=100,profile="cargo",speed=8,dims=None):
    sign=1 if east else -1
    cog=90 if east else 270
    return [point(t,offset-sign*400,0,speed,cog,name,profile,cog,dims),
            point(t+60,offset-sign*200,0,speed,cog,name,profile,cog,dims),
            point(t+120,offset,0,.2,cog,name,profile,cog,dims),
            point(t+180,offset,0,.2,cog,name,profile,cog,dims),
            point(t+240,offset,0,.2,cog,name,profile,cog,dims)]

def evaluate(rows,maps=None,other=None,geography=None):
    history={}
    for i,p in enumerate(rows):
        obs={ID:p}
        if other:
            obs[OTHER]=other[i]
        old=history
        _,history=anomaly.navigation_checks(old,obs,p[0])
        checks=hazards.checks(old,history,obs,p[0],maps,geography)
    return checks,history

class HazardGeometryTests(unittest.TestCase):
    def test_explicit_geometry_only_and_region_privacy(self):
        def way(tags,xy):
            return {"type":"way","tags":tags,"geometry":[dict(zip(("lat","lon"),coord(x,y))) for x,y in xy]}
        fixture={"elements":[
            dict(type="node",tags={"bridge:support":"pier"},lat=LAT,lon=LON),
            way({"bridge":"yes"},[(0,0),(0,100)]), # bridge deck not a pier
            way({"man_made":"quay"},[(0,0),(0,100)]),
            way({"natural":"water","water":"lock"},[(0,0),(50,0),(50,100),(0,100),(0,0)]),
            way({"waterway":"lock_gate"},[(0,0),(50,0)]),
            dict(type="node",tags={"waterway":"lock_gate"},lat=LAT,lon=LON), # not a mapped gate width
            {"type":"way","tags":{"man_made":"quay"},"center":{"lat":LAT,"lon":LON}},
            way({"natural":"water","water":"lock"},[(0,0),(50,0),(50,100)]), # unclosed
        ]}
        payload=json.dumps(fixture).encode()
        with patch.object(geom,"urlopen",return_value=io.BytesIO(payload)) as fetch:
            rows=geom.download(BBOX,"structures")
            self.assertEqual([r["kind"] for r in rows],["Bridge pier","Quay","Lock boundary","Lock gate"])
            query=fetch.call_args.args[0].data.decode()
            self.assertNotIn(ID,query)
            self.assertNotIn("center",query)
        area={"elements":[way({"landuse":"residential"},[(0,0),(100,0),(100,100),(0,100),(0,0)]),
                          way({"natural":"water"},[(0,0),(50,0),(50,50),(0,50),(0,0)]),
                          way({"landuse":"industrial"},[(0,0),(50000,0),(50000,100),(0,0)])]}
        self.assertEqual([r["kind"] for r in geom.parse(json.dumps(area),BBOX,"areas")],["Mapped land use","Mapped water"])
        with self.assertRaises(ValueError):
            geom.parse('{"remark":"timeout","elements":[]}',BBOX,"areas")
        self.assertEqual(geom.region({"configured":True,"latitude":51.91234,"longitude":4.34123}),
                         geom.region({"configured":True,"latitude":51.91235,"longitude":4.34124}))
        self.assertIsNone(geom.region({"configured":False}))

    def test_area_download_splits_and_deduplicates_whole_polygons(self):
        from urllib.parse import parse_qs
        # The ring crosses the central boundary, but is wholly inside the original region.
        row=rectangle("Mapped water",-200,-200,200,200)
        item={"type":"way","tags":{"natural":"water"},
              "geometry":[dict(zip(("lat","lon"),p)) for p in row["points"]]}
        payload=json.dumps({"elements":[item]}).encode()
        with patch.object(geom,"urlopen",side_effect=lambda *a,**kw:io.BytesIO(payload)) as fetch:
            self.assertEqual(geom.download(BBOX,"areas"),[row])
            self.assertEqual(fetch.call_count,4)
            queries=[parse_qs(call.args[0].data.decode())["data"][0] for call in fetch.call_args_list]
            self.assertEqual(len(set(queries)),4)
            self.assertTrue(all('out geom' in query and 'natural' in query and 'landuse' in query for query in queries))

    def test_partial_area_failure_preserves_cache_and_reports_reason(self):
        from urllib.error import HTTPError
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); now=1800000000
            area=rectangle("Mapped water",-200,-200,200,200)
            zones.configure(root,True)
            zones.atomic_json(geom.path_for(root,"areas"),{"region":BBOX,"updated_epoch":now-100,"features":[area]})
            zones.atomic_json(geom.path_for(root,"structures"),{"region":BBOX,"updated_epoch":now,"features":[]})
            old=geom.path_for(root,"areas").read_bytes()
            empty=json.dumps({"elements":[]}).encode()
            responses=[io.BytesIO(empty),io.BytesIO(empty),HTTPError("private",504,"",{},None),TimeoutError()]
            with patch.object(geom,"home_region",return_value=BBOX),patch.object(geom.time,"time",return_value=now), \
                    patch.object(geom.threading,"Thread") as thread,patch.dict(geom._attempts,{},clear=True), \
                    patch.dict(geom._errors,{},clear=True),patch.object(geom,"urlopen",side_effect=responses):
                geom.schedule(root,force=True)
                thread.call_args.kwargs["target"]()
                # Structures consumed first response, first area part second.
                self.assertEqual(geom.path_for(root,"areas").read_bytes(),old)
                status=geom.status(root,now)
                self.assertEqual(status["states"]["areas"],"cached; refresh failed")
                self.assertIn("Map provider returned HTTP 504",status["errors"]["areas"])
                self.assertIn("Map provider timed out; failed part subdivided",status["errors"]["areas"])
                self.assertEqual(status["area_parts_total"],7)
                self.assertEqual(status["retry_seconds"],geom.RETRY)
                self.assertEqual(status["counts"]["areas"],1)

    def test_provider_failures_preserve_actual_size_and_html_causes(self):
        # The live station received MAX_BYTES+1 JSON bytes from Dresel and
        # HTTP 200 HTML/XML from Private Coffee with an internal database error.
        oversized=b'{"elements":['+b" "*geom.MAX_BYTES
        html=b'<?xml version="1.0"?><html>Error: runtime error: open64: 2 No such file or directory /private/server/path</html>'
        providers=(zones.EUROPE_PROVIDER,zones.PROVIDER)
        with patch.object(geom,"urlopen",side_effect=[io.BytesIO(oversized),io.BytesIO(html)]):
            with self.assertRaises(geom.ProviderFailures) as caught:
                geom._download_part(BBOX,BBOX,"areas",providers)
        failure=caught.exception
        self.assertIn("ovp.dresel.systems: Map response exceeds byte limit",str(failure))
        self.assertIn("overpass.private.coffee: Map provider returned HTML/XML error: missing database files",str(failure))
        self.assertNotIn("/private/server/path",str(failure))
        self.assertTrue(geom.should_split(failure))
        self.assertTrue(geom.split_in_current_attempt(failure))
        # A plain provider outage without size evidence is not fixed by tiles.
        with patch.object(geom,"urlopen",side_effect=[io.BytesIO(b"bad JSON"),io.BytesIO(html)]):
            with self.assertRaises(geom.ProviderFailures) as caught:
                geom._download_part(BBOX,BBOX,"areas",providers)
        self.assertFalse(geom.should_split(caught.exception))
        self.assertFalse(geom.split_in_current_attempt(caught.exception))
        # If the fallback succeeds, no failure or subdivision is necessary.
        with patch.object(geom,"urlopen",side_effect=[io.BytesIO(oversized),io.BytesIO(b'{"elements":[]}')]):
            self.assertEqual(geom._download_part(BBOX,BBOX,"areas",providers),[])
        # A real rate-limit response must defer extra child requests.
        from urllib.error import HTTPError
        with patch.object(geom,"urlopen",side_effect=[io.BytesIO(oversized),HTTPError(zones.PROVIDER,429,"",{},None)]):
            with self.assertRaises(geom.ProviderFailures) as caught:
                geom._download_part(BBOX,BBOX,"areas",providers)
        self.assertTrue(geom.should_split(caught.exception))
        self.assertFalse(geom.split_in_current_attempt(caught.exception))
        with self.assertRaisesRegex(geom.GeometryError,"incomplete geometry"):
            geom.parse('{"remark":"runtime error: timeout"}',BBOX,"areas")

    def test_live_three_of_four_checkpoint_resumes_to_ready_in_one_attempt(self):
        from urllib.parse import parse_qs
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); now=1800000000
            target=geom.path_for(root,"areas")
            zones.configure(root,True)
            zones.atomic_json(geom.path_for(root,"structures"),{"region":BBOX,"updated_epoch":now,"features":[]})
            old=[rectangle("Mapped water",x,-10,x+5,10) for x in (0,20,40)]
            new=rectangle("Mapped water",60,-10,65,10)
            empty=b'{"elements":[]}'
            item={"type":"way","tags":{"natural":"water"},
                  "geometry":[dict(zip(("lat","lon"),p)) for p in new["points"]]}
            payload=json.dumps({"elements":[item]}).encode()
            oversized=b'{"elements":['+b" "*geom.MAX_BYTES
            html=b'<html>Error: runtime error: No such file or directory</html>'
            with patch.object(geom.time,"time",return_value=now),patch.object(geom,"home_region",return_value=BBOX), \
                    patch.object(geom.threading,"Thread") as thread,patch.dict(geom._attempts,{},clear=True), \
                    patch.dict(geom._errors,{},clear=True):
                # Exact checkpoint state of the reported station: first three
                # files are complete and the fourth is missing.
                job=geom._new_area_job(target,BBOX)
                for i,area in enumerate(old):
                    geom._save_area_part(target,BBOX,geom.area_parts(BBOX)[i],i,job,[area])
                geom._record_completed(target,job,[0,1,2])
                before=[geom.area_part_path(target,i).read_bytes() for i in range(3)]
                self.assertEqual(geom.status(root,now)["area_parts_saved"],3)
                # First request is too large; fallback is HTML. Child requests
                # can finish immediately without refetching those three parts.
                replies=iter([oversized,html,payload,empty,empty,empty])
                calls=[]
                def response(request,**kw):
                    calls.append(request)
                    if len(calls)>=3:
                        self.assertEqual([geom.area_part_path(target,i).read_bytes() for i in range(3)],before)
                        self.assertEqual(geom.pending_area_job(target,BBOX)["split"],[3])
                    return io.BytesIO(next(replies))
                with patch.object(geom,"urlopen",side_effect=response):
                    geom.schedule(root)
                    thread.call_args.kwargs["target"]()
                query=lambda call:parse_qs(call.data.decode())["data"][0]
                parent=geom.area_parts(BBOX)[3]
                expected=[parent,parent,*geom.area_parts(parent)]
                self.assertEqual(len(calls),6)
                for call,box in zip(calls,expected):
                    self.assertIn("("+",".join(map(str,box))+")",query(call))
                self.assertEqual(geom.status(root,now)["states"]["areas"],"ready")
                self.assertEqual(geom.status(root,now)["counts"]["areas"],4)
                self.assertFalse(geom.area_job_path(target).exists())
                self.assertEqual(json.loads(target.read_text())["features"],old+[new])

    def test_immediate_split_respects_budget_and_resumes_only_missing_children(self):
        with tempfile.TemporaryDirectory() as tmp:
            target=Path(tmp)/"areas.json"
            row=rectangle("Mapped water",0,-10,5,10)
            job=geom._new_area_job(target,BBOX)
            for i in range(3):
                geom._save_area_part(target,BBOX,geom.area_parts(BBOX)[i],i,job,[row] if i==0 else [])
            geom._record_completed(target,job,[0,1,2])
            with patch.object(geom,"MAX_NEW_PART_REQUESTS",2), \
                    patch.object(geom,"_download_part",side_effect=[geom.GeometryError("Map response exceeds byte limit"),[]]) as fetch:
                with self.assertRaisesRegex(geom.GeometryError,"request budget"):
                    geom.download(BBOX,"areas",target=target)
                self.assertEqual(fetch.call_count,2)
            job=geom.pending_area_job(target,BBOX)
            self.assertEqual(job["split"],[3])
            self.assertEqual(job["completed"],[0,1,2,16])
            with patch.object(geom,"_download_part",return_value=[]) as fetch:
                self.assertEqual(geom.download(BBOX,"areas",target=target),[row])
                self.assertEqual([call.args[0] for call in fetch.call_args_list],
                                 list(geom.area_parts(geom.area_parts(BBOX)[3])[1:]))
            self.assertFalse(target.exists())

    def test_failed_area_subdivides_and_preserves_successful_parts(self):
        with tempfile.TemporaryDirectory() as tmp:
            target=Path(tmp)/"areas.json"
            row=rectangle("Mapped water",-20,-20,20,20)
            with patch.object(geom,"_download_part",side_effect=[[row],geom.GeometryError("Map provider timed out")]):
                with self.assertRaisesRegex(geom.GeometryError,"subdivided"):
                    geom.download(BBOX,"areas",target=target)
            job=geom.pending_area_job(target,BBOX)
            self.assertEqual(job["completed"],[0])
            self.assertEqual(job["split"],[1])
            leaves=geom.area_leaves(BBOX,[1])
            self.assertEqual(len(leaves),7)
            # On the next attempt a child also fails; only that child is divided.
            with patch.object(geom,"_download_part",side_effect=[[],geom.GeometryError("Map provider timed out")]):
                with self.assertRaisesRegex(geom.GeometryError,"subdivided"):
                    geom.download(BBOX,"areas",target=target)
            job=geom.pending_area_job(target,BBOX)
            self.assertEqual(job["completed"],[0,8])
            self.assertEqual(job["split"],[1,9])
            leaves=geom.area_leaves(BBOX,job["split"])
            self.assertEqual(len(leaves),10)
            with patch.object(geom,"_download_part",return_value=[]) as fetch:
                self.assertEqual(geom.download(BBOX,"areas",target=target),[row])
                self.assertEqual([call.args[0] for call in fetch.call_args_list],
                                 [box for i,box in leaves.items() if i not in (0,8)])
            self.assertFalse(target.exists())
            geom.clear_area_job(target)
            self.assertFalse(geom.area_job_path(target).exists())
            self.assertFalse(list(Path(tmp).glob("*.part-*.json")))

    def test_area_job_resumes_after_restart_and_keeps_complete_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); now=1800000000
            zones.configure(root,True)
            target=geom.path_for(root,"areas")
            old=rectangle("Mapped water",-200,-200,200,200)
            zones.atomic_json(target,{"region":BBOX,"updated_epoch":now-100,"features":[old]})
            zones.atomic_json(geom.path_for(root,"structures"),{"region":BBOX,"updated_epoch":now,"features":[]})
            old_bytes=target.read_bytes()
            fresh=[rectangle("Mapped water",x,-10,x+5,10) for x in (0,20,40,60)]
            with patch.object(geom,"home_region",return_value=BBOX),patch.object(geom.threading,"Thread") as thread, \
                    patch.dict(geom._attempts,{},clear=True),patch.dict(geom._errors,{},clear=True):
                with patch.object(geom.time,"time",return_value=now), \
                        patch.object(geom,"_download_part",side_effect=[[],[fresh[0]],geom.GeometryError("Invalid map provider response")]):
                    geom.schedule(root,force=True)
                    thread.call_args.kwargs["target"]()
                    status=geom.status(root,now)
                    self.assertEqual(status["area_parts_saved"],1)
                    self.assertTrue(status["area_download_pending"])
                    self.assertEqual(status["states"]["areas"],"cached; refresh failed")
                    self.assertEqual(target.read_bytes(),old_bytes)
                    self.assertEqual(len(geom.active(root,now)["areas"].rows),1)
                # Simulate restarting the service: discard all in-memory
                # attempts, errors and indexes. Fresh old cache must NOT stop
                # the pending explicit refresh from resuming automatically.
                geom._attempts.clear()
                geom._errors.clear()
                geom._read.cache_clear()
                later=now+geom.RETRY+1
                with patch.object(geom.time,"time",return_value=later), \
                        patch.object(geom,"_download_part",side_effect=[[r] for r in fresh[1:]]) as fetch:
                    self.assertEqual(geom.status(root,later)["area_parts_saved"],1)
                    geom.schedule(root)
                    thread.call_args.kwargs["target"]()
                    self.assertEqual([x.args[0] for x in fetch.call_args_list],list(geom.area_parts(BBOX)[1:]))
                    self.assertEqual(len(geom.active(root,later)["areas"].rows),4)
                    self.assertEqual(geom.status(root,later)["states"]["areas"],"ready")
                    self.assertFalse(geom.status(root,later)["area_download_pending"])
                    self.assertFalse(geom.area_job_path(target).exists())
                    self.assertTrue(all(not geom.area_part_path(target,i).exists() for i in range(4)))

    def test_first_import_never_uses_partial_data_and_bad_part_is_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); now=1800000000
            zones.configure(root,True)
            target=geom.path_for(root,"areas")
            area=rectangle("Mapped water",-20,-20,20,20)
            with patch.object(geom,"home_region",return_value=BBOX),patch.object(geom.time,"time",return_value=now):
                with patch.object(geom,"_download_part",side_effect=[[area],[],geom.GeometryError("Provider failed")]):
                    with self.assertRaises(geom.GeometryError):
                        geom.download(BBOX,"areas",target=target)
                self.assertEqual(geom.status(root,now)["area_parts_saved"],2)
                self.assertNotIn("areas",geom.active(root,now))
                self.assertFalse(target.exists())
                # A damaged completed checkpoint is not accepted. The good
                # empty part still counts as complete and must be skipped.
                geom.area_part_path(target,0).write_text("broken JSON")
                with patch.object(geom,"_download_part",side_effect=[[area],[],[]]) as fetch:
                    self.assertEqual(geom.download(BBOX,"areas",target=target),[area])
                    self.assertEqual([x.args[0] for x in fetch.call_args_list],
                                     [geom.area_parts(BBOX)[i] for i in (0,2,3)])
                self.assertFalse(target.exists())  # download alone is staging only
                self.assertNotIn("areas",geom.active(root,now))

    def test_area_jobs_do_not_cross_regions_cache_revisions_or_age(self):
        with tempfile.TemporaryDirectory() as tmp:
            target=Path(tmp)/"areas.json"; now=1800000000
            with patch.object(geom.time,"time",return_value=now),patch.object(geom,"_download_part",side_effect=[[],geom.GeometryError("Provider failed")]):
                with self.assertRaises(geom.GeometryError):
                    geom.download(BBOX,"areas",target=target)
            self.assertIsNotNone(geom.pending_area_job(target,BBOX,now))
            self.assertIsNone(geom.pending_area_job(target,[52,4,53,5],now))
            self.assertIsNone(geom.pending_area_job(target,BBOX,now+geom.PART_JOB_AGE+1))
            # A complete cache written just before a crash makes old staging
            # invalid even if the process never got to cleanup.
            zones.atomic_json(target,{"region":BBOX,"updated_epoch":now,"features":[]})
            self.assertIsNone(geom.pending_area_job(target,BBOX,now))

    def test_dense_area_accepts_four_complete_parts_and_reopens_cache(self):
        # Scale the limits down to exercise all three old aggregate limits
        # without requiring a multi-megabyte fixture. Every part is valid.
        rows=[rectangle("Mapped water",x,-10,x+5,10) for x in range(0,160,20)]
        parts=[rows[i:i+2] for i in range(0,len(rows),2)]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); now=1800000000
            zones.configure(root,True)
            zones.atomic_json(geom.path_for(root,"structures"),{"region":BBOX,"updated_epoch":now,"features":[]})
            with patch.object(geom,"MAX_FEATURES",3),patch.object(geom,"MAX_VERTICES",20), \
                    patch.object(geom,"MAX_BYTES",1000),patch.object(geom,"home_region",return_value=BBOX), \
                    patch.object(geom.time,"time",return_value=now),patch.object(geom,"_download_part",side_effect=parts), \
                    patch.object(geom.threading,"Thread") as thread,patch.dict(geom._attempts,{},clear=True):
                geom.schedule(root)
                thread.call_args.kwargs["target"]()
                self.assertGreater(len(rows),geom.MAX_FEATURES)
                self.assertGreater(sum(len(r["points"]) for r in rows),geom.MAX_VERTICES)
                self.assertGreater(geom.path_for(root,"areas").stat().st_size,geom.MAX_BYTES)
                self.assertLessEqual(geom.path_for(root,"areas").stat().st_size,geom.cache_byte_limit("areas"))
                # Same complete region, all polygon vertices, persisted and
                # available to analyses after a new cache read.
                geom._read.cache_clear()
                index=geom.active(root,now)["areas"]
                self.assertEqual(len(index.rows),8)
                for actual,expected in zip(index.rows,rows):
                    self.assertIsInstance(actual["points"],geom.PackedPoints)
                    self.assertEqual(list(actual["points"]),[tuple(p) for p in expected["points"]])
                    self.assertEqual(actual["points"][1:3],[tuple(p) for p in expected["points"][1:3]])
                self.assertEqual(hazards.area_class(index,point(now,2,0)),"water")
                self.assertEqual(geom.status(root,now)["counts"]["areas"],8)
                self.assertEqual(geom.status(root,now)["states"]["areas"],"ready")

    def test_full_size_dense_provider_responses_exceed_old_total_limits(self):
        # Four legitimate responses, each below provider limits, together
        # exceed both of the original aggregate limits.
        responses=[]
        for part in range(4):
            items=[]
            for i in range(1000):
                x=(i%40)*30+(3000 if part%2 else -3000)
                y=(i//40)*30+(3000 if part//2 else -3000)
                ring=[coord(x+4*math.cos(j*math.tau/24),y+4*math.sin(j*math.tau/24)) for j in range(24)]
                ring.append(ring[0])
                items.append({"type":"way","tags":{"natural":"water"},
                              "geometry":[{"lat":lat,"lon":lon} for lat,lon in ring]})
            payload=json.dumps({"elements":items}).encode()
            self.assertLess(len(payload),geom.MAX_BYTES)
            responses.append(io.BytesIO(payload))
        with patch.object(geom,"urlopen",side_effect=responses) as fetch:
            rows=geom.download(BBOX,"areas")
            self.assertEqual(fetch.call_count,4)
        self.assertEqual(len(rows),4000)
        self.assertEqual(sum(len(r["points"]) for r in rows),100000)
        self.assertGreater(len(rows),geom.MAX_FEATURES)
        self.assertGreater(sum(len(r["points"]) for r in rows),geom.MAX_VERTICES)

    def test_combined_area_limit_rejects_all_parts(self):
        # Four-way aggregate guard remains a backstop, even if a future
        # source accidentally returns more than the per-part contract.
        rows=[rectangle("Mapped water",x,-10,x+5,10) for x in range(0,260,20)]
        with patch.object(geom,"_download_part",side_effect=[rows[:3],rows[3:6],rows[6:9],rows[9:]]),patch.object(geom,"MAX_FEATURES",3):
            with self.assertRaisesRegex(geom.GeometryError,"Combined map geometry"):
                geom.download(BBOX,"areas")
        with patch.object(geom,"MAX_FEATURES",3),patch.object(geom,"MAX_VERTICES",20),patch.object(geom,"MAX_BYTES",1000):
            self.assertEqual(geom.cache_limits("structures"),(3,20,1000))
            self.assertEqual(geom.cache_limits("areas"),(12,80,4000))
            # The provider response limits still apply individually.
            with self.assertRaisesRegex(geom.GeometryError,"response exceeds feature limit"):
                geom.parse(json.dumps({"elements":[{}]*4}),BBOX,"areas")

    def test_map_cache_separate_pause_expiry_and_retries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); now=1800000000
            points=[shape("Bridge pier",[(0,0)])]
            areas=[rectangle("Mapped land use",-500,-500,500,500)]
            with patch.object(geom,"home_region",return_value=BBOX),patch.object(geom.time,"time",return_value=now), \
                    patch.object(geom,"download",side_effect=[points,areas]) as download, \
                    patch.object(geom.threading,"Thread") as thread,patch.dict(geom._attempts,{},clear=True):
                zones.configure(root,True)
                geom.schedule(root)
                self.assertEqual(thread.call_count,1)
                thread.call_args.kwargs["target"]()
                self.assertEqual(download.call_count,2)
                self.assertEqual(set(geom.active(root,now)),{"structures","areas"})
                self.assertEqual(geom.status(root,now)["counts"],{"structures":1,"areas":1})
                geom.schedule(root,force=True)
                self.assertEqual(thread.call_count,1)
                zones.configure(root,False)
                self.assertFalse(geom.active(root,now))
                self.assertTrue(geom.path_for(root,"structures").exists())
                zones.configure(root,True)
                self.assertFalse(geom.active(root,now+geom.MAX_AGE+1))
                with patch.object(geom,"home_region",return_value=[52,4,53,5]):
                    self.assertFalse(geom.active(root,now))

    def test_real_offsets_only_not_illustrative(self):
        raw={"mmsi":ID,"shipname":"TEST","lat":LAT,"lon":LON,"shiptype":70,"speed":8,"cog":90,
             "heading":90,"validated":1,"last_signal":10,"to_bow":30,"to_stern":10,"to_port":4,"to_starboard":4}
        obs=anomaly.motion_observations([raw],100,navigation=True)
        self.assertEqual(obs[ID][8],(30,10,4,4))
        for changed in (dict(raw,heading=511),dict(raw,to_bow=-1),dict(raw,to_port=0,to_starboard=0)):
            self.assertIsNone(anomaly.motion_observations([changed],100,navigation=True)[ID][8])
        p=point(100,0,0,heading=90,dims=(30,10,4,4))
        pier=shape("Bridge pier",[(32,0)])
        self.assertAlmostEqual(geom.object_gap(pier,p),2,delta=.1)
        self.assertAlmostEqual(geom.object_gap(pier,p[:8]),32,delta=.1)

class HazardDetectionTests(unittest.TestCase):
    def test_persistent_circles_and_erratic_not_single_turn(self):
        circles=[]
        for i in range(13):
            angle=math.radians(i*60)
            circles.append(point(100+i*60,100*math.sin(angle),100*math.cos(angle),3.3,(90+i*60)%360))
        checks,_=evaluate(circles)
        self.assertEqual(checks["ais_persistent_turn"]["state"],"bad")
        self.assertIn("Two coherent near-return",checks["ais_persistent_turn"]["local_vessels"][0]["measurement"])
        self.assertNotEqual(evaluate(circles[:7])[0]["ais_persistent_turn"]["state"],"bad")
        # A bad reception jump or missing COG cannot confirm a second loop.
        bad=list(circles);bad[6]=point(460,20000,20000,3.3,90)
        self.assertNotEqual(evaluate(bad)[0]["ais_persistent_turn"]["state"],"bad")
        zigzag=[];x=y=0
        for i,course in enumerate((0,90,0,90,0,90)):
            zigzag.append(point(100+60*i,x,y,8,course))
            x+=200*math.sin(math.radians(course));y+=200*math.cos(math.radians(course))
        self.assertEqual(evaluate(zigzag)[0]["ais_erratic_course"]["state"],"bad")
        self.assertNotEqual(evaluate(zigzag[:4])[0]["ais_erratic_course"]["state"],"bad")
        straight=[point(100+i*60,i*200,0,8,90) for i in range(13)]
        self.assertEqual(evaluate(straight)[0]["ais_persistent_turn"]["state"],"ok")
        self.assertEqual(evaluate(straight)[0]["ais_erratic_course"]["state"],"ok")

    def test_amphibious_land_water_and_unknown_policy(self):
        land=geom.Index([rectangle("Mapped land use",-1000,-1000,1000,1000)])
        water=geom.Index([rectangle("Mapped water",-1000,-1000,1000,1000)])
        both=geom.Index([rectangle("Mapped land use",-1000,-1000,1000,1000),
                         rectangle("Mapped water",50,-1000,1000,1000)])
        def run_course(rows,areas):
            history={}
            for report in rows:
                check,history=anomaly.navigation_checks(history,{ID:report},report[0],areas=areas)
            return check["ais_course"]
        def run_motion(rows,areas):
            previous,pending={},{}
            for report in rows:
                check,previous,pending=anomaly.motion_check(previous,pending,{ID:report},report[0],areas=areas)
            return check
        def run_land(rows,areas):
            return evaluate(rows,{"areas":areas})[0]["ais_land_track"]
        # Three real ground legs and reported turn (not an invented position).
        turn=[point(100,-200,-200,8,0,profile="amphibious"),
              point(160,-200,0,8,90,profile="amphibious"),
              point(220,0,0,8,90,profile="amphibious")]
        transition=[point(100,-200,-200,8,0,profile="amphibious"),
                    point(160,-200,0,8,90,profile="amphibious"),
                    point(220,100,0,8,90,profile="amphibious")]
        self.assertEqual(run_course(turn,land)["state"],"ok")
        self.assertEqual(run_course(turn,land)["manoeuvre_counts"]["amphibious_land"],1)
        self.assertEqual(run_course(transition,both)["manoeuvre_counts"]["amphibious_transition"],1)
        for areas in (water,None):
            course=run_course(turn,areas)
            self.assertEqual(course["state"],"ok")
            self.assertEqual(course["manoeuvre_counts"]["amphibious_course_change"],1)
            self.assertEqual(course["manoeuvre_counts"]["amphibious_transition"],0)
        self.assertEqual(run_land(turn,land)["state"],"ok")
        self.assertEqual(run_land(turn,land)["manoeuvre_counts"]["amphibious_land"],1)
        self.assertEqual(run_land(transition,both)["manoeuvre_counts"]["amphibious_transition"],1)
        cargo=[(*p[:7],"cargo",p[8]) for p in turn]
        self.assertEqual(run_land(cargo,land)["state"],"bad")
        self.assertEqual(run_course(cargo,land)["state"],"bad")
        taxi=stop(profile="amphibious")
        self.assertEqual(run_motion(taxi,land)["state"],"ok")
        self.assertEqual(run_motion(taxi,land)["manoeuvre_counts"]["amphibious_land"],1)
        for areas in (water,None):
            motion=run_motion(taxi,areas)
            self.assertEqual(motion["state"],"ok")
            self.assertEqual(motion["manoeuvre_counts"]["amphibious_speed_drop"],1)
            self.assertEqual(motion["manoeuvre_counts"]["amphibious_transition"],0)
        # A confirmed road-to-water transition retains its geographic label;
        # unknown geometry provides profile context only.
        ramp=geom.Index([rectangle("Mapped land use",-1000,-1000,1000,1000),
                         rectangle("Mapped water",-1000,-1000,-140,1000)])
        self.assertEqual(run_motion(taxi,ramp)["manoeuvre_counts"]["amphibious_transition"],1)
        class BrokenIndex:
            def near(self,*args):
                raise OSError("map unavailable")
        self.assertEqual(run_motion(taxi,BrokenIndex())["manoeuvre_counts"]["amphibious_speed_drop"],1)
        self.assertEqual(run_course(turn,BrokenIndex())["manoeuvre_counts"]["amphibious_course_change"],1)
        # No class exception for inconsistent position-implied movement.
        rows=[point(100,0,0,8,90,profile="amphibious"),
              point(160,4000,0,8,90,profile="amphibious"),
              point(220,8000,0,8,90,profile="amphibious")]
        checks,history={},{}
        for report in rows:
            checks,history=anomaly.navigation_checks(history,{ID:report},report[0],areas=land)
        self.assertEqual(checks["ais_consistency"]["state"],"bad")
        # A preceding isolated turn cannot mask an independently confirmed
        # position jump in the same retained observation window.
        history={}
        for report in turn+[point(280,4000,0,8,90,profile="amphibious"),
                            point(340,8000,0,8,90,profile="amphibious")]:
            checks,history=anomaly.navigation_checks(history,{ID:report},report[0])
        self.assertEqual(checks["ais_consistency"]["state"],"bad")
        self.assertEqual(checks["ais_course"]["state"],"bad")
        # A map-water veto must not be bypassed by overlapping land.
        overlap=geom.Index([rectangle("Mapped land use",-1000,-1000,1000,1000),
                            rectangle("Mapped water",-1000,-1000,1000,1000)])
        self.assertEqual(run_motion(taxi,overlap)["manoeuvre_counts"]["amphibious_speed_drop"],1)
        self.assertEqual(run_course(turn,overlap)["manoeuvre_counts"]["amphibious_course_change"],1)
        self.assertEqual(evaluate(taxi,{"areas":water,"structures":geom.Index([shape("Bridge pier",[(5,0)])])})[0]["ais_structure_contact"]["state"],"bad")
        self.assertEqual(evaluate(taxi,{"areas":water},other=stop("PEER",east=False,offset=15))[0]["ais_vessel_contact"]["state"],"bad")

    def test_amphibious_fleet_without_map_and_conflicting_identity(self):
        # Reproduce the 27 Dec SPLASH TOURS 3 reported COG/SOG sequence
        # using synthetic, plausible ground positions (not the operator track).
        fleet=(("244690547","SPLASHTOURS 1"),("244750342","FLOATING DUTCHMAN"),
               ("244005089","SPLASH TOURS 3"))
        turn=[point(100,0,0,7.2,200.8),point(160,-65,-150,7.5,303.7),
              point(226,-220,-55,4.1,299.7)]
        def observe(ident,name,p,**extra):
            raw=dict(mmsi=ident,shipname=name,lat=p[3],lon=p[4],speed=p[1],cog=p[2],
                     shiptype=60,validated=1,last_signal=0,**extra)
            return anomaly.motion_observations([raw],p[0],navigation=True)
        for ident,name in fleet:
            with self.subTest(ident=ident):
                history={}
                for p in turn:
                    obs=observe(ident,name,p)
                    self.assertEqual(obs[ident][7],"amphibious")
                    checks,history=anomaly.navigation_checks(history,obs,p[0])
                course=checks["ais_course"]
                self.assertEqual(course["state"],"ok")
                self.assertEqual(course["manoeuvre_counts"]["amphibious_course_change"],1)
                self.assertEqual(course["manoeuvre_examples"][0]["service_type"],"Amphibious vehicle")
                self.assertEqual(checks["ais_consistency"]["state"],"ok")
                previous,pending={},{}
                for p in stop():
                    obs=observe(ident,name,p)
                    check,previous,pending=anomaly.motion_check(previous,pending,obs,p[0])
                self.assertEqual(check["state"],"ok")
                self.assertEqual(check["manoeuvre_counts"]["amphibious_speed_drop"],1)
        # A similar name or a conflicting reported callsign must not grant
        # the profile, nor can a mixed-profile report sequence inherit it.
        for ident,name,conflict_at,extra in (
                ("244123456","SPLASH TOURS 3",None,{}),
                ("244005089","SPLASH TOURS 3",1,{"callsign":"WRONG"}),
                ("244005089","OTHER",None,{})):
            with self.subTest(ident=ident,name=name,conflict_at=conflict_at):
                history={}
                for i,p in enumerate(turn):
                    obs=observe(ident,name,p,**(extra if i==conflict_at else {}))
                    checks,history=anomaly.navigation_checks(history,obs,p[0])
                self.assertEqual(checks["ais_course"]["state"],"bad")
                self.assertEqual(checks["ais_course"]["manoeuvre_counts"]["amphibious_course_change"],0)
                previous,pending={},{}
                for i,p in enumerate(stop()):
                    obs=observe(ident,name,p,**(extra if i==conflict_at else {}))
                    check,previous,pending=anomaly.motion_check(previous,pending,obs,p[0])
                self.assertEqual(check["state"],"bad")

    def test_amphibious_unknown_map_keeps_repeated_turn_checks(self):
        circles=[]
        for i in range(13):
            angle=math.radians(i*60)
            circles.append(point(100+i*60,100*math.sin(angle),100*math.cos(angle),3.3,(90+i*60)%360,profile="amphibious"))
        self.assertEqual(evaluate(circles)[0]["ais_persistent_turn"]["state"],"bad")
        zigzag=[];x=y=0
        for i,course in enumerate((0,90,0,90,0,90)):
            zigzag.append(point(100+60*i,x,y,8,course,profile="amphibious"))
            x+=200*math.sin(math.radians(course));y+=200*math.cos(math.radians(course))
        self.assertEqual(evaluate(zigzag)[0]["ais_erratic_course"]["state"],"bad")

    def test_water_taxi_course_information_does_not_disable_hazards(self):
        circles=[]
        for i in range(13):
            angle=math.radians(i*60)
            circles.append(point(100+i*60,100*math.sin(angle),100*math.cos(angle),3.3,(90+i*60)%360,profile="watertaxi"))
        self.assertEqual(evaluate(circles)[0]["ais_persistent_turn"]["state"],"bad")
        zigzag=[];x=y=0
        for i,course in enumerate((0,90,0,90,0,90)):
            zigzag.append(point(100+60*i,x,y,8,course,profile="watertaxi"))
            x+=200*math.sin(math.radians(course));y+=200*math.cos(math.radians(course))
        self.assertEqual(evaluate(zigzag)[0]["ais_erratic_course"]["state"],"bad")
        land=rectangle("Mapped land use",-500,-500,500,500)
        rows=[point(100+i*60,-200+i*200,0,profile="watertaxi") for i in range(3)]
        self.assertEqual(evaluate(rows,{"areas":geom.Index([land])})[0]["ais_land_track"]["state"],"bad")
        taxi=stop(profile="watertaxi")
        # The speed-drop observer can classify this same stable stop as
        # information, without bypassing independently corroborated hazards.
        previous,pending={},{}
        for report in taxi:
            motion,previous,pending=anomaly.motion_check(previous,pending,{ID:report},report[0])
        self.assertEqual(motion["state"],"ok")
        self.assertEqual(motion["manoeuvre_counts"]["water_taxi_stop"],1)
        self.assertEqual(evaluate(taxi,{"structures":geom.Index([shape("Bridge pier",[(5,0)])])})[0]["ais_structure_contact"]["state"],"bad")
        self.assertEqual(evaluate(taxi,other=stop("PEER",east=False,offset=15))[0]["ais_vessel_contact"]["state"],"bad")
        # A change in the static AIS profile also prevents the stable
        # water-taxi stop label, without turning off the hazard observer.
        mixed=taxi[:-1]+[(*taxi[-1][:7],"passenger",taxi[-1][8])]
        previous,pending={},{}
        for report in mixed:
            motion,previous,pending=anomaly.motion_check(previous,pending,{ID:report},report[0])
        self.assertEqual(motion["state"],"ok")
        self.assertEqual(motion["manoeuvre_counts"]["water_taxi_speed_drop"],1)
        self.assertEqual(evaluate(mixed,{"structures":geom.Index([shape("Bridge pier",[(5,0)])])})[0]["ais_structure_contact"]["state"],"bad")
        self.assertEqual(evaluate(mixed,other=stop("PEER",east=False,offset=15))[0]["ais_vessel_contact"]["state"],"bad")

    def test_crossing_ferry_context_does_not_disable_independent_hazards(self):
        ferry=[(*p,True) for p in stop("BLANKENBURG",profile="ferry")]
        terminal=zones.Context([{"kind":"Ferry terminal","name":"Landing","lat":LAT,"lon":LON}])
        previous,pending,nav={},{},{}
        for report in ferry:
            _,nav=anomaly.navigation_checks(nav,{ID:report},report[0])
            motion,previous,pending=anomaly.motion_check(previous,pending,{ID:report},report[0],
                                                         geography=terminal,traffic_history=nav)
        self.assertEqual(motion["state"],"ok")
        self.assertEqual(motion["manoeuvre_counts"]["ferry_berth_stop"],1)
        # A pier and independently corroborated paired stop remain warnings,
        # even when the ferry stop itself has an informational classification.
        self.assertEqual(evaluate(ferry,{"structures":geom.Index([shape("Bridge pier",[(5,0)])])},geography=terminal)[0]["ais_structure_contact"]["state"],"bad")
        self.assertEqual(evaluate(ferry,other=stop("PEER",east=False,offset=15),geography=terminal)[0]["ais_vessel_contact"]["state"],"bad")
        zigzag=[];x=y=0
        for i,course in enumerate((0,90,0,90,0,90)):
            zigzag.append((*point(100+60*i,x,y,8,course,profile="ferry"),True))
            x+=200*math.sin(math.radians(course));y+=200*math.cos(math.radians(course))
        self.assertEqual(evaluate(zigzag)[0]["ais_erratic_course"]["state"],"bad")
        land=rectangle("Mapped land use",-500,-500,500,500)
        rows=[(*point(100+i*60,-200+i*200,0,profile="ferry"),True) for i in range(3)]
        self.assertEqual(evaluate(rows,{"areas":geom.Index([land])})[0]["ais_land_track"]["state"],"bad")

    def test_mapped_waterway_turn_is_context_without_operator_approval(self):
        # Cargo approach along the eastward arm, then northward around a
        # mapped bank. Synthetic positions, not a reconstruction of POOLSTER.
        water=shape("Mapped water",[(-300,-80),(80,-80),(80,300),(-80,300),(-80,80),(-300,80),(-300,-80)])
        land=rectangle("Mapped land use",80,-200,300,200)
        rows=[point(100,-170,0,6.1,90),point(160,0,0,5.1,0),point(220,0,160,5.3,0)]
        def run(sequence,areas,structures=None):
            h={}
            for p in sequence:
                checks,h=anomaly.navigation_checks(h,{ID:p},p[0],areas=areas,**({"structures":structures} if structures else {}))
            return checks
        def index(*shapes):return geom.Index(list(shapes))
        good=run(rows,index(water,land))
        self.assertEqual(good["ais_course"]["state"],"ok")
        self.assertEqual(good["ais_course"]["manoeuvre_counts"]["mapped_waterway_turn"],1)
        self.assertEqual(good["ais_course"]["manoeuvre_examples"][0]["classification"],"mapped_waterway_turn")
        # A corroborated quay at the same water edge can substitute for
        # explicit mapped land; a polygon edge alone is ambiguous.
        quay=shape("Quay",[(80,-75),(80,200)])
        self.assertEqual(run(rows,index(water),index(quay))["ais_course"]["manoeuvre_counts"]["mapped_waterway_turn"],1)
        for bad in (None,index(water),index(land),index(rectangle("Mapped water",-300,-300,300,300),land)):
            self.assertEqual(run(rows,bad)["ais_course"]["state"],"bad")
        self.assertIsNone(hazards.mapped_waterway_turn(*rows,index(water,land),budget=hazards.WorkBudget(1)))
        # No downgrade for contradictory COG, a U-turn or a leg outside water.
        for invalid in (
            rows[:2]+[point(220,160,0,5.3,0)],
            rows[:1]+[point(160,0,0,5.1,270),point(220,-160,0,5.3,270)],
            rows[:2]+[point(220,0,360,5.3,0)],
            [point(100,-170,0,15,90),*rows[1:]]
        ):
            self.assertEqual(run(invalid,index(water,land))["ais_course"]["state"],"bad")
        # An independent AIS inconsistency must promote the course warning.
        conflict=rows+[point(280,30000,0,5,90),point(340,60000,0,5,90)]
        checks=run(conflict,index(water,land))
        self.assertEqual(checks["ais_course"]["state"],"bad")
        self.assertEqual(checks["ais_consistency"]["state"],"bad")
        # Same normal turn does not alter independent danger detection.
        ferry=[*rows,point(280,0,380,5.3,0),point(340,0,540,5.3,0),point(400,0,700,5.3,0)]
        mapped_land=rectangle("Mapped land use",-70,300,150,1000)
        self.assertEqual(evaluate(ferry,{"areas":index(water,land,mapped_land)})[0]["ais_land_track"]["state"],"bad")

    def test_mapped_turning_location_supports_reversal_without_generic_exemption(self):
        rows=[point(100,-170,0,6.1,90),point(160,0,0,5.1,270),point(220,-160,25,5.3,270)]
        water=geom.Index([rectangle("Mapped water",-500,-500,500,500)])
        def geography(kind,offset=0):
            lat,lon=coord(offset,0)
            return zones.Context([{"lat":lat,"lon":lon,"kind":kind,"name":"Example"}])
        def run(sequence,areas,geo=None):
            h={}
            for p in sequence:
                checks,h=anomaly.navigation_checks(h,{ID:p},p[0],areas=areas,geography=geo)
            return checks
        for kind in ("Turning point","Turning basin"):
            checks=run(rows,water,geography(kind))
            self.assertEqual(checks["ais_course"]["state"],"ok")
            self.assertEqual(checks["ais_course"]["manoeuvre_counts"]["mapped_waterway_turn"],1)
            self.assertIn("near mapped "+kind.lower(),checks["ais_course"]["manoeuvre_examples"][0]["measurement"])
        for geo in (None,geography("Dock"),geography("Turning basin",400)):
            self.assertEqual(run(rows,water,geo)["ais_course"]["state"],"bad")
        explicit=geography("Turning basin")
        self.assertEqual(run(rows,None,explicit)["ais_course"]["state"],"bad")
        self.assertEqual(run(rows,geom.Index([rectangle("Mapped water",-80,-80,80,80)]),explicit)["ais_course"]["state"],"bad")
        contradictory=rows[:2]+[point(220,160,0,5.3,270)]
        self.assertEqual(run(contradictory,water,explicit)["ais_course"]["state"],"bad")
        self.assertIsNone(hazards.mapped_waterway_turn(*rows,water,budget=hazards.WorkBudget(1),geography=explicit))
        conflict=rows+[point(280,30000,0,5,90),point(340,60000,0,5,90)]
        check=run(conflict,water,explicit)
        self.assertEqual(check["ais_course"]["state"],"bad")
        self.assertEqual(check["ais_consistency"]["state"],"bad")

    def test_land_observed_positions_not_interpolated_crossing(self):
        land=rectangle("Mapped land use",-500,-500,500,500)
        rows=[point(100+i*60,-200+i*200,0) for i in range(3)]
        maps={"areas":geom.Index([land])}
        checks,_=evaluate(rows,maps)
        self.assertEqual(checks["ais_land_track"]["state"],"bad")
        self.assertEqual(evaluate(rows,{})[0]["ais_land_track"]["state"],"unknown")
        conflict={"areas":geom.Index([land,rectangle("Mapped water",-50,-50,50,50)])}
        self.assertNotEqual(evaluate(rows,conflict)[0]["ais_land_track"]["state"],"bad")
        crossed=[point(100+i*60,-600+i*600,0,20) for i in range(3)]
        self.assertNotEqual(evaluate(crossed,maps)[0]["ais_land_track"]["state"],"bad")
        # Cached points and teleport-like coordinates are not corroboration.
        self.assertNotEqual(evaluate([rows[0],rows[0],rows[0]],maps)[0]["ais_land_track"]["state"],"bad")
        jumped=[rows[0],point(160,0,490,3,90),rows[2]]
        self.assertNotEqual(evaluate(jumped,maps)[0]["ais_land_track"]["state"],"bad")

    def test_budget_and_disabled_map_are_not_normal_observations(self):
        rows=[point(100+i*60,-200+i*200,0) for i in range(3)]
        maps={"areas":geom.Index([rectangle("Mapped land use",-500,-500,500,500)])}
        with patch.object(hazards,"MAP_AREA_WORK",0):
            check=evaluate(rows,maps)[0]["ais_land_track"]
        self.assertEqual(check["state"],"hold")
        self.assertEqual(anomaly.check_presentation("ais_land_track",
            {"state":"unknown","detail":"Optional hazard geometry is disabled or paused"},{}, "monitoring"),"standby")

    def test_structures_perpendicular_approach_and_confirmed_stop(self):
        rows=stop()
        for row in (shape("Bridge pier",[(5,0)]),
                    shape("Quay",[(5,-100),(5,100)]),
                    rectangle("Lock boundary",-1000,-100,5,100),
                    shape("Lock gate",[(5,-100),(5,100)])):
            maps={"structures":geom.Index([row])}
            with self.subTest(kind=row["kind"]):
                checks,_=evaluate(rows,maps)
                self.assertEqual(checks["ais_structure_contact"]["state"],"bad")
                self.assertIn(row["kind"].lower(),checks["ais_structure_contact"]["local_vessels"][0]["measurement"])
                self.assertNotEqual(evaluate(rows[:-1],maps)[0]["ais_structure_contact"]["state"],"bad")
        parallel={"structures":geom.Index([shape("Quay",[(-500,5),(100,5)])])}
        self.assertNotEqual(evaluate(rows,parallel)[0]["ais_structure_contact"]["state"],"bad")
        far={"structures":geom.Index([shape("Bridge pier",[(150,0)])])}
        self.assertNotEqual(evaluate(rows,far)[0]["ais_structure_contact"]["state"],"bad")
        self.assertEqual(evaluate(rows,{})[0]["ais_structure_contact"]["state"],"unknown")
        self.assertNotEqual(evaluate(stop(speed=4),{"structures":geom.Index([shape("Bridge pier",[(5,0)])])})[0]["ais_structure_contact"]["state"],"bad")
        # Reliable true-heading antenna offsets expand evidence to the bow;
        # neither a guessed centre nor a model size is substituted.
        maps={"structures":geom.Index([shape("Bridge pier",[(32,0)])])}
        self.assertNotEqual(evaluate(rows,maps)[0]["ais_structure_contact"]["state"],"bad")
        self.assertEqual(evaluate(stop(dims=(30,10,4,4)),maps)[0]["ais_structure_contact"]["state"],"bad")

    def test_shoreline_stop_not_grounding_and_terminal_context(self):
        rows=stop(speed=9)
        maps={"areas":geom.Index([rectangle("Mapped water",-1000,-200,5,200)])}
        check=evaluate(rows,maps)[0]["ais_structure_contact"]
        self.assertEqual(check["state"],"bad")
        self.assertIn("shoreline stop",check["local_vessels"][0]["measurement"])
        terminal=zones.Context([{"kind":"Ferry terminal","name":"TERMINAL","lat":LAT,"lon":LON}])
        self.assertNotEqual(evaluate(rows,maps,geography=terminal)[0]["ais_structure_contact"]["state"],"bad")

    def test_pair_requires_two_converging_tracks_and_simultaneous_stops(self):
        left=stop("LEFT",east=True,offset=-5)
        right=stop("RIGHT",east=False,offset=5)
        check=evaluate(left,other=right)[0]["ais_vessel_contact"]
        self.assertEqual(check["state"],"bad")
        self.assertEqual({v["mmsi"] for v in check["local_vessels"]},{ID,OTHER})
        self.assertNotEqual(evaluate(left)[0]["ais_vessel_contact"]["state"],"bad")
        self.assertNotEqual(evaluate(left,other=stop("PARALLEL",east=True,offset=5))[0]["ais_vessel_contact"]["state"],"bad")
        self.assertNotEqual(evaluate(left,other=stop("LATE",east=False,offset=5,t=131))[0]["ais_vessel_contact"]["state"],"bad")
        self.assertNotEqual(evaluate(left,other=stop("FAR",east=False,offset=200))[0]["ais_vessel_contact"]["state"],"bad")
        self.assertNotEqual(evaluate(left[:-1],other=right[:-1])[0]["ais_vessel_contact"]["state"],"bad")

    def test_monitor_alert_replay_voice_private_and_rollback_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); monitor=anomaly.Monitor(root)
            zones.configure(root,True)
            items=stop()
            maps={"structures":geom.Index([shape("Bridge pier",[(5,0)])])}
            with patch.object(geom,"active",return_value=maps),patch.object(anomaly,"collect",side_effect=[
                    {"_navigation_observations":{ID:p},"_motion_observations":{ID:p}} for p in items]):
                for p in items:
                    monitor.tick(lambda:True,now=p[0])
            data=monitor.snapshot()
            event=next(e for e in data["active"] if e["rule"]=="ais_structure_contact")
            self.assertEqual(event["local_vessels"][0]["mmsi"],ID)
            self.assertEqual(anomaly.load(root)["active"]["ais_structure_contact"],event)
            self.assertNotIn(ID,str(anomaly.model_evidence(data)))
            self.assertNotIn(ID,str(anomaly.memory.snapshot(root)))
            published=json.loads((root/anomaly.SOURCE).read_text())
            self.assertNotIn("ais_structure_contact",published["active"])
            self.assertIn("ais_structure_contact",published[anomaly.HAZARD_EXTENSION]["active"])
            self.assertTrue(all(e["rule"] not in hazards.RULES for e in published["history"]))
            # Simulate previous release rewriting its normal top-level state.
            published["mqtt"]=True
            (root/anomaly.SOURCE).write_text(json.dumps(published))
            restored=anomaly.load(root)
            self.assertTrue(restored["mqtt"])
            self.assertIn("ais_structure_contact",restored["active"])
            with patch.object(anomaly,"instance",return_value=monitor):
                feed=anomaly.feed_snapshot(root,"maritime",now=340)
            self.assertTrue(any(r["rule"]=="ais_structure_contact" and r["local_vessels"] for r in feed["entries"]))
            self.assertTrue(voice.named_phrase(event,"nl"))
            events=voice.snapshot(root,data,{"ais":True},now=340)["events"]
            self.assertTrue(any(e["code"]=="ais_structure_contact_opened" for e in events))
            self.assertIn("ais_structure_contact_cleared",voice.phrases("nl"))
            with self.assertRaises(ValueError):
                monitor.normal_manoeuvre("ais_structure_contact",event["id"],0,now=341)
