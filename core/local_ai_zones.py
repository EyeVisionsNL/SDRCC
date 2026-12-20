"""Optional, cached OpenStreetMap maritime context. No AIS data is sent."""
from datetime import datetime, timezone
import json
import math
import sqlite3
import threading
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from core import config, local_ai_manoeuvres as learning
from core.bridge_display import atomic_json

SETTINGS = "data/state/maritime_geography_settings.json"
CACHE = "data/state/maritime_geography_cache.json"
PROVIDER = "https://overpass.private.coffee/api/interpreter"
EUROPE_PROVIDER = "https://ovp.dresel.systems/api/interpreter"
MAX_FEATURES = 2500
MAX_BYTES = 3_000_000
REFRESH = 7 * 86400
RETRY = 3600
TAGS = (("waterway", "turning_point", "Turning point"),
        ("seamark:type", "turning_basin", "Turning basin"),
        ("amenity", "ferry_terminal", "Ferry terminal"),
        ("seamark:type", "berth", "Berth"),
        ("waterway", "dock", "Dock"))


def region(home):
    if not home.get("configured"):
        return None
    lat, lon = float(home["latitude"]), float(home["longitude"])
    if not math.isfinite(lat) or not math.isfinite(lon) or not -90 <= lat <= 90 or not -180 <= lon <= 180:
        return None
    lat = math.floor(lat * 4) / 4 + .125
    lon = math.floor(lon * 4) / 4 + .125
    # Rounded regional extent (not exact station coordinates).
    width = min(2, .25 / max(.2, math.cos(math.radians(lat))))
    return [round(max(-90, lat-.25), 3), round(max(-180, lon-width), 3),
            round(min(90, lat+.25), 3), round(min(180, lon+width), 3)]


def home_region():
    try:
        return region(config.get_home_position())
    except (OSError, ValueError, TypeError, KeyError):
        return None


def read_json(path):
    try:
        with path.open("rb") as f:
            data = f.read(MAX_BYTES + 1)
        if len(data) <= MAX_BYTES:
            obj = json.loads(data)
            if isinstance(obj, dict):
                return obj
    except (OSError, ValueError, TypeError):
        pass
    return {}


def valid_point(lat, lon, bbox):
    return (type(lat) in (float, int) and type(lon) in (float, int)
            and bbox[0] <= lat <= bbox[2] and bbox[1] <= lon <= bbox[3])


def _download(bbox, provider):
    box = ",".join(map(str, bbox))
    selectors = "".join(f'nwr["{key}"="{value}"]({box});' for key, value, _ in TAGS)
    query = f"[out:json][timeout:35];({selectors});out center {MAX_FEATURES + 1};"
    req = Request(provider, data=urlencode({"data": query}).encode(),
                  headers={"User-Agent": "SDRCC maritime geography (github.com/EyeVisionsNL/SDRCC)"})
    with urlopen(req, timeout=45) as response:
        payload = response.read(MAX_BYTES + 1)
    if len(payload) > MAX_BYTES:
        raise ValueError("Map response exceeds size limit")
    obj = json.loads(payload)
    elements = obj.get("elements") if isinstance(obj, dict) else None
    if not isinstance(elements, list) or len(elements) > MAX_FEATURES or obj.get("remark"):
        raise ValueError("Map response incomplete or exceeds feature limit")
    points = []
    for item in elements:
        if not isinstance(item, dict):
            continue
        tags = item.get("tags")
        if not isinstance(tags, dict):
            continue
        kind = next((name for k, v, name in TAGS if tags.get(k) == v), None)
        pos = item.get("center", item)
        if not kind or not isinstance(pos, dict) or not valid_point(pos.get("lat"), pos.get("lon"), bbox):
            continue
        points.append({"lat": pos["lat"], "lon": pos["lon"], "kind": kind,
                       "name": str(tags.get("name", ""))[:100]})
    return points


def download(bbox):
    # Use the free, app-identifying European extract endpoint for European
    # stations. Only this rounded box is sent to either public provider.
    if bbox[0] >= 34 and bbox[2] <= 72 and bbox[1] >= -25 and bbox[3] <= 45:
        try:
            return _download(bbox, EUROPE_PROVIDER)
        except (OSError, ValueError, TimeoutError):
            pass
    return _download(bbox, PROVIDER)


def settings(root):
    return read_json(root / SETTINGS)


def _saved_cache(root, bbox):
    """Validate the saved region independently of its active/paused state."""
    data = read_json(root / CACHE)
    stamp = data.get("updated_epoch")
    if (bbox is None or data.get("region") != bbox or not isinstance(data.get("points"), list)
            or type(stamp) not in (int, float) or not 0 < stamp < 4102444800):
        return {}
    points = [p for p in data["points"][:MAX_FEATURES] if isinstance(p, dict)
              and valid_point(p.get("lat"), p.get("lon"), bbox)
              and p.get("kind") in {t[2] for t in TAGS} and isinstance(p.get("name"), str)]
    return dict(data, points=points)


def cache(root, bbox=None):
    """Only provide map context and overlay points while import is enabled."""
    if settings(root).get("enabled") is not True:
        return {}
    return _saved_cache(root, home_region() if bbox is None else bbox)


def configure(root, enabled):
    with _lock:
        atomic_json(root / SETTINGS, {"enabled": enabled})
        # Pausing stops geographic context and new downloads, but retains
        # the matching-region cache and its original successful timestamp.
        # Do not reset the attempt timer or hide an outstanding provider error.


_lock = threading.Lock()
_running = set()
_attempts = {}
_errors = {}


def schedule(root, force=False):
    """Deduplicated asynchronous refresh; no network on AIS or HTTP read paths."""
    if settings(root).get("enabled") is not True:
        return
    bbox = home_region()
    if bbox is None:
        return
    existing = cache(root, bbox)
    now = time.time()
    with _lock:
        if settings(root).get("enabled") is not True or root in _running or now - _attempts.get(root, 0) < RETRY:
            return
        if not force and now - existing.get("updated_epoch", 0) < REFRESH:
            return
        _running.add(root)
        _attempts[root] = now
    def worker():
        try:
            points = download(bbox)
            with _lock:
                # A request already in flight at pause may finish and save
                # its result; a paused station never exposes the saved points.
                if home_region() == bbox:
                    atomic_json(root / CACHE, {"region": bbox, "points": points, "updated_epoch": time.time()})
                    _errors.pop(root, None)
        except Exception:
            with _lock:
                _errors[root] = "Map download unavailable; previous regional cache retained if present."
        finally:
            with _lock:
                _running.discard(root)
    threading.Thread(target=worker, daemon=True, name="sdrcc-maritime-geography").start()


def status(root):
    enabled = settings(root).get("enabled") is True
    bbox = home_region()
    saved = _saved_cache(root, bbox)
    data = saved if enabled else {}
    stamp = saved.get("updated_epoch")
    with _lock:
        running = root in _running
        error = _errors.get(root, "")
        retry_seconds = max(0, math.ceil(_attempts.get(root, 0) + RETRY - time.time()))
    return {"enabled": enabled, "status": "off" if not enabled else "downloading" if running else
            "no_home" if bbox is None else "cached" if data else "failed" if error else "waiting",
            "retry_seconds": retry_seconds if enabled else 0,
            "cache_available": bool(saved), "saved_points": len(saved.get("points", [])),
            "points": len(data.get("points", [])), "error": error if enabled else "",
            "updated_utc": datetime.fromtimestamp(stamp, timezone.utc).isoformat() if type(stamp) in (int,float) and 0 < stamp < 4102444800 else None}


class Context:
    def __init__(self, points):
        self.index = {}
        for point in points:
            key = tuple(learning.geo_cell(point["lat"], point["lon"]))
            self.index.setdefault(key, []).append(point)

    def near(self, point, kinds=None):
        from core.local_ai_maritime import distance_km
        lat, lon = point[3], point[4]
        y, x = learning.geo_cell(lat, lon)
        width = min(20, math.ceil(3 / max(.15, math.cos(math.radians(lat)))))
        nearest = None
        best = .25
        for dy in range(-3, 4):
            for dx in range(-width, width+1):
                for candidate in self.index.get((y+dy, x+dx), ()):
                    if kinds is not None and candidate["kind"] not in kinds:
                        continue
                    distance = distance_km(lat, lon, candidate["lat"], candidate["lon"])
                    if distance <= best:
                        best, nearest = distance, candidate
        if nearest:
            return {"kind": nearest["kind"], "name": nearest["name"], "distance_m": round(best*1000)}
        return None


def overlay(root):
    features = []
    points=cache(root).get("points", [])
    try:
        from core import local_ai_map_coverage as adaptive
        points=points+adaptive.overlay_points(root)
    except (OSError,ValueError,TypeError,KeyError):
        pass
    seen=set()
    for point in points:
        key=(point["lat"],point["lon"],point["kind"],point["name"])
        if key in seen:
            continue
        seen.add(key)
        features.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [point["lon"], point["lat"]]},
                         "properties": {"status": "mapped", "kind": point["kind"], "name": point["name"]}})
    try:
        zones = learning.load(root).geographic_zones()
    except (OSError, ValueError, sqlite3.Error):
        zones = []
    for zone in zones:
        y, x = zone["cell"]
        west, south, east, north = x/1000, y/1000, (x+1)/1000, (y+1)/1000
        features.append({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [
            [[west,south],[east,south],[east,north],[west,north],[west,south]]]},
            "properties": {"status": zone["status"], "approvals": zone["approvals"], "support": zone["support"]}})
    return {"type": "FeatureCollection", "features": features, "geography": status(root)}
