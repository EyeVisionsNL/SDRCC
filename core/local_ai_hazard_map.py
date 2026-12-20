"""Optional, bounded local OSM geometry for retrospective AIS observations.

No water/land complement, no bridge deck as a pier, no inferred lock state,
no navigation chart or depth data. Only rounded region sent to providers.
"""
from array import array
from collections import deque
from functools import lru_cache
from itertools import chain
import json
import logging
import math
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from core import local_ai_zones as zones

GROUPS = {
    "structures": (
        ('node["bridge:support"="pier"]', "Bridge pier"),
        ('way["bridge:support"="pier"]', "Bridge pier"),
        ('way["man_made"="quay"]', "Quay"),
        ('way["natural"="water"]["water"="lock"]', "Lock boundary"),
        ('way["waterway"="lock_gate"]', "Lock gate"),
    ),
    "areas": (
        ('way["landuse"~"^(residential|industrial|commercial|retail)$"]', "Mapped land use"),
        ('way["natural"="water"]', "Mapped water"),
    ),
}
MAX_FEATURES = 3000
MAX_VERTICES = 80000
MAX_VERTICES_PER = 2000
MAX_BYTES = 5_000_000
AREA_PARTS = 4
# Four roots, up to two extra levels (64 leaves / 84 possible parts).
AREA_SPLIT_LIMIT = 20
AREA_NODE_LIMIT = 84
# Bound work on a dense tile even if several subdivisions are necessary.
# Each part tries at most two configured providers; checkpoints survive the cap.
MAX_NEW_PART_REQUESTS = 12
PART_JOB_BYTES = 8192
PART_JOB_AGE = 7 * 86400
MAX_AGE = 30 * 86400
REFRESH = 7 * 86400
RETRY = 3600
METRES = 111195.0
GRID = 100
LOG = logging.getLogger(__name__)


class GeometryError(ValueError):
    """Fixed, safe diagnostic text (never a raw response or coordinates)."""


class ProviderFailures(GeometryError):
    """Preserve each provider's sanitized error, not just the last fallback."""

    def __init__(self, failures):
        self.failures=tuple(failures)
        super().__init__("; ".join(f"{host}: {reason}" for host,reason in self.failures))


def cache_limits(group):
    """Limits for a complete cache, not a single provider response."""
    parts=AREA_PARTS if group=="areas" else 1
    return MAX_FEATURES*parts,MAX_VERTICES*parts,MAX_BYTES*parts


def cache_byte_limit(group):
    return cache_limits(group)[2]


def error_reason(exc):
    if isinstance(exc, GeometryError):
        return str(exc)
    if isinstance(exc, HTTPError):
        return f"Map provider returned HTTP {exc.code}"
    if isinstance(exc, TimeoutError) or (isinstance(exc, URLError) and isinstance(exc.reason, TimeoutError)):
        return "Map provider timed out"
    if isinstance(exc, (json.JSONDecodeError,UnicodeDecodeError)):
        return "Invalid map provider response"
    if isinstance(exc, OSError):
        return "Map provider or local cache unavailable"
    return "Invalid map geometry or cache"

_running = set()
_attempts = {}
_errors = {}
_lock = threading.Lock()


def region(home):
    try:
        if not home.get("configured"):
            return None
        lat, lon = float(home["latitude"]), float(home["longitude"])
        if not math.isfinite(lat) or not math.isfinite(lon) or abs(lat)>80 or abs(lon)>179.5:
            return None
        # Rounded 0.05-degree cell, approx. 16 km square. No actual
        # station coordinate or vessel data leaves the station.
        lat = math.floor(lat*20)/20 + .025
        lon = math.floor(lon*20)/20 + .025
        width = .075 / math.cos(math.radians(lat))
        if abs(lon)+width>=180:
            return None
        return [round(lat-.075,3),round(lon-width,3),
                round(lat+.075,3),round(lon+width,3)]
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
        return None


def home_region():
    try:
        return region(zones.config.get_home_position())
    except (OSError,ValueError,TypeError,KeyError):
        return None


def path_for(root, group):
    return root / ("data/state/maritime_hazard_"+group+".json")


def feature_kind(tags, typ, group):
    if group=="structures":
        if typ in ("way","node") and tags.get("bridge:support")=="pier":
            return "Bridge pier"
        if typ=="way":
            if tags.get("man_made")=="quay":
                return "Quay"
            if tags.get("natural")=="water" and tags.get("water")=="lock":
                return "Lock boundary"
            if tags.get("waterway")=="lock_gate":
                return "Lock gate"
    elif typ=="way":
        if tags.get("natural")=="water":
            return "Mapped water"
        if tags.get("landuse") in ("residential","industrial","commercial","retail"):
            return "Mapped land use"
    return None


def valid_feature(row, bbox, group):
    if not isinstance(row,dict) or row.get("kind") not in {k for _,k in GROUPS[group]}:
        return None
    points = row.get("points")
    if not isinstance(points,list) or not 1<=len(points)<=MAX_VERTICES_PER:
        return None
    if not all(isinstance(p,list) and len(p)==2 and zones.valid_point(*p,bbox) for p in points):
        return None  # incomplete/outside rings and long clipped ways are not used
    kind = row["kind"]
    ring = len(points)>=4 and points[0]==points[-1] and len(set(map(tuple,points)))>=3
    if kind in ("Mapped land use","Mapped water","Lock boundary") and not ring:
        return None
    if kind in ("Quay","Lock gate") and (len(points)<2 or len(set(map(tuple,points)))<2):
        return None
    if kind=="Bridge pier" and len(points)>1 and len(set(map(tuple,points)))<2:
        return None
    return {"kind":kind,"points":points,"ring":ring}


def parse(payload,bbox,group):
    obj = json.loads(payload)
    # Overpass can return a JSON error remark without an elements array.
    # Preserve the meaningful error rather than masking it as malformed data.
    if isinstance(obj,dict) and obj.get("remark"):
        if "no such file or directory" in str(obj["remark"]).lower():
            raise GeometryError("Map provider reported missing database files")
        raise GeometryError("Map provider reported incomplete geometry")
    elements = obj.get("elements") if isinstance(obj,dict) else None
    if not isinstance(elements,list):
        raise GeometryError("Invalid map provider response")
    if len(elements)>MAX_FEATURES:
        raise GeometryError("Map response exceeds feature limit")
    rows=[]
    vertices=0
    for item in elements:
        if not isinstance(item,dict) or not isinstance(item.get("tags"),dict):
            continue
        kind = feature_kind(item["tags"],item.get("type"),group)
        if not kind:
            continue
        # Ways require geometry; never substitute their centre or a line
        # connecting missing vertices. Node-only piers are explicitly points.
        if item.get("type")=="node":
            points=[[item.get("lat"),item.get("lon")]]
        else:
            geom=item.get("geometry")
            if not isinstance(geom,list) or not all(isinstance(p,dict) for p in geom):
                continue
            points=[[p.get("lat"),p.get("lon")] for p in geom]
        row=valid_feature({"kind":kind,"points":points},bbox,group)
        if row:
            vertices+=len(row["points"])
            if vertices>MAX_VERTICES:
                raise GeometryError("Map response exceeds vertex limit")
            rows.append(row)
    return rows


def _download_part(query_bbox, validation_bbox, group, providers):
    box=",".join(map(str,query_bbox))
    selectors="".join(f"{selector}({box});" for selector,_ in GROUPS[group])
    query=f"[out:json][timeout:35];({selectors});out geom {MAX_FEATURES+1};"
    failures=[]
    for provider in providers:
        try:
            request=Request(provider,data=urlencode({"data":query}).encode(),
                            headers={"User-Agent":"SDRCC maritime hazard context (github.com/EyeVisionsNL/SDRCC)"})
            with urlopen(request,timeout=45) as response:
                payload=response.read(MAX_BYTES+1)
            if len(payload)>MAX_BYTES:
                raise GeometryError("Map response exceeds byte limit")
            # A server-side error can be an XML/HTML page with HTTP 200.
            # Don't leak raw server paths, headers or returned map coordinates.
            if payload.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"<"):
                if b"no such file or directory" in payload.lower():
                    raise GeometryError("Map provider returned HTML/XML error: missing database files")
                raise GeometryError("Map provider returned HTML/XML instead of JSON")
            # Full ways are requested, not clipped at the subregion boundary.
            return parse(payload,validation_bbox,group)
        except (OSError,ValueError,TypeError,TimeoutError) as exc:
            failures.append((urlsplit(provider).hostname or "Map provider",error_reason(exc)))
    raise ProviderFailures(failures)


def area_parts(bbox):
    south,west,north,east=bbox
    midlat,midlon=round((south+north)/2,6),round((west+east)/2,6)
    return ([south,west,midlat,midlon],[south,midlon,midlat,east],
            [midlat,west,north,midlon],[midlat,midlon,north,east])


def child_indices(index):
    return range(4+index*4,8+index*4)


def area_leaves(bbox, split):
    """Stable numeric IDs preserve schema-1 checkpoint filenames."""
    def walk(index,part):
        if index in split:
            for child,box in zip(child_indices(index),area_parts(part)):
                yield from walk(child,box)
        else:
            yield index,part
    return dict(item for index,part in enumerate(area_parts(bbox)) for item in walk(index,part))


def valid_split(value):
    return (isinstance(value,list) and len(value)<=AREA_SPLIT_LIMIT
            and all(type(i) is int and 0<=i<AREA_SPLIT_LIMIT for i in value)
            and len(set(value))==len(value)
            and all(i<4 or (i-4)//4 in value for i in value))


SIZE_ERRORS=("exceeds feature limit","exceeds vertex limit","exceeds byte limit")


def _failure_reasons(exc):
    if isinstance(exc,ProviderFailures):
        return [reason.lower() for _,reason in exc.failures]
    return [error_reason(exc).lower()]


def should_split(exc):
    # Any provider's resource failure is evidence for subdivision, even
    # when a later fallback sends malformed JSON or a server error page.
    return any(t in reason for reason in _failure_reasons(exc)
               for t in (*SIZE_ERRORS,"timed out","incomplete geometry","http 504"))


def split_in_current_attempt(exc):
    # A size limit is deterministic, not provider load. Try smaller requests
    # now rather than waiting an hour. Other resource/timeout failures honor
    # the scheduled retry; don't multiply requests during rate limiting or
    # service unavailability.
    reasons=_failure_reasons(exc)
    return (any(t in reason for reason in reasons for t in SIZE_ERRORS)
            and not any(t in reason for reason in reasons for t in ("http 429","http 503","timed out","http 504")))


def area_job_path(target):
    return target.with_name(target.stem+".pending.json")


def area_part_path(target,index):
    return target.with_name(target.stem+f".part-{index}.json")


def _revision(target):
    # A replaced complete cache invalidates any abandoned old refresh job.
    try:
        stat=target.stat()
        return [stat.st_ino,stat.st_mtime_ns,stat.st_size]
    except FileNotFoundError:
        return None


def _bounded_json(path,limit):
    with path.open("rb") as handle:
        raw=handle.read(limit+1)
    if len(raw)>limit:
        raise GeometryError("Map checkpoint exceeds local cache limit")
    return json.loads(raw)


def pending_area_job(target,bbox,now=None):
    """Small checkpoint metadata only; never used as active map geometry."""
    if bbox is None:
        return None
    now=time.time() if now is None else now
    try:
        job=_bounded_json(area_job_path(target),PART_JOB_BYTES)
        if (not isinstance(job,dict) or job.get("schema")!=1 or job.get("region")!=list(bbox)
                or job.get("base_revision")!=_revision(target)
                or not isinstance(job.get("id"),str) or len(job["id"])!=32
                or type(job.get("started_epoch")) not in (int,float)
                or not 0<=now-job["started_epoch"]<=PART_JOB_AGE
                or not isinstance(job.get("completed"),list)
                or not valid_split(job.get("split",[]))
                or len(job["completed"])>AREA_NODE_LIMIT
                or any(type(i) is not int or not 0<=i<AREA_NODE_LIMIT for i in job["completed"])
                or not set(job["completed"]).issubset(area_leaves(bbox,job.get("split",[])))):
            return None
        job.setdefault("split",[])
        return job
    except (OSError,ValueError,TypeError):
        return None


def _new_area_job(target,bbox):
    job={"schema":1,"id":uuid4().hex,"region":list(bbox),
         "base_revision":_revision(target),"started_epoch":time.time(),"completed":[],"split":[]}
    zones.atomic_json(area_job_path(target),job)
    return job


def _read_area_part(target,bbox,part,index,job):
    try:
        data=_bounded_json(area_part_path(target,index),MAX_BYTES+PART_JOB_BYTES)
        if (not isinstance(data,dict) or data.get("job")!=job["id"]
                or data.get("region")!=list(bbox) or data.get("part")!=list(part)
                or not isinstance(data.get("features"),list) or len(data["features"])>MAX_FEATURES):
            return None
        rows=[valid_feature(r,bbox,"areas") for r in data["features"]]
        if any(r is None for r in rows) or sum(len(r["points"]) for r in rows)>MAX_VERTICES:
            return None
        return rows
    except (OSError,ValueError,TypeError):
        return None


def _save_area_part(target,bbox,part,index,job,rows):
    data={"job":job["id"],"region":list(bbox),"part":list(part),"features":rows}
    if len(json.dumps(data,allow_nan=False).encode())>MAX_BYTES+PART_JOB_BYTES:
        raise GeometryError("Map checkpoint exceeds local cache limit")
    zones.atomic_json(area_part_path(target,index),data)


def _record_completed(target,job,completed):
    completed=sorted(completed)
    if completed!=job["completed"]:
        job["completed"]=completed
        zones.atomic_json(area_job_path(target),job)


def clear_area_job(target):
    # Call only after atomic publication of a complete area cache.
    for path in [area_job_path(target),*(area_part_path(target,i) for i in range(AREA_NODE_LIMIT))]:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            # The complete cache has a new revision, so stale checkpoints
            # cannot be resumed even if removing one file fails.
            pass


def download(bbox,group,*,target=None,permitted=None):
    providers=(zones.EUROPE_PROVIDER,zones.PROVIDER) if 34<=bbox[0]<=bbox[2]<=72 and -25<=bbox[1]<=bbox[3]<=45 else (zones.PROVIDER,)
    if group!="areas":
        return _download_part(bbox,bbox,group,providers)
    # Only the complete, deduplicated region can be published. Successful
    # subrequests have independent durable staging files and may survive
    # a failed request, service restart or a later retry of this same job.
    parts=area_leaves(bbox,[])
    job=None
    staged={}
    if target is not None:
        job=pending_area_job(target,bbox) or _new_area_job(target,bbox)
        parts=area_leaves(bbox,job["split"])
        for index,part in parts.items():
            cached=_read_area_part(target,bbox,part,index,job)
            if cached is not None:
                staged[index]=cached
        _record_completed(target,job,staged)
    rows=[]
    seen=set()
    vertices=0
    max_features,max_vertices,_=cache_limits(group)
    pending=deque(parts.items())
    new_requests=0
    while pending:
        index,part=pending.popleft()
        if permitted is not None and not permitted():
            raise GeometryError("Map import paused or region changed")
        if index in staged:
            result=staged[index]
        else:
            if job is not None and new_requests>=MAX_NEW_PART_REQUESTS:
                raise GeometryError("Map request budget reached; saved parts resume on next retry")
            new_requests+=1
            try:
                result=_download_part(part,bbox,group,providers)
            except (OSError,ValueError,TypeError,TimeoutError) as exc:
                if job is not None and index<AREA_SPLIT_LIMIT and should_split(exc):
                    # Commit the split before issuing any child request.
                    # Successful siblings and existing checkpoints remain
                    # untouched across interruption or the request budget.
                    job["split"]=sorted(set(job["split"])|{index})
                    zones.atomic_json(area_job_path(target),job)
                    if split_in_current_attempt(exc):
                        LOG.info("Maritime map part %d subdivided: %s",index,error_reason(exc))
                        pending.extendleft(reversed(list(zip(child_indices(index),area_parts(part)))))
                        continue
                    raise GeometryError(error_reason(exc)+"; failed part subdivided for next retry") from exc
                if job is not None and should_split(exc):
                    raise GeometryError(error_reason(exc)+"; maximum subdivision depth reached") from exc
                raise
            if job is not None:
                _save_area_part(target,bbox,part,index,job,result)
                staged[index]=result
                _record_completed(target,job,staged)
        for row in result:
            key=(row["kind"],tuple(map(tuple,row["points"])))
            if key in seen:
                continue
            seen.add(key)
            rows.append(row)
            vertices+=len(row["points"])
            if len(rows)>max_features or vertices>max_vertices:
                raise GeometryError(f"Combined map geometry exceeds local limit ({len(rows)}/{max_features} features, {vertices}/{max_vertices} vertices)")
    return rows


def bounds(points):
    return min(p[0] for p in points),min(p[1] for p in points),max(p[0] for p in points),max(p[1] for p in points)


class PackedPoints:
    """Lossless double-precision coordinates in compact numeric storage.

    Only used in validated in-memory area indexes. On-disk JSON and provider
    limits remain independently bounded; iteration and slicing preserve the
    original vertex sequence for the existing geometry checks.
    """
    __slots__=("_coordinates",)

    def __init__(self,points):
        self._coordinates=array("d",chain.from_iterable(points))

    def __len__(self):
        return len(self._coordinates)//2

    def __iter__(self):
        values=iter(self._coordinates)
        return zip(values,values)

    def __getitem__(self,index):
        size=len(self)
        if isinstance(index,slice):
            return [self[i] for i in range(*index.indices(size))]
        if index<0:
            index+=size
        if not 0<=index<size:
            raise IndexError(index)
        return self._coordinates[2*index],self._coordinates[2*index+1]


class Index:
    """Small geographic grid; only explicit data inside the imported region."""
    def __init__(self, rows, compact=False):
        self.rows=rows
        self.grid={}
        self.large=[]
        for i,row in enumerate(rows):
            south,west,north,east=bounds(row["points"])
            row["bounds"]=(south,west,north,east)
            if compact:
                row["points"]=PackedPoints(row["points"])
            ys=range(math.floor(south*GRID),math.floor(north*GRID)+1)
            xs=range(math.floor(west*GRID),math.floor(east*GRID)+1)
            if len(ys)*len(xs)>256:
                self.large.append(i)
                continue
            for y in ys:
                for x in xs:
                    cell=(y,x)
                    members=self.grid.get(cell)
                    if members is None:
                        members=self.grid[cell]=array("I") if compact else []
                    members.append(i)

    def near(self, point, metres):
        lat,lon=point[3:5]
        if abs(lat)>80 or abs(lon)>179.5:
            return []
        dy=metres/METRES
        dx=dy/math.cos(math.radians(lat))
        ids=set(self.large)
        for y in range(math.floor((lat-dy)*GRID),math.floor((lat+dy)*GRID)+1):
            for x in range(math.floor((lon-dx)*GRID),math.floor((lon+dx)*GRID)+1):
                ids.update(self.grid.get((y,x),()))
        return [self.rows[i] for i in sorted(ids) if
                self.rows[i]["bounds"][0]<=lat+dy and self.rows[i]["bounds"][2]>=lat-dy and
                self.rows[i]["bounds"][1]<=lon+dx and self.rows[i]["bounds"][3]>=lon-dx]


@lru_cache(maxsize=12)
def _read(path,mtime,size,bbox,group):
    try:
        max_features,max_vertices,max_bytes=cache_limits(group)
        if size>max_bytes:
            return None
        with path.open("rb") as f:
            raw=f.read(max_bytes+1)
        if len(raw)>max_bytes:
            return None
        data=json.loads(raw)
        if (not isinstance(data,dict) or data.get("region")!=list(bbox)
                or type(data.get("updated_epoch")) not in (int,float)
                or not 0<data["updated_epoch"]<4102444800
                or not isinstance(data.get("features"),list) or len(data["features"])>max_features):
            return None
        rows=[valid_feature(r,bbox,group) for r in data["features"]]
        if any(r is None for r in rows) or sum(len(r["points"]) for r in rows)>max_vertices:
            return None
        return data["updated_epoch"],Index(rows,compact=group=="areas")
    except (OSError,ValueError,TypeError,KeyError):
        return None


def saved(root,bbox,group):
    if bbox is None:
        return None
    path=path_for(root,group)
    try:
        stat=path.stat()
        return _read(path,stat.st_mtime_ns,stat.st_size,tuple(bbox),group)
    except OSError:
        return None


def active(root,now):
    if zones.settings(root).get("enabled") is not True:
        return {}
    bbox=home_region()
    output={}
    for group in GROUPS:
        item=saved(root,bbox,group)
        if item and 0<=now-item[0]<=MAX_AGE:
            output[group]=item[1]
    return output


def schedule(root, force=False):
    """Existing map opt-in; geometry failure cannot break the point import."""
    if zones.settings(root).get("enabled") is not True:
        return
    bbox=home_region()
    if bbox is None:
        return
    now=time.time()
    with _lock:
        if zones.settings(root).get("enabled") is not True or root in _running or now-_attempts.get(root,0)<RETRY:
            return
        due=[]
        for group in GROUPS:
            item=saved(root,bbox,group)
            pending=group=="areas" and pending_area_job(path_for(root,group),bbox,now) is not None
            if force or pending or not item or not 0<=now-item[0]<REFRESH:
                due.append(group)
        if not due:
            return
        _running.add(root)
        _attempts[root]=now
    def worker():
        try:
            for group in due:
                if zones.settings(root).get("enabled") is not True or home_region()!=bbox:
                    break
                try:
                    target=path_for(root,group)
                    allowed=lambda: zones.settings(root).get("enabled") is True and home_region()==bbox
                    rows=download(bbox,group,target=target,permitted=allowed) if group=="areas" else download(bbox,group)
                    data={"region":bbox,"updated_epoch":time.time(),"features":rows}
                    if len(json.dumps(data,allow_nan=False).encode())>cache_byte_limit(group):
                        raise GeometryError("Combined map geometry exceeds local cache limit")
                    if allowed():
                        zones.atomic_json(target,data)
                        if group=="areas":
                            clear_area_job(target)
                    with _lock:
                        _errors.pop((root,group),None)
                except (OSError,ValueError,TypeError,TimeoutError) as exc:
                    reason=error_reason(exc)
                    LOG.warning("Maritime hazard map %s: %s",group,reason)
                    with _lock:
                        _errors[(root,group)]=reason
        finally:
            with _lock:
                _running.discard(root)
    threading.Thread(target=worker,daemon=True,name="sdrcc-maritime-hazard-map").start()


def status(root,now=None):
    now=time.time() if now is None else now
    enabled=zones.settings(root).get("enabled") is True
    bbox=home_region()
    counts={}
    states={}
    with _lock:
        running=root in _running
        retry=max(0,math.ceil(_attempts.get(root,0)+RETRY-now))
        errors={g:_errors.get((root,g),"") for g in GROUPS}
    job=pending_area_job(path_for(root,"areas"),bbox,now) if enabled else None
    for group in GROUPS:
        item=saved(root,bbox,group)
        usable=bool(item and 0<=now-item[0]<=MAX_AGE)
        counts[group]=len(item[1].rows) if usable and enabled else 0
        states[group]="off" if not enabled else "no_home" if bbox is None else "updating" if running else "ready" if usable else "failed" if errors[group] else "waiting"
        if usable and enabled and errors[group] and not running:
            states[group]="cached; refresh failed"
        elif usable and group=="areas" and job and not running:
            states[group]="cached; refresh pending"
    return {"enabled":enabled,"states":states,"counts":counts,"errors":errors if enabled else {},
            "area_parts_saved":len(set(job["completed"])) if job else 0,
            "area_parts_total":len(area_leaves(bbox,job["split"])) if job else AREA_PARTS,"area_download_pending":bool(job),
            "retry_seconds":retry if enabled and not running and (job or any(errors.values())) else 0}


def xy(point,lat,lon):
    return (point[1]-lon)*METRES*math.cos(math.radians(lat)),(point[0]-lat)*METRES


def local_vertices(row,point):
    return [xy(p,*point[3:5]) for p in row["points"]]


def closest(p,a,b):
    vx,vy=b[0]-a[0],b[1]-a[1]
    den=vx*vx+vy*vy
    t=max(0,min(1,((p[0]-a[0])*vx+(p[1]-a[1])*vy)/den)) if den else 0
    return a[0]+t*vx,a[1]+t*vy


def dist(a,b):
    return math.hypot(a[0]-b[0],a[1]-b[1])


def segments(vertices):
    return list(zip(vertices,vertices[1:])) or [(vertices[0],vertices[0])]


def inside(p,vertices):
    x,y=p
    within=False
    for a,b in segments(vertices):
        if (a[1]>y)!=(b[1]>y) and x<(b[0]-a[0])*(y-a[1])/(b[1]-a[1])+a[0]:
            within=not within
    return within


def nearest(vertices,p=(0,0)):
    # Return distance, nearest point, and the actual local segment (not
    # a polygon centre). Used to distinguish a perpendicular approach.
    candidates=((closest(p,a,b),a,b) for a,b in segments(vertices))
    q,a,b=min(candidates,key=lambda row:dist(p,row[0]))
    return dist(p,q),q,(a,b)


def hull(point,reference):
    """Only direct AIS antenna offsets + true heading, not map model sizes."""
    if len(point)<9 or point[8] is None or point[6] is None:
        return None
    dims=point[8]
    if (not isinstance(dims,(tuple,list)) or len(dims)!=4 or
            any(type(v) not in (int,float) or not math.isfinite(v) or v<0 for v in dims)
            or not 5<=dims[0]+dims[1]<=450 or not 2<=dims[2]+dims[3]<=90
            or type(point[6]) not in (int,float) or not 0<=point[6]<360):
        return None
    bow,stern,port,starboard=dims
    angle=math.radians(point[6])
    fx,fy=math.sin(angle),math.cos(angle)
    rx,ry=math.cos(angle),-math.sin(angle)
    x,y=xy(point[3:5],*reference[3:5])
    vertices=[(x+f*fx+r*rx,y+f*fy+r*ry) for f,r in
              ((bow,-port),(bow,starboard),(-stern,starboard),(-stern,-port))]
    return vertices+[vertices[0]]


def segment_distance(a,b,c,d):
    def cross(p,q,r):
        return (q[0]-p[0])*(r[1]-p[1])-(q[1]-p[1])*(r[0]-p[0])
    if (max(min(a[0],b[0]),min(c[0],d[0]))<=min(max(a[0],b[0]),max(c[0],d[0]))
            and max(min(a[1],b[1]),min(c[1],d[1]))<=min(max(a[1],b[1]),max(c[1],d[1]))
            and cross(a,b,c)*cross(a,b,d)<=0 and cross(c,d,a)*cross(c,d,b)<=0):
        return 0.0
    return min(dist(p,closest(p,u,v)) for p,u,v in ((a,c,d),(b,c,d),(c,a,b),(d,a,b)))


def shape_gap(a,b,closed_a=False,closed_b=False):
    if (closed_a and inside(b[0],a)) or (closed_b and inside(a[0],b)):
        return 0.0
    return min(segment_distance(p,q,r,s) for p,q in segments(a) for r,s in segments(b))


def object_gap(row,point):
    v=local_vertices(row,point)
    h=hull(point,point)
    solid=row["ring"] and row["kind"] in ("Bridge pier","Quay")
    if h:
        return shape_gap(h,v,True,solid)
    return 0.0 if solid and inside((0,0),v) else nearest(v)[0]


def pair_gap(a,b):
    ha,hb=hull(a,a),hull(b,a)
    if ha and hb:
        return shape_gap(ha,hb,True,True)
    return dist((0,0),xy(b[3:5],*a[3:5]))
