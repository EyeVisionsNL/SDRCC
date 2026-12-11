"""Optional, read-only Map Lab indicators from SDRCC's existing observers.

Does not decode ATIS, classify emergency vessels independently, change SDR
ownership, send notifications, or move the map camera.
"""
from __future__ import annotations

import math
import re
import json
import os
import tempfile
from pathlib import Path
from threading import RLock
from core.features import feature_enabled

from core import emergency_monitor, receiver_monitor, traffic_voice_atis, traffic_voice_audio


def _emergency_rows(payload: object) -> list[dict]:
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return []
    rows = payload.get("vessels")
    if not isinstance(rows, list):
        return []
    results = []
    for row in rows[:80]:
        if not isinstance(row, dict):
            continue
        mmsi = str(row.get("mmsi") or "").strip()
        category = str(row.get("category") or "")
        try:
            lat, lon = float(row["latitude"]), float(row["longitude"])
            remaining = float(row["remaining_seconds"])
        except (TypeError, ValueError, KeyError):
            continue
        if (not re.fullmatch(r"\d{9}", mmsi)
                or category not in ("knrm", "waterpolitie")
                or not all(math.isfinite(n) for n in (lat, lon, remaining))
                or not -90 <= lat <= 90 or not -180 <= lon <= 180
                or not 0 < remaining <= 300):
            continue
        results.append({
            "mmsi": mmsi, "category": category,
            "color": emergency_monitor.safe_ring_color(row.get("color"), category),
            "latitude": lat, "longitude": lon,
            "remaining_seconds": remaining,
        })
    return results


def _atis_event(status: object, matcher=receiver_monitor.match_ais_atis) -> dict | None:
    """Only a fresh validated decoder result with one exact AIS match is marked."""
    if not isinstance(status, dict):
        return None
    latest = status.get("latest")
    if not isinstance(latest, dict) or latest.get("fresh") is not True:
        return None
    # No historical ATIS event, no non-marine audio and no longer-lived match.
    if latest.get("mode_id") != "marine_ais":
        return None
    code = str(latest.get("atis_code") or "").strip()
    event_time = str(latest.get("received_at") or "").strip()
    try:
        age = float(latest.get("age_seconds"))
    except (ValueError, TypeError):
        return None
    if (not re.fullmatch(r"9\d{9}", code) or not event_time
            or not math.isfinite(age) or not 0 <= age < 30):
        return None
    match = matcher(code)
    if not isinstance(match, dict) or match.get("matched") is not True:
        return None
    mmsi = str(match.get("mmsi") or "").strip()
    try:
        lat, lon = float(match["latitude"]), float(match["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    if (not re.fullmatch(r"\d{9}", mmsi)
            or not math.isfinite(lat) or not math.isfinite(lon)
            or not -90 <= lat <= 90 or not -180 <= lon <= 180):
        return None
    return {
        "mmsi": mmsi, "atis_code": code,
        "event_id": (code + "|" + event_time)[:100],
        "latitude": lat, "longitude": lon,
        "remaining_seconds": round(30 - age, 1),
        "match_method": str(match.get("match_method") or "")[:40],
    }


FLEET_PATH = Path(__file__).resolve().parent.parent / "config" / "own_fleet.json"
FLEET_LOCK = RLock()
MAX_FLEET = 200
DEFAULT_FLEET_COLOR = "#ffe600"


def fleet_color():
    with FLEET_LOCK:
        try:
            raw = json.loads(FLEET_PATH.with_suffix(".color.json").read_text(encoding="utf-8"))
            return emergency_monitor.ring_color(raw)
        except (OSError, ValueError):
            return DEFAULT_FLEET_COLOR


def save_fleet_color(color):
    color = emergency_monitor.ring_color(color)
    with FLEET_LOCK:
        emergency_monitor._atomic(FLEET_PATH.with_suffix(".color.json"), color)
    return color


def validate_fleet(rows):
    if not isinstance(rows, list) or len(rows) > MAX_FLEET:
        raise ValueError("Own Fleet supports up to 200 vessels")
    clean, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"name", "mmsi"}:
            raise ValueError("Each vessel needs a name and/or MMSI")
        name, mmsi = row["name"], row["mmsi"]
        if not isinstance(name, str) or not isinstance(mmsi, str):
            raise ValueError("Name and MMSI must be text")
        name, mmsi = " ".join(name.split()), mmsi.strip()
        if len(name) > 70 or "|" in name or (mmsi and not re.fullmatch(r"[0-9]{9}", mmsi)) or not (name or mmsi):
            raise ValueError("Use a ship name (max 70 characters) and/or a nine-digit MMSI")
        key = ("mmsi", mmsi) if mmsi else ("name", name.casefold())
        if key in seen:
            raise ValueError("Duplicate Own Fleet vessel")
        seen.add(key)
        clean.append({"name": name, "mmsi": mmsi})
    return clean


def fleet_settings():
    with FLEET_LOCK:
        if not FLEET_PATH.exists():
            return []
        return validate_fleet(json.loads(FLEET_PATH.read_text(encoding="utf-8")))


def save_fleet(rows):
    clean = validate_fleet(rows)
    with FLEET_LOCK:
        FLEET_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".own-fleet-", dir=FLEET_PATH.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(clean, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, FLEET_PATH)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    return clean


def fleet_matches(rows, ships):
    """Match exact MMSIs first; exact names only when no MMSI is configured."""
    ids = {row["mmsi"] for row in rows if row["mmsi"]}
    names = {row["name"].casefold() for row in rows if not row["mmsi"]}
    result = []
    for ship in ships:
        mmsi = str(ship.get("id") or "")
        name = " ".join(str(ship.get("name") or "").split()).casefold()
        if (not re.fullmatch(r"[0-9]{9}", mmsi) or ship.get("position_stale") is True
                or ship.get("is_offshore_structure") or ship.get("render_profile") == "ais_helicopter"
                or ship.get("validation_state") == "unverified"
                or (mmsi not in ids and (name == mmsi or name not in names))):
            continue
        lat, lon = ship.get("lat"), ship.get("lon")
        if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
            continue
        if not math.isfinite(lat) or not math.isfinite(lon) or not -90 <= lat <= 90 or not -180 <= lon <= 180:
            continue
        result.append({"mmsi": mmsi, "latitude": lat, "longitude": lon})
    return result


def fleet_highlights():
    try:
        if not feature_enabled("ais"):
            return []
        rows = fleet_settings()
        if not rows:
            return []
        from core import traffic_map
        payload, _ = receiver_monitor._read_ais_ships()
        return [dict(row, color=fleet_color()) for row in fleet_matches(rows, traffic_map.vessels(payload))]
    except Exception:
        # Optional overlay cannot interrupt existing emergency or ATIS features.
        return []


def snapshot() -> dict:
    try:
        emergency = _emergency_rows(emergency_monitor.map_highlights())
    except Exception:
        emergency = []
    try:
        # The Marine Voice status route starts the shared UDP audio observer.
        # Standalone Map Lab must also initialize it to receive decoded ATIS.
        # This does not claim or open SDR hardware.
        traffic_voice_audio.ensure_listener()
        atis = _atis_event(traffic_voice_atis.get_status())
    except Exception:
        atis = None
    return {
        "ok": True, "read_only": True, "emergency_vessels": emergency,
        "atis_match": atis, "own_fleet": fleet_highlights(), "refresh_seconds": 10,
        "own_fleet_color": fleet_color(), "emergency_colors": emergency_monitor.map_colors(),
    }
