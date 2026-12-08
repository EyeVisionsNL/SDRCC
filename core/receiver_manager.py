#!/usr/bin/env python3

"""Central receiver assignment and runtime reservation state.

Persistent runtime state uses canonical Receiver Registry IDs. Existing API
consumers keep receiving compatibility maps keyed by runtime aliases.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from pathlib import Path
from threading import RLock
from typing import Any, Callable, Iterable
import json
import time
from uuid import uuid4

from core import event_bus, receiver_reliability
from core.device_manager import get_assigned_device, get_device, get_devices
from core.receiver_registry import resolve_id, resolve_runtime_id

STATE_DIR = Path(__file__).resolve().parent.parent / "data" / "state"
STATE_FILE = STATE_DIR / "receiver_manager.json"
_LOCK = RLock()

DEFAULT_STATE: dict[str, Any] = {
    "reservations": {},
    "last_releases": {},
    "manual_unbound": [],
}

VERSION = "0.54.0b"
ServiceState = Callable[[str], dict[str, Any]]
ServiceAction = Callable[[str, str], Any]
ServiceWait = Callable[[str, str, int], bool]


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _canonical_id(receiver_id: str | None) -> str | None:
    return resolve_id(receiver_id)


def _runtime_id(receiver_id: str | None) -> str | None:
    return resolve_runtime_id(receiver_id)


def _normalise_entry(receiver_id: str, value: dict[str, Any], *, released: bool = False):
    canonical = _canonical_id(value.get("receiver_id") or receiver_id)
    if canonical is None:
        return None, None
    item = deepcopy(value)
    item["receiver_id"] = canonical
    item["registry_id"] = canonical
    item["runtime_id"] = _runtime_id(canonical)
    if released:
        item["status"] = "RELEASED"
    return canonical, item


def _normalise_state(data: Any) -> dict[str, Any]:
    """Return canonical multi-reservation state and migrate legacy aliases."""
    state = deepcopy(DEFAULT_STATE)
    if not isinstance(data, dict):
        return state

    reservations = data.get("reservations")
    if isinstance(reservations, dict):
        for receiver_id, reservation in reservations.items():
            if isinstance(receiver_id, str) and isinstance(reservation, dict):
                canonical, item = _normalise_entry(receiver_id, reservation)
                if canonical and item:
                    state["reservations"][canonical] = item
    else:
        legacy = data.get("reservation")
        if isinstance(legacy, dict) and legacy.get("receiver_id"):
            canonical, item = _normalise_entry(str(legacy["receiver_id"]), legacy)
            if canonical and item:
                state["reservations"][canonical] = item

    state["hardware_recovery"] = deepcopy(data.get("hardware_recovery") or {})
    state["binding_transaction"] = deepcopy(data.get("binding_transaction"))
    for receiver_id in data.get("manual_unbound") or []:
        canonical = _canonical_id(receiver_id)
        if canonical and canonical not in state["manual_unbound"]:
            state["manual_unbound"].append(canonical)
    last_releases = data.get("last_releases")
    if isinstance(last_releases, dict):
        for receiver_id, released in last_releases.items():
            if isinstance(receiver_id, str) and isinstance(released, dict):
                canonical, item = _normalise_entry(receiver_id, released, released=True)
                if canonical and item:
                    state["last_releases"][canonical] = item
    else:
        legacy = data.get("last_release")
        if isinstance(legacy, dict) and legacy.get("receiver_id"):
            canonical, item = _normalise_entry(str(legacy["receiver_id"]), legacy, released=True)
            if canonical and item:
                state["last_releases"][canonical] = item
    return state


def _validate_state_document(data: Any) -> None:
    """Reject malformed persisted ownership instead of silently dropping it."""
    if not isinstance(data, dict):
        raise ValueError("top-level state moet een object zijn")
    manual_unbound = data.get("manual_unbound", [])
    if not isinstance(manual_unbound, list):
        raise ValueError("manual_unbound moet een lijst zijn")
    for receiver_id in manual_unbound:
        if not isinstance(receiver_id, str) or _canonical_id(receiver_id) is None:
            raise ValueError("manual_unbound bevat een onbekende receiver")
    for plural, singular in (
        ("reservations", "reservation"),
        ("last_releases", "last_release"),
    ):
        if plural in data:
            values = data[plural]
            if not isinstance(values, dict):
                raise ValueError(f"{plural} moet een object zijn")
            entries = list(values.items())
        elif singular in data:
            value = data[singular]
            if value is None or value == {}:
                entries = []
            elif isinstance(value, dict):
                entries = [(str(value.get("receiver_id") or ""), value)]
            else:
                raise ValueError(f"{singular} moet een object zijn")
        else:
            entries = []
        for receiver_id, entry in entries:
            if not isinstance(receiver_id, str) or not receiver_id:
                raise ValueError(f"{plural} bevat een ongeldige receiver-id")
            if not isinstance(entry, dict):
                raise ValueError(f"{plural}.{receiver_id} moet een object zijn")
            identity = entry.get("receiver_id") or receiver_id
            if _canonical_id(str(identity)) is None:
                raise ValueError(f"{plural}.{receiver_id} heeft een onbekende receiver")
            if (
                "handover" in entry
                and entry.get("handover") is not None
                and not isinstance(entry.get("handover"), dict)
            ):
                raise ValueError(f"{plural}.{receiver_id}.handover moet een object zijn")


def _load_state() -> dict[str, Any]:
    if not STATE_FILE.exists():
        return deepcopy(DEFAULT_STATE)
    try:
        document = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        _validate_state_document(document)
        return _normalise_state(document)
    except Exception as error:
        raise RuntimeError(
            f"Receiver Manager state is onleesbaar: {STATE_FILE}: {error}"
        ) from error


def _save_state(state: dict[str, Any]) -> None:
    normalised = _normalise_state(state)
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp = STATE_FILE.with_suffix(".json.tmp")
    temp.write_text(json.dumps(normalised, indent=2, ensure_ascii=False), encoding="utf-8")
    temp.replace(STATE_FILE)


def _result_ok(result: Any) -> bool:
    if result is True:
        return True
    if isinstance(result, dict):
        if "ok" in result:
            return bool(result.get("ok"))
        return int(result.get("returncode", 1)) == 0
    return int(getattr(result, "returncode", 1)) == 0


def _result_error(result: Any) -> str:
    if isinstance(result, dict):
        return str(
            result.get("message")
            or result.get("stderr")
            or result.get("error")
            or "service action failed"
        ).strip()
    return str(getattr(result, "stderr", "") or "service action failed").strip()


def _normalise_services(services: Iterable[str] | None) -> list[str]:
    result: list[str] = []
    for value in services or ():
        service = str(value or "").strip()
        if not service or service in result:
            continue
        if not service.endswith(".service") or "/" in service:
            raise ValueError(f"Ongeldige handover-service: {value!r}")
        result.append(service)
    return result


def _reservation_for_mission(
    state: dict[str, Any], mission_key: str,
) -> tuple[str | None, dict[str, Any] | None]:
    return _find_reservation_by_mission(state.get("reservations", {}), mission_key)


def _update_handover(
    mission_key: str,
    updater: Callable[[dict[str, Any], dict[str, Any]], None],
) -> dict[str, Any]:
    with _LOCK:
        state = _load_state()
        canonical, reservation = _reservation_for_mission(state, mission_key)
        if canonical is None or reservation is None:
            raise RuntimeError("Geen passende receiver-handover gevonden")
        handover = reservation.get("handover")
        if not isinstance(handover, dict):
            raise RuntimeError("Receiver-reservering bevat geen handovercontext")
        updater(reservation, handover)
        handover["updated_at"] = _now()
        reservation["handover"] = handover
        state["reservations"][canonical] = reservation
        _save_state(state)
        return deepcopy(reservation)


def _device_summary(device_id: str | None) -> dict[str, Any] | None:
    if not device_id:
        return None
    device = get_device(device_id)
    if device is None:
        return {"id": device_id, "number": str(device_id).upper(), "missing": True}
    return {
        "id": device["id"],
        "runtime_id": device["runtime_id"],
        "registry_id": device["registry_id"],
        "canonical_id": device["canonical_id"],
        "number": device["number"],
        "name": device["name"],
        "serial": device["serial"],
        "presence": device.get("presence", "UNKNOWN"),
        "present": device.get("present", False),
    }


def _decorate_reservation(reservation: dict[str, Any] | None):
    if not isinstance(reservation, dict):
        return None
    item = deepcopy(reservation)
    canonical = _canonical_id(item.get("receiver_id"))
    item["receiver_id"] = canonical
    item["registry_id"] = canonical
    item["runtime_id"] = _runtime_id(canonical)
    item["device"] = _device_summary(canonical)
    return item


def _compatibility_map(canonical_map: dict[str, Any]) -> dict[str, Any]:
    result = {}
    for canonical, value in canonical_map.items():
        runtime = _runtime_id(canonical)
        if runtime:
            result[runtime] = value
    return result


def get_status() -> dict[str, Any]:
    configured = get_assigned_device("weather")
    configured_runtime = configured.get("runtime_id") if configured else None
    configured_canonical = configured.get("registry_id") if configured else None
    with _LOCK:
        state = _load_state()

    canonical_reservations = {
        canonical: _decorate_reservation(reservation)
        for canonical, reservation in state.get("reservations", {}).items()
        if isinstance(reservation, dict)
    }
    canonical_last_releases = {
        canonical: _decorate_reservation(released)
        for canonical, released in state.get("last_releases", {}).items()
        if isinstance(released, dict)
    }
    reservations = _compatibility_map(canonical_reservations)
    last_releases = _compatibility_map(canonical_last_releases)

    receivers = {}
    canonical_receivers = {}
    for device in get_devices():
        runtime = device["runtime_id"]
        canonical = device["registry_id"]
        reservation = canonical_reservations.get(canonical)
        entry = {
            "device": _device_summary(canonical),
            "reservation": reservation,
            "last_release": canonical_last_releases.get(canonical),
            "available": reservation is None and hardware_ready(canonical),
        }
        receivers[runtime] = entry
        canonical_receivers[canonical] = entry

    configured_reservation = canonical_reservations.get(configured_canonical)
    configured_last_release = canonical_last_releases.get(configured_canonical)
    return {
        "ok": True,
        "version": VERSION,
        "identity_authority": "receiver_registry",
        "handover_authority": "receiver_manager",
        "handover_state_file": str(STATE_FILE),
        "state_identity": "canonical",
        "configured_receiver": _device_summary(configured_canonical or configured_runtime),
        "reservation": configured_reservation,
        "last_release": configured_last_release,
        "available": configured_reservation is None and hardware_ready(configured_canonical),
        # Existing compatibility contract.
        "receivers": receivers,
        "reservations": reservations,
        "last_releases": last_releases,
        "available_receivers": [rid for rid, entry in receivers.items() if entry["available"]],
        # Canonical contract for new consumers.
        "canonical_receivers": canonical_receivers,
        "canonical_reservations": canonical_reservations,
        "canonical_last_releases": canonical_last_releases,
        "available_registry_receivers": [rid for rid, entry in canonical_receivers.items() if entry["available"]],
        "attention_required": any(
            str(item.get("status") or "").upper() == "ATTENTION"
            for item in canonical_reservations.values()
        ),
    }


def is_available(receiver_id: str, *, mission_key: str | None = None) -> bool:
    canonical = _canonical_id(receiver_id)
    if canonical is None or not hardware_ready(canonical):
        return False
    with _LOCK:
        reservation = _load_state().get("reservations", {}).get(canonical)
    return reservation is None or bool(mission_key and reservation.get("mission_key") == mission_key)


def reserve(receiver_id: str, *, mission_key: str, mission_id: str | None = None, reason: str = "weather mission") -> dict[str, Any]:
    device = get_device(receiver_id)
    if device is None:
        raise ValueError(f"Onbekende receiver: {receiver_id}")
    canonical = device["registry_id"]
    runtime = device["runtime_id"]
    key = str(mission_key or "").strip()
    if not key:
        raise ValueError("mission_key ontbreekt")

    with _LOCK:
        if not hardware_ready(canonical):
            raise RuntimeError("Receiver hardware is missing, unbound or requires recovery")
        state = _load_state()
        reservations = state["reservations"]
        current = reservations.get(canonical)
        for other_receiver, other in reservations.items():
            if other_receiver != canonical and other.get("mission_key") == key:
                raise RuntimeError("De missie is al aan een andere receiver gekoppeld")
        if current and current.get("mission_key") != key:
            raise RuntimeError(f"{device['number']} is al gereserveerd voor {current.get('mission_key', '-')}")
        created = current is None
        reservation = current or {
            "receiver_id": canonical,
            "registry_id": canonical,
            "runtime_id": runtime,
            "mission_key": key,
            "reserved_at": _now(),
            "status": "RESERVED",
            "reason": str(reason),
        }
        if mission_id:
            reservation["mission_id"] = str(mission_id)
        reservations[canonical] = reservation
        _save_state(state)

    if created:
        event_data = deepcopy(reservation)
        event_data.update({"receiver_number": device["number"], "receiver_name": device["name"], "receiver_serial": device["serial"], "previous_status": "AVAILABLE", "current_status": "RESERVED"})
        event_bus.publish_receiver("INFO", "Receiver reserved", f"{device['number']}: AVAILABLE → RESERVED · owner {key} · {reservation.get('reason', '-')}", data=event_data)
    return get_status()


def _find_reservation_by_mission(reservations: dict[str, dict[str, Any]], mission_key: str):
    for receiver_id, reservation in reservations.items():
        if reservation.get("mission_key") == mission_key:
            return receiver_id, reservation
    return None, None


def activate(*, mission_key: str, mission_id: str | None = None) -> dict[str, Any]:
    key = str(mission_key or "").strip()
    if not key:
        raise ValueError("mission_key ontbreekt")
    with _LOCK:
        state = _load_state()
        canonical, reservation = _find_reservation_by_mission(state["reservations"], key)
        if reservation is None or canonical is None:
            raise RuntimeError("Geen passende receiver-reservering gevonden")
        previous_status = str(reservation.get("status") or "RESERVED").upper()
        if not hardware_ready(canonical):
            raise RuntimeError("Receiver hardware disappeared before activation")
        reservation["status"] = "ACTIVE"
        reservation["activated_at"] = _now()
        if isinstance(reservation.get("handover"), dict):
            reservation["handover"]["status"] = "ACTIVE"
            reservation["handover"]["activated_at"] = reservation["activated_at"]
            reservation["handover"]["updated_at"] = reservation["activated_at"]
        if mission_id:
            reservation["mission_id"] = str(mission_id)
        state["reservations"][canonical] = reservation
        _save_state(state)

    if previous_status != "ACTIVE":
        device = get_device(canonical)
        event_data = deepcopy(reservation)
        event_data.update({"receiver_number": device["number"] if device else canonical.upper(), "receiver_name": device["name"] if device else canonical, "receiver_serial": device["serial"] if device else None, "previous_status": previous_status, "current_status": "ACTIVE"})
        event_bus.publish_receiver("INFO", "Receiver mission active", f"{event_data['receiver_number']}: {previous_status} → ACTIVE · owner {key}", data=event_data)
    return get_status()


def begin_handover(
    receiver_id: str,
    *,
    mission_key: str,
    mission_id: str | None = None,
    reason: str = "receiver handover",
    services: Iterable[str] | None,
    service_state: ServiceState,
    service_action: ServiceAction,
    wait_for_service: ServiceWait,
    previous_profile: str | None = None,
    release_delay_seconds: float = 2.0,
) -> dict[str, Any]:
    """Reserve a receiver and persist exactly what SDRCC stops.

    Service control remains injected by the existing privileged caller.  The
    Receiver Manager owns ordering, durable intent and the restore decision.
    """
    key = str(mission_key or "").strip()
    if not key:
        raise ValueError("mission_key ontbreekt")
    ordered_services = _normalise_services(services)
    device = get_device(receiver_id)
    if device is None:
        raise ValueError(f"Onbekende receiver: {receiver_id}")

    reserve(
        device["id"],
        mission_key=key,
        mission_id=mission_id,
        reason=reason,
    )

    with _LOCK:
        state = _load_state()
        canonical, reservation = _reservation_for_mission(state, key)
        if canonical is None or reservation is None:
            raise RuntimeError("Receiver-reservering ontbreekt na reserve")
        existing = reservation.get("handover")
        if isinstance(existing, dict):
            status = str(existing.get("status") or "").upper()
            if status in {"READY", "ACTIVE"}:
                return get_status()
            if status not in {"RESTORED"}:
                raise RuntimeError(
                    f"Receiver-handover vereist aandacht ({status or 'UNKNOWN'})"
                )

        reservation["handover"] = {
            "version": VERSION,
            "status": "OBSERVING",
            "started_at": _now(),
            "updated_at": _now(),
            "receiver_id": reservation.get("receiver_id"),
            "runtime_id": reservation.get("runtime_id"),
            "mission_key": key,
            "mission_id": mission_id or reservation.get("mission_id"),
            "reason": str(reason),
            "previous_profile": str(previous_profile).strip() if previous_profile else None,
            "stop_order": list(ordered_services),
            "restore_order": list(reversed(ordered_services)),
            "services": [],
            "receiver_release_verified": False,
            "restore_errors": [],
        }
        reservation["status"] = "HANDOVER"
        state["reservations"][canonical] = reservation
        _save_state(state)

    observations: list[dict[str, Any]] = []
    try:
        for index, service in enumerate(ordered_services):
            observed = service_state(service)
            if not isinstance(observed, dict) or "active" not in observed:
                raise RuntimeError(f"Status van {service} kon niet worden vastgesteld")
            observations.append({
                "service": service,
                "stop_order": index + 1,
                "restore_order": len(ordered_services) - index,
                "original_state": str(observed.get("state") or "unknown"),
                "was_active": bool(observed.get("active")),
                "stopped_by_sdrcc": False,
                "stop_status": "PENDING" if observed.get("active") else "NOT_REQUIRED",
                "restore_status": "PENDING" if observed.get("active") else "NOT_REQUIRED",
            })

        def initialise(reservation: dict[str, Any], handover: dict[str, Any]) -> None:
            handover["status"] = "STOPPING"
            handover["services"] = deepcopy(observations)
            reservation["status"] = "HANDOVER"

        _update_handover(key, initialise)

        for service in ordered_services:
            entry = next(item for item in observations if item["service"] == service)
            if not entry["was_active"]:
                continue

            def record_stop_intent(reservation: dict[str, Any], handover: dict[str, Any]) -> None:
                item = next(
                    value for value in handover["services"]
                    if value["service"] == service
                )
                item["stop_status"] = "STOPPING"
                item["stop_requested_at"] = _now()
                reservation["status"] = "HANDOVER"

            _update_handover(key, record_stop_intent)
            result = service_action("stop", service)
            inactive = bool(wait_for_service(service, "inactive", 15))

            def record_stop(reservation: dict[str, Any], handover: dict[str, Any]) -> None:
                item = next(
                    value for value in handover["services"]
                    if value["service"] == service
                )
                item["stopped_by_sdrcc"] = inactive
                item["stop_status"] = "STOPPED" if inactive else "FAILED"
                item["stopped_at"] = _now() if inactive else None
                if not _result_ok(result):
                    item["stop_error"] = _result_error(result)
                reservation["status"] = "HANDOVER"

            _update_handover(key, record_stop)
            if not _result_ok(result) or not inactive:
                raise RuntimeError(
                    f"{service} kon niet veilig worden gestopt"
                    + (f": {_result_error(result)}" if not _result_ok(result) else "")
                )

        time.sleep(max(0.0, float(release_delay_seconds)))
        for service in ordered_services:
            current = service_state(service)
            original = next(item for item in observations if item["service"] == service)
            if bool(current.get("active")):
                raise RuntimeError(f"{service} claimt de receiver opnieuw na stop")

        def mark_ready(reservation: dict[str, Any], handover: dict[str, Any]) -> None:
            handover["status"] = "READY"
            handover["receiver_release_verified"] = True
            handover["receiver_release_verified_at"] = _now()
            reservation["status"] = "RESERVED"

        _update_handover(key, mark_ready)
        event_bus.publish_receiver(
            "SUCCESS",
            "Receiver handover ready",
            f"{device['number']} was safely released for {key}",
            data={
                "receiver_id": device["id"],
                "mission_key": key,
                "stopped_services": [
                    item["service"] for item in observations if item["was_active"]
                ],
            },
        )
        return get_status()
    except Exception as error:
        try:
            def mark_failed(reservation: dict[str, Any], handover: dict[str, Any]) -> None:
                handover["status"] = "ATTENTION"
                handover["error"] = str(error)
                reservation["status"] = "ATTENTION"

            _update_handover(key, mark_failed)
        except Exception:
            pass
        recovery = restore_handover(
            mission_key=key,
            service_state=service_state,
            service_action=service_action,
            wait_for_service=wait_for_service,
            detail="Handover preparation failed",
        )
        if not recovery.get("ok"):
            raise RuntimeError(
                f"{error}; herstel vereist aandacht: "
                + "; ".join(recovery.get("errors") or [])
            ) from error
        raise


def restore_handover(
    *,
    mission_key: str,
    service_state: ServiceState,
    service_action: ServiceAction,
    wait_for_service: ServiceWait,
    detail: str = "Receiver context restored",
) -> dict[str, Any]:
    """Restore only services observed active and stopped by SDRCC."""
    key = str(mission_key or "").strip()
    if not key:
        raise ValueError("mission_key ontbreekt")
    with _LOCK:
        state = _load_state()
        canonical, reservation = _reservation_for_mission(state, key)
        if canonical is None or reservation is None:
            released = next((
                item for item in state.get("last_releases", {}).values()
                if isinstance(item, dict) and item.get("mission_key") == key
            ), None)
            return {
                "ok": released is not None,
                "already_restored": released is not None,
                "released": deepcopy(released),
                "errors": [] if released is not None else ["handover not found"],
            }
        handover = reservation.get("handover")
        if not isinstance(handover, dict):
            return {"ok": False, "errors": ["reservation has no handover context"]}
        services = deepcopy(handover.get("services") or [])
        previous_profile = handover.get("previous_profile")

    device = get_device(canonical)
    if device and device.get("presence") == "MISSING":
        with _LOCK:
            stored = _load_state()
            pending = _current_hardware_recovery(stored, canonical)
            for item in services:
                if item.get("was_active") and (item.get("stopped_by_sdrcc") or item.get("stop_status") in {"STOPPING", "STOPPED"}):
                    if item["service"] not in pending["services"]:
                        pending["services"].append(item["service"])
            stored["reservations"][canonical]["handover"]["status"] = "DEFERRED_HARDWARE"
            _save_state(stored)
        release(mission_key=key, detail="Executor stopped; service restoration deferred until hardware returns")
        return {"ok": True, "released": True, "deferred": True, "errors": []}

    def mark_restoring(reservation: dict[str, Any], handover: dict[str, Any]) -> None:
        handover["status"] = "RESTORING"
        handover["restore_started_at"] = _now()
        reservation["status"] = "RESTORING"

    _update_handover(key, mark_restoring)
    errors: list[str] = []
    restore_blocked = False

    for item in sorted(services, key=lambda value: int(value.get("restore_order") or 0)):
        restore_intent = bool(item.get("stopped_by_sdrcc")) or str(
            item.get("stop_status") or ""
        ).upper() in {"STOPPING", "STOPPED"}
        if not item.get("was_active") or not restore_intent:
            continue
        service = str(item.get("service") or "")
        if restore_blocked:
            errors.append(f"{service}: geblokkeerd na eerdere herstelfout")

            def record_blocked(reservation: dict[str, Any], handover: dict[str, Any]) -> None:
                stored = next(
                    value for value in handover["services"]
                    if value["service"] == service
                )
                stored["restore_status"] = "BLOCKED"
                stored["restore_error"] = errors[-1]

            _update_handover(key, record_blocked)
            continue
        current = service_state(service)
        already_active = bool(current.get("active"))
        result = True if already_active else service_action("start", service)
        active = already_active or bool(wait_for_service(service, "active", 15))
        ok = _result_ok(result) and active
        if not ok:
            errors.append(f"{service}: {_result_error(result) if not _result_ok(result) else 'werd niet actief'}")
            restore_blocked = True

        def record_restore(reservation: dict[str, Any], handover: dict[str, Any]) -> None:
            stored = next(
                value for value in handover["services"]
                if value["service"] == service
            )
            stored["restore_status"] = (
                "ALREADY_ACTIVE" if already_active and ok else
                "RESTORED" if ok else "FAILED"
            )
            stored["restored_at"] = _now() if ok else None
            if not ok:
                stored["restore_error"] = errors[-1]

        _update_handover(key, record_restore)

    if previous_profile:
        try:
            from core import state as receiver_state
            receiver_state.set_sdr2_state(
                status="idle",
                profile=str(previous_profile),
                locked=False,
                process=None,
            )
        except Exception as error:
            errors.append(f"profile {previous_profile}: {error}")

    if errors:
        def mark_attention(reservation: dict[str, Any], handover: dict[str, Any]) -> None:
            handover["status"] = "ATTENTION"
            handover["restore_errors"] = list(errors)
            handover["restore_failed_at"] = _now()
            reservation["status"] = "ATTENTION"

        _update_handover(key, mark_attention)
        event_bus.publish_receiver(
            "ERROR",
            "Receiver handover requires attention",
            "; ".join(errors),
            data={"mission_key": key, "receiver_id": _runtime_id(canonical)},
        )
        return {"ok": False, "attention": True, "released": False, "errors": errors}

    def mark_restored(reservation: dict[str, Any], handover: dict[str, Any]) -> None:
        handover["status"] = "RESTORED"
        handover["restored_at"] = _now()
        handover["restore_errors"] = []
        reservation["status"] = "RESTORED"

    _update_handover(key, mark_restored)
    release(mission_key=key, detail=detail)
    event_bus.publish_receiver(
        "SUCCESS",
        "Receiver handover restored",
        f"Receiver context for {key} was fully restored",
        data={"mission_key": key, "receiver_id": _runtime_id(canonical)},
    )
    return {"ok": True, "attention": False, "released": True, "errors": []}


def recover_handovers(
    *,
    service_state: ServiceState,
    service_action: ServiceAction,
    wait_for_service: ServiceWait,
    active_mission_keys: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Restore unfinished handovers before stale reservations are released."""
    active = {str(value) for value in active_mission_keys or () if str(value)}
    with _LOCK:
        reservations = deepcopy(_load_state().get("reservations", {}))
    results = []
    for reservation in reservations.values():
        if not isinstance(reservation, dict):
            continue
        key = str(reservation.get("mission_key") or "").strip()
        handover = reservation.get("handover")
        if not key or key in active or not isinstance(handover, dict):
            continue
        results.append({
            "mission_key": key,
            **restore_handover(
                mission_key=key,
                service_state=service_state,
                service_action=service_action,
                wait_for_service=wait_for_service,
                detail="Receiver context restored after runtime recovery",
            ),
        })
    return {
        "ok": all(item.get("ok") for item in results),
        "recovered": len([item for item in results if item.get("ok")]),
        "attention": len([item for item in results if not item.get("ok")]),
        "results": results,
    }


def service_action_block(plugin_id: str, action: str) -> dict[str, Any] | None:
    """Block Start/Restart when the assigned receiver is reserved."""
    operation = str(action or "").strip().lower()
    if operation not in {"start", "restart"}:
        return None
    device = get_assigned_device(plugin_id)
    if device is None:
        return {
            "reason": "receiver_assignment_missing",
            "plugin_id": str(plugin_id),
            "action": operation,
        }
    canonical = device["registry_id"]
    if not hardware_ready(canonical):
        return {"reason": "hardware_unavailable", "message": "Receiver hardware is missing, unbound or requires recovery"}
    with _LOCK:
        reservation = deepcopy(_load_state().get("reservations", {}).get(canonical))
    if not isinstance(reservation, dict):
        return None
    return {
        "reason": "receiver_reserved",
        "plugin_id": str(plugin_id),
        "action": operation,
        "receiver_id": device["runtime_id"],
        "receiver_number": device["number"],
        "mission_key": reservation.get("mission_key"),
        "reservation_status": reservation.get("status"),
        "message": (
            f"{device['number']} is gereserveerd voor "
            f"{reservation.get('mission_key') or 'een actieve missie'}; "
            f"{str(plugin_id).upper()} {operation} is geblokkeerd."
        ),
    }


def release(*, mission_key: str | None = None, detail: str = "Missie afgerond") -> dict[str, Any]:
    with _LOCK:
        state = _load_state()
        reservations = state["reservations"]
        if not reservations:
            return get_status()
        if mission_key:
            canonical, reservation = _find_reservation_by_mission(reservations, str(mission_key))
            if reservation is None or canonical is None:
                raise RuntimeError("Geen receiver-reservering voor deze missie gevonden")
        elif len(reservations) == 1:
            canonical, reservation = next(iter(reservations.items()))
        else:
            raise RuntimeError("Meerdere receiver-reserveringen actief; mission_key is verplicht")
        handover = reservation.get("handover")
        if isinstance(handover, dict) and str(handover.get("status") or "").upper() not in {"RESTORED", "DEFERRED_HARDWARE"}:
            raise RuntimeError(
                "Receiver kan niet worden vrijgegeven voordat de handover volledig is hersteld"
            )
        released = deepcopy(reservation)
        released["released_at"] = _now()
        released["release_detail"] = str(detail)
        released["status"] = "RELEASED"
        state["last_releases"][canonical] = released
        reservations.pop(canonical, None)
        _save_state(state)

    device = get_device(canonical)
    event_data = deepcopy(released)
    event_data.update({"receiver_number": device["number"] if device else canonical.upper(), "receiver_name": device["name"] if device else canonical, "receiver_serial": device["serial"] if device else None, "previous_status": str(reservation.get("status") or "RESERVED").upper(), "current_status": "RELEASED"})
    event_bus.publish_receiver("INFO", "Receiver released", f"{event_data['receiver_number']}: {event_data['previous_status']} → RELEASED · owner {released.get('mission_key', '-')} · {detail}", data=event_data)
    return get_status()


# Hardware lifecycle belongs to this existing manager. GET snapshots never bind.
_binding_message = 'Waiting for hardware observation'
_previous_active = {}
_hardware_recovery_generation = uuid4().hex
_tick_lock = RLock()
_crash_budgets = {}
def repair_ais_config_read_access(run_command, helper):
    """Recover only missing read access, using the existing narrow root adapter."""
    from core.receiver_authority import AIS_CONFIG
    try:
        with AIS_CONFIG.open("rb"):
            pass
        return None
    except FileNotFoundError:
        return None
    except PermissionError:
        result = run_command(["sudo", "-n", str(helper),
                              "--repair-config-access"], timeout=25)
        if result.returncode:
            return "AIS config access repair unavailable; check ACL package and installer: " + (result.stderr or result.stdout or "").strip()[:300]
        try:
            with AIS_CONFIG.open("rb"):
                pass
        except FileNotFoundError:
            return None
        except PermissionError:
            return "AIS config access repair did not restore read access"
        return "AIS configuration read access restored"


_CRASH_SERVICES = {"ais": "ais-catcher.service", "adsb": "readsb.service"}


def _current_hardware_recovery(state, key):
    """Return a recovery intent owned by this SDRCC runtime.

    Hardware service recovery is intentionally process-local. Persisted intents
    from an earlier SDRCC runtime are stale and must never start services after
    a dashboard or machine restart.
    """
    recoveries = state.setdefault('hardware_recovery', {})
    recovery = recoveries.get(key)
    if not isinstance(recovery, dict) or recovery.get('runtime_generation') != _hardware_recovery_generation:
        recovery = {'services': [], 'status': 'WAITING', 'runtime_generation': _hardware_recovery_generation}
        recoveries[key] = recovery
    return recovery


def hardware_ready(receiver_id):
    device = get_device(receiver_id)
    if not device or not device.get('present'):
        return False
    with _LOCK:
        state = _load_state()
        return not state.get('binding_transaction') and device['registry_id'] not in state.get('hardware_recovery', {})


def has_pending_hardware_recovery(recoveries) -> bool:
    """Only outstanding service intents or malformed/attention state block updates.

    A missing device can leave an empty WAITING observation. The live
    hardware presence gate still blocks receiver *use*, but not a safe update.
    """
    if not recoveries:
        return False
    if not isinstance(recoveries, dict):
        return True
    return any(
        not isinstance(recovery, dict)
        or not isinstance(recovery.get("services"), list)
        or bool(recovery["services"])
        or str(recovery.get("status") or "WAITING").upper() != "WAITING"
        for recovery in recoveries.values()
    )


def binding_status():
    with _LOCK:
        state = _load_state()
        return {'message': _binding_message, 'transaction': bool(state.get('binding_transaction')),
                'recovery': deepcopy(state.get('hardware_recovery', {})),
                'manual_unbound': deepcopy(state.get('manual_unbound', []))}


def service_control_serialized(function):
    """Prevent a dashboard service start racing a hardware binding commit."""
    from functools import wraps
    @wraps(function)
    def wrapped(*args, **kwargs):
        with _LOCK:
            return function(*args, **kwargs)
    return wrapped


def crash_recovery_exhausted(service):
    """Display-only recovery outcome; never performs a service action."""
    record = _crash_budgets.get(service)
    return bool(record and record[1].exhausted)


def reset_crash_recovery(plugin_id):
    with _LOCK:
        _crash_budgets.pop(_CRASH_SERVICES.get(plugin_id), None)


@service_control_serialized
def recover_confirmed_adsb_stall(candidate, *, service_state, service_action, observe, verify,
                                 read_window, claim, log, allowed=lambda:True):
    def matches(window, started, candidate):
        return (window.get("status")=="ok" and window.get("samples_processed")==0 and window.get("messages")==0
                and window.get("start_epoch",0)>=started and window.get("end_epoch",0)>=candidate["window_end_epoch"])
    def verified(health, after):
        metrics=health.get("metrics") or {}
        return bool(metrics.get("runtime_files_fresh") and (metrics.get("samples_processed") or 0)>0)
    return _recover_confirmed_stall("adsb",candidate,service_state=service_state,service_action=service_action,
        observe=observe,verify=verify,read_window=read_window,claim=claim,log=log,allowed=allowed,
        matches=matches,verified=verified)


@service_control_serialized
def recover_confirmed_ais_stall(candidate, *, service_state, service_action, observe, verify,
                                read_window, claim, log, allowed=lambda:True):
    def matches(window, started, candidate):
        old=candidate.get("input_sample",{})
        a,b=old.get("engine_started_epoch"),window.get("engine_started_epoch")
        return (window.get("status")=="ok" and old.get("status")=="ok"
                and old.get("raw_bytes",0)>0 and window.get("raw_bytes")==old.get("raw_bytes")
                and window.get("messages")==old.get("messages")
                and window.get("source")==old.get("source") and window.get("main_pid")==old.get("main_pid")
                and abs(window.get("started_epoch",0)-started)<=2 and abs(old.get("started_epoch",0)-started)<=2
                and ((a is None and b is None) or (a is not None and b is not None and abs(a-b)<=5))
                and 0<=window.get("observed_epoch",0)-candidate["window_end_epoch"]<=20)
    def verified(health, after):
        sample=read_window()
        return (sample.get("status")=="ok" and sample.get("streaming") is True
                and sample.get("raw_bytes",0)>0 and sample.get("main_pid")==after.get("main_pid")
                and abs(sample.get("started_epoch",0)-(after.get("started_epoch") or 0))<=2)
    return _recover_confirmed_stall("ais",candidate,service_state=service_state,service_action=service_action,
        observe=observe,verify=verify,read_window=read_window,claim=claim,log=log,allowed=allowed,
        matches=matches,verified=verified)


def _recover_confirmed_stall(plugin, candidate, *, service_state, service_action, observe, verify,
                             read_window, claim, log, allowed, matches, verified):
    """One optional soft restart using the existing manager lock and authority.

    Only the existing confirmed anomaly may request this action. Recheck the
    live decoder and receiver ownership; do not infer a stall from aircraft
    counts, start idle services, change bindings, or perform a USB reset.
    """
    from core.device_manager import get_conflicting_services
    service=_CRASH_SERVICES[plugin]
    if not candidate or not allowed() or crash_recovery_exhausted(service):
        return False
    device=get_assigned_device(plugin)
    if not device or not hardware_ready(device["registry_id"]):
        return False
    canonical=device["registry_id"]
    if service_action_block(plugin,"restart") is not None:
        return False
    before=service_state(service)
    started=before.get("started_epoch")
    pid=before.get("main_pid")
    if (not before.get("active") or before.get("sub_state")!="running" or not pid or not started
            or before.get("active_age_seconds") is None or before["active_age_seconds"]<180
            or candidate["window_start_epoch"]<started
            or (plugin=="ais" and candidate.get("input_sample",{}).get("main_pid")!=pid)):
        return False
    conflicts=get_conflicting_services(canonical)
    if service not in conflicts or any(not receiver_reliability.stopped(service_state(other))
                                       for other in conflicts if other!=service):
        return False
    if not observe(plugin).get("runtime_verified"):
        return False
    window=read_window()
    if not matches(window,started,candidate):
        return False
    latest=service_state(service)
    assigned=get_assigned_device(plugin)
    if (not allowed() or not latest.get("active") or latest.get("sub_state")!="running"
            or latest.get("main_pid")!=pid or not assigned or assigned["registry_id"]!=canonical
            or assigned.get("serial")!=device.get("serial")
            or service_action_block(plugin,"restart") is not None
            or any(not receiver_reliability.stopped(service_state(other)) for other in conflicts if other!=service)):
        return False
    if not claim(candidate["id"]):
        return False
    if not allowed():
        return False
    prefix=f"RECEIVER AUTO RECOVERY: {device['number']} "
    log(prefix+service+"; attempt 1/1")
    try:
        result=service_action("restart",service)
        if not _result_ok(result):
            raise RuntimeError("restart command failed")
        health=verify(plugin)
        after=service_state(service)
        if (health.get("healthy") and health.get("runtime_verified")
                and after.get("active") and (after.get("started_epoch") or 0)>started+1
                and verified(health,after)):
            log(prefix+service+" running; runtime verified")
            return True
    except Exception:
        pass
    log(prefix+"FAILED; sample-flow restart not verified; manual attention required")
    return False


@service_control_serialized
def recover_crashed_services(*, service_state, service_action, wait_for_service,
                             verify, observe, log, allowed=lambda: True, usb_reset=None):
    """Recover a requested, repeatedly crashing AIS/readsb unit using existing authority.

    A bounded USB reset may run after all conflicting services are confirmed stopped.
    No binding change, reservation removal or auto-start of idle units.
    The same manager lock protects service actions and mission reservations.
    """
    from core.device_manager import get_conflicting_services
    for plugin, service in _CRASH_SERVICES.items():
        if not allowed():
            return
        device = get_assigned_device(plugin)
        if not device or not hardware_ready(device["registry_id"]):
            continue
        canonical = device["registry_id"]
        observed = service_state(service)
        record = _crash_budgets.get(service)
        if record and record[0] != canonical:
            _crash_budgets.pop(service, None)
            record = None
        if not record and not receiver_reliability.restarting(observed):
            continue
        if not record:
            record = (canonical, receiver_reliability.RecoveryBudget())
            _crash_budgets[service] = record
        budget = record[1]
        if observed.get("active"):
            budget.observe(observed, time.monotonic(),
                           healthy=observe(plugin).get("healthy", False))
            continue
        if not budget.observe(observed, time.monotonic()):
            continue
        if service_action_block(plugin, "start") is not None:
            continue
        conflicts = get_conflicting_services(canonical)
        if service not in conflicts or any(
            not receiver_reliability.stopped(service_state(other))
            for other in conflicts if other != service
        ):
            continue
        # Never use a receiver that was reassigned or claimed between observations.
        if not allowed() or not receiver_reliability.restarting(service_state(service)):
            continue
        while budget.take_attempt():
            log(f"RECEIVER AUTO RECOVERY: {device['number']} {service}; attempt {budget.attempts}/2")
            try:
                result = service_action("stop", service)
                if not _result_ok(result) or not wait_for_service(service, "inactive", 15):
                    raise RuntimeError("Receiver service stop not confirmed")
                if not allowed():
                    return
                if usb_reset is not None:
                    if service_action_block(plugin, "start") is not None or any(
                        not receiver_reliability.stopped(service_state(other)) for other in conflicts
                    ):
                        raise RuntimeError("USB reset blocked: receiver ownership or service state changed")
                    try:
                        log(f"RECEIVER AUTO RECOVERY: {device['number']} {usb_reset(device)}")
                    except Exception as error:
                        log(f"RECEIVER AUTO RECOVERY: {device['number']} USB reset failed: {error}")
                        continue
                    if not allowed() or service_action_block(plugin, "start") is not None:
                        return
                result = service_action("start", service)
                if _result_ok(result) and verify(plugin).get("healthy"):
                    log(f"RECEIVER AUTO RECOVERY: {device['number']} {service} running; runtime verified")
                    break
                observed = service_state(service)
                if observed.get("active") and not receiver_reliability.restarting(observed):
                    log(f"RECEIVER AUTO RECOVERY: {device['number']} service active; runtime verification requires attention")
                    break
                if not receiver_reliability.restarting(observed) and not receiver_reliability.stopped(observed):
                    raise RuntimeError("Receiver transition not confirmed")
            except Exception as error:
                log(f"RECEIVER AUTO RECOVERY: {device['number']} {error}")
                break
        else:
            # Both attempts failed, or a previously recovered service failed again
            # before the healthy observation window elapsed. Halt the systemd loop.
            budget.exhausted = True
            try:
                result = service_action("stop", service)
                if not _result_ok(result) or not wait_for_service(service, "inactive", 15):
                    raise RuntimeError("Final stop not confirmed")
                log(f"RECEIVER AUTO RECOVERY: {device['number']} FAILED; retry budget exhausted; service stopped")
            except Exception as error:
                log(f"RECEIVER AUTO RECOVERY: {device['number']} FAILED; {error}")


def bind_hardware(*, privileged_apply, service_state, mapping=None):
    """Idempotent registry transaction with a durable external-sync intent.

    Existing privileged adapter owns AIS/readsb files, service preservation and
    rollback. On interruption the intent blocks new work until an idempotent retry
    completes; no blank serial is ever passed to an executor. Explicitly
    unbound slots remain excluded from automatic hardware assignment.
    """
    global _binding_message
    from core import receiver_registry, receiver_hardware, receiver_authority, config
    from core.device_manager import get_conflicting_services
    with _LOCK:
        snapshot = receiver_hardware.scan(refresh=True)
        if not snapshot['ok'] or snapshot['ambiguous']:
            raise RuntimeError(snapshot['error'] or 'USB identity is ambiguous')
        state = _load_state()
        rows = receiver_registry.get_receivers(include_disabled=True)
        current = {r['id']: r['serial'] for r in rows}
        enabled = {r['id']: r for r in rows if r['enabled']}
        devices = {r['serial'] for r in snapshot['receivers'] if r['serial']}
        pending = state.get('binding_transaction')
        manual_unbound = set(state.get('manual_unbound', []))
        if pending and current not in (pending['previous'], {**pending['previous'], **pending['mapping']}):
            raise RuntimeError('Registry changed during pending binding; review configuration')
        if pending and mapping is None:
            changes = pending['mapping']
            target_manual_unbound = set(pending.get('manual_unbound', manual_unbound))
        elif mapping is not None:
            if not isinstance(mapping, dict) or not mapping:
                raise ValueError('Select at least one receiver binding')
            changes = {}
            for key, value in mapping.items():
                if key not in enabled or not isinstance(value, str):
                    raise ValueError('Select an enabled receiver and a valid binding')
                value = value.strip()
                if value and value not in devices:
                    raise ValueError('Select a currently present serial or No binding')
                changes[key] = value
            target_manual_unbound = set(manual_unbound)
            for key, value in changes.items():
                if value:
                    target_manual_unbound.discard(key)
                else:
                    target_manual_unbound.add(key)
        else:
            vacant = [
                key for key in enabled
                if key not in manual_unbound
                and (not current[key] or current[key] not in devices)
            ]
            new = sorted(devices - {v for v in current.values() if v})
            # Preserve retained receivers. For two entirely new receivers, sorted
            # serials provide stable first binding independent of USB enumeration.
            if not vacant or not new:
                _binding_message = 'Bindings retained; waiting for missing hardware' if vacant else 'Hardware bindings ready'
                return {'ok': True, 'changed': False}
            if len(vacant) != len(new):
                _binding_message = 'ACTION_REQUIRED: select the receiver bindings below'
                return {'ok': False, 'changed': False, 'message': _binding_message}
            changes = dict(zip(vacant, new))
            target_manual_unbound = set(manual_unbound)
        candidate = {**current, **changes}
        bound = [value for value in candidate.values() if value]
        if len(bound) != len(set(bound)):
            raise ValueError('A physical serial cannot belong to two slots')
        if any(value and value not in devices for value in changes.values()):
            raise RuntimeError('Pending replacement is no longer connected')
        changed = [key for key in changes if candidate[key] != current[key]]
        policy_changed = target_manual_unbound != manual_unbound
        # A manual re-apply of the same serial is an explicit repair request.
        # The automatic watcher must never restart healthy services on a no-op.
        if not changed and not pending and mapping is None and not policy_changed:
            return {'ok': True, 'changed': False, 'bindings': candidate}
        if state['reservations']:
            raise RuntimeError('Waiting for the existing mission/session to release its reservation')
        for key in changed:
            for service in get_conflicting_services(key):
                observation = service_state(service)
                if observation.get('state') not in {'inactive', 'failed'}:
                    raise RuntimeError(f'{service}: stop reception before changing this binding')
        state['binding_transaction'] = {
            'mapping': changes,
            'previous': current,
            'manual_unbound': sorted(target_manual_unbound),
            'started_at': _now(),
        } if mapping is not None else (pending or {
            'mapping': changes,
            'previous': current,
            'manual_unbound': sorted(target_manual_unbound),
            'started_at': _now(),
        })
        _save_state(state)
        # Missing service roles do not prevent HF/mission-only stations binding.
        assignments = config.get_receiver_assignments()
        ids = {role: resolve_id(assignments.get(role)) for role in ('ais', 'adsb')}
        serials = {role: candidate.get(key, '') for role, key in ids.items()}
        from core.features import feature_enabled
        selected_roles=[role for role in ('ais','adsb') if feature_enabled(role)]
        # Synchronize every bound, selected decoder independently. An omitted
        # decoder is left untouched by the helper, which requires it to be stopped.
        # Never pass a placeholder or stale serial for an explicitly unbound role.
        synchronized = [role for role in selected_roles if serials[role]]
        deferred = [role for role in selected_roles if not serials[role]]
        adapter_changed = False
        if synchronized:
            result = privileged_apply(*(serials[role] if role in synchronized else '' for role in ('ais','adsb')))
            if not result.get('ok'):
                _binding_message = 'ACTION_REQUIRED: ' + str(result.get('message', 'External service configuration failed'))
                raise RuntimeError(_binding_message)
            adapter_changed = bool(result.get('changed'))
        receiver_registry.write_bindings(candidate)
        receiver_authority.invalidate_cache()
        state = _load_state()
        state['binding_transaction'] = None
        state['manual_unbound'] = sorted(target_manual_unbound)
        _save_state(state)
        _binding_message = 'Hardware bindings saved; receiver roles preserved.'
        if synchronized:
            _binding_message += ' Decoder configuration synchronized: ' + ', '.join(role.upper() for role in synchronized) + '.'
        if deferred:
            _binding_message += ' Waiting for a hardware binding: ' + ', '.join(role.upper() for role in deferred) + '.'
        return {'ok': True, 'changed': bool(changed or pending or policy_changed or adapter_changed),
                'bindings': candidate, 'synchronized_roles': synchronized,
                'deferred_roles': deferred, 'message': _binding_message}


def hardware_tick(*, service_state, service_action, wait_for_service, stop_receiver, privileged_apply):
    """One bounded observation/recovery cycle, invoked by the dashboard worker."""
    global _binding_message, _previous_active
    from core import receiver_hardware, receiver_usb_reset
    from core.device_manager import get_conflicting_services
    with _tick_lock:
        snapshot = receiver_hardware.scan(refresh=True)
        receiver_usb_reset.remember(snapshot)
        if not snapshot['ok'] or snapshot['ambiguous']:
            _binding_message = snapshot['error'] or 'UNKNOWN USB state'
            return
        devices = get_devices()
        for device in devices:
            key = device['registry_id']
            services = get_conflicting_services(key)
            observations = {name: service_state(name) for name in services}
            active = [name for name, item in observations.items() if item.get('active')]
            if device['presence'] == 'PRESENT':
                _previous_active[key] = active
                continue
            if device['presence'] != 'MISSING':
                continue
            with _LOCK:
                state = _load_state()
                reservation = deepcopy(state['reservations'].get(key))
                pending_services = active + _previous_active.get(key, [])
                existing = state.get('hardware_recovery', {}).get(key)
                if pending_services:
                    recovery = _current_hardware_recovery(state, key)
                    for service in pending_services:
                        if service not in recovery['services']:
                            recovery['services'].append(service)
                    _save_state(state)
                elif (
                    isinstance(existing, dict)
                    and isinstance(existing.get('services'), list)
                    and not existing['services']
                    and str(existing.get('status') or 'WAITING').upper() == 'WAITING'
                ):
                    # Missing USB alone is not a pending service restoration.
                    # Avoid recreating a phantom maintenance/update lock.
                    state['hardware_recovery'].pop(key, None)
                    _save_state(state)
            # Executor stop runs outside the manager lock: watcher cleanup needs it.
            stop_receiver(key, reservation)
            for service in services:
                if observations[service].get('state') not in {'inactive', 'failed'} or observations[service].get('active'):
                    result = service_action('stop', service)
                    if not _result_ok(result) or not wait_for_service(service, 'inactive', 15):
                        raise RuntimeError(f'{service}: hardware-loss stop failed')
            _previous_active[key] = []
        bind_hardware(privileged_apply=privileged_apply, service_state=service_state)
        # Restore only the services retained in the manager's recovery intent.
        with _LOCK:
            state = _load_state()
            if state.get('binding_transaction'): return
            for key in list(state.get('hardware_recovery', {})):
                device = get_device(key)
                if not device or not device.get('present') or key in state['reservations']:
                    continue
                recovery = state['hardware_recovery'][key]
                if recovery.get('runtime_generation') != _hardware_recovery_generation:
                    # A previous SDRCC runtime may have remembered an active
                    # service. Never turn that into autostart after reboot.
                    del state['hardware_recovery'][key]
                    _save_state(state)
                    continue
                for service in sorted(recovery['services'], key=lambda name: (name.endswith('-control.service'), name)):
                    result = service_action('start', service)
                    if not _result_ok(result) or not wait_for_service(service, 'active', 15):
                        recovery['status'] = 'ACTION_REQUIRED'
                        _save_state(state)
                        raise RuntimeError(f'{service}: restart failed; recovery intent retained')
                    recovery['services'].remove(service)
                    _save_state(state)
                del state['hardware_recovery'][key]
                _save_state(state)


def cancel_service_recovery(plugin_id):
    """An explicit operator Stop cancels queued automatic service restoration."""
    from core.device_manager import get_role_handover_services
    cancelled = set(get_role_handover_services(plugin_id))
    with _LOCK:
        reset_crash_recovery(plugin_id)
        state = _load_state()
        recoveries = state.get('hardware_recovery', {})
        for key, recovery in list(recoveries.items()):
            if not isinstance(recovery, dict):
                recoveries.pop(key, None)
                continue
            recovery['services'] = [
                name for name in recovery.get('services', [])
                if name not in cancelled
            ]
            # An empty recovery intent has nothing left to restore and must not
            # keep maintenance/update operations blocked.
            if not recovery['services']:
                recoveries.pop(key, None)
        for key in _previous_active:
            _previous_active[key] = [name for name in _previous_active[key] if name not in cancelled]
        _save_state(state)


def defer_missing_service(service):
    """Let existing controller cleanup defer its exact prior service intent."""
    from core.device_manager import get_conflicting_services
    with _LOCK:
        for device in get_devices():
            if service in get_conflicting_services(device['registry_id']) and device['presence'] == 'MISSING':
                state = _load_state()
                recovery = _current_hardware_recovery(state, device['registry_id'])
                if service not in recovery['services']: recovery['services'].append(service)
                _save_state(state)
                return True
    return False


def recover_idle_receiver(receiver_id: str, *, service_state: ServiceState,
                          service_action=None, wait_for_service=None, usb_reset=None) -> dict[str, Any]:
    """Operator recovery for one *idle* receiver; never reset another slot.

    The caller must first put the scheduler in MANUAL and verify there is no
    active mission or non-systemd receiver session. This second boundary checks
    actual USB presence, service observations and persisted ownership while
    serialized with the hardware observer. It may stop a confirmed restart loop,
    but does not kill live services, change bindings or start services.
    """
    from core import receiver_hardware
    from core.device_manager import get_conflicting_services

    device = get_device(receiver_id)
    if device is None:
        raise ValueError(f"Unknown receiver: {receiver_id}")
    canonical = device["registry_id"]
    services = get_conflicting_services(canonical)
    released = None
    stopped_restart_loops = []
    usb_reset_detail = None
    with _tick_lock:
        snapshot = receiver_hardware.scan(refresh=True)
        if not snapshot.get("ok") or snapshot.get("ambiguous"):
            raise RuntimeError(snapshot.get("error") or "USB discovery unavailable")
        if receiver_hardware.presence(device.get("serial"), snapshot) != "PRESENT":
            raise RuntimeError(
                f"{device['number']}: USB hardware missing or unbound. "
                "Reconnect or correct the receiver binding; software recovery cannot restore missing hardware."
            )
        with _LOCK:
            state = _load_state()
            if state.get("binding_transaction"):
                raise RuntimeError("A receiver binding transaction is pending; resolve it first.")
            if canonical in state.get("manual_unbound", []):
                raise RuntimeError("This receiver is intentionally unbound; select its USB binding first.")

            # Do not lose a live service or active handover by overwriting state.
            loops = []
            for service in services:
                observed = service_state(service)
                if receiver_reliability.stopped(observed):
                    continue
                if (service in _CRASH_SERVICES.values() and receiver_reliability.restarting(observed)
                        and service_action is not None and wait_for_service is not None):
                    loops.append(service)
                    continue
                raise RuntimeError(
                    f"{service} is not confirmed stopped. Stop the active service before recovery."
                )
            for service in loops:
                if not receiver_reliability.restarting(service_state(service)):
                    raise RuntimeError(f"{service} changed state during recovery preparation")
                result = service_action("stop", service)
                if not _result_ok(result) or not wait_for_service(service, "inactive", 15):
                    raise RuntimeError(f"{service}: restart loop stop not confirmed")
                stopped_restart_loops.append(service)
            if any(not receiver_reliability.stopped(service_state(service)) for service in services):
                raise RuntimeError("Receiver services did not remain stopped")
            if usb_reset is not None:
                # Keep stale ownership/recovery evidence intact when reset fails.
                usb_reset_detail = usb_reset(device)
                if any(not receiver_reliability.stopped(service_state(service)) for service in services):
                    raise RuntimeError("Receiver service changed state during USB reset")
            for service in services:
                _crash_budgets.pop(service, None)

            reservation = state["reservations"].get(canonical)
            if reservation is not None:
                released = deepcopy(reservation)
                released["released_at"] = _now()
                released["release_detail"] = "Explicit operator recovery of idle receiver"
                released["status"] = "RELEASED"
                if isinstance(released.get("handover"), dict):
                    # Preserve evidence that original services were NOT restored.
                    released["handover"]["status"] = "ABANDONED_OPERATOR_RECOVERY"
                    released["handover"]["operator_recovered_at"] = released["released_at"]
                state["last_releases"][canonical] = released
                state["reservations"].pop(canonical, None)

            had_recovery = canonical in state.get("hardware_recovery", {})
            state.get("hardware_recovery", {}).pop(canonical, None)
            _previous_active.pop(canonical, None)
            if reservation is not None or had_recovery:
                _save_state(state)

    if released is not None or had_recovery:
        event_bus.publish_receiver(
            "WARNING", "Receiver manually recovered",
            f"{device['number']}: stale idle ownership cleared by operator; no services auto-started",
            data={"receiver_id": device["runtime_id"], "mission_key": (released or {}).get("mission_key"),
                  "had_hardware_recovery": had_recovery},
        )
    return {
        "ok": True,
        "receiver_id": device["runtime_id"],
        "receiver_number": device["number"],
        "released_stale_reservation": released is not None,
        "cleared_hardware_recovery": had_recovery,
        "services_left_stopped": services,
        "stopped_restart_loops": stopped_restart_loops,
        "usb_reset": usb_reset_detail,
        "message": (
            f"{device['number']} recovery complete. "
            + (f"{usb_reset_detail}. " if usb_reset_detail else "USB is present. ")
            + "Stale state cleared. "
            "No services were started. Start ADS-B/AIS manually and verify reception."
        ),
    }
