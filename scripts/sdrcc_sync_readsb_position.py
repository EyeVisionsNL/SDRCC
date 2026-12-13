#!/usr/bin/env python3
"""Synchronise readsb receiver position from SDRCC Home Position."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

READSB_CONFIG = Path("/etc/default/readsb")
READSB_SERVICE = "readsb.service"
DIAGNOSTIC_DROPIN = Path("/etc/systemd/system/readsb.service.d/90-sdrcc-diagnostics.conf")
VENDOR_EXEC = "/usr/bin/readsb --write-json /run/readsb --quiet $RECEIVER_OPTIONS $DECODER_OPTIONS $NET_OPTIONS $JSON_OPTIONS"
VERBOSE_EXEC = VENDOR_EXEC.replace(" --quiet ", " ")
DIAGNOSTIC_UNIT = f"[Service]\nExecStart=\nExecStart={VERBOSE_EXEC}\n"
DIAGNOSTIC_SECONDS = 15 * 60


def deadline_path():
    return DIAGNOSTIC_DROPIN.with_name("90-sdrcc-diagnostics.deadline")


def diagnostic_deadline():
    """Missing/invalid deadline means legacy logging is due for expiry."""
    try:
        value = float(deadline_path().read_text(encoding="utf-8"))
        return value if math.isfinite(value) and 0 <= value <= time.time() + DIAGNOSTIC_SECONDS else 0
    except (OSError, ValueError):
        return 0


def set_diagnostic_deadline(verbose):
    path = deadline_path()
    if not verbose:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".sdrcc-deadline-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(str(time.time() + DIAGNOSTIC_SECONDS))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class SyncError(RuntimeError):
    pass


def coordinate(value, minimum, maximum, label):
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise SyncError(f"{label} must be numeric") from error
    if not math.isfinite(number) or not minimum <= number <= maximum:
        raise SyncError(f"{label} outside valid range")
    return number


def strip_option(options, name):
    pattern = re.compile(
        rf"(^|[ \t])--{re.escape(name)}(?:=[^ \t\"]+|[ \t]+[^ \t\"]+)"
    )
    while True:
        options, count = pattern.subn(lambda match: match.group(1), options)
        if not count:
            break
    return " ".join(options.split())


def render(text, latitude, longitude):
    latitude = coordinate(latitude, -90.0, 90.0, "Latitude")
    longitude = coordinate(longitude, -180.0, 180.0, "Longitude")

    lines = text.splitlines(keepends=True)
    matches = []

    for index, line in enumerate(lines):
        if line.lstrip().startswith("#"):
            continue
        if line.startswith("DECODER_OPTIONS="):
            matches.append((index, line))

    if len(matches) > 1:
        raise SyncError(
            f"Expected at most one active DECODER_OPTIONS line, found {len(matches)}"
        )

    position = f"--lat {latitude:.6f} --lon {longitude:.6f}"

    if not matches:
        suffix = "" if not text or text.endswith("\n") else "\n"
        return text + suffix + f'DECODER_OPTIONS="{position}"\n'

    index, line = matches[0]
    match = re.fullmatch(r'DECODER_OPTIONS="([^"\n]*)"[ \t]*\n?', line)
    if not match:
        raise SyncError(
            "Unrecognised DECODER_OPTIONS format; existing configuration preserved"
        )

    options = strip_option(match.group(1), "lat")
    options = strip_option(options, "lon")
    options = f"{position} {options}".strip()

    newline = "\n" if line.endswith("\n") else ""
    lines[index] = f'DECODER_OPTIONS="{options}"{newline}'
    return "".join(lines)


def render_diagnostics(text):
    """Enable verbose auto gain without changing a manually selected gain."""
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        match = re.fullmatch(r'(\s*RECEIVER_OPTIONS=")([^"\n]*)("[ \t]*\n?)', line)
        if match:
            options = re.sub(r'(?<!\S)--gain(?:=|[ \t]+)auto(?=[ \t]|$)',
                             '--gain auto-verbose', match.group(2))
            lines[index] = match.group(1) + options + match.group(3)
    return "".join(lines)


def diagnostic_exec_action(unit_text):
    """Only override the known packaged command; preserve custom service units."""
    commands = []
    section = None
    for line in unit_text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line
        elif section == "[Service]" and line.startswith("ExecStart="):
            value = line.partition("=")[2].strip()
            if not value:
                commands.clear()
            else:
                commands.append(" ".join(value.split()))
    if commands == [VENDOR_EXEC]:
        return "install"
    if commands == [VERBOSE_EXEC]:
        return "already"
    return "custom"


def install_diagnostic_dropin():
    action = diagnostic_exec_action(systemctl("cat", READSB_SERVICE).stdout)
    if action != "install":
        return False, action
    if DIAGNOSTIC_DROPIN.exists():
        raise SyncError("Existing readsb diagnostic override not effective; preserved")
    DIAGNOSTIC_DROPIN.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".sdrcc-diagnostics-", dir=DIAGNOSTIC_DROPIN.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(DIAGNOSTIC_UNIT)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, DIAGNOSTIC_DROPIN)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return True, "installed"


def atomic_write(path, text):
    previous = path.stat()

    backup = path.with_name(path.name + ".before-flexground-initialization")
    if not backup.exists():
        shutil.copy2(path, backup)

    fd, temporary = tempfile.mkstemp(
        prefix=path.name + ".",
        suffix=".sdrcc-position.tmp",
        dir=path.parent,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())

        os.chmod(temporary, previous.st_mode & 0o7777)
        os.chown(temporary, previous.st_uid, previous.st_gid)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def sync_file(path, latitude, longitude, diagnostics=False):
    if not path.exists():
        raise SyncError(f"readsb configuration missing: {path}")

    original = path.read_text(encoding="utf-8")
    updated = render(original, latitude, longitude)
    if diagnostics:
        updated = render_diagnostics(updated)

    if updated == original:
        return False

    atomic_write(path, updated)
    return True


def systemctl(*args, check=True):
    result = subprocess.run(
        ["systemctl", *args],
        text=True,
        capture_output=True,
        timeout=45,
        check=False,
    )
    if check and result.returncode:
        raise SyncError(
            (result.stderr or result.stdout or "systemctl failed").strip()
        )
    return result


GAIN_RE = re.compile(r'(?<![\w-])--gain(?:=|[ \t]+)([^ \t\r\n"\']+)')
QUIET_RE = re.compile(r'(?<!\S)--quiet(?=\s|$)')


def gain_match(text):
    matches = [(index, match) for index, line in enumerate(text.splitlines(keepends=True))
               if not line.lstrip().startswith("#")
               for match in GAIN_RE.finditer(line)]
    if len(matches) != 1:
        raise SyncError("Expected exactly one active readsb --gain option; configuration preserved")
    return matches[0]


def configured_gain(text):
    return gain_match(text)[1].group(1)


def replace_gain(text, value):
    index, match = gain_match(text)
    lines = text.splitlines(keepends=True)
    lines[index] = lines[index][:match.start()] + "--gain " + value + lines[index][match.end():]
    return "".join(lines)


def gain_value(mode, value, verbose):
    if mode == "auto":
        return "auto-verbose" if verbose else "auto"
    if mode != "manual":
        raise SyncError("Unknown gain mode")
    return f"{coordinate(value, 0, 59, 'Gain'):.1f}"


def unit_command(text):
    commands = []
    section = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line
        elif section == "[Service]" and line.startswith("ExecStart="):
            value = line.partition("=")[2].strip()
            if not value:
                commands.clear()
            else:
                commands.append(value)
    if len(commands) != 1 or not commands[0].startswith("/usr/bin/readsb ") or commands[0].endswith("\\"):
        raise SyncError("Unsupported readsb ExecStart; configuration preserved")
    return commands[0]


def logging_command(command, verbose):
    # Preserve the packaged or locally extended argument list, changing only quiet.
    if verbose:
        return QUIET_RE.sub("", command).strip()
    if QUIET_RE.search(command):
        return command
    return command + " --quiet"


def read_unit_command():
    return unit_command(systemctl("cat", READSB_SERVICE).stdout)


def runtime_arguments():
    pid = systemctl("show", READSB_SERVICE, "--property=MainPID", "--value").stdout.strip()
    if not pid.isdigit() or int(pid) == 0:
        return []
    try:
        return [v.decode("utf-8", errors="replace") for v in
                Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") if v]
    except OSError:
        return []


def runtime_matches(args, value, verbose):
    for index, arg in enumerate(args):
        if arg == "--gain" and index + 1 < len(args):
            actual = args[index + 1]
            break
        if arg.startswith("--gain="):
            actual = arg.partition("=")[2]
            break
    else:
        return False
    return actual == value and ("--quiet" not in args) == verbose


def gain_snapshot():
    value = configured_gain(READSB_CONFIG.read_text(encoding="utf-8"))
    verbose = not bool(QUIET_RE.search(read_unit_command()))
    mode = "auto" if value in ("auto", "auto-verbose") else "manual"
    args = runtime_arguments()
    return {"ok": True, "gain_mode": mode, "gain_db": None if mode == "auto" else coordinate(value, 0, 59, "Gain"),
            "verbose": verbose and (mode != "auto" or value == "auto-verbose"),
            "configured_gain": value, "running": bool(args),
            "logging_active": verbose,
            "diagnostics_expires_epoch": diagnostic_deadline() if verbose else None,
            "runtime_verified": runtime_matches(args, value, verbose) if args else None,
            "quiet": "--quiet" in args if args else None}


def write_override(command):
    DIAGNOSTIC_DROPIN.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".sdrcc-diagnostics-", dir=DIAGNOSTIC_DROPIN.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(f"[Service]\nExecStart=\nExecStart={command}\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, DIAGNOSTIC_DROPIN)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def wait_runtime(value, verbose):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if runtime_matches(runtime_arguments(), value, verbose):
            return
        time.sleep(0.5)
    raise SyncError("readsb runtime did not apply the requested gain/logging options")


def apply_settings(updated, value, verbose, *, verify_active=True):
    """Update the existing config and a single managed drop-in, with rollback."""
    original = READSB_CONFIG.read_text(encoding="utf-8")
    previous_unit = read_unit_command()
    desired_unit = logging_command(previous_unit, verbose)
    previous_override = DIAGNOSTIC_DROPIN.read_text(encoding="utf-8") if DIAGNOSTIC_DROPIN.exists() else None
    service_state = systemctl("is-active", READSB_SERVICE, check=False).stdout.strip()
    if service_state not in ("active", "inactive", "failed"):
        raise SyncError("readsb is transitioning; retry after it settles")
    was_active = service_state == "active"
    config_changed = updated != original
    unit_changed = desired_unit != previous_unit or previous_override is None
    restarted = False
    try:
        if config_changed:
            atomic_write(READSB_CONFIG, updated)
        if unit_changed:
            write_override(desired_unit)
            systemctl("daemon-reload")
            if read_unit_command() != desired_unit:
                raise SyncError("A different systemd override takes precedence")
        if was_active and (config_changed or unit_changed or not runtime_matches(runtime_arguments(), value, verbose)):
            restarted = True
            systemctl("restart", READSB_SERVICE)
        if was_active and verify_active:
            wait_runtime(value, verbose)
        return {"changed": config_changed or unit_changed, "readsb_restarted": restarted}
    except Exception as error:
        try:
            if config_changed:
                atomic_write(READSB_CONFIG, original)
            if unit_changed:
                if previous_override is None:
                    DIAGNOSTIC_DROPIN.unlink(missing_ok=True)
                else:
                    # Restore the previous trusted systemd override byte-for-byte.
                    DIAGNOSTIC_DROPIN.write_text(previous_override, encoding="utf-8")
                systemctl("daemon-reload")
            if was_active and restarted:
                systemctl("restart", READSB_SERVICE)
        except Exception as rollback_error:
            raise SyncError(f"{error}; rollback failed: {rollback_error}") from error
        raise


def main():
    if os.geteuid() != 0:
        raise SystemExit("FAIL: root rights required")
    try:
        if sys.argv[1:] == ["--status"]:
            print(json.dumps(gain_snapshot()))
            return 0
        if sys.argv[1:] == ["--expire"]:
            status = gain_snapshot()
            if not status["logging_active"] or status["diagnostics_expires_epoch"] > time.time():
                print(json.dumps({**status, "expired": False}))
                return 0
            value = status["configured_gain"]
            if value == "auto-verbose":
                value = "auto"
            original = READSB_CONFIG.read_text(encoding="utf-8")
            result = apply_settings(replace_gain(original, value), value, False)
            set_diagnostic_deadline(False)
            print(json.dumps({**gain_snapshot(), **result, "expired": True}))
            return 0
        if len(sys.argv) == 5 and sys.argv[1] == "--gain":
            mode, raw, detail = sys.argv[2:]
            if detail not in ("on", "off"):
                raise SyncError("Invalid logging setting")
            verbose = detail == "on"
            value = gain_value(mode, raw, verbose)
            original = READSB_CONFIG.read_text(encoding="utf-8")
            result = apply_settings(replace_gain(original, value), value, verbose)
            set_diagnostic_deadline(verbose)
            print(json.dumps({**gain_snapshot(), **result}))
            return 0
        if len(sys.argv) != 3:
            raise SyncError("Usage: sdrcc-sync-readsb-position LAT LON | --status | --expire | --gain auto|manual DB on|off")
        latitude = coordinate(sys.argv[1], -90.0, 90.0, "Latitude")
        longitude = coordinate(sys.argv[2], -180.0, 180.0, "Longitude")
        if not READSB_CONFIG.exists():
            load = systemctl("show", READSB_SERVICE, "--property=LoadState", "--value", check=False)
            if load.stdout.strip() == "not-found":
                print(json.dumps({"ok": True, "changed": False, "skipped": "readsb not installed"}))
                return 0
        original = READSB_CONFIG.read_text(encoding="utf-8")
        value = configured_gain(original)
        # New stations start quiet; preserve existing diagnostics until expiry.
        verbose = not bool(QUIET_RE.search(read_unit_command())) if DIAGNOSTIC_DROPIN.exists() else False
        if value in ("auto", "auto-verbose"):
            value = gain_value("auto", "0", verbose)
        result = apply_settings(replace_gain(render(original, latitude, longitude), value), value, verbose)
        print(json.dumps({"ok": True, **result, "latitude": latitude, "longitude": longitude,
                          "configured_gain": value, "verbose": verbose}))
        return 0
    except Exception as error:
        print(json.dumps({"ok": False, "message": str(error)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
