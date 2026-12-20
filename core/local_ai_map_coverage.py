"""Optional adaptive maritime map coverage from anonymous, coarse AIS cells.

Only fixed padded tile bounds are sent to the existing public map providers.
No identity, exact position, tracks, counts or reception times are sent.
The existing home-region caches, settings and old-release schema are unchanged.
"""
from functools import lru_cache
import json
import logging
import math
import re
import threading
import time

from core import local_ai_zones as zones, local_ai_hazard_map as geometry

SETTINGS = "data/state/maritime_adaptive_settings.json"
OBSERVATIONS = "data/state/maritime_adaptive_observations.json"
ATTEMPTS = "data/state/maritime_adaptive_attempts.json"
CACHE = "data/state/maritime_adaptive_tiles"
GRID = 8  # fixed 0.125-degree cells; ~14 x 9 km at 52 degrees latitude
BUCKET = 600
WINDOW = 7 * 86400
MIN_BUCKETS = 3
MAX_OBSERVED = 128
MAX_SELECTED = 16
MAX_CACHED = 20
MAX_OBSERVATION_BYTES = 2_000_000
RETRY = 3600
TILE_RETRY = 6 * 3600
MAX_OVERLAY_POINTS = 6000
GROUPS = ("structures", "areas", "points")
_lock = threading.RLock()
_running = set()
_errors = {}


def enabled(root):
    return (zones.settings(root).get("enabled") is True
            and zones.read_json(root / SETTINGS).get("enabled") is True)


def configure(root, value):
    with _lock:
        zones.atomic_json(root / SETTINGS, {"enabled": bool(value)})


def tile_key(lat, lon):
    if (not isinstance(lat, (int, float)) or not isinstance(lon, (int, float))
            or not math.isfinite(lat) or not math.isfinite(lon) or abs(lat)>=80 or abs(lon)>=179.5):
        return None
    return f"{math.floor(lat*GRID)}_{math.floor(lon*GRID)}"


def core_bounds(key):
    if not isinstance(key,str) or not re.fullmatch(r"-?\d{1,4}_-?\d{1,4}",key):
        return None
    y,x=map(int,key.split("_"))
    if f"{y}_{x}"!=key or not (-80*GRID<=y<80*GRID and -179.5*GRID<=x<179.5*GRID):
        return None
    return [y/GRID,x/GRID,(y+1)/GRID,(x+1)/GRID]


def bounds(key):
    core=core_bounds(key)
    if core is None:
        return None
    s,w,n,e=core
    # Fixed overlap gives local geometry near tile boundaries space for its
    # full mapped shape. Oversized/incomplete geometry is still not inferred.
    pad=.006/max(.17,math.cos(math.radians((s+n)/2)))
    return [round(s-.006,3),round(w-pad,3),round(n+.006,3),round(e+pad,3)]


def inside(inner, outer):
    return bool(inner and outer and outer[0]<=inner[0]<=inner[2]<=outer[2]
                and outer[1]<=inner[1]<=inner[3]<=outer[3])


def _anchor():
    return zones.home_region()


@lru_cache(maxsize=4)
def _load_observations(path,mtime,size):
    return zones.read_json(path) if size<=MAX_OBSERVATION_BYTES else {}


def _raw_observations(root):
    path=root / OBSERVATIONS
    try:
        stat=path.stat()
        return _load_observations(path,stat.st_mtime_ns,stat.st_size)
    except OSError:
        return {}


def _read_observations(root, anchor, now):
    data=_raw_observations(root)
    if (not anchor or data.get("anchor")!=anchor
            or not isinstance(data.get("cells"),dict) or len(data["cells"])>MAX_OBSERVED):
        return {}
    low=int(now//BUCKET)-WINDOW//BUCKET+1
    high=int(now//BUCKET)
    cells={key: sorted(set(b for b in items if type(b) is int and low<=b<=high))
            for key,items in data["cells"].items()
            if core_bounds(key) and isinstance(items,list) and len(items)<=WINDOW//BUCKET}
    return {key:items for key,items in cells.items() if items}


def observe(root, previous, observations, now):
    """Call on the existing scheduled observation, never during an API read."""
    if not enabled(root):
        return
    anchor=_anchor()
    if anchor is None:
        return
    from core import local_ai_hazards as hazards
    seen={}
    for ident,p in (observations or {}).items():
        old=previous.get(ident,[])
        if (len(p)<8 or not old or not 0<=now-p[0]<=60
                or not hazards.sane_leg(old[-1],p,moving=False)):
            continue
        key=tile_key(p[3],p[4])
        if key is not None:
            seen.setdefault(key,set()).add(int(p[0]//BUCKET))
    with _lock:
        if not enabled(root) or anchor!=_anchor():
            return
        cells=_read_observations(root,anchor,now)
        raw=_raw_observations(root)
        original=raw.get("cells",{}) if raw.get("anchor")==anchor else {}
        for key,buckets in seen.items():
            cells[key]=sorted(set(cells.get(key,[]))|buckets)
        # Fresh reports can straddle the prior bucket at a boundary; keep
        # only the actual seven-day window and a fixed maximum of cells.
        low=int(now//BUCKET)-WINDOW//BUCKET+1
        cells={key:[b for b in items if b>=low] for key,items in cells.items() if items}
        cells={key:items for key,items in cells.items() if items}
        cells=dict(sorted(cells.items(),key=lambda kv:(-len(kv[1]),-kv[1][-1],kv[0]))[:MAX_OBSERVED])
        if cells!=original:
            data={"anchor":anchor,"cells":cells}
            if len(json.dumps(data,separators=(",",":")))>MAX_OBSERVATION_BYTES:
                return
            zones.atomic_json(root / OBSERVATIONS,data)


def selection(root,now):
    if not enabled(root):
        return [],0,0
    cells=_read_observations(root,_anchor(),now)
    home=geometry.home_region()
    if home is None:
        return [],len(cells),0
    candidates=[(key,items) for key,items in cells.items()
                if len(items)>=MIN_BUCKETS and not inside(core_bounds(key),home)]
    candidates.sort(key=lambda kv:(-len(kv[1]),-kv[1][-1],kv[0]))
    return [key for key,_ in candidates[:MAX_SELECTED]],len(cells),len(candidates)


def file_for(root,key,group):
    if core_bounds(key) is None or group not in GROUPS:
        raise ValueError("Invalid map tile")
    return root / CACHE / f"{key}_{group}.json"


def groups_for(key,home_points):
    return ("structures","areas") if inside(core_bounds(key),home_points) else GROUPS


def file_stamp(root,key,group,now):
    try:
        path=file_for(root,key,group)
        stat=path.stat()
        limit=zones.MAX_BYTES if group=="points" else geometry.cache_byte_limit(group)
        return stat.st_mtime if path.is_file() and not path.is_symlink() and 0<stat.st_size<=limit and 0<=now-stat.st_mtime<=geometry.MAX_AGE else None
    except OSError:
        return None


@lru_cache(maxsize=16)
def _read_points(path,mtime,size,box):
    data=zones.read_json(path)
    stamp=data.get("updated_epoch")
    if (data.get("region")!=list(box) or type(stamp) not in (int,float) or not 0<stamp<4102444800
            or not isinstance(data.get("points"),list)
            or len(data["points"])>zones.MAX_FEATURES):
        return None
    rows=data["points"]
    if any(not isinstance(p,dict) or not zones.valid_point(p.get("lat"),p.get("lon"),box)
           or p.get("kind") not in {t[2] for t in zones.TAGS}
           or not isinstance(p.get("name"),str) for p in rows):
        return None
    return stamp,rows,zones.Context(rows)


def tile_data(root,key,group,now):
    if file_stamp(root,key,group,now) is None:
        return None
    path=file_for(root,key,group)
    try:
        stat=path.stat()
        box=tuple(bounds(key))
        if group=="points":
            item=_read_points(path,stat.st_mtime_ns,stat.st_size,box)
            return item[1:] if item and 0<=now-item[0]<=geometry.MAX_AGE else None
        item=geometry._read(path,stat.st_mtime_ns,stat.st_size,box,group)
        return item[1] if item and 0<=now-item[0]<=geometry.MAX_AGE else None
    except (OSError,ValueError,TypeError):
        return None


class TileIndex:
    def __init__(self,root,now,keys,group,base):
        self.root,self.now,self.keys,self.group,self.base=root,now,set(keys),group,base
        self.loaded={}

    def near(self,point,metres):
        # The core tile owns the point; its padded bounding box supplies
        # nearby context. Base data are also consulted, including water veto.
        rows=self.base.near(point,metres) if self.base else []
        key=tile_key(point[3],point[4])
        if key in self.keys:
            if key not in self.loaded:
                self.loaded[key]=tile_data(self.root,key,self.group,self.now)
            index=self.loaded[key]
            if index:
                rows=rows+index.near(point,metres)
        if len(rows)<2 or len(rows)>128 or sum(len(r["points"]) for r in rows)>12000:
            return rows  # existing hazard work guard rejects very dense context
        # Identical overlapping OSM geometry must not double the work budget.
        distinct={}
        for row in rows:
            signature=(row["kind"],tuple(map(tuple,row["points"])))
            distinct.setdefault(signature,row)
        return list(distinct.values())


def extend_geometry(root,now,base):
    keys,_,_=selection(root,now)
    if not keys:
        return base
    output=dict(base)
    for group in geometry.GROUPS:
        ready=[key for key in keys if file_stamp(root,key,group,now) is not None]
        if ready:
            output[group]=TileIndex(root,now,ready,group,base.get(group))
    return output


class PointContext:
    def __init__(self,root,now,keys,base):
        self.root,self.now,self.keys,self.base=root,now,set(keys),base

    def near(self,point,kinds=None):
        first=self.base.near(point,kinds) if self.base else None
        key=tile_key(point[3],point[4])
        if key not in self.keys:
            return first
        item=tile_data(self.root,key,"points",self.now)
        second=item[1].near(point,kinds) if item else None
        return min((p for p in (first,second) if p),key=lambda p:p["distance_m"],default=None)


def extend_points(root,now,base):
    keys,_,_=selection(root,now)
    keys=[key for key in keys if file_stamp(root,key,"points",now) is not None]
    return PointContext(root,now,keys,base) if keys else base


def overlay_points(root,now=None):
    now=time.time() if now is None else now
    keys,_,_=selection(root,now)
    points=[]
    for key in keys:
        data=tile_data(root,key,"points",now)
        if data:
            points.extend(data[0][:MAX_OVERLAY_POINTS-len(points)])
        if len(points)>=MAX_OVERLAY_POINTS:
            break
    return points


def _attempt_state(root,now):
    data=zones.read_json(root / ATTEMPTS)
    last=data.get("last",0)
    if type(last) not in (int,float) or not 0<=last<=now:
        last=0
    rows=data.get("tiles",{})
    if not isinstance(rows,dict):
        rows={}
    valid={k:v for k,v in rows.items() if core_bounds(k) and type(v) in (int,float)
           and 0<=now-v<=WINDOW}
    return last,dict(sorted(valid.items(),key=lambda kv:-kv[1])[:WINDOW//RETRY+MAX_SELECTED])


def prune(root,selected):
    # Only files with our exact generated names in our dedicated cache.
    # Preserve the selected set plus a few recently used tiles.
    directory=root / CACHE
    if not directory.is_dir() or directory.is_symlink():
        return
    files={}
    for path in directory.iterdir():
        match=re.fullmatch(r"(-?\d{1,4}_-?\d{1,4})_(?:(?:structures|areas|points)|areas\.(?:pending|part-(?:[0-9]|[1-7][0-9]|8[0-3])))\.json",path.name)
        if match and core_bounds(match[1]) and path.is_file() and not path.is_symlink():
            files.setdefault(match[1],[]).append(path)
    others=sorted((k for k in files if k not in selected),
                  key=lambda k:max(p.stat().st_mtime for p in files[k]),reverse=True)
    keep=set(selected)|set(others[:max(0,MAX_CACHED-len(selected))])
    for key in files.keys()-keep:
        for path in files[key]:
            path.unlink(missing_ok=True)


def schedule(root, force=False):
    """One selected tile per hour, only due groups, async and persisted retry."""
    if not enabled(root):
        return
    now=time.time()
    anchor=_anchor()
    if anchor is None:
        return
    with _lock:
        if root in _running or not enabled(root):
            return
        last,attempts=_attempt_state(root,now)
        if last and now-last<RETRY:
            return
        keys,_,_=selection(root,now)
        pending={key for key in keys if geometry.pending_area_job(file_for(root,key,"areas"),bounds(key),now)}
        for key in sorted(keys,key=lambda k:(k not in pending,attempts.get(k,0))):
            if key in attempts and now-attempts[key]<TILE_RETRY:
                continue
            stamps={g:file_stamp(root,key,g,now) for g in groups_for(key,anchor)}
            due=[g for g,stamp in stamps.items() if stamp is None or now-stamp>=geometry.REFRESH or (g=="areas" and key in pending)]
            if not due:
                continue
            break
        else:
            return
        if root in zones._running or root in geometry._running:
            return
        attempts[key]=now
        zones.atomic_json(root / ATTEMPTS,{"last":now,"tiles":attempts})
        _running.add(root)
    def worker():
        try:
            for group in due:
                if not enabled(root) or anchor!=_anchor():
                    break
                try:
                    box=bounds(key)
                    path=file_for(root,key,group)
                    allowed=lambda: enabled(root) and anchor==_anchor()
                    rows=(zones.download(box) if group=="points" else
                          geometry.download(box,group,target=path,permitted=allowed) if group=="areas" else geometry.download(box,group))
                    data={"region":box,"updated_epoch":time.time(),"points" if group=="points" else "features":rows}
                    limit=zones.MAX_BYTES if group=="points" else geometry.cache_byte_limit(group)
                    if len(json.dumps(data,allow_nan=False).encode())>limit:
                        raise geometry.GeometryError("Adaptive map tile exceeds cache limit")
                    with _lock:
                        if allowed():
                            zones.atomic_json(path,data)
                            if group=="areas":
                                geometry.clear_area_job(path)
                            _errors.pop((root,key,group),None)
                except (OSError,ValueError,TypeError,TimeoutError) as exc:
                    reason=geometry.error_reason(exc)
                    logging.getLogger(__name__).warning("Adaptive maritime map %s: %s",group,reason)
                    with _lock:
                        _errors[(root,key,group)]=reason
            with _lock:
                selected,_,_=selection(root,time.time())
                prune(root,selected)
                for error_key in list(_errors):
                    if error_key[0]==root and error_key[1] not in selected:
                        _errors.pop(error_key,None)
        finally:
            with _lock:
                _running.discard(root)
    threading.Thread(target=worker,daemon=True,name="sdrcc-adaptive-maritime-map").start()


def status(root,now=None):
    now=time.time() if now is None else now
    configured=zones.read_json(root / SETTINGS).get("enabled") is True
    active=enabled(root)
    keys,observed,qualified=selection(root,now)
    full=sum(all(file_stamp(root,k,g,now) is not None for g in ("structures","areas")) for k in keys)
    structures=sum(file_stamp(root,k,"structures",now) is not None for k in keys)
    areas=sum(file_stamp(root,k,"areas",now) is not None for k in keys)
    points=sum(file_stamp(root,k,"points",now) is not None for k in keys)
    pending=sum(geometry.pending_area_job(file_for(root,k,"areas"),bounds(k),now) is not None for k in keys)
    last,_=_attempt_state(root,now)
    anchor=_anchor()
    with _lock:
        running=root in _running
        failed=sum(any((root,k,g) in _errors for g in groups_for(k,anchor)) for k in keys)
    state="off" if not configured else "paused" if not active else "no_home" if anchor is None else "downloading" if running else "learning" if not keys else "ready" if full==len(keys) else "waiting"
    return {"enabled":configured,"active":active,"state":state,"selected":len(keys),"observed":observed,
            "qualified":qualified,"ready":full,"structures":structures,"areas":areas,"points":points,
            "failed":failed,"areas_pending":pending,"limit":MAX_SELECTED,"days":7,"retry_seconds":max(0,math.ceil(last+RETRY-now)) if active and last else 0}
