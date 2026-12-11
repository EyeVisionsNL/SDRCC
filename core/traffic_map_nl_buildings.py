"""Optional open 3DBAG building heights for Map Lab (CC BY 4.0).
Fixed public WFS destination; bounded view requests, no receiver controls.
"""
from __future__ import annotations

from collections import OrderedDict
import json
import math
import threading
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

UPSTREAM = "https://data.3dbag.nl/api/BAG3D/wfs"
ATTRIBUTION = "3DBAG (TU Delft / 3DGI), CC BY 4.0"
GRID = 400
MAX_FEATURES = 4000
MAX_BYTES = 8 * 1024 * 1024
MAX_POINTS = 200000
CACHE_TTL = 3600
_CACHE = OrderedDict()
_LOCK = threading.Lock()
_BUSY = False
_NEXT_REQUEST = 0.0


def parse_extent(raw):
    """Integer grid bounds, never a caller-provided URL or arbitrary query."""
    if not isinstance(raw, str) or len(raw) > 40:
        raise ValueError("Invalid extent")
    parts = raw.split(",")
    if len(parts) != 4 or any(not p.isascii() or not p.isdecimal() for p in parts):
        raise ValueError("Invalid extent")
    w, s, e, n = map(int, parts)
    if not (1200 <= w < e <= 3000 and 20200 <= s < n <= 21400):
        raise ValueError("Outside Netherlands")
    if e - w > 24 or n - s > 16 or (e-w)*(n-s) > 180:
        raise ValueError("Zoom in for NL buildings")
    return w, s, e, n


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError, OverflowError):
        return None


def normalize(payload, extent):
    """Return small WGS84 polygons with height above local ground, not NAP."""
    if not isinstance(payload, dict) or payload.get("type") != "FeatureCollection":
        raise ValueError("Invalid WFS response")
    rows = payload.get("features")
    if not isinstance(rows, list) or len(rows) >= MAX_FEATURES:
        raise ValueError("Incomplete or oversized WFS response")
    matched = _number(payload.get("numberMatched", payload.get("totalFeatures")))
    if matched is not None and matched > len(rows):
        raise ValueError("Incomplete WFS response")
    w, s, e, n = (v / GRID for v in extent)
    points = 0
    features = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        props, geom = row.get("properties"), row.get("geometry")
        if not isinstance(props, dict) or not isinstance(geom, dict):
            continue
        ground = _number(props.get("b3_h_maaiveld"))
        roof = _number(props.get("b3_h_70p", props.get("b3_h_dak_70p")))
        if ground is None or roof is None or not 0.5 <= roof - ground <= 350:
            continue
        kind, coords = geom.get("type"), geom.get("coordinates")
        if kind not in ("Polygon", "MultiPolygon") or not isinstance(coords, list):
            continue
        polys = [coords] if kind == "Polygon" else coords
        clean = []
        valid = True
        for poly in polys:
            if not isinstance(poly, list) or not poly:
                valid = False
                break
            rings = []
            for ring in poly:
                if not isinstance(ring, list) or len(ring) < 4:
                    valid = False
                    break
                out = []
                for pt in ring:
                    points += 1
                    if points > MAX_POINTS:
                        raise ValueError("Geometry budget exceeded")
                    if not isinstance(pt, list) or len(pt) < 2:
                        valid = False
                        break
                    x, y = _number(pt[0]), _number(pt[1])
                    if x is None or y is None or not (w-.02 <= x <= e+.02 and s-.02 <= y <= n+.02):
                        valid = False
                        break
                    out.append([round(x, 6), round(y, 6)])
                if not valid or out[0] != out[-1]:
                    valid = False
                    break
                rings.append(out)
            if not valid:
                break
            clean.append(rings)
        if valid and clean:
            features.append({"type": "Feature",
                "geometry": {"type": kind, "coordinates": clean[0] if kind == "Polygon" else clean},
                "properties": {"height_m": round(roof-ground, 1)}})
    if rows and not features:
        raise ValueError("No usable building heights or coordinates")
    return {"type": "FeatureCollection", "features": features}


def fetch(raw, opener=None):
    """Serialize upstream misses, cache bounded extents and fail closed."""
    global _BUSY, _NEXT_REQUEST
    try:
        extent = parse_extent(raw)
    except ValueError:
        return {"ok": False, "error": "extent"}
    now = time.monotonic()
    with _LOCK:
        hit = _CACHE.get(extent)
        if hit and now - hit[0] < CACHE_TTL:
            _CACHE.move_to_end(extent)
            return hit[1]
        if _BUSY or now < _NEXT_REQUEST:
            return {"ok": False, "error": "busy"}
        _BUSY = True
        _NEXT_REQUEST = now + 3
    try:
        w, s, e, n = (v / GRID for v in extent)
        params = {"service": "WFS", "version": "2.0.0", "request": "GetFeature",
            "typeNames": "BAG3D:lod12", "outputFormat": "application/json",
            "srsName": "EPSG:4326",
            "bbox": f"{w:.5f},{s:.5f},{e:.5f},{n:.5f},urn:ogc:def:crs:OGC::CRS84",
            "count": MAX_FEATURES}
        request = Request(UPSTREAM + "?" + urlencode(params),
                          headers={"Accept": "application/json", "User-Agent": "SDRCC/3DBAG"})
        with (opener or urlopen)(request, timeout=10) as response:
            data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("Response budget exceeded")
        collection = normalize(json.loads(data), extent)
        result = {"ok": True, "data": collection, "attribution": ATTRIBUTION}
        with _LOCK:
            _CACHE[extent] = (time.monotonic(), result)
            _CACHE.move_to_end(extent)
            while len(_CACHE) > 8:
                _CACHE.popitem(last=False)
        return result
    except (OSError, ValueError, TypeError, OverflowError):
        with _LOCK:
            _NEXT_REQUEST = time.monotonic() + 15
        return {"ok": False, "error": "source_unavailable"}
    finally:
        with _LOCK:
            _BUSY = False
