"""Optional read-only SDRCC Emergency Monitor (v0.67.8).

Consumes local readsb/AIS-catcher observations without touching receiver ownership.
Only outgoing Home Assistant MQTT notifications are opt-in. P2000 remains entirely in Home Assistant.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import threading
import time
from typing import Any

from core import config as station_config, event_bus, receiver_monitor

ROOT = Path(__file__).resolve().parent.parent
SETTINGS_FILE = ROOT / "data" / "config" / "emergency_monitor.json"
STATE_FILE = ROOT / "data" / "state" / "emergency_monitor.json"
_lock = threading.RLock()
_worker: threading.Thread | None = None
_stop: threading.Event | None = None
_runtime: dict[str, Any] = {"mqtt": "OFF", "adsb": "OFF", "ais": "OFF", "last_error": ""}
_recent: dict[str, float] = {}
_presence: dict[str, int] = {}
_announced: set[str] = set()
_active_targets: dict[str, dict[str, Any]] = {}
ADSB_LOST_SECONDS = 90
AIS_LOST_SECONDS = 180
ACTIVE_SYNC_SECONDS = 30
AIS_REPEAT_SECONDS = 5 * 60  # Per MMSI: repeat moving, freshly observed vessels.
ADSB_REPEAT_SECONDS = 5 * 60  # Per ICAO hex: repeat moving, freshly observed aircraft.
_map_recent: dict[str, dict[str, Any]] = {}  # Five-minute qualified AIS highlights; RAM only.
_mqtt_client: Any = None
_mqtt_ha_active = False
_DEFAULT = {
    "enabled": False,
    "radius_km": 20,
    # Optional category-specific distance (km); None preserves general range.
    "category_radius_km": {"lifeliner": None, "police_helicopter": None,
                           "knrm": None, "waterpolitie": None},
    "ring_colors": {"knrm": "#ffffff", "waterpolitie": "#2499ff"},
    "motion_only": False,
    "categories": {"lifeliner": True, "police_helicopter": True, "knrm": True,
                   "waterpolitie": True},
    "ha_notifications": False,
    "mqtt_host": "",
    "mqtt_port": 1883,
    "mqtt_user": "",
    "mqtt_password": "",
    "mqtt_tls": False,
    "aircraft_hex": {"lifeliner": [], "police_helicopter": []},
    "vessel_mmsi": {"knrm": [], "waterpolitie": []},
}


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _atomic(path: Path, data: dict, *, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    try:
        with temp.open("w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp, 0o600 if private else 0o644)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def ring_color(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        raise ValueError("Ring color must be a six-digit hex color.")
    return value.lower()


def safe_ring_color(value: Any, category: str) -> str:
    try:
        return ring_color(value)
    except ValueError:
        return _DEFAULT["ring_colors"].get(category, "#ffffff")


def map_colors() -> dict:
    return {key: safe_ring_color(value, key) for key, value in settings()["ring_colors"].items()}


def settings() -> dict:
    data = deepcopy(_DEFAULT)
    stored = _read_json(SETTINGS_FILE)
    for key in data:
        if key in ("categories", "aircraft_hex", "vessel_mmsi", "category_radius_km", "ring_colors"):
            if isinstance(stored.get(key), dict):
                for name, value in stored[key].items():
                    if name in data[key]:
                        data[key][name] = value
        elif key in stored:
            data[key] = stored[key]
    return data


def public_settings() -> dict:
    data = settings()
    data["mqtt_password_set"] = bool(data.pop("mqtt_password", ""))
    return data


def _identifiers(source: Any, pattern: str) -> list[str]:
    if isinstance(source, str):
        values = re.split(r"[\s,;]+", source.strip())
    elif isinstance(source, list):
        values = source
    else:
        raise ValueError("Identifiers must be a list or comma-separated string.")
    output = []
    for raw in values:
        value = str(raw).strip().upper()
        if not value:
            continue
        if not re.fullmatch(pattern, value):
            raise ValueError("Invalid monitored identifier: " + value[:30])
        if value not in output:
            output.append(value)
    if len(output) > 200:
        raise ValueError("Too many identifiers (maximum 200).")
    return output


def validate(payload: Any) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Settings must be a JSON object.")
    previous = settings()
    data = deepcopy(previous)
    for field in ("enabled", "motion_only", "ha_notifications", "mqtt_tls"):
        if field in payload:
            if not isinstance(payload[field], bool):
                raise ValueError(field + " must be a boolean.")
            data[field] = payload[field]
    if "radius_km" in payload:
        radius = payload["radius_km"]
        if isinstance(radius, bool) or not isinstance(radius, (int, float)) or not math.isfinite(radius) or not 1 <= radius <= 100:
            raise ValueError("Detection radius must be between 1 and 100 km.")
        data["radius_km"] = int(radius)
    if "category_radius_km" in payload:
        values = payload["category_radius_km"]
        if not isinstance(values, dict) or set(values) - set(_DEFAULT["categories"]):
            raise ValueError("Unknown category detection radius.")
        for category, radius in values.items():
            if radius is None:
                data["category_radius_km"][category] = None
            elif (isinstance(radius, bool) or not isinstance(radius, int)
                  or not 1 <= radius <= 100):
                raise ValueError("Category detection radius must be a whole number from 1 to 100 km.")
            else:
                data["category_radius_km"][category] = radius
    if "ring_colors" in payload:
        colors = payload["ring_colors"]
        if not isinstance(colors, dict) or set(colors) - set(_DEFAULT["ring_colors"]):
            raise ValueError("Unknown emergency ring category.")
        for category, color in colors.items():
            data["ring_colors"][category] = ring_color(color)
    if "categories" in payload:
        value = payload["categories"]
        if not isinstance(value, dict) or set(value) - set(_DEFAULT["categories"]):
            raise ValueError("Unknown monitoring category.")
        for key, flag in value.items():
            if not isinstance(flag, bool):
                raise ValueError("Category selection must be true or false.")
            data["categories"][key] = flag
    if "mqtt_host" in payload:
        host = str(payload["mqtt_host"]).strip()
        if len(host) > 253 or not re.fullmatch(r"[A-Za-z0-9_.:-]*", host):
            raise ValueError("Invalid MQTT hostname.")
        data["mqtt_host"] = host
    if "mqtt_port" in payload:
        port = payload["mqtt_port"]
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("Invalid MQTT port.")
        data["mqtt_port"] = port
    if "mqtt_user" in payload:
        user = str(payload["mqtt_user"]).strip()
        if len(user) > 128:
            raise ValueError("MQTT username is too long.")
        data["mqtt_user"] = user
    if payload.get("clear_mqtt_password") is True:
        data["mqtt_password"] = ""
    elif payload.get("mqtt_password"):
        password = str(payload["mqtt_password"])
        if len(password) > 512:
            raise ValueError("MQTT password is too long.")
        data["mqtt_password"] = password
    for field, categories, pattern in (
        ("aircraft_hex", ("lifeliner", "police_helicopter"), r"[0-9A-F]{6}"),
        ("vessel_mmsi", ("knrm", "waterpolitie"), r"[0-9]{9}"),
    ):
        if field in payload:
            supplied = payload[field]
            if not isinstance(supplied, dict) or set(supplied) - set(categories):
                raise ValueError("Unknown identity category.")
            for name, value in supplied.items():
                data[field][name] = _identifiers(value, pattern)
    return data


def save(payload: Any) -> dict:
    previous = settings()
    data = validate(payload)
    with _lock:
        _atomic(SETTINGS_FILE, data, private=True)
        if previous["motion_only"] != data["motion_only"]:
            # Discard targets admitted under the previous movement filter.
            _map_recent.clear()
    # Radius, speed and identity changes are applied by the next poll. Do not
    # restart a live worker or erase its ADS-B/AIS statuses for ordinary saves.
    # Only an enable/disable transition or MQTT connection change needs a restart.
    mqtt_fields = ("ha_notifications", "mqtt_host", "mqtt_port", "mqtt_user",
                   "mqtt_password", "mqtt_tls")
    restart = (previous["enabled"] != data["enabled"] or
               any(previous[key] != data[key] for key in mqtt_fields))
    sync_worker(restart=restart)
    return public_settings()


def distance_km(a: float, b: float, c: float, d: float) -> float:
    radius = 6371.0088
    x, y = math.radians(float(a)), math.radians(float(c))
    delta = math.radians(float(d) - float(b))
    h = math.sin((y-x)/2)**2 + math.cos(x)*math.cos(y)*math.sin(delta/2)**2
    return 2*radius*math.asin(min(1.0, math.sqrt(max(0.0, h))))


def _number(value: Any) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def classify_aircraft(item: dict, data: dict) -> str | None:
    hex_id = str(item.get("hex") or "").strip().upper()
    callsign = str(item.get("flight") or "").strip().upper()
    if not re.fullmatch(r"[0-9A-F]{6}", hex_id):
        return None
    if hex_id in data["aircraft_hex"]["lifeliner"] or re.fullmatch(r"LIFELN[1-9]", callsign):
        return "lifeliner"
    if hex_id in data["aircraft_hex"]["police_helicopter"]:
        return "police_helicopter"
    return None


def classify_vessel(item: dict, data: dict) -> str | None:
    mmsi = str(item.get("mmsi") or "").strip()
    if mmsi.endswith(".0"):
        mmsi = mmsi[:-2]
    if not re.fullmatch(r"[0-9]{9}", mmsi):
        return None
    if mmsi in data["vessel_mmsi"]["knrm"]:
        return "knrm"
    if mmsi in data["vessel_mmsi"]["waterpolitie"]:
        return "waterpolitie"
    return None


def _load_history() -> dict:
    state = _read_json(STATE_FILE)
    history = state.get("history") or []
    if not isinstance(history, list):
        history = []
    history = [event for event in history if isinstance(event, dict) and event.get("source") != "p2000"]
    last_sent = state.get("last_sent") if isinstance(state.get("last_sent"), dict) else {}
    last_sent = {key: value for key, value in last_sent.items() if not str(key).startswith("p2000:")}
    active = state.get("active_targets", {})
    if not isinstance(active, dict):
        active = {}
    active = {str(key): dict(item) for key, item in list(active.items())[:200]
              if isinstance(item, dict) and str(key).startswith(("adsb:", "ais:"))}
    return {"history": history[:50], "last_sent": last_sent, "active_targets": active}


def _purge_legacy_p2000_history() -> None:
    """Remove any old P2000 events stored by the withdrawn beta implementation."""
    if not STATE_FILE.is_file():
        return
    raw = _read_json(STATE_FILE)
    sanitized = _load_history()
    if (raw.get("history") != sanitized["history"] or
            raw.get("last_sent") != sanitized["last_sent"] or
            raw.get("active_targets", {}) != sanitized["active_targets"]):
        _atomic(STATE_FILE, sanitized)


def _store_event(event: dict, *, send_mqtt: bool = True) -> None:
    with _lock:
        state = _load_history()
        state["history"] = ([event] + state["history"])[:50]
        state["last_sent"] = {key: val for key, val in _recent.items() if time.time()-val < 86400}
        state["active_targets"] = {key: dict(value) for key, value in _active_targets.items()}
        _atomic(STATE_FILE, state)
        client = _mqtt_client
        cfg = settings()
    try:
        event_bus.publish_info("EMERGENCY", event["title"], event.get("detail", ""), data={
            "source": event["source"], "category": event["category"], "distance_km": event.get("distance_km")})
    except Exception:
        pass
    if send_mqtt and cfg["ha_notifications"] and client is not None:
        try:
            client.publish("sdrcc/emergency/events", json.dumps(event), qos=1, retain=False)
        except Exception as error:
            with _lock:
                _runtime["last_error"] = "MQTT publish failed: " + str(error)[:160]


def publish_station_anomaly(event: dict) -> str:
    """Best-effort technical events on a separate topic; no emergency state changes."""
    with _lock:
        client, active = _mqtt_client, _mqtt_ha_active
        connected = _runtime.get("mqtt") == "CONNECTED"
    if client is None or not active or not connected:
        return "Broker unavailable (existing Emergency Monitor MQTT connection required)"
    try:
        payload = {key: event[key] for key in ("id", "rule", "title", "transition", "timestamp", "detail")}
        outcome = client.publish("sdrcc/intelligence/anomalies", json.dumps(payload), qos=1, retain=False)
        return "Queued to broker (delivery not confirmed)" if outcome.rc == 0 else f"MQTT publish rejected ({outcome.rc})"
    except Exception:
        return "MQTT publish failed"


def _notification_id(source: str, identity: str) -> str:
    """Stable per-target Home Assistant notification ID, never for P2000."""
    return "sdrcc_" + source + "_" + re.sub(r"[^a-z0-9]", "_", identity.lower())


def _save_active_targets() -> None:
    """Preserve notification presence across an SDRCC worker restart."""
    with _lock:
        state = _load_history()
        state["active_targets"] = {key: dict(value) for key, value in _active_targets.items()}
        state["last_sent"] = {key: val for key, val in _recent.items() if time.time()-val < 86400}
        _atomic(STATE_FILE, state)


def _clear_target(key: str, *, reason: str) -> None:
    """Publish one clear event without touching existing emergency alarm topic."""
    target = _active_targets.pop(key, None)
    _presence.pop(key, None)
    _announced.discard(key)
    _recent.pop(key, None)
    if target is None:
        return
    _save_active_targets()
    event = {
        "id": hashlib.sha256((key + ":clear:" + str(time.time())).encode()).hexdigest()[:16],
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "source": target["source"], "category": target["category"],
        "identity": target["identity"], "label": target["label"],
        "kind": "no_longer_observed", "reason": reason,
        "title": target["category"].replace("_", " ").title() + " no longer observed",
        "detail": target["label"] + " is no longer observed by SDRCC.",
        "notification_id": _notification_id(target["source"], target["identity"]),
        "last_seen": datetime.fromtimestamp(target["last_seen"], timezone.utc).isoformat(),
    }
    with _lock:
        client, active = _mqtt_client, _mqtt_ha_active
    if client is not None and active:
        try:
            result = client.publish("sdrcc/emergency/cleared", json.dumps(event), qos=1, retain=False)
            if result.rc != 0:
                with _lock:
                    _runtime["last_error"] = "MQTT clear publish failed: " + str(result.rc)
        except Exception as error:
            with _lock:
                _runtime["last_error"] = "MQTT clear publish failed: " + str(error)[:160]


def _expire_targets(data: dict, *, now: float | None = None) -> None:
    """A stale signal never means an actual emergency has ended."""
    current = time.time() if now is None else now
    for key, target in list(_active_targets.items()):
        if not data["categories"].get(target["category"], False):
            _clear_target(key, reason="category_disabled")
            continue
        timeout = ADSB_LOST_SECONDS if target["source"] == "adsb" else AIS_LOST_SECONDS
        if current - target["last_seen"] >= timeout:
            _clear_target(key, reason="position_stale")


def speed_knots(source: str, item: dict) -> float | None:
    """Use reported ground speed, not small position changes.

    readsb aircraft.json uses 'gs' in knots. AIS-catcher ships.json uses
    'speed'/'sog' in knots. AIS 102.3 means unknown ground speed.
    """
    keys = ("gs",) if source == "adsb" else ("speed", "sog")
    speed = receiver_monitor._first_number(item, keys)
    if speed is None or not math.isfinite(speed) or speed < 0:
        return None
    if source == "ais" and speed >= 102.3:
        return None
    return speed


def moving_enough(source: str, speed: float | None) -> bool:
    """Require reported movement when motion-only is selected."""
    return speed is not None and math.isfinite(speed) and speed >= (30.0 if source == "adsb" else 2.0)


def radius_for_category(data: dict, category: str) -> int:
    """Return the category range, inheriting the general setting when blank."""
    overrides = data.get("category_radius_km")
    radius = overrides.get(category) if isinstance(overrides, dict) else None
    if isinstance(radius, int) and not isinstance(radius, bool) and 1 <= radius <= 100:
        return radius
    return int(data["radius_km"])


def _target_event(
    source: str,
    category: str,
    identity: str,
    label: str,
    distance: float,
    data: dict,
    *,
    ground_speed_knots: float | None = None,
) -> None:
    key = source + ":" + identity
    now = time.time()
    radius = radius_for_category(data, category)
    if distance > radius + 2:
        _clear_target(key, reason="out_of_range")
        return
    if distance > radius:
        return
    if data.get("motion_only", False) and not moving_enough(source, ground_speed_knots):
        # Silent for moored vessels, parked aircraft and unknown ground speed.
        # Require two new qualifying samples if the target starts moving.
        _presence.pop(key, None)
        return
    _presence[key] = min(_presence.get(key, 0) + 1, 3)
    if key in _active_targets:
        # A single fresh sample immediately renews restored session presence.
        _active_targets[key]["last_seen"] = now
    # Both sources: first alert after two eligible samples, then at most one
    # reminder per five minutes per target identity. Reminders require reported
    # movement (AIS >= 2 kn, ADS-B >= 30 kn), even if motion_only is disabled.
    # Position freshness and the radius are checked on each source poll.
    if _presence[key] < 2:
        return
    repeat = key in _announced
    if repeat and not moving_enough(source, ground_speed_knots):
        return
    cooldown = ADSB_REPEAT_SECONDS if source == "adsb" else AIS_REPEAT_SECONDS
    if now - _recent.get(key, 0) < cooldown:
        return
    _recent[key] = now
    _announced.add(key)
    _active_targets[key] = {
        "source": source, "category": category, "identity": identity,
        "label": label, "last_seen": now,
    }
    event = {
        "id": hashlib.sha256((key + ":" + str(now)).encode()).hexdigest()[:16],
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "source": source, "category": category, "kind": "nearby_detected",
        "title": category.replace("_", " ").title() + " nearby",
        "detail": label + " detected within " + str(radius) + " km.",
        "identity": identity, "label": label,
        "notification_id": _notification_id(source, identity),
        "distance_km": round(distance, 1), "radius_km": radius,
    }
    if ground_speed_knots is not None:
        event["speed_knots"] = round(ground_speed_knots, 1)
    if repeat:
        # Keep "kind" unchanged for existing HA automations.
        event["repeat"] = True
    _store_event(event)


def _poll_positions(data: dict) -> None:
    home = station_config.get_home_position()
    home_lat, home_lon = home["latitude"], home["longitude"]
    payload, source = receiver_monitor._read_json_file(receiver_monitor.READSB_AIRCRAFT_FILES)
    fresh = False
    if source:
        try:
            fresh = time.time() - Path(source).stat().st_mtime <= 5
        except OSError:
            pass
    with _lock:
        _runtime["adsb"] = "LIVE" if fresh else "UNAVAILABLE"
    if fresh and isinstance(payload, dict):
        for item in payload.get("aircraft", []):
            if not isinstance(item, dict):
                continue
            category = classify_aircraft(item, data)
            if not category or not data["categories"].get(category):
                continue
            lat, lon = _number(item.get("lat")), _number(item.get("lon"))
            age = _number(item.get("seen_pos"))
            if lat is None or lon is None or age is None or not 0 <= age <= 30 or not -90 <= lat <= 90 or not -180 <= lon <= 180:
                continue
            identity = str(item["hex"]).strip().upper()
            flight = str(item.get("flight") or identity).strip()
            _target_event("adsb", category, identity, flight, distance_km(home_lat, home_lon, lat, lon),
                          data, ground_speed_knots=speed_knots("adsb", item))

    ships, _ = receiver_monitor._read_ais_ships()
    with _lock:
        _runtime["ais"] = "LIVE" if ships is not None else "UNAVAILABLE"
    if ships is None:
        return
    for item in receiver_monitor._extract_list(ships, ("ships", "vessels", "targets", "data")):
        category = classify_vessel(item, data)
        if not category or not data["categories"].get(category):
            continue
        age = receiver_monitor._first_number(item, ("last_signal", "last_signal_seconds", "age"))
        validated = item.get("validated")
        lat = receiver_monitor._first_number(item, ("lat", "latitude"))
        lon = receiver_monitor._first_number(item, ("lon", "longitude"))
        if age is None or not 0 <= age <= 120 or (validated is not None and str(validated) not in ("1", "True", "true")):
            continue
        if lat is None or lon is None or not -90 <= lat <= 90 or not -180 <= lon <= 180:
            continue
        mmsi = str(item.get("mmsi")).replace(".0", "")
        label = str(item.get("shipname") or item.get("name") or mmsi).strip()[:80]
        _target_event("ais", category, mmsi, label, distance_km(home_lat, home_lon, lat, lon),
                      data, ground_speed_knots=speed_knots("ais", item))


def map_highlights() -> dict:
    """Read-only KNRM/waterpolitie targets for the AIS-Catcher and 2D/3D maps.

    Fresh, validated AIS positions within the configured category radius qualify.
    Apply Emergency Monitor motion_only: when disabled, stationary vessels and
    unknown speeds also qualify. Last qualifying positions linger for up to
    300 seconds without another observation. No receiver or map ownership changes.
    """
    now = time.monotonic()
    data = settings()
    with _lock:
        if not data["enabled"]:
            _map_recent.clear()
            return {"ok": True, "vessels": [], "linger_seconds": 300}
        try:
            home = station_config.get_home_position()
            latitude = float(home["latitude"])
            longitude = float(home["longitude"])
            payload, _ = receiver_monitor._read_ais_ships()
            ships = receiver_monitor._extract_list(payload, ("ships", "vessels", "targets", "data"))
            for item in ships:
                category = classify_vessel(item, data)
                if category not in ("knrm", "waterpolitie") or not data["categories"].get(category):
                    continue
                age = receiver_monitor._first_number(item, ("last_signal", "last_signal_seconds", "age"))
                if age is None or not 0 <= age <= 120:
                    continue
                validated = item.get("validated")
                if validated is not None and str(validated).lower() not in ("1", "true"):
                    continue
                lat = receiver_monitor._first_number(item, ("lat", "latitude"))
                lon = receiver_monitor._first_number(item, ("lon", "longitude"))
                if lat is None or lon is None or not -90 <= lat <= 90 or not -180 <= lon <= 180:
                    continue
                if distance_km(latitude, longitude, lat, lon) > radius_for_category(data, category):
                    continue
                speed = speed_knots("ais", item)
                if data.get("motion_only", False) and not moving_enough("ais", speed):
                    continue
                mmsi = str(item["mmsi"]).replace(".0", "")
                _map_recent[mmsi] = {
                    "mmsi": mmsi, "category": category,
                    "latitude": lat, "longitude": lon,
                    "speed_knots": round(speed, 1) if speed is not None else None,
                    "last_qualifying": now,
                }
            result = []
            for mmsi, item in list(_map_recent.items()):
                if (now - item["last_qualifying"] > 300 or
                        not data["categories"].get(item["category"]) or
                        distance_km(latitude, longitude, item["latitude"], item["longitude"])
                        > radius_for_category(data, item["category"]) or
                        mmsi not in data["vessel_mmsi"][item["category"]]):
                    _map_recent.pop(mmsi, None)
                    continue
                result.append({
                    "mmsi": mmsi, "category": item["category"],
                    "color": safe_ring_color(data["ring_colors"].get(item["category"]), item["category"]),
                    "latitude": item["latitude"], "longitude": item["longitude"],
                    "speed_knots": item["speed_knots"],
                    "remaining_seconds": max(0, int(300 - (now - item["last_qualifying"]))),
                })
            return {"ok": True, "vessels": result[:80], "linger_seconds": 300}
        except Exception:
            # This optional overlay must never affect main Emergency Monitor.
            return {"ok": True, "vessels": [], "linger_seconds": 300}


def _start_mqtt(data: dict) -> None:
    global _mqtt_client, _mqtt_ha_active
    if not data["ha_notifications"]:
        with _lock:
            _runtime["mqtt"] = "OFF"
        return
    if not data["mqtt_host"]:
        with _lock:
            _runtime["mqtt"] = "NOT CONFIGURED"
        return
    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        with _lock:
            _runtime["mqtt"] = "DEPENDENCY MISSING (paho-mqtt)"
        return
    client = mqtt.Client(client_id="sdrcc-emergency-" + str(os.getpid()), protocol=mqtt.MQTTv311)
    if data["mqtt_user"]:
        client.username_pw_set(data["mqtt_user"], data["mqtt_password"] or None)
    if data["mqtt_tls"]:
        client.tls_set()
    def connected(client, userdata, flags, rc, *args):
        with _lock:
            _runtime["mqtt"] = "CONNECTED" if rc == 0 else "ERROR " + str(rc)
        if rc == 0:
            client.publish("sdrcc/emergency/status", "online", qos=1, retain=True)
    def disconnected(client, userdata, rc, *args):
        with _lock:
            _runtime["mqtt"] = "DISCONNECTED"
    client.on_connect = connected
    client.on_disconnect = disconnected
    if data["ha_notifications"]:
        client.will_set("sdrcc/emergency/status", "offline", qos=1, retain=True)
    try:
        client.connect(data["mqtt_host"], data["mqtt_port"], keepalive=60)
        _mqtt_ha_active = bool(data["ha_notifications"])
        _mqtt_client = client
        client.loop_start()
        with _lock:
            _runtime["last_error"] = ""
    except Exception as error:
        with _lock:
            _runtime["mqtt"] = "ERROR"
            _runtime["last_error"] = str(error)[:160]


def _close_mqtt() -> None:
    global _mqtt_client, _mqtt_ha_active
    client = _mqtt_client
    ha_enabled = _mqtt_ha_active
    _mqtt_client = None
    _mqtt_ha_active = False
    if client is not None:
        try:
            if ha_enabled:
                client.publish("sdrcc/emergency/status", "offline", qos=1, retain=True).wait_for_publish(timeout=2)
            client.disconnect()
            client.loop_stop()
        except Exception:
            pass


def _loop(cancel: threading.Event) -> None:
    _presence.clear()
    _announced.clear()
    _active_targets.clear()
    with _lock:
        _map_recent.clear()
    try:
        _purge_legacy_p2000_history()
        state = _load_history()
        now = time.time()
        _recent.clear()
        _recent.update({str(k): float(v) for k, v in state["last_sent"].items()
                        if isinstance(v, (int, float)) and now - v < 86400})
        for key, target in state.get("active_targets", {}).items():
            stamp = target.get("last_seen")
            source, identity, category = target.get("source"), target.get("identity"), target.get("category")
            if (source in ("adsb", "ais") and isinstance(identity, str) and
                    key == source + ":" + identity and
                    category in ("lifeliner", "police_helicopter", "knrm", "waterpolitie") and
                    isinstance(stamp, (int, float)) and math.isfinite(stamp) and
                    0 < stamp <= now + 30 and isinstance(target.get("label"), str)):
                _active_targets[key] = target
                _announced.add(key)
        data = settings()
        try:
            _start_mqtt(data)
        except Exception as error:
            with _lock:
                _runtime["mqtt"] = "ERROR"
                _runtime["last_error"] = "Optional MQTT failed: " + str(error)[:140]
        # Warm up to avoid firing for all aircraft already in range during startup.
        cancel.wait(60)
        reconnect_after = time.monotonic() + 30
        last_active_sync = time.monotonic()
        while not cancel.is_set():
            # Read settings on every poll so a radius/category/identity save is
            # effective without interrupting the live receiver observations.
            data = settings()
            if data["ha_notifications"] and _mqtt_client is None and time.monotonic() >= reconnect_after:
                try:
                    _start_mqtt(data)
                except Exception as error:
                    with _lock:
                        _runtime["mqtt"] = "ERROR"
                        _runtime["last_error"] = "Optional MQTT reconnect failed: " + str(error)[:140]
                reconnect_after = time.monotonic() + 30
            try:
                _poll_positions(data)
            except Exception as error:
                with _lock:
                    _runtime["last_error"] = str(error)[:160]
            try:
                _expire_targets(data)
                if _active_targets and time.monotonic() - last_active_sync >= ACTIVE_SYNC_SECONDS:
                    _save_active_targets()
                    last_active_sync = time.monotonic()
            except Exception as error:
                with _lock:
                    _runtime["last_error"] = "Presence expiry failed: " + str(error)[:140]
            cancel.wait(5)
    finally:
        # Read the current settings: a disable may stop the worker before its
        # next poll has reloaded the updated configuration.
        try:
            closing_settings = settings()
        except Exception:
            closing_settings = data if "data" in locals() else _DEFAULT
        if not closing_settings["enabled"] or not closing_settings["ha_notifications"]:
            for key in list(_active_targets):
                try:
                    _clear_target(key, reason="monitor_disabled")
                except Exception:
                    pass
        _close_mqtt()
        with _lock:
            _runtime["adsb"] = "OFF"
            _runtime["ais"] = "OFF"
            _runtime["mqtt"] = "OFF"


def sync_worker(*, restart: bool = True) -> None:
    global _worker, _stop
    with _lock:
        _purge_legacy_p2000_history()
        # Previous beta versions also copied P2000 into the general Event Bus.
        # Purge only those old copies; never change Home Assistant or other events.
        event_bus.purge_legacy_emergency_p2000_events()
        # Keep source status and MQTT connection stable on non-connection edits.
        if not restart and settings()["enabled"] and _worker is not None and _worker.is_alive():
            return
        if _stop is not None:
            _stop.set()
        previous = _worker
    if previous is not None and previous.is_alive():
        previous.join(timeout=8)
        if previous.is_alive():
            raise RuntimeError("Emergency Monitor worker did not stop cleanly.")
    with _lock:
        _worker, _stop = None, None
        if not settings()["enabled"]:
            _runtime.update({"adsb": "OFF", "ais": "OFF", "mqtt": "OFF"})
            return
        # The worker warms up alert detection for 60 seconds. During this
        # interval 'CHECKING' is accurate; 'OFF' would falsely imply that
        # readsb and AIS-Catcher had stopped.
        _runtime.update({"adsb": "CHECKING", "ais": "CHECKING"})
        _stop = threading.Event()
        _worker = threading.Thread(target=_loop, args=(_stop,), daemon=True, name="sdrcc-emergency")
        _worker.start()


def snapshot() -> dict:
    with _lock:
        data = public_settings()
        state = _load_history()
        return {"ok": True, "settings": data, "runtime": dict(_runtime),
                "events": state["history"][:20], "running": bool(_worker and _worker.is_alive())}


def test_ha() -> dict:
    data = settings()
    if not data["enabled"] or not data["ha_notifications"]:
        raise ValueError("Enable Emergency Monitor and Home Assistant notifications first.")
    with _lock:
        client = _mqtt_client
        status = _runtime["mqtt"]
    if client is None or status != "CONNECTED":
        raise ValueError("MQTT broker is not connected.")
    event = {
        "id": "test-" + str(int(time.time() * 1000)),
        "timestamp": datetime.now(timezone.utc).isoformat(), "source": "test",
        "category": "test", "kind": "test", "title": "SDRCC Emergency Monitor test",
        "detail": "Test message from SDRCC, not a real emergency.", "test": True,
    }
    result = client.publish("sdrcc/emergency/events", json.dumps(event), qos=1, retain=False)
    if result.rc != 0:
        raise ValueError("MQTT publish failed with code " + str(result.rc))
    return {"ok": True, "message": "Test event sent to MQTT."}
