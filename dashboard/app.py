#!/usr/bin/env python3

import sys
import os
import signal
import json
import logging
import subprocess
import threading
import time
from io import BytesIO
from pathlib import Path
from datetime import datetime

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from flask import Flask, Response, jsonify, render_template, request, send_file, abort, stream_with_context
from core.features import get_features

from core import device_manager
from core import weather_planning as weather_planning_core
from core import downloader as tle_downloader
from core import event_bus
from core import live_rf
from core import log_sources
from core import logger as station_logger
from core import config as config_core
from core import mobile_capabilities as mobile_capabilities_core
from core import controlled_iq_capture
from core import iss_voice
from core import iss_sstv
from core import iss_voice_audio
from core import iss_voice_audio_monitor
from core import iss_voice_executor
from core import iss_voice_runtime
from core import iss_voice_runtime_recovery
from core import mission_recordings as mission_recordings_core
from core import passes
from core import plugin_registry
from core import plugin_runtime as plugin_runtime_core
from core import plugin_execution_runtime as plugin_execution_runtime_core
from core import plugin_health as plugin_health_core
from core import plugin_manager as plugin_manager_core
from core import plugin_capabilities as plugin_capabilities_core
from core import execution_plan_consumer as execution_plan_consumer_core
from core import execution_journal as execution_journal_core
from core import receiver_manager, receiver_reliability
from core import receiver_authority
from core import receiver_registry
from core import receiver_runtime as receiver_runtime_core
from core import receiver_inventory as receiver_inventory_core
from core import receiver_contexts as receiver_contexts_core
from core import receiver_monitor
from core import traffic_map as traffic_map_core
from core import traffic_map_highlights
from core import traffic_map_sectors
from core import traffic_map_rws
from core import traffic_map_aircraft_photo
from core import emergency_monitor
from core import state
from core import tle
from core import system_stats
from core import mission_engine as mission_engine_core
from core import mission_history as mission_history_core
from core import mission_diagnostics
from core import mission_operations
from core import mission_preflight
from core import mission_simulator
from core import mission_scheduler as mission_scheduler_core
from core import mission_queue as mission_queue_core
from core import process_manager
from core import profiles
from core import satdump as satdump_core
from core import satellite_view as satellite_view_core
from core import traffic_voice as traffic_voice_core
from core import traffic_voice_audio
from core import reception_analytics
from core import atis_statistics
from core import traffic_voice_controller
from core import traffic_voice_vessel_photo
from core import traffic_voice_rensendriessen_image
from core import hf_monitor as hf_monitor_core
from core import hf_monitor_backend
from core import hf_monitor_controller
from core import update_manager

app = Flask(__name__)
logging.getLogger("werkzeug").addFilter(station_logger.QuietHTTPFilter())
from core import bridge_display
bridge_display.register(app, PROJECT_ROOT, update_manager.installed_version)

# Optional AI: imports only; no model, download, database or worker at startup.
from core.local_ai import bp as local_ai_blueprint
app.register_blueprint(local_ai_blueprint)

LOG_FILE = PROJECT_ROOT / "logs" / "sdrcc.log"
SDRCC_SCRIPT = PROJECT_ROOT / "scripts" / "sdrcc.py"
RECEIVER_ROLE_HELPER = Path("/usr/local/sbin/sdrcc-apply-receiver-roles")
AIS_AUTOSTART_HELPER = Path("/usr/local/sbin/sdrcc-disable-ais-autostart")
SDRCC_AUTOSTART_HELPER = Path("/usr/local/sbin/sdrcc-disable-self-autostart")
SDRCC_UPDATE_HELPER = Path("/usr/local/sbin/sdrcc-update")
AIS_CONTROL_SERVICE = "ais-catcher-control.service"
WEATHER_GAIN_RESULT_PREFIX = "SDRCC_WEATHER_GAIN="
UPDATE_SERVICE_STATE_FILE = PROJECT_ROOT / "data" / "state" / "update_service_state.json"
UPDATE_RESTORE_SERVICES = ("readsb.service", "ais-catcher.service", AIS_CONTROL_SERVICE)

IMAGE_DIRS = [
    PROJECT_ROOT / "data" / "images",
    PROJECT_ROOT / "captures",
]

SERVICE_ACTIONS = {
    "start_ais": {
        "label": "AIS starten",
        "plugin_id": "ais",
        "systemctl": "start",
    },
    "stop_ais": {
        "label": "AIS stoppen",
        "plugin_id": "ais",
        "systemctl": "stop",
    },
    "restart_ais": {
        "label": "AIS herstarten",
        "plugin_id": "ais",
        "systemctl": "restart",
    },
    "start_ais_control": {
        "label": "AIS-Catcher Control starten",
        "plugin_id": "ais",
        "systemctl": "start",
        "maintenance_service": AIS_CONTROL_SERVICE,
    },
    "stop_ais_control": {
        "label": "AIS-Catcher Control stoppen",
        "plugin_id": "ais",
        "systemctl": "stop",
        "maintenance_service": AIS_CONTROL_SERVICE,
    },
    "start_adsb": {
        "label": "ADS-B starten",
        "plugin_id": "adsb",
        "systemctl": "start",
    },
    "stop_adsb": {
        "label": "ADS-B stoppen",
        "plugin_id": "adsb",
        "systemctl": "stop",
    },
    "restart_adsb": {
        "label": "ADS-B herstarten",
        "plugin_id": "adsb",
        "systemctl": "restart",
    },
}

SERVICE_STARTING_GRACE_SECONDS = 20.0
SERVICE_LIFECYCLE_TIMEOUT_SECONDS = 20.0

SCHEDULER_ACTIONS = {
    "scheduler_auto": {
        "label": "Scheduler AUTO",
        "mode": "AUTO",
    },
    "scheduler_manual": {
        "label": "Scheduler MANUAL",
        "mode": "MANUAL",
    },
    "scheduler_paused": {
        "label": "Scheduler PAUSED",
        "mode": "PAUSED",
    },
}


SCHEDULER_ACTIONS = {
    "scheduler_auto": {
        "label": "Scheduler AUTO",
        "mode": "AUTO",
    },
    "scheduler_manual": {
        "label": "Scheduler MANUAL",
        "mode": "MANUAL",
    },
    "scheduler_paused": {
        "label": "Scheduler PAUSED",
        "mode": "PAUSED",
    },
}


SDRCC_ACTIONS = {
    "next_pass": {"label": "Volgende passage", "command": [sys.executable, str(SDRCC_SCRIPT), "next"], "mode": "run"},
    "schedule": {"label": "Planning tonen", "command": [sys.executable, str(SDRCC_SCRIPT), "schedule"], "mode": "run"},
    "simulate_record": {"label": "Simuleer opname", "command": [sys.executable, str(SDRCC_SCRIPT), "simulate-record"], "mode": "run"},
    "record": {"label": "Record NOW", "command": [sys.executable, str(SDRCC_SCRIPT), "record"], "mode": "start"},
    "disable_ais_autostart": {"label": "Disable AIS autostart", "mode": "maintenance"},
    "disable_sdrcc_autostart": {"label": "Disable SDRCC autostart", "mode": "maintenance"},
}

ACTIONS = {}
ACTIONS.update(SERVICE_ACTIONS)
ACTIONS.update(SCHEDULER_ACTIONS)
ACTIONS.update(SDRCC_ACTIONS)


def write_log(message):
    station_logger.write(message, LOG_FILE)


def start_virtual_mission():
    """Compatibility wrapper for the existing dashboard action."""
    return mission_simulator.start(
        scenario="success",
        receiver_id="sdr2",
        duration_seconds=15,
    )["mission"]


def stop_virtual_mission():
    """Compatibility wrapper used by STOP MISSION."""
    status = mission_simulator.stop()
    return bool(status.get("ok"))

def run_command(command, timeout=60):
    return subprocess.run(
        command,
        cwd=str(PROJECT_ROOT),
        text=True,
        capture_output=True,
        timeout=timeout,
    )


def run_systemctl(action, service):
    return run_command(["sudo", "-n", "systemctl", action, service], timeout=60 if action == "stop" and service == "readsb.service" else 30)


def run_systemctl_for_update(action, service):
    """Issue update quiesce/restore service actions without blocking on systemd jobs."""
    if action not in {"start", "stop"}:
        raise ValueError(f"Unsupported update systemctl action: {action}")
    # Older installations only allow the exact blocking start/stop command.
    # Check permission before choosing a command; do not retry a failed action.
    command = ["/usr/bin/systemctl", "--no-block", action, service]
    permitted = run_command(["sudo", "-n", "-l", "--", *command], timeout=10)
    if permitted.returncode != 0:
        return run_systemctl(action, service)
    return run_command(["sudo", "-n", *command], timeout=10)


def _update_service_needs_stop(service_name):
    """Treat starting/stopping receiver units as work that must reach inactive."""
    observed = service_state(service_name)
    state_name = str(observed.get("state") or "").strip().lower()
    return bool(observed.get("active")) or state_name not in {
        "inactive",
        "failed",
        "unknown",
        "not-found",
    }


def apply_receiver_service_configuration(ais_serial, adsb_serial):
    """Use the existing privileged adapter and return its structured result."""
    import json

    result = run_command([
        "sudo",
        "-n",
        str(RECEIVER_ROLE_HELPER),
        str(ais_serial),
        str(adsb_serial),
    ], timeout=180)
    raw = (result.stdout or "").strip()
    try:
        payload = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        payload = {}
    if result.returncode != 0 or not payload.get("ok"):
        payload.update({
            "ok": False,
            "message": payload.get("message")
            or (result.stderr or raw or "Serviceconfiguratie synchroniseren mislukt").strip(),
            "returncode": result.returncode,
        })
    return payload


def service_state(service_name):
    active_result = subprocess.run(
        ["systemctl", "is-active", service_name],
        text=True,
        capture_output=True,
        timeout=10,
    )

    enabled_result = subprocess.run(
        ["systemctl", "is-enabled", service_name],
        text=True,
        capture_output=True,
        timeout=10,
    )

    active_text = active_result.stdout.strip()
    enabled_text = enabled_result.stdout.strip()

    details = {}
    try:
        details_result = subprocess.run(
            [
                "systemctl",
                "show",
                service_name,
                "--property=MainPID",
                "--property=ActiveEnterTimestampMonotonic",
                "--property=ActiveState",
                "--property=SubState",
                "--property=Result",
                "--property=NRestarts",
            ],
            text=True,
            capture_output=True,
            timeout=10,
        )
        for line in details_result.stdout.splitlines():
            key, separator, value = line.partition("=")
            if separator:
                details[key.strip()] = value.strip()
    except (OSError, subprocess.SubprocessError):
        details = {}

    active_text = details.get("ActiveState") or active_text
    try:
        restart_count = int(details.get("NRestarts") or 0)
    except (ValueError, TypeError):
        restart_count = 0
    try:
        main_pid = int(details.get("MainPID") or 0)
    except (TypeError, ValueError):
        main_pid = 0
    try:
        active_enter_monotonic = (
            int(details.get("ActiveEnterTimestampMonotonic") or 0) / 1_000_000
        )
    except (TypeError, ValueError):
        active_enter_monotonic = 0.0
    active_age_seconds = (
        max(0.0, time.monotonic() - active_enter_monotonic)
        if active_text == "active" and active_enter_monotonic > 0
        else None
    )
    started_epoch = (
        time.time() - active_age_seconds
        if active_age_seconds is not None
        else None
    )

    return {
        "service": service_name,
        "active": active_text == "active",
        "state": active_text if active_text else "unknown",
        "enabled": enabled_text if enabled_text else "unknown",
        "main_pid": main_pid,
        "sub_state": details.get("SubState"),
        "restart_count": restart_count,
        "result": details.get("Result"),
        "recovery_exhausted": receiver_manager.crash_recovery_exhausted(service_name),
        "active_age_seconds": (
            round(active_age_seconds, 1)
            if active_age_seconds is not None
            else None
        ),
        "started_epoch": started_epoch,
    }


def _service_group_names(plugin_id):
    """Return only services owned by normal plugin Start/Stop controls."""
    names = plugin_registry.get_plugin_lifecycle_services(plugin_id)
    if not names:
        names = plugin_registry.get_plugin_services(plugin_id)
    return list(dict.fromkeys(str(name).strip() for name in names if str(name).strip()))


def _observe_service_group(plugin_id):
    return {
        service_name: service_state(service_name)
        for service_name in _service_group_names(plugin_id)
    }


def _primary_service_state(plugin_id, service_states):
    primary_services = plugin_registry.get_plugin_services(plugin_id)
    primary_name = primary_services[0] if primary_services else None
    if primary_name and primary_name in service_states:
        primary = service_states[primary_name]
    else:
        primary = next(iter(service_states.values()), {
            "service": primary_name,
            "active": False,
            "state": "unknown",
            "enabled": "unknown",
        })

    # Dashboard service observations expose systemd's MainPID as ``main_pid``.
    # Receiver Authority predates that observer contract and consumes ``pid``.
    # Keep the observer field and add the compatibility alias at this boundary,
    # otherwise every active AIS/readsb process is incorrectly checked as PID 0.
    normalized = dict(primary or {})
    if not normalized.get("pid"):
        normalized["pid"] = normalized.get("main_pid") or 0
    return normalized


def _derive_service_lifecycle(plugin_id, service_states, authority_role, metrics=None):
    """Project service observations into a display-only lifecycle state."""
    names = _service_group_names(plugin_id)
    members = [
        dict(service_states.get(name) or {
            "service": name,
            "active": False,
            "state": "unknown",
            "enabled": "unknown",
        })
        for name in names
    ]
    primary = _primary_service_state(plugin_id, service_states)
    active_members = [item for item in members if item.get("active")]
    active_count = len(active_members)
    member_count = len(members)
    active_ages = [
        float(item["active_age_seconds"])
        for item in active_members
        if item.get("active_age_seconds") is not None
    ]
    newly_started = bool(active_ages) and min(active_ages) <= SERVICE_STARTING_GRACE_SECONDS
    runtime_verified = bool((authority_role or {}).get("runtime_verified"))
    autostart_disabled = bool(members) and all(
        str(item.get("enabled") or "").lower() == "disabled"
        for item in members
    )
    metrics = dict(metrics or {})

    lifecycle_state = "ATTENTION"
    detail = "Service lifecycle could not be verified."
    if plugin_id == "ais":
        if active_count == 0:
            if autostart_disabled:
                lifecycle_state = "STOPPED"
                detail = "AIS-Catcher receiver service is stopped."
            else:
                lifecycle_state = "ATTENTION"
                detail = "AIS-Catcher is stopped, but its autostart state requires attention."
        elif active_count < member_count:
            lifecycle_state = "PARTIAL"
            detail = (
                f"{active_count}/{member_count} operational AIS services active."
            )
        elif not autostart_disabled:
            lifecycle_state = "ATTENTION"
            detail = "AIS-Catcher is active, but its autostart is not disabled."
        elif runtime_verified:
            lifecycle_state = "RUNNING"
            detail = "AIS-Catcher active; receiver serial verified."
        elif newly_started:
            lifecycle_state = "STARTING"
            detail = "AIS-Catcher is active; receiver verification is starting."
        else:
            lifecycle_state = "ATTENTION"
            detail = "AIS-Catcher is active, but the receiver serial is not verified."
    else:
        runtime_files_fresh = bool(metrics.get("runtime_files_fresh"))
        if active_count == 0:
            lifecycle_state = "STOPPED"
            detail = "readsb is stopped."
        elif runtime_verified and runtime_files_fresh and metrics.get("samples_processed") != 0:
            lifecycle_state = "RUNNING"
            detail = "readsb active; receiver serial and current runtime files verified."
            if metrics.get("samples_processed") is not None:
                detail += " Raw samples processed."
            else:
                detail += " Raw sample counter unavailable."
        elif newly_started:
            lifecycle_state = "STARTING"
            detail = "readsb is active; receiver and runtime-file verification is starting."
        else:
            lifecycle_state = "ATTENTION"
            detail = ("readsb is active, but no raw samples have been processed."
                      if metrics.get("samples_processed") == 0 and runtime_files_fresh
                      else "readsb is active, but receiver or runtime-file verification failed.")

    override = receiver_reliability.lifecycle_override(members)
    if override:
        lifecycle_state, detail = override
    if not active_count and any(item.get("recovery_exhausted") for item in members):
        lifecycle_state = "FAILED"
        detail = "Automatic receiver recovery exhausted; use Recover Receiver or Start to retry."
    can_start = bool(members) and all(receiver_reliability.stopped(item) for item in members)
    if plugin_id == "ais" and lifecycle_state == "PARTIAL":
        can_start = True
    can_stop = active_count > 0 or any(receiver_reliability.transitional(item) for item in members)

    return {
        "plugin_id": plugin_id,
        "service": primary.get("service"),
        "active": bool(primary.get("active")),
        "state": primary.get("state"),
        "enabled": primary.get("enabled"),
        "lifecycle_state": lifecycle_state,
        "healthy": lifecycle_state == "RUNNING",
        "detail": detail,
        "members": members,
        "member_count": member_count,
        "active_member_count": active_count,
        "all_members_active": bool(members) and active_count == member_count,
        "autostart_disabled": autostart_disabled,
        "runtime_verified": runtime_verified,
        "runtime_files_fresh": bool(metrics.get("runtime_files_fresh")),
        "metrics": metrics,
        "can_start": can_start,
        "can_stop": can_stop,
        "read_only_status": True,
    }


def get_service_lifecycle_snapshot(plugin_id, *, service_states=None, authority_snapshot=None):
    states = service_states or _observe_service_group(plugin_id)
    primary = _primary_service_state(plugin_id, states)
    authority = authority_snapshot or receiver_authority.get_snapshot(
        service_states={plugin_id: primary},
        use_cache=False,
    )
    authority_role = ((authority.get("roles") or {}).get(plugin_id) or {})
    metrics = None
    if plugin_id == "adsb":
        metrics = receiver_monitor.get_adsb_metrics(
            bool(primary.get("active")),
            service_started_epoch=primary.get("started_epoch"),
        )
    return _derive_service_lifecycle(
        plugin_id,
        states,
        authority_role,
        metrics,
    )


def get_ais_control_snapshot(*, observed=None):
    """Observe the optional AIS-Catcher configuration interface.

    This maintenance service is not part of the normal AIS lifecycle.  It is
    exposed separately so operators can start it temporarily without teaching
    Start AIS to launch it automatically.
    """
    state = dict(observed or service_state(AIS_CONTROL_SERVICE))
    active = bool(state.get("active"))
    enabled = str(state.get("enabled") or "unknown").lower()
    if active:
        lifecycle_state = "RUNNING"
        detail = "AIS-Catcher Control configuration interface is active on port 8110."
    elif enabled == "disabled":
        lifecycle_state = "STOPPED"
        detail = "AIS-Catcher Control is stopped and disabled at boot."
    else:
        lifecycle_state = "ATTENTION"
        detail = "AIS-Catcher Control is stopped, but its autostart state requires attention."
    return {
        **state,
        "service": AIS_CONTROL_SERVICE,
        "lifecycle_state": lifecycle_state,
        "detail": detail,
        "can_start": not active,
        "can_stop": active,
        "autostart_disabled": enabled == "disabled",
        "maintenance_only": True,
        "read_only_status": True,
    }


def serialize_pass(pass_data):
    if pass_data is None:
        return None

    start_local = pass_data["start"].astimezone()
    maximum_local = pass_data["maximum"].astimezone()
    end_local = pass_data["end"].astimezone()

    return {
        "name": pass_data["name"],
        "start": start_local.strftime("%Y-%m-%d %H:%M:%S"),
        "maximum": maximum_local.strftime("%Y-%m-%d %H:%M:%S"),
        "end": end_local.strftime("%Y-%m-%d %H:%M:%S"),
        "start_epoch": int(start_local.timestamp()),
        "maximum_epoch": int(maximum_local.timestamp()),
        "end_epoch": int(end_local.timestamp()),
        "max_elevation": pass_data["max_elevation"],
        "azimuth": pass_data["azimuth"],
        "frequency_mhz": round(pass_data["frequency"] / 1000000, 3),
        "mode": pass_data["mode"],
        "pipeline": pass_data.get("pipeline"),
    }


def read_log_lines(limit=120):
    payload = log_sources.read_source("sdrcc", limit)
    if payload.get("ok"):
        return payload.get("lines") or ["Log file is empty."]
    return [str(payload.get("error") or "Unable to read log file.")]


def detect_image_size(path):
    try:
        with path.open("rb") as file:
            header = file.read(32)

        if header.startswith(b"\x89PNG\r\n\x1a\n"):
            width = int.from_bytes(header[16:20], "big")
            height = int.from_bytes(header[20:24], "big")
            return width, height

        if header.startswith(b"\xff\xd8"):
            with path.open("rb") as file:
                file.read(2)
                while True:
                    marker_start = file.read(1)
                    if not marker_start:
                        break
                    if marker_start != b"\xff":
                        continue

                    marker = file.read(1)
                    while marker == b"\xff":
                        marker = file.read(1)

                    if marker in [b"\xc0", b"\xc2"]:
                        file.read(3)
                        height = int.from_bytes(file.read(2), "big")
                        width = int.from_bytes(file.read(2), "big")
                        return width, height

                    length_bytes = file.read(2)
                    if len(length_bytes) != 2:
                        break
                    length = int.from_bytes(length_bytes, "big")
                    file.seek(length - 2, 1)

    except Exception:
        return None, None

    return None, None


def classify_capture(path):
    name = path.name.lower()

    if "meteor" in name or "m2" in name:
        satellite = "METEOR"
        pipeline = "LRPT"
    elif "noaa" in name:
        satellite = "NOAA"
        pipeline = "APT"
    else:
        satellite = "Onbekend"
        pipeline = "Onbekend"

    if "rgb" in name:
        product = "RGB Composite"
    elif "ir" in name or "thermal" in name:
        product = "Infrared / Thermal"
    elif "221" in name:
        product = "221 Composite"
    else:
        product = "Image"

    return satellite, pipeline, product


def capture_to_dict(path, mission=None, root=None):
    stat = path.stat()
    age_seconds = int(datetime.now().timestamp() - stat.st_mtime)
    width, height = detect_image_size(path)
    satellite, pipeline, product = classify_capture(path)

    mission = mission if isinstance(mission, dict) else None
    if mission:
        satellite = str(mission.get("satellite") or satellite)
        pipeline = str(mission.get("pipeline") or pipeline)

    if mission and root is not None:
        relative = path.relative_to(root)
        relative_value = str(relative).replace("\\", "/")
        url = f"/mission-preview/{mission.get('mission_id')}/{relative_value}"
        source = "mission"
        mission_id = mission.get("mission_id")
    else:
        relative = path.relative_to(PROJECT_ROOT)
        relative_value = str(relative).replace("\\", "/")
        url = "/capture/" + relative_value
        source = "legacy"
        mission_id = None

    return {
        "filename": path.name,
        "relative_path": relative_value,
        "modified": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        "size_kb": round(stat.st_size / 1024, 1),
        "size_mb": round(stat.st_size / 1024 / 1024, 2),
        "age_seconds": age_seconds,
        "live": age_seconds <= 60,
        "url": url,
        "width": width,
        "height": height,
        "resolution": f"{width}x{height}" if width and height else "-",
        "satellite": satellite,
        "pipeline": pipeline,
        "product": product,
        "source": source,
        "mission_id": mission_id,
    }


def _capture_image_score(path):
    """Prefer useful processed composites over raw channels and map products."""
    name = path.name.lower()
    score = 0
    preferred_tokens = ("rgb", "composite", "msa", "avhrr", "221", "false_color", "false-colour")
    raw_tokens = ("msu-mr-1", "msu-mr-2", "msu-mr-3", "channel", "map", "projection")

    for token in preferred_tokens:
        if token in name:
            score += 20
    for token in raw_tokens:
        if token in name:
            score -= 8

    try:
        stat = path.stat()
        score += min(int(stat.st_size / (256 * 1024)), 20)
        modified = stat.st_mtime
    except OSError:
        modified = 0

    return score, modified, name


def _mission_capture_files(mission):
    output_value = str(mission.get("output_path") or "").strip()
    if not output_value:
        return None, []

    try:
        root = Path(output_value).expanduser().resolve()
    except OSError:
        return None, []
    if not root.exists() or not root.is_dir():
        return None, []

    try:
        files = [
            path for path in root.rglob("*")
            if path.is_file() and path.suffix.lower() in MISSION_IMAGE_EXTENSIONS
        ]
    except OSError:
        files = []

    return root, sorted(files, key=_capture_image_score, reverse=True)


def _latest_successful_image_mission():
    try:
        payload = mission_history_core.get_history_payload(limit=100)
    except Exception:
        return None, None, []

    missions = payload.get("missions", []) if isinstance(payload, dict) else []
    for mission in missions:
        result = str(mission.get("result") or mission.get("status") or "").upper()
        is_success = bool(mission.get("success")) or result == "SUCCESS"
        if not is_success:
            continue

        root, files = _mission_capture_files(mission)
        if files:
            return mission, root, files

    return None, None, []


def find_capture_files():
    allowed_extensions = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
    candidates = []

    for image_dir in IMAGE_DIRS:
        if not image_dir.exists():
            continue

        for path in image_dir.rglob("*"):
            if path.is_file() and path.suffix.lower() in allowed_extensions:
                candidates.append(path)

    return sorted(candidates, key=lambda path: path.stat().st_mtime, reverse=True)


def find_latest_capture():
    mission, root, files = _latest_successful_image_mission()
    if files:
        return capture_to_dict(files[0], mission=mission, root=root)

    files = find_capture_files()
    if not files:
        return None
    return capture_to_dict(files[0])


def recent_captures(limit=10):
    mission, root, files = _latest_successful_image_mission()
    if files:
        return [capture_to_dict(path, mission=mission, root=root) for path in files[:limit]]

    return [capture_to_dict(path) for path in find_capture_files()[:limit]]



MISSION_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
MISSION_RECORDING_EXTENSIONS = {".wav", ".raw", ".iq", ".cfile", ".bin"}
MISSION_LOG_EXTENSIONS = {".log", ".txt"}
MISSION_TELEMETRY_EXTENSIONS = {".json", ".csv", ".cadu"}


def _mission_event_matches(event, mission_id):
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    if str(data.get("mission_id") or "") == mission_id:
        return True
    cancelled = data.get("cancelled_job")
    return isinstance(cancelled, dict) and str(cancelled.get("mission_id") or "") == mission_id


def _mission_output_inventory(mission):
    output_value = str(mission.get("output_path") or "").strip()
    inventory = {
        "available": False,
        "output_path": output_value,
        "recording": {"available": False, "count": 0, "bytes": 0},
        "images": {"available": False, "count": 0, "bytes": 0},
        "logs": {"available": False, "count": 0, "bytes": 0},
        "telemetry": {"available": False, "count": 0, "bytes": 0},
        "other": {"available": False, "count": 0, "bytes": 0},
        "preview": None,
        "image_files": [],
    }
    if not output_value:
        return inventory

    root = Path(output_value).expanduser()
    try:
        root = root.resolve()
    except OSError:
        return inventory
    if not root.exists() or not root.is_dir():
        return inventory

    inventory["available"] = True
    image_candidates = []
    try:
        files = [path for path in root.rglob("*") if path.is_file()]
    except OSError:
        files = []

    for path in files[:5000]:
        suffix = path.suffix.lower()
        name = path.name.lower()
        try:
            size = path.stat().st_size
        except OSError:
            size = 0

        if suffix in MISSION_IMAGE_EXTENSIONS:
            bucket = "images"
            image_candidates.append(path)
        elif suffix in MISSION_RECORDING_EXTENSIONS:
            bucket = "recording"
        elif suffix in MISSION_LOG_EXTENSIONS or "log" in name:
            bucket = "logs"
        elif suffix in MISSION_TELEMETRY_EXTENSIONS or "telemetry" in name:
            bucket = "telemetry"
        else:
            bucket = "other"

        inventory[bucket]["count"] += 1
        inventory[bucket]["bytes"] += size
        inventory[bucket]["available"] = True

    if image_candidates:
        image_candidates = sorted(
            image_candidates,
            key=lambda path: (
                str(path.relative_to(root).parent).lower(),
                path.name.lower(),
            ),
        )
        for path in image_candidates[:500]:
            relative = path.relative_to(root)
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            relative_value = str(relative).replace(chr(92), "/")
            inventory["image_files"].append({
                "filename": path.name,
                "relative_path": relative_value,
                "directory": str(relative.parent).replace(chr(92), "/"),
                "bytes": size,
                "url": f"/mission-preview/{mission.get('mission_id')}/{relative_value}",
            })

        newest = max(image_candidates, key=lambda path: path.stat().st_mtime if path.exists() else 0)
        relative = newest.relative_to(root)
        relative_value = str(relative).replace(chr(92), "/")
        inventory["preview"] = {
            "filename": newest.name,
            "relative_path": relative_value,
            "url": f"/mission-preview/{mission.get('mission_id')}/{relative_value}",
        }

    return inventory


def _mission_quality(mission, events, inventory):
    result = str(mission.get("result") or mission.get("status") or "UNKNOWN").upper()
    mission_type = str(mission.get("mission_type") or "").strip().lower()
    plugin_id = str(mission.get("plugin_id") or "").strip().lower()
    pipeline = str(mission.get("pipeline") or "").strip().lower()
    is_iss_voice = (
        mission_type == "iss_voice"
        or plugin_id == "iss_voice"
        or pipeline == "wideband_iq_offline_fm"
    )
    event_text = " ".join(
        f"{event.get('category', '')} {event.get('title', '')} {event.get('detail', '')}"
        for event in events
    ).upper()
    images = max(int(mission.get("image_count") or 0), inventory["images"]["count"])
    recording = (
        bool(mission.get("started_at"))
        or "RECORDING" in event_text
        or inventory["recording"]["available"]
    )

    if is_iss_voice:
        return {
            "result": result,
            "mission_type": "iss_voice",
            "receiver_lock": bool(
                mission.get("receiver")
                or mission.get("receiver_id")
                or mission.get("receiver_serial")
            ),
            "recording": recording,
            "decoder": None,
            "decoder_applicable": False,
            "images": None,
            "images_applicable": False,
            "peak_snr_db": None,
            "snr_applicable": False,
            "audio_content_assessment": str(
                mission.get("audio_content_assessment") or "UNASSESSED"
            ).upper(),
        }

    return {
        "result": result,
        "mission_type": mission_type or "weather",
        "receiver_lock": bool(mission.get("receiver")) and (
            "LOCK RECEIVER" in event_text or "RECEIVER GELOCKED" in event_text or "RECEIVER LOCK" in event_text
        ),
        "recording": recording,
        "decoder": images > 0,
        "decoder_applicable": True,
        "images": images,
        "images_applicable": True,
        "peak_snr_db": mission.get("peak_snr_db"),
        "snr_applicable": True,
    }

def get_mission_data_for_status():
    mission = mission_engine_core.get_mission_status()

    step_objects = mission.get("steps", [])
    step_names = [step.get("name", "-") for step in step_objects]

    active_index = 0
    for index, step in enumerate(step_objects):
        if step.get("status") == "active":
            active_index = index
            break

    mission["step_states"] = step_objects
    mission["steps"] = step_names
    mission["active_index"] = active_index

    return mission


def get_dashboard_data(include_logs=True):
    sdr2 = state.get_sdr2_state()
    raw_next_pass = passes.get_next_pass()
    next_pass = serialize_pass(raw_next_pass)
    devices = device_manager.get_devices()

    ais_service_states = _observe_service_group("ais")
    adsb_service_states = _observe_service_group("adsb")
    ais_control = get_ais_control_snapshot()
    ais_primary = _primary_service_state("ais", ais_service_states)
    adsb_primary = _primary_service_state("adsb", adsb_service_states)
    logs = read_log_lines() if include_logs else []
    latest_capture = find_latest_capture()
    captures = recent_captures()
    mission = get_mission_data_for_status()
    scheduler = mission_scheduler_core.get_scheduler_status()
    assignments = config_core.get_receiver_assignments()
    live_rf_status = live_rf.get_status()

    mission_phase = str(mission.get("state") or mission.get("phase") or "").upper()
    observer_phase = str((scheduler.get("observer") or {}).get("phase") or "").upper()
    weather_active = mission_phase in {"LOCK RECEIVER", "RECORDING"} or observer_phase in {
        "PREPARE RECEIVER",
        "FINAL APPROACH",
        "PASS ACTIVE",
    }
    iss_runtime = iss_voice_runtime.get_status()
    iss_active = bool(iss_runtime.get("active"))
    authority_snapshot = receiver_authority.get_snapshot(
        service_states={"ais": ais_primary, "adsb": adsb_primary},
        mission_status=mission,
        weather_runtime=live_rf_status,
        iss_runtime=iss_runtime,
        use_cache=False,
    )
    authority_roles = authority_snapshot.get("roles") or {}
    weather_runtime = authority_roles.get("weather") or {}
    ais_runtime = authority_roles.get("ais") or {}
    adsb_runtime = authority_roles.get("adsb") or {}
    iss_verified_runtime = authority_roles.get("iss_voice") or {}
    ais = _derive_service_lifecycle(
        "ais",
        ais_service_states,
        ais_runtime,
    )
    adsb_metrics = receiver_monitor.get_adsb_metrics(
        bool(adsb_primary.get("active")),
        service_started_epoch=adsb_primary.get("started_epoch"),
    )
    adsb = _derive_service_lifecycle(
        "adsb",
        adsb_service_states,
        adsb_runtime,
        adsb_metrics,
    )

    for device in devices:
        device_id = device.get("id")

        default_tasks = []
        if assignments.get("ais") == device_id:
            default_tasks.append("AIS")
        if assignments.get("adsb") == device_id:
            default_tasks.append("ADS-B")
        default_task = " / ".join(default_tasks) if default_tasks else "Vrij"

        current_task = "Vrij"
        active_detail = "Geen actieve service"
        status_label = "AVAILABLE"

        if (
            iss_verified_runtime.get("runtime_active")
            and iss_verified_runtime.get("verified_runtime_receiver")
            and device_id == iss_verified_runtime.get("verified_runtime_receiver")
        ):
            current_task = "ISS Voice"
            active_detail = str(iss_runtime.get("phase") or "Actieve ISS-missie")
            status_label = (
                "DRIFT" if iss_verified_runtime.get("configuration_drift") else "LOCKED"
            )
        elif (
            weather_runtime.get("runtime_active")
            and weather_runtime.get("verified_runtime_receiver")
            and device_id == weather_runtime.get("verified_runtime_receiver")
        ):
            current_task = "Weather / METEOR"
            active_detail = "Actieve satellietmissie"
            status_label = "DRIFT" if weather_runtime.get("configuration_drift") else "LOCKED"
        elif (
            ais_runtime.get("service_active")
            and ais_runtime.get("verified_runtime_receiver") == device_id
        ):
            current_task = "AIS"
            active_detail = "ais-catcher.service · verified runtime"
            status_label = "DRIFT" if ais_runtime.get("configuration_drift") else "IN USE"
        elif (
            adsb_runtime.get("service_active")
            and adsb_runtime.get("verified_runtime_receiver") == device_id
        ):
            current_task = "ADS-B"
            active_detail = "readsb.service · verified runtime"
            status_label = "DRIFT" if adsb_runtime.get("configuration_drift") else "IN USE"

        configured_unverified = [
            item for item in (
                weather_runtime,
                ais_runtime,
                adsb_runtime,
                iss_verified_runtime,
            )
            if item.get("runtime_active")
            and item.get("configured_receiver") == device_id
            and not item.get("verified_runtime_receiver")
        ]
        configured_drift = [
            item for item in (
                weather_runtime,
                ais_runtime,
                adsb_runtime,
                iss_verified_runtime,
            )
            if item.get("configuration_drift")
            and item.get("configured_receiver") == device_id
        ]
        if current_task == "Vrij" and configured_unverified:
            current_task = "Runtime unverified"
            active_detail = ", ".join(
                str(item.get("role") or "service").upper()
                for item in configured_unverified
            )
            status_label = "UNVERIFIED"
        elif current_task == "Vrij" and configured_drift:
            active_detail = "Configured receiver differs from verified runtime"
            status_label = "DRIFT"

        next_task = (
            "ISS Voice" if assignments.get("iss_voice") == device_id and not iss_active
            else "Weather / METEOR" if assignments.get("weather") == device_id and not weather_active
            else "-"
        )

        device["default_task"] = default_task
        device["current_task"] = current_task
        device["next_task"] = next_task
        device["active_detail"] = active_detail
        if device.get("presence") != "PRESENT":
            status_label = device.get("presence", "UNKNOWN")
            device["active_detail"] = "Receiver USB status: " + status_label
        device["status_label"] = status_label
        device["in_use"] = status_label in {"IN USE", "LOCKED", "DRIFT", "UNVERIFIED"}

    return {
        "server_time_epoch": int(datetime.now().timestamp()),
        "sdr2": sdr2,
        "next_pass": next_pass,
        "ais": ais,
        "ais_control": ais_control,
        "adsb": adsb,
        "devices": devices,
        "assignments": assignments,
        "receiver_authority": authority_snapshot,
        "weather_rf": config_core.get_weather_rf_config(),
        "iss_voice_settings": iss_voice.get_settings(),
        "tle_present": tle.exists(),
        "system": system_stats.get_stats(),
        "logs": logs,
        "latest_capture": latest_capture,
        "recent_captures": captures,
        "mission": mission,
        "iss_voice": iss_runtime,
        "scheduler": scheduler,
        "actions": [{"id": action_id, "label": data["label"]} for action_id, data in ACTIONS.items()],
    }


def _service_action_steps(plugin_id, systemctl_action):
    stop_order = _service_group_names(plugin_id)
    start_order = list(reversed(stop_order))
    if systemctl_action == "stop":
        return [("stop", service) for service in stop_order]
    if systemctl_action == "start":
        return [("start", service) for service in start_order]
    if systemctl_action == "restart":
        return [
            *[("stop", service) for service in stop_order],
            *[("start", service) for service in start_order],
        ]
    return []


def _restore_service_group(plugin_id, previous_states):
    """Best-effort restore after a failed multi-service operation."""
    restored = []
    stop_order = _service_group_names(plugin_id)
    for service in stop_order:
        if bool((previous_states.get(service) or {}).get("active")):
            continue
        result = run_systemctl("stop", service)
        reached = result.returncode == 0 and wait_for_service(service, "inactive", 15)
        restored.append({
            "operation": "stop",
            "service": service,
            "returncode": result.returncode,
            "state_reached": reached,
        })
    for service in reversed(stop_order):
        if not bool((previous_states.get(service) or {}).get("active")):
            continue
        observed = service_state(service)
        if receiver_reliability.transitional(observed):
            stop_result = run_systemctl("stop", service)
            if stop_result.returncode != 0 or not wait_for_service(service, "inactive", 15):
                restored.append({"operation": "stop", "service": service, "state_reached": False})
                continue
        result = run_systemctl("start", service)
        reached = result.returncode == 0 and wait_for_service(service, "active", 15)
        restored.append({
            "operation": "start",
            "service": service,
            "returncode": result.returncode,
            "state_reached": reached,
        })
    return restored


def _wait_for_plugin_lifecycle(plugin_id, expected_state, timeout=SERVICE_LIFECYCLE_TIMEOUT_SECONDS):
    deadline = time.monotonic() + timeout
    latest = None
    while time.monotonic() < deadline:
        latest = get_service_lifecycle_snapshot(plugin_id)
        if latest.get("lifecycle_state") == expected_state:
            return latest
        time.sleep(0.5)
    return latest or get_service_lifecycle_snapshot(plugin_id)


def handle_maintenance_service_action(action_id, action):
    """Run one explicitly allow-listed maintenance service action.

    The existing dashboard systemctl adapter remains the executor.  Starting
    the optional control interface is blocked while Receiver Manager owns the
    assigned AIS receiver; stopping it is always allowed so a mission can
    release the hardware.
    """
    plugin_id = str(action["plugin_id"]).strip().lower()
    systemctl_action = str(action["systemctl"]).strip().lower()
    target = str(action.get("maintenance_service") or "").strip()
    label = action["label"]

    if target != AIS_CONTROL_SERVICE or systemctl_action not in {"start", "stop"}:
        return jsonify({
            "ok": False,
            "message": "Unsupported maintenance service action.",
        }), 400

    block = receiver_manager.service_action_block(plugin_id, systemctl_action)
    if block is not None:
        message = block.get("message") or (
            f"{label} geweigerd: receiver is niet beschikbaar."
        )
        write_log(f"{label}: geblokkeerd door Receiver Manager - {message}")
        return jsonify({
            "ok": False,
            "message": message,
            "receiver_handover_block": block,
            "authority": "receiver_manager",
        }), 409

    before = get_ais_control_snapshot()
    expected_unit_state = "active" if systemctl_action == "start" else "inactive"
    write_log(f"{label}: systemctl {systemctl_action} {target}")
    result = run_systemctl(systemctl_action, target)
    state_reached = (
        result.returncode == 0
        and wait_for_service(target, expected_unit_state, 15)
    )
    after = get_ais_control_snapshot()
    if result.returncode != 0 or not state_reached:
        message = (result.stderr or result.stdout or "requested state was not reached").strip()
        write_log(f"{label}: mislukt - {message}")
        return jsonify({
            "ok": False,
            "message": f"{label} failed: {message}",
            "before": before,
            "after": after,
            "service": target,
            "authority": "existing_dashboard_systemctl_path",
        }), 500

    write_log(f"{label}: {after['lifecycle_state']}")
    return jsonify({
        "ok": True,
        "message": f"{label} completed. Status: {after['lifecycle_state']}",
        "before": before,
        "after": after,
        "service": target,
        "automatic_restart_performed": False,
        "autostart_changed": False,
        "authority": "existing_dashboard_systemctl_path",
    })


def handle_ais_autostart_disable_action():
    """Restore SDRCC's no-autostart policy after an AIS update.

    The root-owned helper has no arguments and can only disable the two exact
    AIS units.  It deliberately omits ``--now`` so current reception and the
    temporary Control interface keep their runtime state.
    """
    services = ("ais-catcher.service", AIS_CONTROL_SERVICE)
    before = {service: service_state(service) for service in services}
    write_log("Disable AIS autostart: privileged fixed-target helper")
    result = run_command(["sudo", "-n", str(AIS_AUTOSTART_HELPER)], timeout=30)
    raw = (result.stdout or "").strip()
    try:
        helper = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        helper = {}
    after = {service: service_state(service) for service in services}
    disabled = all(
        str(state.get("enabled") or "").lower() in {"disabled", "masked"}
        for state in after.values()
    )
    if result.returncode != 0 or not helper.get("ok") or not disabled:
        message = (
            helper.get("message")
            or result.stderr
            or raw
            or "AIS autostart state could not be verified"
        ).strip()
        write_log(f"Disable AIS autostart: failed - {message}")
        return jsonify({
            "ok": False,
            "message": f"AIS autostart disable failed: {message}",
            "before": before,
            "after": after,
            "runtime_state_changed": False,
            "authority": "fixed_ais_autostart_helper",
        }), 500

    write_log("Disable AIS autostart: both AIS services disabled at boot")
    return jsonify({
        "ok": True,
        "message": "AIS autostart disabled for AIS-Catcher and Control. Running services were not stopped.",
        "before": before,
        "after": after,
        "runtime_state_changed": False,
        "authority": "fixed_ais_autostart_helper",
    })


def handle_sdrcc_autostart_disable_action():
    """Disable only SDRCC boot autostart without stopping this process."""
    service = "sdrcc.service"
    before = service_state(service)
    write_log("Disable SDRCC autostart: privileged fixed-target helper")
    result = run_command(["sudo", "-n", str(SDRCC_AUTOSTART_HELPER)], timeout=30)
    raw = (result.stdout or "").strip()
    try:
        helper = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        helper = {}
    after = service_state(service)
    disabled = str(after.get("enabled") or "").lower() in {"disabled", "masked"}
    runtime_changed = bool(before.get("active")) != bool(after.get("active"))
    if result.returncode != 0 or not helper.get("ok") or not disabled or runtime_changed:
        message = (
            helper.get("message")
            or result.stderr
            or raw
            or "SDRCC autostart state could not be verified"
        ).strip()
        write_log(f"Disable SDRCC autostart: failed - {message}")
        return jsonify({
            "ok": False,
            "message": f"SDRCC autostart disable failed: {message}",
            "before": before,
            "after": after,
            "runtime_state_changed": runtime_changed,
            "authority": "fixed_sdrcc_autostart_helper",
        }), 500

    write_log("Disable SDRCC autostart: sdrcc.service disabled at boot")
    return jsonify({
        "ok": True,
        "message": (
            "SDRCC autostart disabled. The current dashboard keeps running. "
            "After reboot, restore with: sudo systemctl enable --now sdrcc.service"
        ),
        "before": before,
        "after": after,
        "runtime_state_changed": False,
        "authority": "fixed_sdrcc_autostart_helper",
    })


@receiver_manager.service_control_serialized
def handle_service_action(action_id, action):
    plugin_id = str(action["plugin_id"]).strip().lower()
    systemctl_action = str(action["systemctl"]).strip().lower()
    label = action["label"]
    if systemctl_action == "stop":
        receiver_manager.cancel_service_recovery(plugin_id)

    block = receiver_manager.service_action_block(plugin_id, systemctl_action)
    if block is not None:
        message = block.get("message") or (
            f"{label} geweigerd: receiver is niet beschikbaar."
        )
        write_log(f"{label}: geblokkeerd door Receiver Manager - {message}")
        return jsonify({
            "ok": False,
            "message": message,
            "receiver_handover_block": block,
            "authority": "receiver_manager",
        }), 409

    delegation = execution_plan_consumer_core.delegate_service_action(
        plugin_id,
        systemctl_action,
    )
    service = delegation.get("delegated_target")

    write_log(
        f"{label}: Execution Plan-delegatie "
        f"({plugin_id}, valid={delegation['ok']}, "
        f"target={service!r}, action={systemctl_action})"
    )

    if not delegation["ok"] or not service:
        errors = delegation.get("errors") or [
            "Execution Plan leverde geen geldig servicetarget."
        ]
        message = "; ".join(str(error) for error in errors)
        write_log(f"{label}: delegatie geweigerd - {message}")
        return jsonify({
            "ok": False,
            "message": f"{label} geweigerd: {message}",
            "execution_plan_delegation": delegation,
        }), 409

    service_group = _service_group_names(plugin_id)
    if service not in service_group:
        message = (
            f"{label} rejected: delegated target {service!r} is not part of "
            f"the registered lifecycle group."
        )
        write_log(message)
        return jsonify({
            "ok": False,
            "message": message,
            "execution_plan_delegation": delegation,
        }), 409

    steps = _service_action_steps(plugin_id, systemctl_action)
    if not steps:
        return jsonify({
            "ok": False,
            "message": f"Unsupported service action: {systemctl_action}",
            "execution_plan_delegation": delegation,
        }), 400

    before_states = _observe_service_group(plugin_id)
    before = get_service_lifecycle_snapshot(
        plugin_id,
        service_states=before_states,
    )
    write_log(
        f"{label}: lifecycle was {before['lifecycle_state']} "
        f"({', '.join(service_group)})"
    )

    if systemctl_action == "start" and any(
        receiver_reliability.transitional(item) for item in before_states.values()
    ):
        return jsonify({"ok": False, "message": "Receiver is transitioning. Stop it or use Recover Receiver before starting."}), 409
    if systemctl_action in {"start", "restart"}:
        receiver_manager.reset_crash_recovery(plugin_id)

    action_results = []
    for operation, target in steps:
        write_log(f"{label}: systemctl {operation} {target}")
        result = run_systemctl(operation, target)
        stdout = (result.stdout or "").strip()
        stderr = (result.stderr or "").strip()
        if stdout:
            for line in stdout.splitlines():
                write_log(line)
        if stderr:
            for line in stderr.splitlines():
                write_log("ERROR: " + line)

        expected_unit_state = "active" if operation == "start" else "inactive"
        state_reached = (
            result.returncode == 0
            and wait_for_service(target, expected_unit_state, 15)
        )
        action_results.append({
            "operation": operation,
            "service": target,
            "returncode": result.returncode,
            "state_reached": state_reached,
            "stdout": stdout,
            "stderr": stderr,
        })
        if result.returncode != 0 or not state_reached:
            write_log(f"{label}: group operation failed at {operation} {target}")
            restore_results = _restore_service_group(plugin_id, before_states)
            receiver_authority.invalidate_cache()
            after = get_service_lifecycle_snapshot(plugin_id)
            return jsonify({
                "ok": False,
                "message": (
                    f"{label} failed at {target}; " + ("previous service states were restored." if all(item.get("state_reached") for item in restore_results) else "rollback incomplete; inspect service state.")
                ),
                "before": before,
                "after": after,
                "service_group": service_group,
                "service_actions": action_results,
                "restore_actions": restore_results,
                "execution_plan_delegation": delegation,
                "execution_plan_consumption": delegation,
            }), 500

    receiver_authority.invalidate_cache()
    expected_lifecycle = "STOPPED" if systemctl_action == "stop" else "RUNNING"
    after = _wait_for_plugin_lifecycle(plugin_id, expected_lifecycle)
    if after.get("lifecycle_state") != expected_lifecycle:
        write_log(
            f"{label}: service action complete, lifecycle requires attention "
            f"({after.get('lifecycle_state')})"
        )
        return jsonify({
            "ok": False,
            "message": (
                f"{label} completed, but runtime verification reports "
                f"{after.get('lifecycle_state')}. No automatic restart was performed."
            ),
            "before": before,
            "after": after,
            "service_group": service_group,
            "service_actions": action_results,
            "execution_plan_delegation": delegation,
            "execution_plan_consumption": delegation,
        }), 503

    write_log(f"{label}: lifecycle is now {after['lifecycle_state']}")
    return jsonify({
        "ok": True,
        "message": f"{label} completed. Status: {after['lifecycle_state']}",
        "before": before,
        "after": after,
        "service_group": service_group,
        "service_actions": action_results,
        "automatic_restart_performed": False,
        "execution_plan_delegation": delegation,
        "execution_plan_consumption": delegation,
    })


def wait_for_profile_stopped(profile_name, timeout=15):
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        profile_status = process_manager.get_profile_process_status(
            profile_name
        )

        if profile_status is None:
            return False

        service_active = profile_status.get("active", False)
        process_running = bool(
            str(profile_status.get("process", "")).strip()
        )

        if not service_active and not process_running:
            return True

        time.sleep(0.5)

    return False


def apply_weather_gain_message(line, *, record_data=None, live=False):
    """Apply a measured gain snapshot from the current weather recorder."""
    if not line.startswith(WEATHER_GAIN_RESULT_PREFIX):
        return False
    try:
        selection = json.loads(line[len(WEATHER_GAIN_RESULT_PREFIX):])
        if not isinstance(selection, dict):
            raise ValueError("Invalid Weather gain snapshot")
        gain = selection.get("gain_db")
        smart_gain = selection.get("smart_gain")
        mission_engine_core.mission_update_gain(
            gain_mode=selection.get("gain_mode"), gain_db=gain, smart_gain=smart_gain,
        )
        if record_data is not None:
            record_data.setdefault("rf", {}).update({
                "gain_mode": selection.get("gain_mode"), "gain_db": gain,
                "smart_gain": smart_gain,
            })
        if live:
            live_rf.update_gain(gain_db=gain, smart_gain=smart_gain)
        write_log(f"Mission Engine: Weather Smart Gain {gain} dB")
    except (TypeError, ValueError, json.JSONDecodeError) as error:
        write_log(f"Mission Engine: Smart Gain-resultaat onleesbaar: {error}")
    return True


def monitor_record_process(process):
    try:
        stdout, stderr = process.communicate()

        if stdout:
            for line in stdout.strip().splitlines():
                if apply_weather_gain_message(line):
                    continue
                write_log(line)

        if stderr:
            for line in stderr.strip().splitlines():
                write_log("ERROR: " + line)

        if process.returncode == 0:
            write_log("Mission Engine: SatDump-opname succesvol afgerond")

            mission_engine_core.mission_set_state("DECODING")
            time.sleep(1)

            mission_engine_core.mission_set_state("PROCESSING")
            time.sleep(1)

            mission_engine_core.mission_set_state("ARCHIVING")
            time.sleep(1)

            mission_engine_core.mission_finish_job(success=True)
            mission_engine_core.mission_set_state("READY")

            write_log("Mission Engine: Mission Job succesvol afgerond")

        else:
            error_message = (
                f"SatDump gestopt met foutcode {process.returncode}"
            )

            write_log(f"Mission Engine: {error_message}")
            mission_engine_core.mission_finish_job(
                success=False,
                error=error_message,
            )
            mission_engine_core.mission_set_state("READY")

    except Exception as error:
        write_log(f"Mission Engine procesbewaking mislukt: {error}")

        try:
            mission_engine_core.mission_finish_job(
                success=False,
                error=str(error),
            )
            mission_engine_core.mission_set_state("READY")
        except Exception as reset_error:
            write_log(
                "Mission Engine kon na procesfout niet herstellen: "
                f"{reset_error}"
            )


def wait_for_service(service_name, expected_state, timeout=15):
    deadline = time.monotonic() + timeout
    active_since = None
    stable_start = expected_state == "active" and service_name in {"readsb.service", "ais-catcher.service"}
    while time.monotonic() < deadline:
        observed = service_state(service_name)
        if observed["state"] == expected_state and not receiver_reliability.restarting(observed):
            if not stable_start:
                return True
            if active_since is None:
                active_since = time.monotonic()
            elif time.monotonic() - active_since >= 2:
                return True
        else:
            active_since = None
        time.sleep(0.5)
    return False


def handle_scheduler_action(action):
    mode = action["mode"]
    label = action["label"]

    scheduler = mission_scheduler_core.set_scheduler_mode(mode)

    write_log(
        f"Scheduler-modus gewijzigd naar {scheduler['mode']}"
    )

    return jsonify({
        "ok": True,
        "message": f"{label} actief.",
        "scheduler": scheduler,
    })


def handle_sdrcc_action(action_id, action):
    label = action["label"]
    command = action["command"]
    mode = action["mode"]

    write_log(f"Dashboard actie gestart: {label}")

    if mode == "start":
        process = subprocess.Popen(
            command,
            cwd=str(PROJECT_ROOT),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        if action_id == "record":
            watcher = threading.Thread(
                target=monitor_record_process,
                args=(process,),
                daemon=True,
                name="sdrcc-record-monitor",
            )
            watcher.start()

        write_log(
            f"Dashboard actie loopt op achtergrond: {label} "
            f"(PID {process.pid})"
        )

        return jsonify({
            "ok": True,
            "message": f"{label} gestart.",
            "pid": process.pid,
        })

    result = run_command(command, timeout=60)

    if result.stdout.strip():
        for line in result.stdout.strip().splitlines():
            write_log(line)

    if result.stderr.strip():
        for line in result.stderr.strip().splitlines():
            write_log("ERROR: " + line)

    if result.returncode == 0:
        write_log(f"Dashboard actie klaar: {label}")
        return jsonify({
            "ok": True,
            "message": f"{label} uitgevoerd.",
            "output": result.stdout,
        })

    write_log(f"Dashboard actie fout: {label} returncode {result.returncode}")
    return jsonify({
        "ok": False,
        "message": f"{label} gaf een fout.",
        "output": result.stdout,
        "error": result.stderr,
    }), 500


AUTOPILOT_POLL_SECONDS = 0.5

autopilot_runtime = {
    "pass_key": None,
    "target_pass": None,
    "preflight_ok": False,
    "last_preflight_attempt": 0.0,
    "prepared": False,
    "locked": False,
    "record_started": False,
    "record_data": None,
    "process": None,
    "stop_requested": False,
    "iss_execution_active": False,
    "iss_execution_result": None,
}


def reset_autopilot_runtime(target_pass=None):
    autopilot_runtime.update({
        "pass_key": mission_queue_core.get_pass_key(target_pass),
        "target_pass": target_pass,
        "preflight_ok": False,
        "last_preflight_attempt": 0.0,
        "prepared": False,
        "locked": False,
        "record_started": False,
        "record_data": None,
        "process": None,
        "stop_requested": False,
        "iss_execution_active": False,
        "iss_execution_result": None,
    })


def restore_autopilot_receiver(detail):
    """Restore or release the current autopilot reservation exactly once."""
    mission_key = autopilot_runtime.get("pass_key")
    if not mission_key:
        return {"ok": True, "released": False, "reason": "no mission key"}
    status = receiver_manager.get_status()
    reservation = next((
        item for item in status.get("canonical_reservations", {}).values()
        if isinstance(item, dict) and item.get("mission_key") == mission_key
    ), None)
    if reservation is None:
        return {"ok": True, "released": False, "reason": "no reservation"}
    if isinstance(reservation.get("handover"), dict):
        return receiver_manager.restore_handover(
            mission_key=mission_key,
            service_state=service_state,
            service_action=run_systemctl,
            wait_for_service=wait_for_service,
            detail=str(detail),
        )
    receiver_manager.release(mission_key=mission_key, detail=str(detail))
    return {"ok": True, "released": True, "errors": []}


def reconcile_idle_autopilot_runtime():
    """Clear finished/abandoned pass flags only after receiver work is really idle.

    MANUAL/PAUSED used to skip the normal autopilot cleanup loop entirely,
    leaving prepared/locked/record_started True after completed or aborted
    missions.  Those flags incorrectly blocked the dashboard updater forever.
    Never clear a live mission, subprocess, simulator or ISS executor.
    """
    tracked = ("prepared", "locked", "record_started")
    if not any(autopilot_runtime.get(name) for name in tracked):
        return False

    mission = mission_engine_core.get_mission_status()
    phase = str(mission.get("phase") or mission.get("state") or "").upper()
    if mission.get("active_job") is not None or phase not in {"READY", "WAIT FOR PASS"}:
        return False
    if (
        autopilot_runtime.get("process") is not None
        or autopilot_runtime.get("iss_execution_active")
        or mission_simulator.get_status().get("simulator", {}).get("active")
    ):
        return False

    scheduler_mode = str(
        mission_scheduler_core.get_scheduler_status().get("mode") or "MANUAL"
    ).upper()
    recorded = bool(autopilot_runtime.get("record_started"))
    target = autopilot_runtime.get("target_pass") or {}
    mission_type = str(target.get("mission_type") or "weather")

    # Pending preparation under AUTO must remain reserved for the next pass.
    if not recorded and scheduler_mode not in {"MANUAL", "PAUSED"}:
        return False
    # An ISS execution thread may be starting while its active flag is still
    # False. Require a completed result before retiring record_started.
    if (
        recorded
        and mission_type in {"iss_voice", "iss_sstv"}
        and autopilot_runtime.get("iss_execution_result") is None
    ):
        return False

    try:
        restored = restore_autopilot_receiver(
            "Receiver context restored after idle autopilot cleanup"
        )
        if not restored.get("ok"):
            write_log("Managed update: idle receiver restoration still requires attention")
            return False
    except Exception as error:
        write_log(f"Managed update: idle autopilot restoration failed: {error}")
        return False

    reset_autopilot_runtime()
    write_log("Managed update: cleared stale completed/paused autopilot flags")
    return True


def autopilot_prepare_receiver():
    write_log("AUTO: T-90 ontvanger voorbereiden")
    device = device_manager.get_assigned_device("weather")
    if device is None:
        raise RuntimeError("Geen Weather-ontvanger toegewezen")

    conflict_services = device_manager.get_conflicting_services(
        device["id"], exclude_role="weather"
    )
    receiver_manager.begin_handover(
        device["id"],
        mission_key=autopilot_runtime["pass_key"],
        reason="AUTO Weather-missie",
        services=conflict_services,
        service_state=service_state,
        service_action=run_systemctl,
        wait_for_service=wait_for_service,
        previous_profile=state.get_sdr2_state().get("profile"),
    )

    try:
        profiles.set_active_profile("weather")
    except Exception:
        restore_autopilot_receiver(
            "Weather receiver context restored after profile activation failure"
        )
        raise
    write_log(
        f"AUTO: Weather actief op {device['number']} "
        f"({device['serial']}); conflicts={','.join(conflict_services) or 'geen'}"
    )
    event_bus.publish_receiver(
        "INFO",
        "Weather receiver prepared",
        f"{device['number']} ({device['serial']}) is available for AUTO",
        data={
            "device_id": device["id"],
            "serial": device["serial"],
            "conflicting_services": conflict_services,
            "handover_authority": "receiver_manager",
        },
    )


def autopilot_lock_receiver():
    record_data = satdump_core.build_record_command(
        autopilot_runtime.get("target_pass")
    )

    if record_data is None:
        raise RuntimeError("Geen geschikte passage gevonden")

    if not record_data["allowed"]:
        raise RuntimeError(record_data["reason"])

    pass_data = record_data["pass"]
    target = autopilot_runtime["target_pass"]

    if target is not None:
        expected_start = int(target["start_epoch"])
        actual_start = int(pass_data["start"].timestamp())

        if abs(expected_start - actual_start) > 5:
            raise RuntimeError(
                "SatDump-pass wijkt af van de geplande AUTO-pass"
            )

    record_data["output_path"].mkdir(
        parents=True,
        exist_ok=True,
    )

    mission_status = mission_engine_core.get_mission_status()

    if mission_status.get("active_job") is None:
        mission_engine_core.mission_create_job(
            satellite=pass_data["name"],
            frequency=pass_data["frequency"],
            mode=pass_data["mode"],
            pipeline=pass_data["pipeline"],
            output_path=str(record_data["output_path"]),
            receiver=record_data["device"]["number"],
            receiver_id=record_data["device"]["id"],
            receiver_serial=record_data["device"]["serial"],
            min_elevation=pass_data.get("min_elevation"),
            max_elevation=pass_data.get("max_elevation"),
            azimuth=pass_data.get("azimuth"),
            sample_rate=pass_data.get("sample_rate"),
            gain_mode=(record_data.get("rf") or {}).get("gain_mode"),
            gain_db=(record_data.get("rf") or {}).get("gain_db"),
            dc_block=(record_data.get("rf") or {}).get("dc_block"),
            iq_swap=(record_data.get("rf") or {}).get("iq_swap"),
        )

    mission_engine_core.mission_set_state("LOCK RECEIVER")
    autopilot_runtime["record_data"] = record_data

    write_log(
        "AUTO: T-30 receiver gelocked voor "
        f"{pass_data['name']} / {record_data['device']['serial']}"
    )
    event_bus.publish_receiver(
        "SYSTEM",
        "Receiver locked",
        f"{record_data['device']['number']} for {pass_data['name']}",
        data={
            "device_id": record_data["device"]["id"],
            "serial": record_data["device"]["serial"],
            "satellite": pass_data["name"],
            "mission_id": (
                mission_engine_core.get_mission_status().get("active_job") or {}
            ).get("mission_id"),
        },
    )


def set_autopilot_process(process):
    autopilot_runtime["process"] = process


def mission_stop_requested():
    return bool(autopilot_runtime.get("stop_requested"))


def cancel_active_mission(detail="Mission geannuleerd door operator"):
    status = mission_engine_core.get_mission_status()
    if status.get("active_job") is not None:
        mission_engine_core.mission_cancel(detail)


def monitor_auto_record_process(process):
    output_lines = []
    try:
        if process.stdout is not None:
            for raw_line in process.stdout:
                line = raw_line.rstrip("\r\n")
                if not line:
                    continue
                if apply_weather_gain_message(line, record_data=autopilot_runtime.get("record_data"), live=True):
                    continue
                output_lines.append(line)
                write_log(line)
                live_rf.update_line(line)

        process.wait()
        autopilot_runtime["process"] = None

        if mission_stop_requested():
            write_log("AUTO: actieve missie is door operator geannuleerd")
            try:
                live_rf.fail("Mission geannuleerd door operator")
            except Exception as live_error:
                write_log(f"AUTO: Live RF stopstatus kon niet worden gezet: {live_error}")
            cancel_active_mission()
            return

        live_stdout = "\n".join(output_lines)
        record_data = autopilot_runtime.get("record_data") or {}
        output_path = record_data.get("output_path")
        pipeline = (record_data.get("pass") or {}).get("pipeline")

        initial = satdump_core.analyze_satdump_result(
            returncode=process.returncode,
            stdout=live_stdout,
            stderr="",
            output_path=output_path,
            context=satdump_core.build_event_context(record_data),
        )

        decode_data = None
        combined_stdout = live_stdout
        final_returncode = process.returncode

        if (
            initial.get("cadu_bytes", 0) > 0
            and initial.get("image_count", 0) == 0
            and output_path
            and pipeline
        ):
            mission_engine_core.mission_set_state("DECODING")
            write_log(
                "AUTO: live-opname bevat CADU maar nog geen beelden; "
                "offline productdecode gestart"
            )
            event_bus.publish_satdump(
                "INFO",
                "SatDump product decode started",
                "CADU is being processed into METEOR image products",
                data=satdump_core.build_event_context(record_data),
            )

            decode_data = satdump_core.decode_cadu_products(
                output_path=output_path,
                pipeline=pipeline,
                line_callback=lambda line: (
                    write_log(line),
                    live_rf.update_line(line),
                ),
                process_callback=set_autopilot_process,
            )

            if mission_stop_requested():
                write_log("AUTO: productdecode is door operator geannuleerd")
                try:
                    live_rf.fail("Mission geannuleerd door operator")
                except Exception as live_error:
                    write_log(f"AUTO: Live RF stopstatus kon niet worden gezet: {live_error}")
                cancel_active_mission()
                return

            combined_stdout = "\n".join(
                part
                for part in (live_stdout, decode_data.get("stdout", ""))
                if part
            )
            final_returncode = decode_data.get("returncode")
            mission_engine_core.mission_set_state("PROCESSING")

            event_bus.publish_satdump(
                "INFO" if final_returncode == 0 else "WARNING",
                "SatDump product decode completed",
                f"Return code {final_returncode}; output is being validated",
                data={
                    **satdump_core.build_event_context(record_data),
                    "returncode": final_returncode,
                    "command": decode_data.get("command"),
                    "cadu_file": decode_data.get("cadu_file"),
                    "products_dir": decode_data.get("products_dir"),
                    "log_file": decode_data.get("log_file"),
                },
            )

        if mission_stop_requested():
            write_log("AUTO: missie geannuleerd vóór resultaatverwerking")
            try:
                live_rf.fail("Mission geannuleerd door operator")
            except Exception as live_error:
                write_log(f"AUTO: Live RF stopstatus kon niet worden gezet: {live_error}")
            cancel_active_mission()
            return

        analysis = satdump_core.analyze_satdump_result(
            returncode=final_returncode,
            stdout=combined_stdout,
            stderr="",
            output_path=output_path,
            context=satdump_core.build_event_context(record_data),
        )
        live_rf.finish(analysis)

        write_log(
            "AUTO: SatDump-resultaat "
            f"{analysis['result']} - {analysis['detail']}"
        )

        mission_engine_core.mission_set_state("ARCHIVING")

        active_job = (
            mission_engine_core.get_mission_status().get("active_job") or {}
        )
        diagnostics = mission_diagnostics.write_mission_diagnostics(
            mission={
                **active_job,
                "result": analysis.get("result"),
                "detail": analysis.get("detail"),
                "error": analysis.get("error"),
                "peak_snr_db": analysis.get("peak_snr_db"),
                "frames": analysis.get("frames"),
                "cadu_bytes": analysis.get("cadu_bytes"),
                "image_count": analysis.get("image_count"),
                "duration_seconds": record_data.get("timeout_seconds"),
                "ended_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            },
            pass_data=record_data.get("pass") or {},
            rf=record_data.get("rf") or {},
            analysis=analysis,
            live_returncode=process.returncode,
            live_command=record_data.get("command"),
            decode_data=decode_data,
        )

        metrics = {
            "peak_snr_db": analysis.get("peak_snr_db"),
            "frames": analysis.get("frames"),
            "cadu_bytes": analysis.get("cadu_bytes"),
            "image_count": analysis.get("image_count"),
            "duration_seconds": record_data.get("timeout_seconds"),
            "quality_score": diagnostics.get("quality_score"),
            "quality_grade": diagnostics.get("quality_grade"),
            "diagnostics_path": diagnostics.get("diagnostics_file"),
        }

        write_log(
            "AUTO: Mission Summary | "
            f"satellite={record_data.get('pass', {}).get('name', '-')} | "
            f"duration={metrics.get('duration_seconds', '-')}s | "
            f"peak_snr={metrics.get('peak_snr_db')} dB | "
            f"frames={metrics.get('frames', 0)} | "
            f"images={metrics.get('image_count', 0)} | "
            f"result={analysis['result']}"
        )

        mission_engine_core.mission_finish_job(
            success=analysis["success"],
            result=analysis["result"],
            detail=analysis["detail"],
            error=analysis.get("error"),
            metrics=metrics,
        )

    except Exception as error:
        write_log(f"AUTO: procesbewaking mislukt: {error}")
        try:
            live_rf.fail(str(error))
        except Exception as live_rf_error:
            write_log(f"AUTO: Live RF kon niet worden afgerond: {live_rf_error}")

        try:
            mission_engine_core.mission_finish_job(
                success=False,
                error=str(error),
            )
        except Exception as finish_error:
            write_log(
                "AUTO: Mission Job kon niet worden afgerond: "
                f"{finish_error}"
            )

    finally:
        try:
            restored = receiver_manager.restore_handover(
                mission_key=autopilot_runtime.get("pass_key"),
                service_state=service_state,
                service_action=run_systemctl,
                wait_for_service=wait_for_service,
                detail="Weather receiver context restored after mission",
            )
            if not restored.get("ok"):
                write_log(
                    "AUTO ERROR: receiver handover vereist aandacht: "
                    + "; ".join(restored.get("errors") or [])
                )
        except Exception as restore_error:
            write_log(f"AUTO ERROR: receiver handover herstellen mislukt: {restore_error}")
        autopilot_runtime["process"] = None
        mission_engine_core.mission_set_state("READY")
        write_log("AUTO: missie afgerond; oorspronkelijke receivercontext hersteld")
        if autopilot_runtime.get("stop_requested"):
            reset_autopilot_runtime()


def autopilot_start_recording():
    record_data = autopilot_runtime.get("record_data")

    if record_data is None:
        raise RuntimeError(
            "Geen voorbereid SatDump-commando beschikbaar"
        )

    mission_status = mission_engine_core.get_mission_status()
    active_job = mission_status.get("active_job") or {}
    receiver_manager.activate(
        mission_key=autopilot_runtime["pass_key"],
        mission_id=active_job.get("mission_id"),
    )

    gain_selection = satdump_core.resolve_record_gain(record_data)
    if gain_selection["gain_mode"] == "smart":
        mission_engine_core.mission_update_gain(
            gain_mode=gain_selection["gain_mode"],
            gain_db=gain_selection["gain_db"],
            smart_gain=gain_selection.get("smart_gain"),
        )
    satdump_core.align_timeout_to_pass_end(record_data)

    mission_engine_core.mission_set_state("RECORDING")

    process = subprocess.Popen(
        record_data["command"],
        cwd=str(PROJECT_ROOT),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=1,
        start_new_session=True,  # Isolate SatDump and its children for reliable Stop Mission.
    )
    autopilot_runtime["process"] = process
    autopilot_runtime["stop_requested"] = False
    live_rf.start(record_data, process.pid)

    watcher = threading.Thread(
        target=monitor_auto_record_process,
        args=(process,),
        daemon=True,
        name="sdrcc-auto-record-monitor",
    )
    watcher.start()

    write_log(
        "AUTO: SatDump gestart "
        f"(PID {process.pid}) voor "
        f"{record_data['pass']['name']}"
    )
    event_bus.publish_satdump(
        "INFO",
        "SatDump AUTO started",
        f"PID {process.pid} for {record_data['pass']['name']}",
        data={
            **satdump_core.build_event_context(record_data),
            "pid": process.pid,
        },
    )


def run_iss_voice_preflight(target):
    """Check receiver readiness for either ISS Voice or ISS SSTV."""
    checks = []
    mission_type = str(target.get("mission_type") or "iss_voice")
    is_sstv = mission_type == "iss_sstv"
    mission_label = "ISS SSTV" if is_sstv else "ISS Voice"

    mission_status = mission_engine_core.get_mission_status()
    mission_ready = (
        mission_status.get("active_job") is None
        and str(mission_status.get("phase") or "").upper() == "READY"
    )
    checks.append({
        "name": "Mission Engine",
        "ok": mission_ready,
        "detail": "READY en geen actieve Mission Job" if mission_ready else (
            f"Phase={mission_status.get('phase')}, "
            f"active_job={mission_status.get('active_job') is not None}"
        ),
    })

    validation = iss_voice.validate_config()
    checks.append({
        "name": "ISS receiver configuration",
        "ok": bool(validation.get("ok")),
        "detail": "Configuration valid" if validation.get("ok") else "; ".join(validation.get("errors") or []),
    })

    if is_sstv:
        try:
            event = iss_sstv.get_settings()
            target_in_event = iss_sstv.pass_is_in_event(target, event)
            decoder = iss_sstv.decoder_status(event["mode"])
            checks.extend([
                {
                    "name": "ISS SSTV event window",
                    "ok": target_in_event,
                    "detail": event["name"] if target_in_event else "The queued pass no longer fits the configured event window",
                },
                {
                    "name": "ISS SSTV decoder",
                    "ok": bool(decoder["available"]),
                    "detail": f"sstv {decoder.get('version')}" if decoder["available"] else str(decoder.get("error") or "Decoder unavailable"),
                },
            ])
        except (ValueError, OSError) as error:
            checks.append({"name": "ISS SSTV event settings", "ok": False, "detail": str(error)})

    device = device_manager.get_assigned_device("iss_voice")
    device_ok = bool(device and device.get("serial"))
    checks.append({
        "name": "Assigned receiver",
        "ok": device_ok,
        "detail": (
            f"{device.get('number')} / {device.get('serial')}"
            if device_ok else "No receiver assigned to ISS Voice"
        ),
    })

    receiver_available = bool(
        device and receiver_manager.is_available(
            device["id"], mission_key=autopilot_runtime.get("pass_key")
        )
    )
    checks.append({
        "name": "Receiver availability",
        "ok": receiver_available,
        "detail": (
            f"{device.get('number')} is available"
            if receiver_available and device else "Assigned receiver is reserved by another mission"
        ),
    })

    passed = all(item["ok"] for item in checks)
    failed = [item["name"] for item in checks if not item["ok"]]
    result = {
        "passed": passed,
        "status": "OK" if passed else "FAILED",
        "detail": f"All {mission_label} preflight checks passed" if passed else "Failed: " + ", ".join(failed),
        "checks": checks,
    }
    event_bus.publish_preflight(
        "SUCCESS" if passed else "WARNING",
        f"{mission_label} preflight passed" if passed else f"{mission_label} preflight failed",
        result["detail"],
        data={"passed": passed, "failed_checks": failed, "checks": checks, "pass": target},
    )
    return result


def prepare_iss_voice_receiver(target):
    """Validate the configured receiver before the reservation boundary."""
    device = device_manager.get_assigned_device("iss_voice")
    if device is None:
        raise RuntimeError("No receiver assigned to ISS Voice")
    if not receiver_manager.is_available(
        device["id"], mission_key=autopilot_runtime.get("pass_key")
    ):
        raise RuntimeError(f"{device['number']} is reserved by another mission")
    write_log(
        f"AUTO: {target.get('mission_type', 'iss_voice')} receiver prepared: {device['number']} ({device['serial']})"
    )
    event_bus.publish_receiver(
        "INFO",
        f"{target.get('mission_type', 'iss_voice').replace('_', ' ').upper()} receiver prepared",
        f"{device['number']} ({device['serial']}) passed preparation checks",
        data={
            "device_id": device["id"],
            "serial": device["serial"],
            "mission_type": target.get("mission_type", "iss_voice"),
            "pass": target,
        },
    )


def lock_iss_voice_receiver(target):
    """Reserve the configured receiver at the normal mission lock boundary."""
    device = device_manager.get_assigned_device("iss_voice")
    if device is None:
        raise RuntimeError("No receiver assigned to ISS Voice")
    receiver_manager.reserve(
        device["id"],
        mission_key=autopilot_runtime["pass_key"],
        reason=f"AUTO {target.get('mission_type', 'iss_voice').replace('_', ' ').upper()} mission",
    )
    write_log(
        f"AUTO: {target.get('mission_type', 'iss_voice')} receiver locked: {device['number']} ({device['serial']})"
    )
    event_bus.publish_mission(
        "INFO",
        f"{target.get('mission_type', 'iss_voice').replace('_', ' ').upper()} mission locked",
        f"{device['number']} reserved for {target.get('name', 'ISS')}",
        data={
            "device_id": device["id"],
            "serial": device["serial"],
            "mission_type": target.get("mission_type", "iss_voice"),
            "pass": target,
        },
    )


def run_iss_voice_autopilot(target):
    """Execute one queue-selected ISS mission through the flexible receiver lifecycle."""
    mission_label = "ISS SSTV" if target.get("mission_type") == "iss_sstv" else "ISS Voice"
    autopilot_runtime["iss_execution_active"] = True
    try:
        write_log(f"AUTO: {mission_label} execution started for {target.get('name', 'ISS')}")
        result = iss_voice_executor.execute_pass(
            target=target, service_state=service_state, service_action=run_systemctl,
            wait_for_service=wait_for_service,
            mission_key=autopilot_runtime.get("pass_key"),
        )
        autopilot_runtime["iss_execution_result"] = result
        write_log(f"AUTO: {mission_label} execution PASS: {result['mission']['mission_id']}")
    except Exception as error:
        autopilot_runtime["iss_execution_result"] = {"ok": False, "error": str(error)}
        write_log(f"AUTO: {mission_label} execution FAILED: {error}")
        event_bus.publish_mission("ERROR", f"{mission_label} mission failed", str(error), data={"pass": target})
    finally:
        autopilot_runtime["iss_execution_active"] = False


def mission_autopilot_worker():
    write_log("Mission autopilot gestart")

    while True:
        try:
            scheduler = mission_scheduler_core.get_scheduler_status()
            mode = str(scheduler.get("mode") or "MANUAL").upper()
            next_pass = scheduler.get("next_pass")

            if mode in {"MANUAL", "PAUSED"}:
                reconcile_idle_autopilot_runtime()
                time.sleep(AUTOPILOT_POLL_SECONDS)
                continue

            # A saved SSTV event can change an already selected Voice pass (and
            # vice versa). Retire only a waiting ISS contract; never disturb a
            # prepared/locked receiver or running capture. Re-read the planner
            # on the following loop rather than reuse a possibly stale snapshot.
            waiting_target = autopilot_runtime.get("target_pass") or {}
            if waiting_target.get("mission_type") in {"iss_voice", "iss_sstv"} and (
                iss_sstv.target_needs_replan(autopilot_runtime, iss_sstv.get_settings())
            ):
                write_log("AUTO: ISS event changed; refreshing waiting pass")
                reset_autopilot_runtime()
                time.sleep(AUTOPILOT_POLL_SECONDS)
                continue

            if mission_queue_core.is_pass_skipped(next_pass):
                if autopilot_runtime.get("target_pass") and not autopilot_runtime.get("record_started"):
                    restore_autopilot_receiver(
                        "Receiver context restored after Mission Queue skip"
                    )
                    reset_autopilot_runtime()
                time.sleep(AUTOPILOT_POLL_SECONDS)
                continue

            if autopilot_runtime["target_pass"] is None and next_pass is not None:
                reset_autopilot_runtime(next_pass)
                write_log(
                    "AUTO: passage geselecteerd: "
                    f"{next_pass['name']} at {next_pass['start']}"
                )
                event_bus.publish_automation(
                    "INFO",
                    "Pass selected",
                    f"{next_pass['name']} at {next_pass['start']}",
                    data={"pass": next_pass},
                )

            target = autopilot_runtime["target_pass"]

            if target is None:
                time.sleep(AUTOPILOT_POLL_SECONDS)
                continue

            # A queue override can be changed while a target is already prepared.
            if mission_queue_core.is_pass_skipped(target) and not autopilot_runtime.get("record_started"):
                write_log(f"AUTO: passage overgeslagen via Mission Queue: {target.get('name', '-')}")
                restore_autopilot_receiver(
                    "Receiver context restored after Mission Queue override"
                )
                reset_autopilot_runtime()
                time.sleep(AUTOPILOT_POLL_SECONDS)
                continue

            now_epoch = int(time.time())
            start_epoch = int(target["start_epoch"])
            end_epoch = int(target["end_epoch"])
            seconds_until_start = start_epoch - now_epoch

            mission_type = str(target.get("mission_type") or "weather")
            config = scheduler["observer"]["config"]
            preflight_seconds = int(config["preflight_seconds"])
            prepare_seconds = int(config["prepare_seconds"])
            lock_seconds = int(config["lock_seconds"])

            if mission_type in {"iss_voice", "iss_sstv"}:
                if (
                    0 < seconds_until_start <= preflight_seconds
                    and not autopilot_runtime["preflight_ok"]
                    and time.monotonic() - autopilot_runtime["last_preflight_attempt"] >= 10
                ):
                    autopilot_runtime["last_preflight_attempt"] = time.monotonic()
                    result = run_iss_voice_preflight(target)
                    if result["passed"]:
                        autopilot_runtime["preflight_ok"] = True
                        write_log(f"AUTO: {mission_type.replace('_', ' ').upper()} preflight OK for {target['name']}")
                    else:
                        write_log(f"AUTO: {mission_type.replace('_', ' ').upper()} preflight FAILED: {result['detail']}")

                if (
                    0 < seconds_until_start <= prepare_seconds
                    and autopilot_runtime["preflight_ok"]
                    and not autopilot_runtime["prepared"]
                ):
                    prepare_iss_voice_receiver(target)
                    autopilot_runtime["prepared"] = True

                if (
                    0 < seconds_until_start <= lock_seconds
                    and autopilot_runtime["prepared"]
                    and not autopilot_runtime["locked"]
                ):
                    lock_iss_voice_receiver(target)
                    autopilot_runtime["locked"] = True

                if (
                    -2 <= seconds_until_start <= 1
                    and autopilot_runtime["locked"]
                    and not autopilot_runtime["record_started"]
                ):
                    autopilot_runtime["record_started"] = True
                    threading.Thread(
                        target=run_iss_voice_autopilot, args=(dict(target),), daemon=True,
                        name="sdrcc-iss-voice-executor",
                    ).start()

                if now_epoch > end_epoch and not autopilot_runtime["record_started"]:
                    try:
                        restore_autopilot_receiver(
                            f"{mission_type.replace('_', ' ').upper()} pass missed before execution"
                        )
                    except Exception as restore_error:
                        write_log(f"AUTO: {mission_type.replace('_', ' ').upper()} reservation restore failed: {restore_error}")
                    write_log(f"AUTO: {mission_type.replace('_', ' ').upper()} pass missed without recording")
                    reset_autopilot_runtime()

                if (
                    autopilot_runtime["record_started"]
                    and not autopilot_runtime.get("iss_execution_active")
                    and autopilot_runtime.get("iss_execution_result") is not None
                ):
                    reset_autopilot_runtime()
                time.sleep(AUTOPILOT_POLL_SECONDS)
                continue

            if (
                0 < seconds_until_start <= preflight_seconds
                and not autopilot_runtime["preflight_ok"]
                and time.monotonic() - autopilot_runtime["last_preflight_attempt"] >= 10
            ):
                autopilot_runtime["last_preflight_attempt"] = time.monotonic()
                result = mission_preflight.run_preflight()
                if result["passed"]:
                    autopilot_runtime["preflight_ok"] = True
                    write_log(f"AUTO: preflight OK voor {target['name']}")
                else:
                    write_log(f"AUTO: preflight FAILED: {result['detail']}")

            if (
                0 < seconds_until_start <= prepare_seconds
                and autopilot_runtime["preflight_ok"]
                and not autopilot_runtime["prepared"]
            ):
                autopilot_prepare_receiver()
                autopilot_runtime["prepared"] = True

            if (
                0 < seconds_until_start <= lock_seconds
                and autopilot_runtime["prepared"]
                and not autopilot_runtime["locked"]
            ):
                autopilot_lock_receiver()
                autopilot_runtime["locked"] = True

            if (
                -2 <= seconds_until_start <= 1
                and autopilot_runtime["locked"]
                and not autopilot_runtime["record_started"]
            ):
                autopilot_runtime["record_started"] = True
                autopilot_start_recording()

            if now_epoch > end_epoch and not autopilot_runtime["record_started"]:
                write_log("AUTO: passage gemist zonder opname; ontvangers herstellen")
                if autopilot_runtime.get("prepared"):
                    restored = restore_autopilot_receiver(
                        "Weather receiver context restored after missed pass"
                    )
                    if not restored.get("ok"):
                        write_log(
                            "AUTO ERROR: herstel na gemiste passage vereist aandacht: "
                            + "; ".join(restored.get("errors") or [])
                        )
                mission_engine_core.mission_reset()
                reset_autopilot_runtime()

            if (
                autopilot_runtime["record_started"]
                and mission_engine_core.get_mission_status()["active_job"] is None
                and mission_engine_core.get_mission_status()["phase"] == "READY"
                and not autopilot_runtime.get("stop_requested")
            ):
                reset_autopilot_runtime()

        except Exception as error:
            write_log(f"Mission autopilot fout: {error}")
            event_bus.publish_automation(
                "ERROR",
                "Mission autopilot error",
                str(error),
                data={"pass": autopilot_runtime.get("target_pass")},
            )
            time.sleep(2)

        time.sleep(AUTOPILOT_POLL_SECONDS)

def start_mission_autopilot():
    worker = threading.Thread(
        target=mission_autopilot_worker,
        daemon=True,
        name="sdrcc-mission-autopilot",
    )
    worker.start()
    return worker


@app.route("/")
def index():
    from core.features import intelligence_features
    caps=intelligence_features()
    return render_template("index.html", features=get_features(), ai_adsb_available=caps["adsb"], ai_ais_available=caps["ais"], asset_version=update_manager.installed_version(), ais_viewer_port=update_manager.ais_viewer_status()["port"])


@app.route("/map-lab")
def traffic_map_lab():
    """Standalone, read-only ADS-B/AIS 2D/3D preview."""
    return render_template("traffic_map_lab.html", asset_version=update_manager.installed_version(),
                           bridge_view=False, bridge_enabled=app.config["BRIDGE_DISPLAY_ENABLED"])


@app.route("/api/map-lab/traffic")
def api_traffic_map_lab():
    """Read live positions only; never operate receiver hardware."""
    return jsonify(traffic_map_core.snapshot())

@app.route("/api/map-lab/intelligence-zones")
def api_traffic_map_intelligence_zones():
    """Read cached public map context and anonymized learned cells only."""
    from core import local_ai_zones
    if not get_features().get("ais", True):
        return jsonify(type="FeatureCollection", features=[], geography={"status":"unavailable","enabled":False})
    return jsonify(local_ai_zones.overlay(PROJECT_ROOT))


@app.route("/api/map-lab/ais-tracks")
def api_traffic_map_all_ais_tracks():
    """Read-only AIS-Catcher paths, clipped to a bounded 1–60 minute interval."""
    try:
        minutes = int(request.args.get("minutes", "15"))
    except (TypeError, ValueError):
        minutes = 15
    return jsonify(traffic_map_core.all_tracks_snapshot(minutes=max(1, min(60, minutes))))


@app.route("/api/map-lab/ais-track/<mmsi>")
def api_traffic_map_ais_track(mmsi):
    """Selected AIS-Catcher native track; read-only and loopback only."""
    result = traffic_map_core.track_snapshot(mmsi)
    return jsonify(result), (200 if result["ok"] else 400)


@app.route("/api/own-fleet", methods=["GET", "POST"])
def api_own_fleet():
    """Operator-only local fleet configuration; never change receiver state."""
    if not get_features().get("ais", True):
        return jsonify({"ok": False, "message": "AIS is not installed."}), 404
    try:
        if request.method == "POST":
            if request.content_length is None or request.content_length > 65536:
                return jsonify({"ok": False, "message": "Invalid fleet request size."}), 400
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict) or ("vessels" not in payload or set(payload) - {"vessels", "color"}):
                return jsonify({"ok": False, "message": "Invalid fleet settings."}), 400
            if "color" in payload:
                emergency_monitor.ring_color(payload["color"])
            rows = traffic_map_highlights.save_fleet(payload["vessels"])
            if "color" in payload:
                traffic_map_highlights.save_fleet_color(payload["color"])
        else:
            rows = traffic_map_highlights.fleet_settings()
        return jsonify({"ok": True, "vessels": rows, "color": traffic_map_highlights.fleet_color()})
    except ValueError as error:
        return jsonify({"ok": False, "message": str(error)}), 400
    except OSError:
        return jsonify({"ok": False, "message": "Own Fleet storage unavailable."}), 500


@app.route("/api/map-lab/highlights")
def api_traffic_map_highlights():
    """Read-only emergency vessel and validated ATIS-AIS indicators."""
    return jsonify(traffic_map_highlights.snapshot())

@app.route("/api/map-lab/vts-sectors")
def api_traffic_map_vts_sectors():
    """Optional read-only local Rijnmond sector overlay from AIS-Catcher plugin."""
    return jsonify(traffic_map_sectors.snapshot())

@app.route("/api/map-lab/rws/<kind>", methods=["GET"])
def api_traffic_map_rws(kind):
    """Same-origin, read-only RWS WaterWebservices measurements.

    Only four predefined official observations are permitted; the browser
    cannot choose an upstream URL, station, process or time range.
    """
    if kind not in traffic_map_rws.KINDS:
        return jsonify({"ok": False, "error": "unsupported_measurement"}), 404
    result = traffic_map_rws.fetch(kind)
    response = jsonify(result)
    response.headers["Cache-Control"] = "no-store"
    return response, (200 if result["ok"] else 503)


@app.route("/api/map-lab/aircraft-photo/<hex_id>")
def api_traffic_map_aircraft_photo(hex_id):
    """Optional on-click photo lookup; bounded ICAO hex and trusted source URLs."""
    return jsonify(traffic_map_aircraft_photo.lookup(
        hex_id, request.args.get("reg", ""), request.args.get("icaoType", "")))


@app.route("/api/mobile/capabilities")
def api_mobile_capabilities():
    """Read-only installed/disabled feature detection for responsive Mobile UI."""
    try:
        return jsonify(mobile_capabilities_core.get_snapshot()), 200
    except Exception as error:
        write_log(f"Mobile capability detection failed: {error}")
        return jsonify({
            "ok": False,
            "read_only": True,
            "error": "Mobile feature detection unavailable",
            "components": {},
        }), 503


@app.route("/api/status")
def api_status():
    include_logs = str(request.args.get("include_logs", "1")).strip().lower() not in {
        "0",
        "false",
        "no",
    }
    return jsonify(get_dashboard_data(include_logs=include_logs))


@app.route("/api/logs")
def api_logs():
    """Read one fixed log source without controlling or mutating its service."""

    payload = log_sources.read_source(
        request.args.get("source", "sdrcc"),
        request.args.get("limit", log_sources.DEFAULT_LIMIT),
    )
    if payload.get("ok"):
        return jsonify(payload)
    status_code = 400 if payload.get("error") == "Unknown log source." else 503
    return jsonify(payload), status_code



@app.route("/api/home-position", methods=["GET", "POST"])
def api_home_position():
    """Read or update the single station-location authority in station.yaml."""
    if request.method == "GET":
        try:
            return jsonify({
                "ok": True,
                "authority": "config/station.yaml:station",
                "position": config_core.get_home_position(),
            })
        except (ValueError, OSError, KeyError) as error:
            return jsonify({"ok": False, "message": str(error)}), 500

    mission = get_mission_data_for_status()
    scheduler = mission_scheduler_core.get_scheduler_status()
    mission_phase = str(mission.get("state") or mission.get("phase") or "").upper()
    observer_phase = str((scheduler.get("observer") or {}).get("phase") or "").upper()
    blocked = mission_phase not in {"", "READY", "WAIT FOR PASS"} or observer_phase in {
        "PREPARE RECEIVER", "FINAL APPROACH", "PASS ACTIVE"
    }
    if blocked:
        return jsonify({
            "ok": False,
            "message": "Home Position is locked while a mission is active or preparing.",
        }), 409

    try:
        position = config_core.set_home_position(request.get_json(silent=True) or {})
        satellite_view_core.invalidate_cache()
        write_log(
            "Home Position changed: "
            f"{position['location']} "
            f"{position['latitude']:.6f}, {position['longitude']:.6f}, "
            f"{position['altitude_m']:.1f} m"
        )
        event_bus.publish_system(
            "SYSTEM",
            "Home Position updated",
            (
                f"{position['location']} · "
                f"{position['latitude']:.6f}, {position['longitude']:.6f} · "
                f"{position['altitude_m']:.1f} m"
            ),
            data={"home_position": position},
        )
        return jsonify({
            "ok": True,
            "authority": "config/station.yaml:station",
            "position": position,
            "message": (
                "Home Position saved. Radio View, satellite planning and "
                "station-relative Doppler now use this position."
            ),
        })
    except ValueError as error:
        return jsonify({"ok": False, "message": str(error)}), 400
    except OSError as error:
        return jsonify({
            "ok": False,
            "message": f"Home Position could not be saved: {error}",
        }), 500


@app.route("/api/satellite-view")
def api_satellite_view():
    """Read-only live geometry for the Radio View world map."""
    try:
        snapshot = satellite_view_core.get_snapshot()
        return jsonify(snapshot), (200 if snapshot.get("ok") else 503)
    except Exception as error:
        return jsonify({
            "ok": False,
            "authority": satellite_view_core.AUTHORITY,
            "error": str(error),
            "satellites": [],
        }), 503



@app.route("/api/iss-voice/audio-monitor", methods=["GET"])
def api_iss_voice_audio_monitor():
    """Read-only status for the ISS Voice live-audio foundation."""
    try:
        return jsonify(iss_voice_audio_monitor.get_status())
    except Exception as error:
        return jsonify({"ok": False, "authority": "observer_only", "error": str(error)}), 500


@app.route("/api/iss-voice/audio-stream", methods=["GET"])
def api_iss_voice_audio_stream():
    """Stream read-only live PCM audio from the active ISS IQ recording."""
    mission_id = str(request.args.get("mission_id") or "").strip()
    if not mission_id:
        return jsonify({"ok": False, "error": "mission_id ontbreekt"}), 400
    try:
        generator = iss_voice_audio_monitor.stream_wav(mission_id)
        return Response(
            stream_with_context(generator),
            mimetype="audio/wav",
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate",
                "Pragma": "no-cache",
                "X-Content-Type-Options": "nosniff",
            },
        )
    except (ValueError, RuntimeError) as error:
        return jsonify({"ok": False, "authority": "observer_only", "error": str(error)}), 409


@app.route("/api/mission-operations")
def api_mission_operations():
    try:
        return jsonify(mission_operations.get_snapshot())
    except Exception as error:
        return jsonify({
            "ok": False,
            "error": str(error),
        }), 500



@app.route("/api/plugins", methods=["GET"])
def api_plugins():
    """Expose the central read-only plugin registry."""
    include_planned = request.args.get(
        "include_planned",
        default="true",
        type=str,
    ).strip().lower() not in {"0", "false", "no", "off"}

    validation = plugin_registry.validate_registry(
        assignment_roles=config_core.get_assignment_roles(),
    )
    if not validation["ok"]:
        return jsonify({
            "ok": False,
            "read_only": True,
            "source": "plugin_registry",
            "validation": validation,
            "plugins": [],
        }), 500

    payload = plugin_registry.get_registry_snapshot(
        include_planned=include_planned,
    )
    payload["validation"] = validation
    return jsonify(payload)


@app.route("/api/traffic-voice", methods=["GET"])
def api_traffic_voice():
    """Expose Traffic Voice configuration and observed runtime."""
    try:
        snapshot = traffic_voice_core.get_snapshot()
        return jsonify(snapshot), 200 if snapshot.get("ok") else 500
    except Exception as error:
        return jsonify({
            "ok": False,
            "version": "0.55.0e",
            "source": "traffic_voice",
            "read_only": False,
            "foundation_only": False,
            "execution_enabled": True,
            "error": str(error),
        }), 500



@app.route("/api/reception-analytics", methods=["GET"])
def api_reception_analytics():
    try:return jsonify(reception_analytics.report(request.args.get("period","24h")))
    except ValueError as error:return jsonify({"ok":False,"error":str(error)}),400

@app.route("/api/reception-analytics/reset", methods=["POST"])
def api_reception_analytics_reset():
    """Confirm before permanently deleting Reception Analytics samples."""
    payload=request.get_json(silent=True)
    if (not request.is_json or not isinstance(payload,dict) or
            payload.get("confirm")!="RESET_ALL_RECEPTION_ANALYTICS"):
        return jsonify({"ok":False,"error":"Explicit reset confirmation required"}),400
    try:
        result=reception_analytics.reset_all_stats()
        write_log("Reception Analytics reset: "+
            f"{result['deleted_reception_samples']} RF samples and "+
            f"{result['deleted_atis_events']} ATIS events")
        return jsonify(result)
    except Exception:
        app.logger.exception("Reception Analytics reset failed")
        return jsonify({"ok":False,"error":"Could not reset statistics; check SDRCC logs"}),500


@app.route("/api/hf-monitor", methods=["GET"])
def api_hf_monitor():
    """Expose HF configuration and measured live runtime."""
    try:
        snapshot = hf_monitor_core.get_snapshot()
        return jsonify(snapshot), 200 if snapshot.get("ok") else 500
    except Exception as error:
        return jsonify({
            "ok": False,
            "version": "0.56.0d",
            "source": "hf_monitor",
            "read_only": False,
            "foundation_only": False,
            "execution_enabled": True,
            "start_allowed": False,
            "error": str(error),
        }), 500


@app.route("/api/hf-monitor/action", methods=["POST"])
def api_hf_monitor_action():
    """Run bounded HF lifecycle or retune the existing live backend."""
    payload = request.get_json(silent=True) or {}
    action = str(payload.get("action") or "").strip().lower()
    if action not in {"start", "stop", "retune", "rf_settings"}:
        return jsonify({
            "ok": False,
            "message": f"Niet-ondersteunde HF Monitor-actie: {action or '<leeg>'}.",
            "supported_actions": ["start", "stop", "retune", "rf_settings"],
        }), 400
    try:
        if action == "start":
            result = hf_monitor_controller.start(
                payload.get("selection") or {},
                service_state=service_state,
                service_action=run_systemctl,
                wait_for_service=wait_for_service,
            )
        elif action == "stop":
            result = hf_monitor_controller.stop(
                service_state=service_state,
                service_action=run_systemctl,
                wait_for_service=wait_for_service,
            )
        elif action == "retune":
            result = hf_monitor_controller.retune(payload.get("selection") or {})
        else:
            result = hf_monitor_controller.update_rf_controls(payload.get("rf_controls") or {})
        receiver_authority.invalidate_cache()
        write_log(f"HF Monitor {action}: {result['message']}")
        result["snapshot"] = hf_monitor_core.get_snapshot()
        return jsonify(result)
    except ValueError as error:
        write_log(f"HF Monitor {action} rejected: {error}")
        return jsonify({
            "ok": False,
            "action": action,
            "message": str(error),
            "configuration_authority": "config/hf_monitor.yaml",
        }), 400
    except RuntimeError as error:
        message = str(error)
        write_log(f"HF Monitor {action} failed: {message}")
        status_code = 409 if any(
            marker in message.lower()
            for marker in ("gereserveerd", "handover", "sessie", "missie", "draait al")
        ) else 500
        return jsonify({
            "ok": False,
            "action": action,
            "message": message,
            "receiver_authority": "receiver_manager",
            "service_authority": "existing_dashboard_systemctl_path",
        }), status_code


@app.route("/api/hf-monitor/audio-stream", methods=["GET"])
def api_hf_monitor_audio_stream():
    """Stream the live HF demodulator output as mono PCM16 WAV."""
    try:
        generator = hf_monitor_backend.stream_wav()
        return Response(
            stream_with_context(generator),
            mimetype="audio/wav",
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate",
                "Pragma": "no-cache",
                "X-Content-Type-Options": "nosniff",
            },
        )
    except RuntimeError as error:
        return jsonify({
            "ok": False,
            "authority": "hf_audio_bridge",
            "error": str(error),
        }), 409


@app.route("/api/traffic-voice/channel-list.xlsx", methods=["GET"])
def api_traffic_voice_channel_list_export():
    try:
        content = traffic_voice_core.export_channel_list_xlsx()
        return send_file(BytesIO(content), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", as_attachment=True, download_name="sdrcc-traffic-voice-channel-list.xlsx", max_age=0)
    except ValueError as error:
        return jsonify({"ok": False, "message": str(error)}), 400
    except Exception as error:
        write_log(f"Traffic Voice channel export failed: {error}")
        return jsonify({"ok": False, "message": "Channel list export failed."}), 500


@app.route("/api/traffic-voice/channel-list/import", methods=["POST"])
def api_traffic_voice_channel_list_import():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        return jsonify({"ok": False, "message": "Select an .xlsx channel list first."}), 400
    if not upload.filename.lower().endswith(".xlsx"):
        return jsonify({"ok": False, "message": "Only .xlsx channel lists are accepted."}), 400
    try:
        result = traffic_voice_core.import_channel_list_xlsx(upload.read(), source_name=upload.filename)
        write_log(f"Traffic Voice channel list imported: marine={result['marine_channels']} aviation={result['aviation_channels']}")
        result["snapshot"] = traffic_voice_core.get_snapshot()
        return jsonify(result), 200
    except ValueError as error:
        write_log(f"Traffic Voice channel import rejected: {error}")
        return jsonify({"ok": False, "message": str(error), "configuration_authority": "config/traffic_voice.yaml"}), 400
    except Exception as error:
        write_log(f"Traffic Voice channel import failed: {error}")
        return jsonify({"ok": False, "message": "Channel list import failed."}), 500


@app.route("/api/traffic-voice/action", methods=["POST"])
@receiver_manager.service_control_serialized
def api_traffic_voice_action():
    """Run bounded Traffic Voice transactions via existing service authority."""
    payload = request.get_json(silent=True) or {}
    action = str(payload.get("action") or "").strip().lower()
    if action not in {"start_marine", "start_airband", "stop", "apply_settings"}:
        return jsonify({
            "ok": False,
            "message": f"Niet-ondersteunde Traffic Voice-actie: {action or '<leeg>'}.",
            "supported_actions": ["start_marine", "start_airband", "stop", "apply_settings"],
        }), 400
    if action == "start_airband" and not get_features()["adsb"]:
        return jsonify({"ok": False, "action": action,
                        "message": "Airband + ADS-B is not installed."}), 400
    try:
        if action == "start_marine":
            traffic_voice_audio.ensure_listener()
            result = traffic_voice_controller.start_marine(
                service_state=service_state,
                service_action=run_systemctl,
                wait_for_service=wait_for_service,
            )
        elif action == "start_airband":
            traffic_voice_audio.ensure_listener()
            result = traffic_voice_controller.start_airband(
                service_state=service_state,
                service_action=run_systemctl,
                wait_for_service=wait_for_service,
            )
        elif action == "stop":
            receiver_manager.cancel_service_recovery("traffic_voice")
            result = traffic_voice_controller.stop(
                service_state=service_state,
                service_action=run_systemctl,
                wait_for_service=wait_for_service,
            )
        else:
            result = traffic_voice_controller.apply_receiver_settings(
                payload.get("settings") or {},
                service_state=service_state,
                service_action=run_systemctl,
                wait_for_service=wait_for_service,
            )
        receiver_authority.invalidate_cache()
        write_log(f"Traffic Voice {action}: {result['message']}")
        result["snapshot"] = traffic_voice_core.get_snapshot()
        return jsonify(result)
    except ValueError as error:
        message = str(error)
        write_log(f"Traffic Voice {action} rejected: {message}")
        return jsonify({
            "ok": False,
            "action": action,
            "message": message,
            "configuration_authority": "config/traffic_voice.yaml",
        }), 400
    except RuntimeError as error:
        message = str(error)
        status_code = 409 if (
            "actieve missie" in message
            or "gereserveerd" in message
            or "receiver-handover" in message
        ) else 500
        write_log(f"Traffic Voice {action} failed: {message}")
        return jsonify({
            "ok": False,
            "action": action,
            "message": message,
            "receiver_authority": "receiver_manager",
            "service_authority": "existing_dashboard_systemctl_path",
        }), status_code
    except Exception as error:
        write_log(f"Traffic Voice {action} failed: {error}")
        return jsonify({"ok": False, "action": action, "message": str(error)}), 500


@app.route("/api/traffic-voice/audio-stream", methods=["GET"])
def api_traffic_voice_audio_stream():
    """Stream the localhost backend audio bridge as PCM16 WAV."""
    try:
        speech_filter = request.args.get("speech_filter", "normal")
        if speech_filter not in traffic_voice_audio.SPEECH_FILTERS:
            return jsonify({"ok": False, "error": "Unknown speech filter"}), 400
        denoise = request.args.get("denoise", "off")
        mode = request.args.get("mode")
        if denoise not in ("off", "speex", "rnnoise") or mode not in (None, "marine_ais", "airband_adsb"):
            return jsonify({"ok": False, "error": "Unknown audio processing setting"}), 400
        generator = traffic_voice_audio.stream_wav(speech_filter, denoise, mode)
        return Response(
            stream_with_context(generator),
            mimetype="audio/wav",
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate",
                "Pragma": "no-cache",
                "X-Content-Type-Options": "nosniff",
            },
        )
    except RuntimeError as error:
        return jsonify({
            "ok": False,
            "authority": "audio_bridge_only",
            "error": str(error),
        }), 409


@app.route("/api/traffic-voice/recordings/<recording_id>.wav", methods=["GET"])
def api_traffic_voice_recording(recording_id):
    """Serve one of the four most recent completed Marine transmissions."""
    recording = traffic_voice_audio.get_recording_wav(recording_id)
    if recording is None:
        abort(404)
    return Response(
        recording,
        mimetype="audio/wav",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.route("/api/traffic-voice/recordings/<recording_id>/save", methods=["POST"])
def api_traffic_voice_recording_save(recording_id):
    """Permanently save one completed temporary Marine replay."""
    try:
        result = traffic_voice_audio.save_recording(
            recording_id, request.get_json(silent=True) or {},
        )
        write_log(f"Marine replay saved: {result['filename']}")
        return jsonify(result)
    except ValueError as error:
        return jsonify({"ok": False, "message": str(error)}), 404
    except OSError as error:
        return jsonify({"ok": False, "message": f"Could not save recording: {error}"}), 500


@app.route("/api/traffic-voice/vessel-photo", methods=["GET"])
def api_traffic_voice_vessel_photo():
    """Only the enabled browser requests credited photos; Rensen JPEGs are branded."""
    try:
        values = tuple(request.args.get(key, "") for key in ("mmsi", "shipname", "imo", "eni"))
        result = traffic_voice_vessel_photo.lookup(*values)
        if result.get("ok") and result.get("source") == "Rensen-Driessen":
            from importlib.util import find_spec
            if find_spec("PIL") is not None:
                from urllib.parse import urlencode
                result["source_image_url"] = result["image_url"]
                result["image_url"] = "/api/traffic-voice/vessel-photo/branded?" + urlencode(
                    dict(zip(("mmsi", "shipname", "imo", "eni"), values))
                )
                result["logo_embedded"] = True
                result["logo_overlay"] = False
        return jsonify(result), 200
    except ValueError as error:
        return jsonify({"ok": False, "status": "invalid", "message": str(error)}), 400


@app.route("/api/traffic-voice/vessel-photo/branded", methods=["GET"])
def api_traffic_voice_rensen_driessen_photo():
    """Return the branded JPEG; never serve the unstamped Rensen original."""
    try:
        values = tuple(request.args.get(key, "") for key in ("mmsi", "shipname", "imo", "eni"))
        result = traffic_voice_vessel_photo.lookup(*values)
        if not result.get("ok") or result.get("source") != "Rensen-Driessen":
            abort(404)
        image_bytes = traffic_voice_rensendriessen_image.render(result["image_url"])
        return send_file(BytesIO(image_bytes), mimetype="image/jpeg",
                         download_name="Rensen-Driessen-vessel.jpg", max_age=900)
    except (OSError, ValueError):
        abort(502)


@app.route("/api/plugin-runtime", methods=["GET"])
def api_plugin_runtime():
    """Expose the read-only plugin runtime observation snapshot."""
    include_planned = request.args.get(
        "include_planned",
        default="true",
        type=str,
    ).strip().lower() not in {"0", "false", "no", "off"}

    try:
        return jsonify(plugin_runtime_core.get_snapshot(
            include_planned=include_planned,
        ))
    except Exception as error:
        return jsonify({
            "ok": False,
            "read_only": True,
            "metadata_authority": "plugin_registry",
            "receiver_authority": "receiver_manager",
            "source": "plugin_runtime",
            "error": str(error),
            "plugins": [],
        }), 500



@app.route("/api/plugin-execution-runtime", methods=["GET"])
def api_plugin_execution_runtime():
    """Expose the observer-only plugin execution lifecycle foundation."""
    include_planned = request.args.get("include_planned", default="true", type=str).strip().lower() not in {"0", "false", "no", "off"}
    try:
        return jsonify(plugin_execution_runtime_core.get_snapshot(include_planned=include_planned))
    except Exception as error:
        return jsonify({"ok": False, "read_only": True, "foundation_only": True, "behavior_changed": False, "error": str(error), "plugins": []}), 500


@app.route("/api/receiver-inventory", methods=["GET"])
def api_receiver_inventory():
    """Expose the read-only physical-to-runtime receiver inventory."""
    try:
        snapshot = receiver_inventory_core.get_snapshot()
        snapshot["assignment_verification"] = receiver_authority.get_snapshot()
        return jsonify(snapshot)
    except Exception as error:
        return jsonify({"ok": False, "read_only": True, "error": str(error), "receivers": []}), 500

@app.route("/api/plugin-health", methods=["GET"])
def api_plugin_health():
    """Expose the read-only plugin health and validation snapshot."""
    include_planned = request.args.get(
        "include_planned",
        default="true",
        type=str,
    ).strip().lower() not in {"0", "false", "no", "off"}

    try:
        return jsonify(plugin_health_core.get_snapshot(
            include_planned=include_planned,
        ))
    except Exception as error:
        return jsonify({
            "ok": False,
            "read_only": True,
            "metadata_authority": "plugin_registry",
            "receiver_authority": "receiver_manager",
            "runtime_source": "plugin_runtime",
            "source": "plugin_health",
            "error": str(error),
            "plugins": [],
        }), 500


@app.route("/api/execution-plan-consumers", methods=["GET"])
def api_execution_plan_consumers():
    return jsonify(execution_plan_consumer_core.get_snapshot())


@app.route("/api/execution-journal", methods=["GET"])
def api_execution_journal():
    """Expose observer-only Execution Plan journal entries."""
    limit = request.args.get("limit", default=100, type=int)
    offset = request.args.get("offset", default=0, type=int)
    plugin_id = request.args.get("plugin", default=None, type=str)
    status = request.args.get("status", default=None, type=str)
    execution_id = request.args.get("execution_id", default=None, type=str)
    return jsonify(execution_journal_core.get_snapshot(
        limit=limit,
        offset=offset,
        plugin_id=plugin_id,
        status=status,
        execution_id=execution_id,
    ))


@app.route("/api/plugin-manager", methods=["GET"])
def api_plugin_manager():
    """Expose the central read-only Plugin Manager facade."""
    include_planned = request.args.get(
        "include_planned",
        default="true",
        type=str,
    ).strip().lower() not in {"0", "false", "no", "off"}

    try:
        return jsonify(plugin_manager_core.get_snapshot(
            include_planned=include_planned,
        ))
    except Exception as error:
        return jsonify({
            "ok": False,
            "read_only": True,
            "source": "plugin_manager",
            "metadata_authority": "plugin_registry",
            "receiver_authority": "receiver_manager",
            "runtime_source": "plugin_runtime",
            "health_source": "plugin_health",
            "error": str(error),
            "plugins": [],
        }), 500


@app.route("/api/plugin-manager/<plugin_id>/action", methods=["POST"])
def api_plugin_manager_action(plugin_id):
    """Execute an enabled service plugin through existing authority.

    v0.45.0 enables Weather through the existing Mission Scheduler/autopilot
    and keeps AIS/ADS-B on handle_service_action(). No direct SatDump or new
    service-control authority is introduced.
    """
    normalized_plugin = str(plugin_id or "").strip().lower()
    payload = request.get_json(silent=True) or {}
    normalized_action = str(payload.get("action") or "").strip().lower()

    if normalized_plugin == "weather":
        if normalized_action == "start":
            mission_status = mission_engine_core.get_mission_status()
            active_job = mission_status.get("active_job")
            active_runtime = any((
                autopilot_runtime.get("prepared"),
                autopilot_runtime.get("locked"),
                autopilot_runtime.get("record_started"),
                autopilot_runtime.get("process") is not None,
            ))
            if active_job is not None or active_runtime:
                return jsonify({
                    "ok": False,
                    "message": "Er is al een Weather-missie actief of in voorbereiding.",
                    "plugin_id": "weather",
                    "execution_enabled": True,
                    "authority": "existing_mission_scheduler_autopilot_path",
                }), 409

            scheduler_before = mission_scheduler_core.get_scheduler_status()
            next_pass = scheduler_before.get("next_pass")
            if not isinstance(next_pass, dict) or not next_pass.get("name"):
                return jsonify({
                    "ok": False,
                    "message": "Geen geldige eerstvolgende Weather-passage beschikbaar.",
                    "plugin_id": "weather",
                    "execution_enabled": True,
                    "authority": "existing_mission_scheduler_autopilot_path",
                }), 409

            scheduler_after = mission_scheduler_core.set_scheduler_mode("AUTO")
            return jsonify({
                "ok": True,
                "message": "Weather is ingeschakeld voor de eerstvolgende geldige passage.",
                "plugin_id": "weather",
                "action": "start",
                "execution_enabled": True,
                "execution_mode": "delegated_mission_scheduler_autopilot",
                "operation_authority": "existing_mission_scheduler_autopilot_path",
                "behavior_changed": False,
                "immediate_recording": False,
                "selected_pass": next_pass,
                "scheduler_before": scheduler_before,
                "scheduler": scheduler_after,
            })

        if normalized_action == "stop":
            mission_status = mission_engine_core.get_mission_status()
            active_job = mission_status.get("active_job")
            active_runtime = any((
                autopilot_runtime.get("prepared"),
                autopilot_runtime.get("locked"),
                autopilot_runtime.get("record_started"),
                autopilot_runtime.get("process") is not None,
            ))
            if active_job is not None or active_runtime:
                result, status_code = _stop_active_mission()
                result.update({
                    "plugin_id": "weather",
                    "execution_enabled": True,
                    "execution_mode": "delegated_mission_scheduler_autopilot",
                    "operation_authority": "existing_mission_scheduler_autopilot_path",
                    "behavior_changed": False,
                })
                return jsonify(result), status_code

            scheduler_before = mission_scheduler_core.get_scheduler_status()
            scheduler_after = mission_scheduler_core.set_scheduler_mode("MANUAL")
            return jsonify({
                "ok": True,
                "message": "Weather is uitgeschakeld; de Scheduler staat op MANUAL.",
                "plugin_id": "weather",
                "action": "stop",
                "execution_enabled": True,
                "execution_mode": "delegated_mission_scheduler_autopilot",
                "operation_authority": "existing_mission_scheduler_autopilot_path",
                "behavior_changed": False,
                "active_mission_stopped": False,
                "scheduler_before": scheduler_before,
                "scheduler": scheduler_after,
            })

        return jsonify({
            "ok": False,
            "message": f"Niet-ondersteunde WEATHER-actie: {normalized_action!r}",
            "plugin_id": "weather",
            "supported_actions": ["start", "stop"],
        }), 400

    service_actions = {
        "ais": {
            "start": "start_ais",
            "stop": "stop_ais",
            "restart": "restart_ais",
        },
        "adsb": {
            "start": "start_adsb",
            "stop": "stop_adsb",
            "restart": "restart_adsb",
        },
    }

    plugin_actions = service_actions.get(normalized_plugin)
    if plugin_actions is None:
        return jsonify({
            "ok": False,
            "message": f"Plugin execution is nog niet ingeschakeld voor {normalized_plugin or '<leeg>'}.",
            "plugin_id": normalized_plugin,
            "execution_enabled": False,
            "authority": "existing_dashboard_systemctl_path",
        }), 409

    action_id = plugin_actions.get(normalized_action)
    action = SERVICE_ACTIONS.get(action_id) if action_id else None
    if action is None:
        return jsonify({
            "ok": False,
            "message": f"Niet-ondersteunde {normalized_plugin.upper()}-actie: {normalized_action!r}",
            "plugin_id": normalized_plugin,
            "supported_actions": ["start", "stop", "restart"],
        }), 400

    return handle_service_action(action_id, action)


@app.route("/api/plugin-capabilities", methods=["GET"])
def api_plugin_capabilities():
    """Expose the central read-only Plugin Capability Layer."""
    include_planned = request.args.get(
        "include_planned",
        default="true",
        type=str,
    ).strip().lower() not in {"0", "false", "no", "off"}

    try:
        return jsonify(plugin_capabilities_core.get_snapshot(
            include_planned=include_planned,
        ))
    except Exception as error:
        return jsonify({
            "ok": False,
            "read_only": True,
            "source": "plugin_capabilities",
            "metadata_authority": "plugin_registry",
            "error": str(error),
            "plugins": {},
            "capabilities": {},
        }), 500


@app.route("/api/receiver-registry", methods=["GET"])
def api_receiver_registry():
    try:
        return jsonify(receiver_registry.public_snapshot())
    except Exception as error:
        return jsonify({"ok": False, "error": str(error)}), 500


@app.route("/api/receiver-contexts", methods=["GET"])
def api_receiver_contexts():
    """Expose the read-only assignment/default/restore foundation."""
    try:
        return jsonify(receiver_contexts_core.get_snapshot())
    except Exception as error:
        return jsonify({"ok": False, "read_only": True, "error": str(error)}), 500


def _receiver_assignment_block_reason():
    mission = mission_engine_core.get_mission_status()
    receiver_status = get_reconciled_receiver_manager_status()
    reservations = receiver_status.get("canonical_reservations")
    if not isinstance(reservations, dict):
        reservations = receiver_status.get("reservations") or {}
    if (
        mission.get("phase") not in {"READY", "WAIT FOR PASS"}
        or autopilot_runtime.get("prepared")
        or autopilot_runtime.get("locked")
        or autopilot_runtime.get("record_started")
        or any(isinstance(value, dict) for value in reservations.values())
    ):
        return "Receiver assignments kunnen niet tijdens een actieve missie worden gewijzigd."
    return None


def _reserve_assignment_transaction_receivers():
    """Atomically protect the transaction against new mission reservations.

    Receiver Manager remains the reservation authority. Unique owner keys let
    us protect both receivers using its existing one-owner-per-receiver model.
    If a concurrent mission wins either reservation, no assignment mutation is
    started and every reservation already obtained here is released.
    """
    reservation_keys = []
    try:
        receiver_ids = config_core.get_assignment_restore_policy()["receiver_ids"]
        for receiver_id in receiver_ids:
            key = f"receiver_authority:{receiver_id}"
            receiver_manager.reserve(
                receiver_id,
                mission_key=key,
                reason="receiver assignment transaction",
            )
            reservation_keys.append(key)
        return reservation_keys
    except Exception:
        for key in reversed(reservation_keys):
            try:
                receiver_manager.release(
                    mission_key=key,
                    detail="Receiver assignment transaction afgebroken",
                )
            except Exception:
                pass
        raise


def _release_assignment_transaction_receivers(reservation_keys):
    errors = []
    for key in reversed(reservation_keys or []):
        try:
            receiver_manager.release(
                mission_key=key,
                detail="Receiver assignment transaction afgerond",
            )
        except Exception as error:
            errors.append(f"{key}: {error}")
    return errors


@receiver_manager.service_control_serialized
def _apply_receiver_assignment_changes(changes):
    blocked = _receiver_assignment_block_reason()
    if blocked:
        return {"ok": False, "message": blocked}, 409
    reservation_keys = []
    try:
        # Reject invalid requests before interrupting reception. End the voice
        # session before reservations capture the service states for handover.
        _, candidate = config_core.validate_assignment_changes(changes)
        receiver_authority.service_serials(candidate)
        receiver_authority.service_serials(config_core.get_receiver_assignments())
        receiver_manager.cancel_service_recovery("traffic_voice")
        traffic_voice_controller.stop(
            service_state=service_state,
            service_action=run_systemctl,
            wait_for_service=wait_for_service,
            restore_voice=False,
        )
        if service_state(traffic_voice_controller.VOICE_SERVICE).get("active"):
            raise RuntimeError("Traffic Voice houdt de receiver nog bezet")
        reservation_keys = _reserve_assignment_transaction_receivers()
        result = receiver_authority.apply_assignments(
            changes,
            privileged_apply=apply_receiver_service_configuration,
        )
    except (TypeError, ValueError) as error:
        return {"ok": False, "message": str(error)}, 400
    except RuntimeError as error:
        return {
            "ok": False,
            "message": f"Receiverwisseling afgebroken: {error}",
        }, 409
    except Exception as error:
        return {"ok": False, "message": str(error)}, 500
    finally:
        release_errors = _release_assignment_transaction_receivers(reservation_keys)
        if release_errors:
            write_log(
                "Receiver Authority reservation release fout: "
                + "; ".join(release_errors)
            )

    if not result.get("ok"):
        write_log(
            "Receiver Authority transaction mislukt: "
            f"{result.get('message')}; rollback_ok={result.get('rollback_ok')}"
        )
        return result, (409 if result.get("rollback_ok") else 500)

    assignments = result.get("assignments") or {}
    write_log(
        "Receiver Authority toegepast: "
        + ", ".join(f"{role}={receiver}" for role, receiver in assignments.items())
    )
    event_bus.publish_receiver(
        "INFO",
        "Receiver assignments applied",
        "Assignment Authority and service configuration are synchronized",
        data={
            "assignment_authority": result.get("assignment_authority"),
            "assignments": assignments,
            "changed": result.get("changed"),
            "configuration_drift": (
                result.get("verification") or {}
            ).get("configuration_drift"),
        },
    )
    return result, 200


def adsb_restart_authorized():
    block = receiver_manager.service_action_block("adsb", "restart")
    if block or _receiver_assignment_block_reason():
        return (block or {}).get("message") or "Receiver reserved or mission active."
    delegation = execution_plan_consumer_core.delegate_service_action("adsb", "restart")
    if not delegation.get("ok") or delegation.get("delegated_target") != "readsb.service":
        return "ADS-B execution plan did not authorize readsb."
    return None


@receiver_manager.service_control_serialized
def expire_adsb_diagnostics():
    """Use the same receiver lock and execution authority as manual changes."""
    if not get_features().get("adsb", True) or UPDATE_SERVICE_STATE_FILE.exists():
        return
    command = ["sudo", "-n", "/usr/local/sbin/sdrcc-sync-readsb-position"]
    result = run_command(command + ["--status"], timeout=10)
    if result.returncode:
        return
    data = json.loads(result.stdout)
    if not data.get("ok") or not data.get("logging_active"):
        return
    deadline = data.get("diagnostics_expires_epoch")
    if type(deadline) not in (int, float) or deadline > time.time():
        return
    if adsb_restart_authorized():
        return  # retry when the receiver is available, never interrupt a mission
    result = run_command(command + ["--expire"], timeout=100)
    data = json.loads(result.stdout)
    if result.returncode or not data.get("ok"):
        raise RuntimeError(data.get("message") or "Unable to expire ADS-B logging")
    if data.get("expired"):
        write_log("ADS-B detailed gain logging expired; quiet mode restored")
        if data.get("readsb_restarted"):
            receiver_manager.reset_crash_recovery("adsb")


def adsb_diagnostics_worker():
    last_warning = 0
    while True:
        try:
            expire_adsb_diagnostics()
        except Exception as error:
            if time.monotonic() - last_warning >= 300 or not last_warning:
                logging.getLogger(__name__).warning("ADS-B logging timeout check failed: %s", error)
                last_warning = time.monotonic()
        time.sleep(30)


@app.route("/api/adsb/settings", methods=["GET", "POST"])
@receiver_manager.service_control_serialized
def api_adsb_settings():
    """Read/adjust readsb only; existing receiver manager lock protects handovers."""
    if not get_features().get("adsb", True):
        return jsonify({"ok": False, "message": "ADS-B is not installed."}), 404
    command = ["sudo", "-n", "/usr/local/sbin/sdrcc-sync-readsb-position"]
    if request.method == "POST":
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or payload.get("gain_mode") not in ("auto", "manual") or type(payload.get("verbose")) is not bool:
            return jsonify({"ok": False, "message": "Invalid ADS-B settings"}), 400
        mode = payload["gain_mode"]
        gain = payload.get("gain_db", 0)
        if mode == "manual" and (type(gain) not in (int, float) or not 0 <= gain <= 59):
            return jsonify({"ok": False, "message": "Gain must be between 0 and 59 dB"}), 400
        blocked = adsb_restart_authorized()
        if blocked:
            return jsonify({"ok": False, "message": blocked}), 409
        command += ["--gain", mode, str(gain if mode == "manual" else 0), "on" if payload["verbose"] else "off"]
    else:
        command += ["--status"]
    try:
        result = run_command(command, timeout=100 if request.method == "POST" else 10)
        data = json.loads(result.stdout)
        if result.returncode or not data.get("ok"):
            return jsonify({"ok": False, "message": data.get("message") or "readsb settings unavailable"}), 409
        if request.method == "POST":
            write_log("ADS-B gain/logging settings applied: " + data["configured_gain"])
            if data.get("readsb_restarted"):
                receiver_manager.reset_crash_recovery("adsb")
        data["metrics"] = {}
        if data.get("running"):
            try:
                stats_path = Path("/run/readsb/stats.json")
                if 0 <= time.time() - stats_path.stat().st_mtime <= 15:
                    stats = json.loads(stats_path.read_text(encoding="utf-8"))
                    minute = stats.get("last1min") or {}
                    local = minute.get("local") or {}
                    data["metrics"] = {"current_gain": stats.get("gain_db"),
                        "signal": local.get("signal"), "noise": local.get("noise"),
                        "messages": minute.get("messages_valid")}
            except (OSError, ValueError, TypeError):
                pass
        return jsonify(data)
    except Exception as error:
        return jsonify({"ok": False, "message": str(error)}), 500


@app.route("/api/receiver-assignments", methods=["GET", "POST"])
def api_receiver_assignments():
    """Expose and change the single Receiver Assignment Authority."""
    if request.method == "GET":
        try:
            return jsonify(receiver_authority.get_snapshot())
        except Exception as error:
            return jsonify({"ok": False, "message": str(error)}), 500

    payload = request.get_json(silent=True) or {}
    raw_changes = payload.get("assignments", payload)
    if not isinstance(raw_changes, dict):
        return jsonify({"ok": False, "message": "assignments moet een mapping zijn"}), 400
    allowed = {"weather", "ais", "adsb", "iss_voice"}
    unknown = set(raw_changes) - allowed
    if unknown:
        return jsonify({
            "ok": False,
            "message": "Onbekende receiverrol: " + ", ".join(sorted(unknown)),
        }), 400
    changes = {role: raw_changes[role] for role in allowed if role in raw_changes}
    if not changes:
        return jsonify({"ok": False, "message": "Geen assignments aangeleverd"}), 400
    result, status = _apply_receiver_assignment_changes(changes)
    return jsonify(result), status


@app.route("/api/mission-assignments", methods=["POST"])
def api_mission_assignments():
    payload = request.get_json(silent=True) or {}
    changes = {
        role: payload.get(role)
        for role in config_core.get_mission_assignment_roles()
        if role in payload
    }
    result, status = _apply_receiver_assignment_changes(changes)
    result["mission_assignments"] = config_core.get_mission_assignments()
    result.setdefault("message", "Mission assignments via Assignment Authority toegepast.")
    return jsonify(result), status


@app.route("/api/receiver-defaults", methods=["POST"])
def api_receiver_defaults():
    payload = request.get_json(silent=True) or {}
    try:
        defaults = payload.get("receiver_defaults", payload)
        if not isinstance(defaults, dict):
            raise ValueError("Receiver defaults moeten als mapping worden aangeleverd")
        changes = {"ais": None, "adsb": None}
        for receiver_id, raw_plugins in defaults.items():
            plugins = [raw_plugins] if isinstance(raw_plugins, str) else (raw_plugins or [])
            for plugin_id in plugins:
                normalized = str(plugin_id or "").strip().lower()
                if normalized in changes:
                    if changes[normalized] is not None:
                        raise ValueError(f"{normalized.upper()} kan maar één receiver hebben")
                    changes[normalized] = receiver_id
    except Exception as error:
        return jsonify({"ok": False, "message": str(error)}), 400
    result, status = _apply_receiver_assignment_changes(changes)
    result["receiver_defaults"] = config_core.get_receiver_defaults()
    result.setdefault("message", "Receiver defaults via Assignment Authority toegepast.")
    return jsonify(result), status


@app.route("/api/receiver-runtime", methods=["GET"])
def api_receiver_runtime():
    """Expose the read-only Receiver Runtime observation snapshot."""
    try:
        snapshot = receiver_runtime_core.get_snapshot()
        snapshot["assignment_verification"] = receiver_authority.get_snapshot()
        return jsonify(snapshot)
    except Exception as error:
        return jsonify({
            "ok": False,
            "read_only": True,
            "authority": "receiver_manager",
            "error": str(error),
            "receivers": {},
        }), 500


@app.route("/api/receiver-monitor")
def api_receiver_monitor():
    try:
        mission = mission_engine_core.get_mission_status()
        ais = service_state("ais-catcher.service")
        adsb = service_state("readsb.service")
        live = live_rf.get_status()
        authority = receiver_authority.get_snapshot(
            mission_status=mission,
            weather_runtime=live,
            iss_runtime=iss_voice_runtime.get_status(),
            use_cache=False,
        )
        return jsonify(receiver_monitor.get_snapshot(
            devices=device_manager.get_devices(),
            assignments=config_core.get_receiver_assignments(),
            ais_service=ais,
            adsb_service=adsb,
            mission=mission,
            live_rf=live,
            authority_snapshot=authority,
        ))
    except Exception as error:
        return jsonify({
            "ok": False,
            "error": str(error),
            "receivers": [],
        }), 500

@app.route("/api/live-rf")
def api_live_rf():
    try:
        return jsonify(live_rf.get_status())
    except Exception as error:
        return jsonify({
            "active": False,
            "state": "ERROR",
            "error": str(error),
        }), 500

@app.route("/api/events")
def api_events():
    try:
        limit = request.args.get("limit", default=100, type=int)
        level_values = request.args.getlist("level")
        category_values = request.args.getlist("category")
        events = event_bus.get_events(
            limit=limit or 100,
            levels=level_values,
            categories=category_values,
            newest_first=True,
        )
        status = event_bus.get_status()
        return jsonify({
            "ok": True,
            "count": len(events),
            "total": status["count"],
            "limit": status["limit"],
            "events": events,
        })
    except Exception as error:
        return jsonify({
            "ok": False,
            "error": str(error),
            "count": 0,
            "events": [],
        }), 500


@app.route("/api/mission-scheduler")
def api_mission_scheduler():
    try:
        return jsonify(mission_scheduler_core.get_scheduler_status())
    except Exception as error:
        return jsonify({
            "ok": False,
            "error": str(error),
        }), 500



@app.route("/api/mission-queue", methods=["GET", "PUT"])
def api_mission_queue():
    try:
        if request.method == "PUT":
            payload = request.get_json(silent=True) or {}
            mission_queue_core.update_item(
                payload.get("queue_key"),
                action=payload.get("action"),
            )
        limit = request.args.get("limit", default=10, type=int) or 10
        hours = request.args.get("hours", default=48, type=int) or 48
        target = autopilot_runtime.get("target_pass") or {}
        # The planner already has the new event contract, even if the worker has
        # not yet reached its next poll. Don't project an obsolete waiting pin.
        if target.get("mission_type") in {"iss_voice", "iss_sstv"} and (
            iss_sstv.target_needs_replan(autopilot_runtime, iss_sstv.get_settings())
        ):
            target = {}
        target_key = mission_queue_core.get_pass_key(target)
        iss_runtime = iss_voice_runtime.get_status()
        iss_active_key = (
            str(iss_runtime.get("queue_key") or "").strip()
            if iss_runtime.get("active")
            else None
        )
        active_key = iss_active_key or (
            target_key
            if target_key and autopilot_runtime.get("record_started")
            else None
        )

        mission_status = mission_engine_core.get_mission_status()
        if iss_runtime.get("active"):
            live_status = str(iss_runtime.get("phase") or "RECORDING").upper()
        else:
            live_status = str(
                mission_status.get("phase")
                or mission_status.get("state")
                or "WAITING"
            ).upper()
        return jsonify(mission_queue_core.get_payload(
            limit=limit,
            hours_ahead=hours,
            active_pass_key=active_key,
            target_pass_key=target_key,
            controller_status=live_status,
            pinned_pass=target or None,
        ))
    except ValueError as error:
        return jsonify({"ok": False, "error": str(error)}), 400
    except Exception as error:
        return jsonify({"ok": False, "error": str(error), "queue": []}), 500


@app.route("/api/mission-history")
def api_mission_history():
    try:
        limit = request.args.get("limit", default=100, type=int)
        result = request.args.get("result", default="", type=str)
        satellite = request.args.get("satellite", default="", type=str)
        query = request.args.get("q", default="", type=str)
        return jsonify(mission_history_core.get_history_payload(
            limit=limit or 100,
            result=result,
            satellite=satellite,
            query=query,
        ))
    except Exception as error:
        return jsonify({
            "ok": False,
            "error": str(error),
            "count": 0,
            "missions": [],
            "statistics": {},
        }), 500


def _active_mission_id():
    status = mission_engine_core.get_mission_status() or {}
    candidates = [
        status.get("active_job"),
        status.get("mission"),
        status.get("target_pass"),
    ]
    for candidate in candidates:
        if isinstance(candidate, dict):
            value = str(candidate.get("mission_id") or "").strip()
            if value:
                return value
    return str(status.get("mission_id") or "").strip()


@app.route("/api/mission-history/<mission_id>", methods=["GET", "DELETE"])
def api_mission_history_detail(mission_id):
    if request.method == "DELETE":
        try:
            if mission_id == _active_mission_id():
                return jsonify({
                    "ok": False,
                    "error": "De actieve missie kan niet worden verwijderd",
                }), 409

            result = mission_history_core.delete_mission(mission_id)
            event_bus.publish_mission(
                "INFO",
                "Mission History entry deleted",
                f"Mission {mission_id} was manually deleted",
                data={
                    "mission_id": mission_id,
                    "satellite": result.get("satellite"),
                    "output_path": result.get("output_path"),
                },
            )
            return jsonify(result)
        except LookupError as error:
            return jsonify({"ok": False, "error": str(error)}), 404
        except ValueError as error:
            return jsonify({"ok": False, "error": str(error)}), 400
        except OSError as error:
            return jsonify({
                "ok": False,
                "error": f"Missiebestanden konden niet worden verwijderd: {error}",
            }), 500
        except Exception as error:
            return jsonify({"ok": False, "error": str(error)}), 500

    try:
        mission = mission_history_core.get_mission(mission_id)
        if mission is None:
            return jsonify({
                "ok": False,
                "error": "Mission niet gevonden",
            }), 404

        mission_id_value = str(mission.get("mission_id") or mission_id)
        events = [
            event for event in event_bus.get_events(limit=100, newest_first=False)
            if _mission_event_matches(event, mission_id_value)
        ]
        inventory = _mission_output_inventory(mission)
        diagnostics = mission_diagnostics.read_mission_diagnostics(
            mission.get("output_path")
        )
        quality = _mission_quality(mission, events, inventory)
        if diagnostics.get("available") and diagnostics.get("quality"):
            quality["score"] = diagnostics["quality"].get("score")
            quality["grade"] = diagnostics["quality"].get("grade")
            quality["components"] = diagnostics["quality"].get("components")
        return jsonify({
            "ok": True,
            "mission": mission,
            "quality": quality,
            "diagnostics": diagnostics,
            "files": inventory,
            "events": events,
        })
    except Exception as error:
        return jsonify({
            "ok": False,
            "error": str(error),
        }), 500


@app.route("/mission-preview/<mission_id>/<path:relative_path>")
def mission_preview_file(mission_id, relative_path):
    mission = mission_history_core.get_mission(mission_id)
    if mission is None:
        abort(404)

    output_value = str(mission.get("output_path") or "").strip()
    if not output_value:
        abort(404)

    root = Path(output_value).expanduser().resolve()
    requested = (root / relative_path).resolve()
    try:
        requested.relative_to(root)
    except ValueError:
        abort(403)

    if requested.suffix.lower() not in MISSION_IMAGE_EXTENSIONS:
        abort(403)
    if not requested.exists() or not requested.is_file():
        abort(404)
    return send_file(requested)


def _mission_monitor_payload():
    """Return current mission state and the best available mission image."""
    live = live_rf.get_status() or {}
    active = bool(live.get("active"))
    satellite = str(live.get("satellite") or "").strip()
    state = str(live.get("state") or "IDLE").upper()
    detail = str(live.get("detail") or live.get("last_line") or "").strip()
    output_path = str(live.get("output_path") or "").strip()

    mission = None
    root = None
    files = []

    if output_path:
        mission = {
            "mission_id": "active",
            "satellite": satellite or "Weather mission",
            "pipeline": live.get("pipeline"),
            "output_path": output_path,
        }
        root, files = _mission_capture_files(mission)

    if not files:
        mission, root, files = _latest_successful_image_mission()

    image = None
    if mission and root is not None and files:
        selected = files[0]
        if str(mission.get("mission_id")) == "active":
            try:
                relative = selected.relative_to(root)
                image = capture_to_dict(selected, mission=None, root=None)
                image["url"] = f"/active-mission-preview/{str(relative).replace(chr(92), '/')}"
                image["source"] = "active"
            except (ValueError, OSError):
                image = None
        else:
            image = capture_to_dict(selected, mission=mission, root=root)

    if active:
        title = satellite or "Active weather mission"
        message = detail or "Waiting for the first decoded image..."
    elif image:
        title = str((mission or {}).get("satellite") or "Last successful mission")
        message = "Last successful mission image"
    else:
        title = "No active weather mission"
        message = "Waiting for the next mission..."

    return {
        "ok": True,
        "active": active,
        "state": state,
        "title": title,
        "message": message,
        "satellite": satellite or (mission or {}).get("satellite"),
        "image": image,
        "image_count": int(live.get("image_count") or 0),
        "frames": int(live.get("frames") or 0),
        "cadu_bytes": int(live.get("cadu_bytes") or 0),
        "peak_snr_db": live.get("peak_snr_db"),
        "updated_at": live.get("updated_at"),
    }


@app.route("/api/mission-monitor")
def api_mission_monitor():
    try:
        return jsonify(_mission_monitor_payload())
    except Exception as error:
        return jsonify({"ok": False, "error": str(error)}), 500


@app.route("/active-mission-preview/<path:relative_path>")
def active_mission_preview(relative_path):
    live = live_rf.get_status() or {}
    output_value = str(live.get("output_path") or "").strip()
    if not output_value:
        abort(404)
    root = Path(output_value).expanduser().resolve()
    requested = (root / relative_path).resolve()
    try:
        requested.relative_to(root)
    except ValueError:
        abort(403)
    if requested.suffix.lower() not in MISSION_IMAGE_EXTENSIONS:
        abort(403)
    if not requested.exists() or not requested.is_file():
        abort(404)
    return send_file(requested)


@app.route("/api/mission-simulator")
def api_mission_simulator_status():
    return jsonify(mission_simulator.get_status())


@app.route("/api/mission-simulator/start", methods=["POST"])
def api_mission_simulator_start():
    payload = request.get_json(silent=True) or {}
    try:
        result = mission_simulator.start(
            scenario=payload.get("scenario", "success"),
            receiver_id=payload.get("receiver_id", "sdr2"),
            duration_seconds=payload.get("duration_seconds", 15),
        )
        return jsonify(result)
    except (ValueError, RuntimeError) as error:
        return jsonify({"ok": False, "message": str(error)}), 409
    except Exception as error:
        write_log(f"Mission Simulator startfout: {error}")
        return jsonify({"ok": False, "message": str(error)}), 500


@app.route("/api/mission-simulator/stop", methods=["POST"])
def api_mission_simulator_stop():
    result = mission_simulator.stop()
    return jsonify(result), (200 if result.get("ok") else 409)


@app.route("/api/mission-engine")
def api_mission_engine():
    try:
        return jsonify(mission_engine_core.get_mission_status())
    except Exception as error:
        return jsonify({
            "phase": "IDLE",
            "detail": f"Mission Engine fout: {error}",
            "progress": 0,
            "steps": [],
            "error": str(error),
        })



@app.route("/api/mission-engine/next", methods=["POST"])
def api_mission_engine_next():
    try:
        return jsonify(mission_engine_core.mission_next_state())
    except Exception as error:
        return jsonify({
            "ok": False,
            "error": str(error),
        }), 500


def _normalise_receiver_id(value):
    text = str(value or "").strip().lower()
    aliases = {
        "1": "sdr1",
        "sdr 1": "sdr1",
        "sdr1": "sdr1",
        "2": "sdr2",
        "sdr 2": "sdr2",
        "sdr2": "sdr2",
    }
    return aliases.get(text)


def _active_mission_receiver(mission_status=None):
    mission_status = mission_status or mission_engine_core.get_mission_status()
    active_job = mission_status.get("active_job") or {}

    for key in ("receiver_id", "receiver", "receiver_name", "device"):
        receiver_id = _normalise_receiver_id(active_job.get(key))
        if receiver_id:
            return receiver_id

    reservation = receiver_manager.get_status().get("reservation") or {}
    device = reservation.get("device") or {}
    for value in (device.get("id"), device.get("number"), device.get("name")):
        receiver_id = _normalise_receiver_id(value)
        if receiver_id:
            return receiver_id

    return None


def _stop_active_mission(receiver_id=None, *, hardware_loss=False):
    """Stop the active task for one receiver while preserving legacy behaviour.

    The simulator is stopped without changing Scheduler mode. A production
    mission retains the proven safety behaviour and switches the Scheduler to
    MANUAL before cancellation. The optional receiver_id prevents one receiver
    button from stopping work owned by the other receiver.
    """
    requested_receiver = _normalise_receiver_id(receiver_id)
    if receiver_id is not None and requested_receiver is None:
        return {
            "ok": False,
            "message": f"Onbekende receiver: {receiver_id}",
        }, 400

    simulator_status = mission_simulator.get_status().get("simulator", {})
    if simulator_status.get("active"):
        simulator_receiver = _normalise_receiver_id(simulator_status.get("receiver_id"))
        if requested_receiver and simulator_receiver != requested_receiver:
            return {
                "ok": False,
                "message": (
                    f"De actieve simulatiemissie draait op "
                    f"{str(simulator_receiver or 'onbekend').upper()}, niet op "
                    f"{requested_receiver.upper()}."
                ),
                "receiver_id": requested_receiver,
                "active_receiver_id": simulator_receiver,
            }, 409

        result = mission_simulator.stop()
        result.update({
            "operation": "stop",
            "runtime_type": "simulator",
            "receiver_id": simulator_receiver,
            "scheduler_changed": False,
            "scheduler": mission_scheduler_core.get_scheduler_status(),
        })
        return result, (200 if result.get("ok") else 409)

    mission_status = mission_engine_core.get_mission_status()
    active_job = mission_status.get("active_job")
    active_runtime = any((
        autopilot_runtime.get("prepared"),
        autopilot_runtime.get("locked"),
        autopilot_runtime.get("record_started"),
        autopilot_runtime.get("process") is not None,
    ))

    if active_job is None and not active_runtime:
        return {
            "ok": False,
            "message": "Er is geen actieve missie om te stoppen.",
            "mission": mission_status,
        }, 409

    active_receiver = _active_mission_receiver(mission_status)
    if requested_receiver and active_receiver and requested_receiver != active_receiver:
        return {
            "ok": False,
            "message": (
                f"De actieve missie draait op {active_receiver.upper()}, niet op "
                f"{requested_receiver.upper()}."
            ),
            "receiver_id": requested_receiver,
            "active_receiver_id": active_receiver,
            "mission": mission_status,
        }, 409

    mission_scheduler_core.set_scheduler_mode("MANUAL")
    autopilot_runtime["stop_requested"] = True

    process = autopilot_runtime.get("process")
    process_stopped = False
    if process is not None and process.poll() is None:
        write_log(f"STOP MISSION: proces {process.pid} en onderliggende processen beëindigen")
        # Only use killpg for jobs started in their own session by SDRCC.
        # A legacy, non-isolated process must never receive a group-wide signal.
        try:
            isolated = os.getpgid(process.pid) == process.pid
        except ProcessLookupError:
            isolated = False
        if isolated:
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            write_log(f"STOP MISSION: proces {process.pid} reageert niet; kill")
            if isolated:
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
            process.wait(timeout=5)
        process_stopped = True

    # Vóór Recording bestaat er geen watcher die annulering en herstel uitvoert.
    if not autopilot_runtime.get("record_started"):
        cancel_active_mission()
        try:
            restored = restore_autopilot_receiver(
                "Receiver context restored after operator stop"
            )
            if not restored.get("ok"):
                write_log(
                    "STOP MISSION: receiver handover vereist aandacht: "
                    + "; ".join(restored.get("errors") or [])
                )
        except Exception as restore_error:
            write_log(f"STOP MISSION: receiverherstel mislukt: {restore_error}")
        reset_autopilot_runtime()

    event_bus.publish_mission(
        "WARNING",
        "Mission stopped after USB loss" if hardware_loss else "Mission stopped by operator",
        "Receiver disconnected; cancellation requested; Scheduler is now MANUAL" if hardware_loss else "Active mission was safely cancelled; Scheduler is now MANUAL",
        data={
            "mission_id": (active_job or {}).get("mission_id"),
            "receiver_id": active_receiver or requested_receiver,
            "process_stopped": process_stopped,
            "scheduler_mode": "MANUAL",
        },
    )
    write_log("STOP MISSION: annulering aangevraagd; Scheduler MANUAL")

    return {
        "ok": True,
        "message": "Missie gestopt. Mission Scheduler staat op MANUAL.",
        "operation": "stop",
        "runtime_type": "mission_engine",
        "receiver_id": active_receiver or requested_receiver,
        "process_stopped": process_stopped,
        "scheduler_changed": True,
        "mission": mission_engine_core.get_mission_status(),
        "scheduler": mission_scheduler_core.get_scheduler_status(),
    }, 200


@app.route("/api/mission-operations/stop", methods=["POST"])
def api_mission_operations_stop():
    payload = request.get_json(silent=True) or {}
    result, status_code = _stop_active_mission(payload.get("receiver_id"))
    return jsonify(result), status_code


@app.route("/api/mission/stop", methods=["POST"])
def api_stop_mission():
    """Backward-compatible global stop endpoint."""
    result, status_code = _stop_active_mission()
    return jsonify(result), status_code


@app.route("/api/mission-engine/reset", methods=["POST"])
def api_mission_engine_reset():
    try:
        return jsonify(mission_engine_core.mission_reset())
    except Exception as error:
        return jsonify({
            "ok": False,
            "error": str(error),
        }), 500



@app.route("/api/mission-engine/finish-recording", methods=["POST"])
def api_mission_engine_finish_recording():
    try:
        mission_engine_core.mission_set_state("DECODING")
        mission_engine_core.mission_set_state("PROCESSING")
        mission_engine_core.mission_set_state("ARCHIVING")
        mission_engine_core.mission_set_state("READY")
        write_log("Mission Engine: opname-afhandeling afgerond")
        return jsonify(mission_engine_core.get_mission_status())
    except Exception as error:
        return jsonify({
            "ok": False,
            "error": str(error),
        }), 500



def get_reconciled_receiver_manager_status(*, recover=False):
    """Release a persisted receiver reservation when no mission runtime owns it.

    Receiver reservations are stored on disk so they survive a process restart.
    After an unexpected restart this can leave an ACTIVE reservation behind while
    Mission Engine is already back in READY or WAIT FOR PASS.  Only clear it when
    there is no active Mission Job and no prepared/locked/recording runtime.
    """
    if not recover:
        return receiver_manager.get_status()

    mission = mission_engine_core.get_mission_status()
    phase = str(mission.get("phase") or mission.get("state") or "").upper()
    runtime_active = any((
        mission_simulator.get_status().get("simulator", {}).get("active"),
        autopilot_runtime.get("prepared"),
        autopilot_runtime.get("locked"),
        autopilot_runtime.get("record_started"),
        autopilot_runtime.get("process") is not None,
    ))

    active_keys = []
    if runtime_active and autopilot_runtime.get("pass_key"):
        active_keys.append(autopilot_runtime["pass_key"])
    recovery = receiver_manager.recover_handovers(
        service_state=service_state,
        service_action=run_systemctl,
        wait_for_service=wait_for_service,
        active_mission_keys=active_keys,
    )
    if recovery.get("recovered"):
        write_log(
            "Receiver Manager: "
            f"{recovery['recovered']} achtergebleven handover(s) hersteld"
        )
    if recovery.get("attention"):
        write_log(
            "Receiver Manager: handover recovery vereist aandacht: "
            + str(recovery.get("results"))
        )

    status = receiver_manager.get_status()
    idle_runtime = (
        mission.get("active_job") is None
        and phase in {"READY", "WAIT FOR PASS"}
        and not runtime_active
    )

    if idle_runtime:
        canonical_reservations = status.get("canonical_reservations")
        if not isinstance(canonical_reservations, dict):
            canonical_reservations = {}

        stale_reservations = [
            reservation
            for reservation in canonical_reservations.values()
            if isinstance(reservation, dict)
            and not isinstance(reservation.get("handover"), dict)
            and str(reservation.get("status") or "").upper() != "ATTENTION"
        ]
        for stale in stale_reservations:
            mission_key = str(stale.get("mission_key") or "").strip()
            if not mission_key:
                continue
            receiver_id = (
                stale.get("runtime_id")
                or stale.get("receiver_id")
                or stale.get("registry_id")
                or "-"
            )
            try:
                receiver_manager.release(
                    mission_key=mission_key,
                    detail="Automatisch vrijgegeven na runtime-recovery: geen actieve missie",
                )
                write_log(
                    "Receiver Manager: achtergebleven reservering automatisch "
                    f"vrijgegeven ({receiver_id}, {mission_key})"
                )
            except Exception as release_error:
                write_log(
                    "Receiver Manager: automatische reservation recovery mislukt "
                    f"({receiver_id}, {mission_key}): {release_error}"
                )

        if stale_reservations:
            status = receiver_manager.get_status()

    return status


@app.route("/api/iss-voice/controlled-capture", methods=["POST"])
def api_iss_voice_controlled_capture():
    """Run one explicit bounded IQ capture; never schedule automatically."""
    payload = request.get_json(silent=True) or {}
    try:
        duration = int(payload.get("duration_seconds", 5))
        result = controlled_iq_capture.execute_controlled_capture(
            duration_seconds=duration,
            mission_id=payload.get("mission_id"),
            service_state=service_state,
            service_action=run_systemctl,
            wait_for_service=wait_for_service,
        )
        write_log(
            "ISS CONTROLLED CAPTURE: "
            f"{result['mission_id']} via {result['receiver']['number']} PASS"
        )
        return jsonify(result)
    except ValueError as error:
        return jsonify({"ok": False, "error": str(error)}), 400
    except Exception as error:
        write_log(f"ISS CONTROLLED CAPTURE FAILED: {error}")
        return jsonify({"ok": False, "error": str(error)}), 409


@app.route("/api/iss-voice/demodulate", methods=["POST"])
def api_iss_voice_demodulate():
    """Demodulate one existing ISS Voice IQ capture without receiver access."""
    payload = request.get_json(silent=True) or {}
    try:
        validation = iss_voice.validate_config()
        if not validation["ok"]:
            raise RuntimeError("ISS Voice-config ongeldig: " + "; ".join(validation["errors"]))
        config = validation["config"]
        if not bool(config.get("offline_demodulation_enabled")):
            raise RuntimeError("Offline demodulatie is uitgeschakeld")
        result = iss_voice_audio.demodulate_mission(payload.get("mission_id"), config)
        write_log(
            "ISS OFFLINE DEMODULATION: "
            f"{payload.get('mission_id')} -> {result['wav_path']} PASS"
        )
        return jsonify(result)
    except ValueError as error:
        return jsonify({"ok": False, "error": str(error)}), 400
    except Exception as error:
        write_log(f"ISS OFFLINE DEMODULATION FAILED: {error}")
        return jsonify({"ok": False, "error": str(error)}), 409


@app.route("/api/mission-recordings", methods=["GET"])
def api_mission_recordings():
    try:
        return jsonify(mission_recordings_core.inventory(
            limit=request.args.get("limit", default=100, type=int) or 100
        ))
    except Exception as error:
        return jsonify({"ok": False, "error": str(error)}), 500


@app.route("/api/mission-recordings/file/<path:relative_path>", methods=["GET"])
def api_mission_recording_file(relative_path):
    try:
        path = mission_recordings_core.safe_path(str(mission_recordings_core.ROOT / relative_path))
        return send_file(path, conditional=True)
    except (ValueError, FileNotFoundError):
        abort(404)


@app.route("/api/iss-voice/execute", methods=["POST"])
def api_iss_voice_execute():
    payload = request.get_json(silent=True) or {}
    try:
        result = iss_voice_executor.execute_pass(
            target=payload, service_state=service_state, service_action=run_systemctl,
            wait_for_service=wait_for_service,
        )
        return jsonify(result)
    except ValueError as error:
        return jsonify({"ok": False, "error": str(error)}), 400
    except Exception as error:
        return jsonify({"ok": False, "error": str(error)}), 409


@app.route("/api/receiver-manager", methods=["GET"])
def api_receiver_manager():
    return jsonify(get_reconciled_receiver_manager_status())


@app.route("/api/receiver-assignment", methods=["POST"])
def api_receiver_assignment():
    payload = request.get_json(silent=True) or {}
    device_id = payload.get("weather")
    try:
        device = device_manager.get_device(device_id)
        if device is None:
            raise ValueError("Onbekende SDR-keuze")
    except Exception as error:
        return jsonify({"ok": False, "message": str(error)}), 400
    result, status = _apply_receiver_assignment_changes({"weather": device_id})
    result["device"] = device
    result.setdefault("message", f"Weather gebruikt nu {device['number']}.")
    return jsonify(result), status



@app.route("/api/receiver-roles", methods=["POST"])
def api_receiver_roles():
    payload = request.get_json(silent=True) or {}
    roles = {
        "sdr1": str(payload.get("sdr1", "manual")).strip().lower(),
        "sdr2": str(payload.get("sdr2", "manual")).strip().lower(),
    }
    try:
        if any(role not in {"ais", "adsb", "manual"} for role in roles.values()):
            raise ValueError("Receiverrol moet AIS, ADS-B of manual zijn")
        if len([role for role in roles.values() if role == "ais"]) > 1:
            raise ValueError("AIS kan maar aan één receiver worden toegewezen")
        if len([role for role in roles.values() if role == "adsb"]) > 1:
            raise ValueError("ADS-B kan maar aan één receiver worden toegewezen")
        changes = {
            "ais": next((receiver for receiver, role in roles.items() if role == "ais"), None),
            "adsb": next((receiver for receiver, role in roles.items() if role == "adsb"), None),
        }
    except Exception as error:
        return jsonify({"ok": False, "message": str(error)}), 400
    result, status = _apply_receiver_assignment_changes(changes)
    result["roles"] = roles
    result.setdefault("message", "Receiverrollen via Assignment Authority toegepast.")
    return jsonify(result), status


@app.route("/api/receiver-roles/apply", methods=["POST"])
def api_receiver_roles_apply():
    assignments = config_core.get_receiver_assignments()
    result, status = _apply_receiver_assignment_changes(assignments)
    result.setdefault("message", "Serviceconfiguratie met Assignment Authority gesynchroniseerd.")
    return jsonify(result), status


@app.route("/api/weather-planning", methods=["GET", "POST"])
def api_weather_planning():
    if request.method == "GET":
        try:
            return jsonify({
                "ok": True,
                "settings": weather_planning_core.get_config(),
                "tle": tle.get_status(),
            })
        except (ValueError, OSError) as error:
            return jsonify({"ok": False, "message": str(error)}), 500

    payload = request.get_json(silent=True) or {}
    if str(payload.get("action") or "").lower() == "refresh":
        result = tle_downloader.refresh_required_tles(force=bool(payload.get("force", False)))
        usable = bool(result.get("ok") or result.get("preserved"))
        write_log(
            "Mission Planner TLE refresh: "
            + (result.get("message") or result.get("error") or "unknown result")
        )
        return jsonify({
            "ok": usable,
            "warning": not bool(result.get("ok")),
            "message": result.get("message"),
            "error": result.get("error"),
            "tle": result.get("status") or tle.get_status(),
            "settings": weather_planning_core.get_config(),
        }), (200 if usable else 503)

    mission = get_mission_data_for_status()
    scheduler = mission_scheduler_core.get_scheduler_status()
    mission_phase = str(mission.get("state") or mission.get("phase") or "").upper()
    observer_phase = str((scheduler.get("observer") or {}).get("phase") or "").upper()
    blocked = mission_phase not in {"", "READY", "WAIT FOR PASS"} or observer_phase in {
        "PREPARE RECEIVER", "FINAL APPROACH", "PASS ACTIVE"
    }
    if blocked:
        return jsonify({"ok": False, "message": "Weather Planning is geblokkeerd tijdens een missie."}), 409
    try:
        settings = weather_planning_core.set_config(payload)
        profiles = settings["profiles"]
        write_log(
            "Mission Planner satellite profiles updated: "
            f"M2-3={profiles['meteor_m2_3']['frequency_hz']} Hz "
            f"M2-4={profiles['meteor_m2_4']['frequency_hz']} Hz"
        )
        return jsonify({
            "ok": True,
            "settings": settings,
            "tle": tle.get_status(),
            "message": "Satellite plans saved. New Mission Queue entries use them immediately.",
        })
    except ValueError as error:
        return jsonify({"ok": False, "message": str(error)}), 400
    except OSError as error:
        return jsonify({"ok": False, "message": f"Configuratie kon niet worden opgeslagen: {error}"}), 500


@app.route("/api/iss-sstv/announcements")
def api_iss_sstv_announcements():
    from core.iss_sstv_announcements import get_announcements
    return jsonify(get_announcements())


@app.route("/api/iss-sstv/settings", methods=["GET", "POST"])
def api_iss_sstv_settings():
    if request.method == "GET":
        try:
            settings = iss_sstv.get_settings()
            return jsonify({
                "ok": True,
                "settings": settings,
                "event_status": iss_sstv.event_status(settings),
                "decoder": iss_sstv.decoder_status(settings["mode"]),
            })
        except (ValueError, OSError) as error:
            return jsonify({"ok": False, "error": str(error)}), 500

    mission = get_mission_data_for_status()
    scheduler = mission_scheduler_core.get_scheduler_status()
    mission_phase = str(mission.get("state") or mission.get("phase") or "").upper()
    observer_phase = str((scheduler.get("observer") or {}).get("phase") or "").upper()
    blocked = mission_phase not in {"", "READY", "WAIT FOR PASS"} or observer_phase in {
        "PREPARE RECEIVER", "FINAL APPROACH", "PASS ACTIVE"
    }
    # The observer's next pass may differ from the actual pinned target.
    # Preserve the event contract once a receiver has been committed.
    blocked = blocked or any(
        autopilot_runtime.get(key)
        for key in ("prepared", "locked", "record_started", "iss_execution_active")
    )
    if blocked:
        return jsonify({"ok": False, "error": "ISS SSTV-eventinstellingen zijn geblokkeerd tijdens een actieve missie."}), 409
    try:
        settings = iss_sstv.set_settings(request.get_json(silent=True) or {})
        decoder = iss_sstv.decoder_status(settings["mode"])
        write_log(
            "ISS SSTV event updated: "
            f"enabled={settings['enabled']} start={settings['start_utc']} end={settings['end_utc']} "
            f"frequency={settings['frequency_hz']} mode={settings['mode']}"
        )
        return jsonify({
            "ok": True,
            "settings": settings,
            "event_status": iss_sstv.event_status(settings),
            "decoder": decoder,
            "message": "ISS SSTV-event opgeslagen. Bij Mission Scheduler AUTO worden passende passages direct bijgewerkt.",
        })
    except ValueError as error:
        return jsonify({"ok": False, "error": str(error)}), 400
    except OSError as error:
        return jsonify({"ok": False, "error": f"ISS SSTV-event kon niet worden opgeslagen: {error}"}), 500


@app.route("/api/weather-rf", methods=["GET", "POST"])
def api_weather_rf():
    if request.method == "GET":
        return jsonify({"ok": True, "settings": config_core.get_weather_rf_config()})
    payload = request.get_json(silent=True) or {}
    mission = get_mission_data_for_status()
    scheduler = mission_scheduler_core.get_scheduler_status()
    mission_phase = str(mission.get("state") or mission.get("phase") or "").upper()
    observer_phase = str((scheduler.get("observer") or {}).get("phase") or "").upper()
    blocked = mission_phase not in {"", "READY", "WAIT FOR PASS"} or observer_phase in {
        "PREPARE RECEIVER", "FINAL APPROACH", "PASS ACTIVE"
    }
    if blocked:
        return jsonify({"ok": False, "message": "RF-instellingen zijn geblokkeerd tijdens een missie."}), 409
    try:
        settings = config_core.set_weather_rf_config(payload)
        write_log(f"Weather/METEOR-instellingen gewijzigd: mode={settings['gain_mode']} gain={settings['gain_db']} dB lna_agc={settings['lna_agc']} fill_missing={settings['fill_missing']} rs_usecheck={settings['rs_usecheck']}")
        return jsonify({"ok": True, "settings": settings, "message": "Weather / METEOR-instellingen opgeslagen."})
    except ValueError as error:
        return jsonify({"ok": False, "message": str(error)}), 400


@app.route("/api/iss-voice/settings", methods=["GET", "POST"])
def api_iss_voice_settings():
    """Read and update bounded ISS receiver/audio settings without runtime authority."""
    if request.method == "GET":
        return jsonify({"ok": True, "settings": iss_voice.get_settings()})

    mission = get_mission_data_for_status()
    scheduler = mission_scheduler_core.get_scheduler_status()
    mission_phase = str(mission.get("state") or mission.get("phase") or "").upper()
    observer_phase = str((scheduler.get("observer") or {}).get("phase") or "").upper()
    blocked = (
        bool(iss_voice_runtime.get_status().get("active"))
        or mission_phase not in {"", "READY", "WAIT FOR PASS"}
        or observer_phase in {"PREPARE RECEIVER", "FINAL APPROACH", "PASS ACTIVE"}
    )
    if blocked:
        return jsonify({
            "ok": False,
            "message": "ISS Voice settings are locked during an active mission.",
        }), 409
    try:
        settings = iss_voice.set_settings(request.get_json(silent=True) or {})
        write_log(
            "ISS Voice settings changed: "
            f"gain_mode={settings['gain_mode']} gain={settings['gain_db']} dB "
            f"squelch={settings['squelch_enabled']} "
            f"threshold={settings['squelch_threshold_dbfs']} dBFS"
        )
        return jsonify({
            "ok": True,
            "settings": settings,
            "message": "ISS Voice settings saved for the next recording.",
        })
    except ValueError as error:
        return jsonify({"ok": False, "message": str(error)}), 400
    except OSError as error:
        return jsonify({
            "ok": False,
            "message": f"ISS Voice settings could not be saved: {error}",
        }), 500


@app.route("/api/capture-status")
def api_capture_status():
    latest_capture = find_latest_capture()

    if latest_capture is None:
        return jsonify({
            "available": False,
            "latest_capture": None,
        })

    return jsonify({
        "available": True,
        "latest_capture": latest_capture,
        "server_time_epoch": int(datetime.now().timestamp()),
    })



@app.route("/api/update-status")
def api_update_status():
    refresh = str(request.args.get("refresh") or "").strip().lower() in {"1", "true", "yes"}
    if refresh:
        return jsonify(update_manager.check_remote_version())
    return jsonify(update_manager.get_status())


@app.route("/api/update/channel", methods=["POST"])
def api_update_channel():
    payload = request.get_json(silent=True) or {}
    beta_program = payload.get("beta_program")
    if not isinstance(beta_program, bool):
        return jsonify({
            "ok": False,
            "message": "beta_program must be true or false.",
        }), 400

    status = update_manager.get_status()
    worker_state = str((status.get("worker") or {}).get("state") or "")
    if worker_state in {
        "queued", "starting", "downloading", "validating",
        "backing_up", "installing", "restarting",
    }:
        return jsonify({
            "ok": False,
            "message": "Update channel cannot be changed while an update is running.",
        }), 409

    return jsonify(update_manager.set_beta_program(beta_program))


def _update_receiver_runtime_blockers():
    """List the real reasons for a receiver update lock, for diagnostics."""
    mission = mission_engine_core.get_mission_status()
    checks = {
        "mission_job": mission.get("active_job") is not None,
        "mission_simulator": bool(
            mission_simulator.get_status().get("simulator", {}).get("active")
        ),
        "receiver_prepared": bool(autopilot_runtime.get("prepared")),
        "receiver_locked": bool(autopilot_runtime.get("locked")),
        "recording_started": bool(autopilot_runtime.get("record_started")),
        "satdump_process": autopilot_runtime.get("process") is not None,
        "iss_execution": bool(autopilot_runtime.get("iss_execution_active")),
    }
    return [name for name, active in checks.items() if active]


def _update_receiver_runtime_active():
    """Compatibility helper for callers requiring a boolean busy state."""
    return bool(_update_receiver_runtime_blockers())


def _stop_service_group_for_update(plugin_id):
    """Stop receiver services without blocking on units that are mid-transition."""
    receiver_manager.cancel_service_recovery(plugin_id)
    stopped = []
    for operation, target in _service_action_steps(plugin_id, "stop"):
        if not _update_service_needs_stop(target):
            continue
        result = run_systemctl_for_update(operation, target)
        reached = result.returncode == 0 and wait_for_service(target, "inactive", 20)
        if not reached:
            message = (result.stderr or result.stdout or "inactive state not reached").strip()
            raise RuntimeError(f"Could not stop {target} for update: {message}")
        stopped.append(target)
        write_log(f"Managed update: stopped {target}")
    return stopped


def _write_update_service_plan(active_services):
    """Persist the exact normal receiver-service state for the detached worker."""
    wanted = set(active_services or [])
    payload = {
        "version": 1,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "active_services": [
            service for service in UPDATE_RESTORE_SERVICES if service in wanted
        ],
    }
    UPDATE_SERVICE_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = UPDATE_SERVICE_STATE_FILE.with_name(
        UPDATE_SERVICE_STATE_FILE.name + ".tmp"
    )
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(UPDATE_SERVICE_STATE_FILE)
    return payload


def _read_update_service_plan():
    try:
        payload = json.loads(UPDATE_SERVICE_STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(payload, dict) or payload.get("version") != 1:
        raise RuntimeError("Update service-state plan is invalid")
    active = payload.get("active_services")
    if not isinstance(active, list) or any(
        not isinstance(service, str) or service not in UPDATE_RESTORE_SERVICES
        for service in active
    ):
        raise RuntimeError("Update service-state plan contains unsupported services")
    return payload


def _restore_update_service_plan():
    """Best-effort exact restore when an update fails before the worker owns it."""
    try:
        payload = _read_update_service_plan()
    except Exception as error:
        return [str(error)]
    if payload is None:
        return []

    wanted = set(payload.get("active_services") or [])
    errors = []
    stop_order = (AIS_CONTROL_SERVICE, "ais-catcher.service", "readsb.service")
    start_order = ("readsb.service", "ais-catcher.service", AIS_CONTROL_SERVICE)

    for service in stop_order:
        if service in wanted or not _update_service_needs_stop(service):
            continue
        result = run_systemctl_for_update("stop", service)
        if result.returncode != 0 or not wait_for_service(service, "inactive", 20):
            errors.append(f"stop {service}")

    for service in start_order:
        if service not in wanted or service_state(service).get("active"):
            continue
        result = run_systemctl_for_update("start", service)
        if result.returncode != 0 or not wait_for_service(service, "active", 20):
            errors.append(f"start {service}")

    if not errors:
        UPDATE_SERVICE_STATE_FILE.unlink(missing_ok=True)
    return errors


def _prepare_receiver_work_for_update():
    """Quiesce ordinary receiver work; preserve mission/hardware safety blocks."""
    reconcile_idle_autopilot_runtime()
    blockers = _update_receiver_runtime_blockers()
    if blockers:
        write_log("Managed update blocked by receiver runtime: " + ", ".join(blockers))
        return {
            "ok": False,
            "message": (
                "Receiver runtime is still reserved ("
                + ", ".join(blockers)
                + "). Finish or stop the active work before updating SDRCC."
            ),
            "runtime_blockers": blockers,
            "stopped_services": [],
        }

    stopped = []
    try:
        hf_session = hf_monitor_controller.get_session()
        if hf_session is not None:
            hf_monitor_controller.stop(
                service_state=service_state,
                service_action=run_systemctl_for_update,
                wait_for_service=wait_for_service,
            )
            stopped.append("HF Monitor")
            write_log("Managed update: stopped HF Monitor")

        receiver_status = get_reconciled_receiver_manager_status(recover=True)
        reservations = receiver_status.get("canonical_reservations") or {}
        if reservations:
            return {
                "ok": False,
                "message": "Receiver reservation still requires attention before the update.",
                "reservations": reservations,
                "binding": receiver_manager.binding_status(),
                "stopped_services": stopped,
            }

        voice_state = service_state(traffic_voice_controller.VOICE_SERVICE)
        voice_session = getattr(traffic_voice_controller, "SESSION_FILE", None)
        if voice_state.get("active") or (voice_session is not None and voice_session.exists()):
            receiver_manager.cancel_service_recovery("traffic_voice")
            traffic_voice_controller.stop(
                service_state=service_state,
                service_action=run_systemctl_for_update,
                wait_for_service=wait_for_service,
            )
            stopped.append(traffic_voice_controller.VOICE_SERVICE)
            write_log("Managed update: stopped Traffic Voice")

        observed = {}
        for plugin_id in ("ais", "adsb"):
            observed.update(_observe_service_group(plugin_id))
        service_plan = _write_update_service_plan([
            service for service, item in observed.items()
            if item.get("active")
            or str(item.get("state") or "").strip().lower()
            in {"activating", "reloading"}
        ])

        for plugin_id in ("ais", "adsb"):
            stopped.extend(_stop_service_group_for_update(plugin_id))

        receiver_status = get_reconciled_receiver_manager_status(recover=True)
        reservations = receiver_status.get("canonical_reservations") or {}
        binding = receiver_manager.binding_status()
        if (reservations or binding.get("transaction")
                or receiver_manager.has_pending_hardware_recovery(binding.get("recovery"))):
            restore_errors = _restore_update_service_plan()
            return {
                "ok": False,
                "message": (
                    "Receiver hardware binding or recovery still requires attention "
                    "before installing the SDRCC update."
                ),
                "reservations": reservations,
                "binding": binding,
                "stopped_services": stopped,
                "service_restore_errors": restore_errors,
            }

        return {
            "ok": True,
            "stopped_services": stopped,
            "restore_services": service_plan.get("active_services") or [],
            "reservations": {},
            "binding": binding,
        }
    except Exception as error:
        restore_errors = _restore_update_service_plan()
        write_log(f"Managed update receiver shutdown failed: {error}")
        return {
            "ok": False,
            "message": str(error),
            "stopped_services": stopped,
            "service_restore_errors": restore_errors,
            "reservations": receiver_manager.get_status().get("canonical_reservations") or {},
            "binding": receiver_manager.binding_status(),
        }


@app.route("/api/update/install", methods=["POST"])
@receiver_manager.service_control_serialized
def api_update_install():
    # Guard an already-running legacy external worker during migration.
    if service_state("sdrcc-external-update.service").get("active"):
        return jsonify({"ok": False, "message": "A legacy external update is still running."}), 409
    status = update_manager.check_remote_version()
    if status.get("check_error"):
        return jsonify({
            "ok": False,
            "message": "Update check failed: " + str(status["check_error"]),
        }), 503
    if not (status.get("update_available") or status.get("can_complete_audio_setup") or status.get("can_repair_ais_map") or status.get("can_repair_rws_data")):
        message = (
            f"Installed {status.get('installed_version')} is already current."
            if status.get("same_version")
            else (
                f"No newer {status.get('source_channel', 'main')} release is available "
                f"(installed {status.get('installed_version')}, "
                f"{status.get('source_channel', 'main')} {status.get('latest_version')})."
            )
        )
        return jsonify({"ok": False, "message": message}), 409
    if not SDRCC_UPDATE_HELPER.exists():
        return jsonify({
            "ok": False,
            "message": f"Managed update helper missing: {SDRCC_UPDATE_HELPER}",
        }), 500

    preparation = _prepare_receiver_work_for_update()
    if not preparation.get("ok"):
        return jsonify(preparation), 409

    write_log(
        "Managed SDRCC update requested: "
        f"{status.get('installed_version')} -> {status.get('latest_version')} "
        f"via {status.get('source_channel', 'main')}"
    )
    result = run_command(["sudo", "-n", str(SDRCC_UPDATE_HELPER)], timeout=30)
    raw = (result.stdout or "").strip()
    try:
        payload = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        payload = {}
    if result.returncode != 0 or not payload.get("ok"):
        message = (
            payload.get("message")
            or result.stderr
            or raw
            or "Managed update helper failed to start"
        ).strip()
        restore_errors = _restore_update_service_plan()
        write_log(f"Managed SDRCC update start failed: {message}")
        return jsonify({
            "ok": False,
            "message": message,
            "service_restore_errors": restore_errors,
        }), 500

    return jsonify({
        "ok": True,
        "message": payload.get("message") or "SDRCC update started.",
        "installed_version": status.get("installed_version"),
        "latest_version": status.get("latest_version"),
        "source_channel": status.get("source_channel", "main"),
        "stopped_services": preparation.get("stopped_services") or [],
    }), 202


@app.route("/api/action", methods=["POST"])
def api_action():
    payload = request.get_json(silent=True) or {}
    action_id = payload.get("action")

    if action_id not in ACTIONS:
        write_log(f"Onbekende dashboardactie geweigerd: {action_id}")
        return jsonify({"ok": False, "message": f"Onbekende actie: {action_id}"}), 400

    action = ACTIONS[action_id]

    try:
        if action_id in SERVICE_ACTIONS:
            if action.get("maintenance_service"):
                return handle_maintenance_service_action(action_id, action)
            return handle_service_action(action_id, action)

        if action_id == "disable_ais_autostart":
            return handle_ais_autostart_disable_action()

        if action_id == "disable_sdrcc_autostart":
            return handle_sdrcc_autostart_disable_action()

        if action_id in SCHEDULER_ACTIONS:
            return handle_scheduler_action(action)

        if action_id == "simulate_record":
            mission = start_virtual_mission()
            return jsonify({
                "ok": True,
                "message": "Virtuele missie gestart. STOP MISSION is nu beschikbaar.",
                "mission": mission,
            })

        if action_id == "record":
            record_data = satdump_core.build_record_command()

            if record_data is None:
                write_log("Record NOW geweigerd: geen geschikte passage gevonden")
                return jsonify({
                    "ok": False,
                    "message": "Geen geschikte satellietpassage gevonden.",
                }), 400

            if not record_data["allowed"]:
                reason = record_data["reason"]
                write_log(f"Record NOW geweigerd: {reason}")
                return jsonify({
                    "ok": False,
                    "message": reason,
                }), 400

            pass_data = record_data["pass"]
            weather_rf = record_data.get("rf") or {}

            mission_engine_core.mission_create_job(
                satellite=pass_data["name"],
                frequency=pass_data["frequency"],
                mode=pass_data["mode"],
                pipeline=pass_data["pipeline"],
                output_path=str(record_data["output_path"]),
                receiver=record_data["device"]["number"],
                receiver_id=record_data["device"]["id"],
                receiver_serial=record_data["device"]["serial"],
                sample_rate=pass_data.get("sample_rate"),
                gain_mode=weather_rf.get("gain_mode"),
                gain_db=weather_rf.get("gain_db"),
                dc_block=weather_rf.get("dc_block"),
                iq_swap=weather_rf.get("iq_swap"),
            )

            mission_engine_core.mission_set_state("LOCK RECEIVER")
            mission_engine_core.mission_set_state("RECORDING")
            write_log(
                "Mission Engine: ontvangers voorbereiden voor SatDump"
            )

            write_log(
                "Mission Engine: Record NOW gestart voor "
                f"{pass_data['name']} naar {record_data['output_path']}"
            )

        return handle_sdrcc_action(action_id, action)

    except subprocess.TimeoutExpired:
        write_log(f"Dashboard actie timeout: {action['label']}")
        return jsonify({"ok": False, "message": f"{action['label']} duurde te lang."}), 500

    except Exception as error:
        write_log(f"Dashboard actie mislukt: {action['label']} - {error}")
        return jsonify({"ok": False, "message": str(error)}), 500


@app.route("/capture/<path:relative_path>")
def capture_file(relative_path):
    requested = (PROJECT_ROOT / relative_path).resolve()

    allowed_roots = [
        (PROJECT_ROOT / "data" / "images").resolve(),
        (PROJECT_ROOT / "captures").resolve(),
    ]

    if not any(str(requested).startswith(str(root)) for root in allowed_roots):
        abort(403)

    if not requested.exists() or not requested.is_file():
        abort(404)

    return send_file(requested)



def recover_stale_hf_monitor():
    """Stop stale in-process HF work and restore its exact receiver context."""
    try:
        result = hf_monitor_controller.recover_stale_session(
            service_state=service_state,
            service_action=run_systemctl,
            wait_for_service=wait_for_service,
        )
        if result.get("changed"):
            write_log(
                "HF Monitor: achtergebleven sessie veilig gestopt en hersteld "
                f"({result.get('session_id') or '-'})"
            )
        return result
    except Exception as recovery_error:
        write_log(f"HF Monitor runtime recovery vereist aandacht: {recovery_error}")
        return {"ok": False, "changed": False, "error": str(recovery_error)}


def recover_stale_iss_voice_observer():
    """Reconcile the persisted ISS observer after an interrupted restart."""
    try:
        receiver_status = get_reconciled_receiver_manager_status(recover=True)
        result = iss_voice_runtime_recovery.recover_if_stale(
            mission_status=mission_engine_core.get_mission_status(),
            receiver_status=receiver_status,
            iss_execution_active=bool(autopilot_runtime.get("iss_execution_active")),
        )
        if result.get("changed"):
            write_log(
                "ISS Voice runtime: achtergebleven observerstatus automatisch "
                f"hersteld ({result.get('mission_id') or '-'})"
            )
        return result
    except Exception as recovery_error:
        write_log(f"ISS Voice runtime recovery overgeslagen: {recovery_error}")
        return {"ok": False, "changed": False, "error": str(recovery_error)}


def stop_receiver_for_hardware_loss(receiver_id, reservation):
    """Reuse each executor's stop path; never remove a live owner's reservation."""
    session = hf_monitor_controller.get_session()
    if session and receiver_registry.resolve_id((session.get('receiver') or {}).get('registry_id')) == receiver_id:
        hf_monitor_controller.stop(service_state=service_state, service_action=run_systemctl,
                                   wait_for_service=wait_for_service)
        return
    active = _active_mission_receiver()
    if active and receiver_registry.resolve_id(active) == receiver_id:
        _stop_active_mission(receiver_id, hardware_loss=True)
    elif reservation:
        raise RuntimeError('Receiver owner requires attention: ' + str(reservation.get('mission_key')))


def reset_receiver_usb_for_recovery(device):
    from core import receiver_usb_reset
    if UPDATE_SERVICE_STATE_FILE.exists():
        raise RuntimeError("USB reset blocked while SDRCC update is pending")
    write_log(f"RECEIVER USB RESET: {device['number']} serial={device['serial']}")
    try:
        detail = receiver_usb_reset.reset_receiver(device)
    except Exception as error:
        write_log(f"RECEIVER USB RESET FAILED: {device['number']} {error}")
        raise RuntimeError(f"USB reset failed: {error}") from error
    write_log(f"RECEIVER USB RESET: {device['number']} {detail}")
    return detail


def recover_confirmed_adsb_sample_flow():
    from core import local_ai, local_ai_anomaly, local_ai_aviation
    def allowed():
        return local_ai.enabled() and local_ai.installed() and not UPDATE_SERVICE_STATE_FILE.exists()
    if not allowed():
        return
    monitor=local_ai_anomaly.instance(PROJECT_ROOT)
    candidate=monitor.recovery_candidate()
    if not candidate:
        return
    def read_window():
        now=time.time()
        payload=local_ai_aviation.fresh_json(receiver_monitor.READSB_STATS_FILES,now,15)
        return local_ai_aviation.decoder_window(payload,now)
    receiver_manager.recover_confirmed_adsb_stall(
        candidate,service_state=service_state,service_action=run_systemctl,
        observe=get_service_lifecycle_snapshot,verify=lambda plugin:_wait_for_plugin_lifecycle(plugin,"RUNNING"),
        read_window=read_window,claim=monitor.claim_recovery,log=write_log,allowed=allowed)


def recover_confirmed_ais_input_flow():
    from core import local_ai, local_ai_anomaly
    def allowed():
        return local_ai.enabled() and local_ai.installed() and not UPDATE_SERVICE_STATE_FILE.exists()
    if not allowed():
        return
    monitor=local_ai_anomaly.instance(PROJECT_ROOT)
    candidate=monitor.recovery_candidate(plugin="ais")
    if not candidate:
        return
    def read_window():
        return receiver_monitor.ais_input_snapshot(service_state("ais-catcher.service"),min_age=0)
    receiver_manager.recover_confirmed_ais_stall(
        candidate,service_state=service_state,service_action=run_systemctl,
        observe=get_service_lifecycle_snapshot,verify=lambda plugin:_wait_for_plugin_lifecycle(plugin,"RUNNING"),
        read_window=read_window,claim=lambda ident:monitor.claim_recovery(ident,plugin="ais"),log=write_log,allowed=allowed)


def receiver_hardware_worker():
    next_access_check = 0.0
    last_access_message = None
    while True:
        try:
            if time.monotonic() >= next_access_check and not UPDATE_SERVICE_STATE_FILE.exists():
                next_access_check = time.monotonic() + 60
                try:
                    message = receiver_manager.repair_ais_config_read_access(run_command, AIS_AUTOSTART_HELPER)
                except (OSError, subprocess.SubprocessError) as error:
                    message = "AIS config access repair unavailable: " + str(error)[:300]
                if message and message != last_access_message:
                    write_log(message)
                last_access_message = message
            receiver_manager.hardware_tick(
                service_state=service_state, service_action=run_systemctl,
                wait_for_service=wait_for_service,
                stop_receiver=stop_receiver_for_hardware_loss,
                privileged_apply=apply_receiver_service_configuration)
            if not UPDATE_SERVICE_STATE_FILE.exists():
                receiver_manager.recover_crashed_services(
                    service_state=service_state, service_action=run_systemctl,
                    wait_for_service=wait_for_service,
                    verify=lambda plugin: _wait_for_plugin_lifecycle(plugin, "RUNNING"),
                    observe=get_service_lifecycle_snapshot, log=write_log,
                    allowed=lambda: not UPDATE_SERVICE_STATE_FILE.exists(),
                    usb_reset=reset_receiver_usb_for_recovery,
                )
                recover_confirmed_adsb_sample_flow()
                recover_confirmed_ais_input_flow()
        except Exception as error:
            receiver_manager._binding_message = str(error)
        time.sleep(3)



@app.route("/api/receiver-recovery", methods=["POST"])
def api_receiver_recovery():
    """Manual recovery of one idle receiver; never override a live mission."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or payload.get("confirm") != "RECOVER_RECEIVER":
        return jsonify({"ok": False, "message": "Explicit recovery confirmation required."}), 400

    receiver_id = payload.get("receiver_id")
    device = device_manager.get_device(receiver_id)
    if device is None:
        return jsonify({"ok": False, "message": "Unknown receiver."}), 400

    try:
        if UPDATE_SERVICE_STATE_FILE.exists():
            raise RuntimeError("Receiver recovery blocked while SDRCC update is pending")
        # Inspect live work before changing the global scheduler mode.
        reconcile_idle_autopilot_runtime()
        mission = mission_engine_core.get_mission_status()
        process = autopilot_runtime.get("process")
        running_process = process is not None and process.poll() is None
        simulator = mission_simulator.get_status().get("simulator") or {}
        busy = (
            mission.get("active_job") is not None
            or running_process
            or any(autopilot_runtime.get(key) for key in (
                "prepared", "locked", "record_started", "iss_execution_active"
            ))
            or bool(simulator.get("active"))
        )
        if busy:
            return jsonify({
                "ok": False,
                "message": "A mission or simulator is still active. Stop it first, then retry recovery.",
            }), 409

        hf_session = hf_monitor_controller.get_session()
        if hf_session and receiver_registry.resolve_id(
            (hf_session.get("receiver") or {}).get("registry_id")
        ) == device["registry_id"]:
            return jsonify({
                "ok": False,
                "message": "HF Monitor still owns this receiver. Stop its session first.",
            }), 409

        # Only after proving the receiver idle, pause automatic mission starts.
        mission_scheduler_core.set_scheduler_mode("MANUAL")
        # Re-check after the mode transition in case AUTO started a job meanwhile.
        recheck = mission_engine_core.get_mission_status()
        process = autopilot_runtime.get("process")
        if (recheck.get("active_job") is not None or (
            process is not None and process.poll() is None
        ) or any(autopilot_runtime.get(key) for key in (
            "prepared", "locked", "record_started", "iss_execution_active"
        ))):
            return jsonify({
                "ok": False,
                "message": "Mission became active during recovery preparation; no receiver state was cleared.",
                "scheduler_mode": "MANUAL",
            }), 409

        result = receiver_manager.recover_idle_receiver(
            device["registry_id"], service_state=service_state,
            service_action=run_systemctl, wait_for_service=wait_for_service,
            usb_reset=reset_receiver_usb_for_recovery,
        )
        receiver_authority.invalidate_cache()
        result["scheduler_mode"] = "MANUAL"
        write_log(
            f"RECEIVER RECOVERY: {device['number']} - "
            f"reservation={result['released_stale_reservation']}, "
            f"hardware_recovery={result['cleared_hardware_recovery']}; stopped_restart_loops={result['stopped_restart_loops']}"
        )
        return jsonify(result)
    except (ValueError, RuntimeError) as error:
        write_log(f"RECEIVER RECOVERY blocked: {device['number']} - {error}")
        return jsonify({
            "ok": False,
            "message": str(error),
        }), 409
    except Exception as error:
        write_log(f"RECEIVER RECOVERY failed: {device['number']} - {error}")
        return jsonify({"ok": False, "message": "Receiver recovery failed; check SDRCC logs."}), 500


@app.route('/api/receiver-bindings', methods=['POST'])
def api_receiver_bindings():
    payload = request.get_json(silent=True) or {}
    try:
        result = receiver_manager.bind_hardware(
            mapping=payload.get('bindings') or {},
            service_state=service_state,
            privileged_apply=apply_receiver_service_configuration)
        return jsonify(result)
    except (ValueError, RuntimeError) as error:
        return jsonify({'ok': False, 'message': str(error)}), 409



@app.route("/api/emergency-monitor", methods=["GET", "POST"])
def api_emergency_monitor():
    """Opt-in observer; never changes any receiver service or P2000 add-on."""
    if request.method == "GET":
        return jsonify(emergency_monitor.snapshot())
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "message": "Expected a settings object."}), 400
    try:
        new_settings = emergency_monitor.save(payload)
        return jsonify({"ok": True, "settings": new_settings, "message": "Emergency Monitor settings saved."})
    except (ValueError, TypeError) as error:
        return jsonify({"ok": False, "message": str(error)}), 400
    except OSError:
        return jsonify({"ok": False, "message": "Cannot save Emergency Monitor settings."}), 500


@app.route("/api/emergency-monitor/map-highlights", methods=["GET"])
def api_emergency_monitor_map_highlights():
    """Read-only vessel overlays, with a lightweight ATIS-only poll."""
    if request.args.get("atis_only") == "1":
        payload = {"ok": True, "atis_match": traffic_map_highlights.atis_highlight()}
    else:
        payload = emergency_monitor.map_highlights()
        payload["own_fleet"] = traffic_map_highlights.fleet_highlights()
    result = jsonify(payload)
    result.headers["Cache-Control"] = "no-store"
    # Only AIS-Catcher on this station's configured viewer ports may fetch
    # this read-only overlay from a stand-alone viewer. Never allow generic
    # third-party origins to read the monitor's configured identities.
    origin = request.headers.get("Origin", "")
    ports = {8119, update_manager.ais_viewer_status()["port"]}
    expected = {f"{request.scheme}://{request.host.rsplit(':', 1)[0]}:{port}" for port in ports}
    if origin in expected:
        result.headers["Access-Control-Allow-Origin"] = origin
        result.headers["Access-Control-Allow-Credentials"] = "true"
        result.headers.add("Vary", "Origin")
    return result


@app.route("/api/emergency-monitor/test", methods=["POST"])
def api_emergency_monitor_test():
    try:
        return jsonify(emergency_monitor.test_ha())
    except ValueError as error:
        return jsonify({"ok": False, "message": str(error)}), 409


def run():
    recover_stale_hf_monitor()
    recover_stale_iss_voice_observer()
    event_bus.publish_system(
        "SYSTEM",
        "Event Bus started",
        "SDRCC operator event storage and API are active.",
    )
    threading.Thread(target=update_manager.check_remote_version, name="update-check", daemon=True).start()
    threading.Thread(target=receiver_hardware_worker, name="receiver-hardware", daemon=True).start()
    threading.Thread(target=adsb_diagnostics_worker, name="adsb-diagnostics-expiry", daemon=True).start()
    start_mission_autopilot()
    reception_analytics.start_worker()
    from core import local_ai, local_ai_anomaly, local_ai_briefing, local_ai_recovery
    local_ai_recovery.start_worker(
        PROJECT_ROOT, lambda: not UPDATE_SERVICE_STATE_FILE.exists(),
        lambda: local_ai_anomaly.instance(PROJECT_ROOT).snapshot().get("enabled", False)
        and local_ai_anomaly.instance(PROJECT_ROOT).snapshot().get("mqtt", False),
    )
    local_ai_anomaly.start_worker(
        PROJECT_ROOT, lambda: local_ai.enabled() and local_ai.installed() and not UPDATE_SERVICE_STATE_FILE.exists()
    )
    atis_statistics.start_worker()
    local_ai_briefing.start_worker(
        PROJECT_ROOT, lambda: local_ai.enabled() and local_ai.installed() and not UPDATE_SERVICE_STATE_FILE.exists()
    )
    emergency_monitor.sync_worker()
    app.run(
        host="0.0.0.0",
        port=8080,
        debug=False,
        use_reloader=False,
    )


if __name__ == "__main__":
    run()
