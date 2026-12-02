#!/usr/bin/env python3
"""Disable AIS boot autostart or repair the SDRCC service user's config access."""
from __future__ import annotations

import json
import os
from pathlib import Path
import pwd
import stat
import subprocess
import sys


SERVICES = ("ais-catcher.service", "ais-catcher-control.service")
SAFE_DISABLED_STATES = {"disabled", "masked"}
SYSTEMCTL = "/usr/bin/systemctl"


def _run(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, text=True, capture_output=True, timeout=30, check=False)


def disable_ais_autostart(run=_run) -> dict:
    load_states = {}
    for service in SERVICES:
        observed = run([SYSTEMCTL, "show", service, "--property=LoadState", "--value"])
        load_state = (observed.stdout or "").strip()
        load_states[service] = load_state or "unknown"
        if observed.returncode != 0 or load_state in {"", "not-found"}:
            return {
                "ok": False,
                "message": f"Service unit not found: {service}",
                "load_states": load_states,
            }

    changed = run([SYSTEMCTL, "disable", *SERVICES])
    enabled_states = {}
    for service in SERVICES:
        observed = run([SYSTEMCTL, "is-enabled", service])
        enabled_states[service] = (observed.stdout or "").strip() or "unknown"

    ok = changed.returncode == 0 and all(
        state in SAFE_DISABLED_STATES for state in enabled_states.values()
    )
    detail = (changed.stderr or changed.stdout or "").strip()
    return {
        "ok": ok,
        "message": (
            "AIS-Catcher and Control are disabled at boot. Running services were not stopped."
            if ok else detail or "Unable to verify disabled AIS autostart state."
        ),
        "load_states": load_states,
        "enabled_states": enabled_states,
        "runtime_state_changed": False,
    }


AIS_CONFIG = Path("/etc/AIS-catcher/aiscatcher.json")
SETFACL = "/usr/bin/setfacl"


def grant_config_access(uid, *, config=AIS_CONFIG, owners=None, run=subprocess.run):
    """Fixed directory traverse and single-file read ACL, no config writes.

    Use opened descriptors, not paths that can be swapped to a symlink by
    the decoder user. Refuse non-regular or hard-linked config files.
    """
    if type(uid) is not int or uid <= 0:
        raise ValueError("Non-root SDRCC service user required")
    if owners is None:
        owners = {0, pwd.getpwnam("aiscatcher").pw_uid}
    dir_fd = os.open(config.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(dir_fd).st_uid not in owners:
            raise ValueError("Unexpected AIS configuration directory owner")
        file_fd = os.open(config.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        try:
            info = os.fstat(file_fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid not in owners:
                raise ValueError("Unsafe AIS configuration file")
            for fd, rights in ((dir_fd, "--x"), (file_fd, "r--")):
                run([SETFACL, "-m", f"u:{uid}:{rights}", f"/proc/self/fd/{fd}"],
                    pass_fds=(fd,), capture_output=True, text=True, timeout=10, check=True)
        finally:
            os.close(file_fd)
    finally:
        os.close(dir_fd)


def repair_config_access():
    """Only the account configured in the installed SDRCC systemd unit."""
    if os.geteuid() != 0:
        raise PermissionError("Root required")
    result = _run([SYSTEMCTL, "show", "sdrcc.service", "--property=User", "--value"])
    if result.returncode or not result.stdout.strip():
        raise ValueError("SDRCC service user unavailable")
    uid = pwd.getpwnam(result.stdout.strip()).pw_uid
    try:
        grant_config_access(uid)
    except FileNotFoundError as error:
        # Distinguish an incomplete AIS setup from an absent ACL utility.
        if error.filename == SETFACL:
            raise RuntimeError("ACL utility unavailable; install the acl package") from error
        if error.filename in (str(AIS_CONFIG.parent), AIS_CONFIG.name):
            return {"ok": True, "deferred": True, "message": "AIS config not created yet"}
        raise
    return {"ok": True, "message": "SDRCC AIS configuration read access restored; no service state changed"}


def main() -> int:
    if sys.argv[1:] == ["--repair-config-access"]:
        try:
            payload = repair_config_access()
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
            payload = {"ok": False, "message": str(error)}
    elif not sys.argv[1:]:
        payload = disable_ais_autostart()
    else:
        payload = {"ok": False, "message": "Unsupported AIS maintenance action"}
    print(json.dumps(payload, sort_keys=True))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
