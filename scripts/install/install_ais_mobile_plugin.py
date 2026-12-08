#!/usr/bin/env python3
"""Restore SDRCC's dedicated AIS-catcher map companion without reinstalling radios.

Installs only sdrcc-mobile-atis.pjs in the existing AIS-catcher plugin folder.
No services, user configuration, passwords, other plugins or SDRCC runtime are
changed. Non-SDRCC files are never overwritten.
"""
from __future__ import annotations

import argparse
import copy
import json
import shutil
import socket
import subprocess
import time
import urllib.request
import os
from pathlib import Path
import stat
import sys
import tempfile

SCRIPT_PATH = Path(__file__).resolve()
PROJECT = SCRIPT_PATH.parents[2] if len(SCRIPT_PATH.parents) >= 3 else SCRIPT_PATH.parent
DEFAULT_SOURCE = PROJECT / "dashboard/static/mobile/atis-highlight.pjs"
DEFAULT_TARGET = Path("/etc/AIS-catcher/plugins/sdrcc-mobile-atis.pjs")
MARKER = b"SDRCC-ATIS-MOBILE-BRIDGE"
MAX_BYTES = 25_000
VIEWER_CONFIG = Path("/etc/AIS-catcher/aiscatcher.json")
VIEWER_STATUS = Path("/var/lib/sdrcc/ais-plugin-viewer.json")
VIEWER_PORT = 8120
VIEWER_PORTS = range(8120, 8130)
VIEWER_DESCRIPTION = "SDRCC plugin viewer"
PLUGIN_DIR = "/etc/AIS-catcher/plugins"
MANAGED_RESTRICTION = b"plugins and an about page are not served beside the control panel"


def switch_on(value):
    return value is True or str(value).strip().lower() in {"true", "on", "1", "yes"}


def port_number(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def plugin_dirs(value):
    if value is None:
        return []
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise ValueError("Unsupported existing plugin_dir format")
    return list(dict.fromkeys(x.strip() for x in value if x.strip()))


def viewer_config_plan(value, *, port=VIEWER_PORT):
    """Pure additive migration; never change receiver, output or main settings."""
    if type(port) is not int or port not in VIEWER_PORTS:
        raise ValueError("Invalid managed plugin viewer port")
    if not isinstance(value, dict) or not isinstance(value.get("control"), dict):
        raise ValueError("Managed AIS configuration unavailable")
    services = value.get("services", [])
    if not isinstance(services, list) or any(not isinstance(s, dict) for s in services):
        raise ValueError("Invalid services list; existing configuration preserved")
    legacy = value.get("server", [])
    if isinstance(legacy, dict):
        legacy = [legacy]
    if not isinstance(legacy, list) or any(not isinstance(s, dict) for s in legacy):
        raise ValueError("Invalid legacy server list")
    mains = [s for s in services if switch_on(s.get("main"))]
    if len(mains) > 1:
        raise ValueError("Multiple main servers; existing configuration preserved")
    main = mains[0] if mains else value["control"].get("viewer", {})
    if not isinstance(main, dict):
        raise ValueError("Invalid main viewer settings")
    if main.get("tls"):
        raise ValueError("Custom TLS viewer: configure the plugin server in AIS-Catcher Services")
    owned = [s for s in services if s.get("description") == VIEWER_DESCRIPTION]
    if len(owned) > 1 or (owned and port_number(owned[0].get("port")) != port):
        raise ValueError("Existing SDRCC plugin viewer must retain its port")
    existing = [s for s in services + legacy if port_number(s.get("port")) == port]
    if existing:
        s = existing[0]
        if (len(existing) == 1 and s in services and
                s.get("description") == VIEWER_DESCRIPTION and
                switch_on(s.get("active", True)) and switch_on(s.get("ui", True)) and
                switch_on(s.get("replay", True)) and s.get("bind") == "0.0.0.0" and
                PLUGIN_DIR in plugin_dirs(s.get("plugin_dir")) and not s.get("tls")):
            return value, False
        raise ValueError(f"Port {port} is already configured; no existing server changed")
    extra = {k: copy.deepcopy(main[k]) for k in (
        "plugin", "style", "about", "context", "station_link",
        "webcontrol_http", "frame_ancestors", "mbtiles", "mboverlay",
        "fstiles", "fsoverlay", "share_loc"
    ) if k in main}
    dirs = plugin_dirs(main.get("plugin_dir"))
    if PLUGIN_DIR not in dirs:
        dirs.append(PLUGIN_DIR)
    extra.update({"description": VIEWER_DESCRIPTION, "port": port,
                  "bind": "0.0.0.0", "active": True, "ui": True,
                  "replay": True, "api": False, "mcp": False, "system": False,
                  "log": False, "plugin_dir": ",".join(dirs)})
    updated = copy.deepcopy(value)
    updated["services"] = copy.deepcopy(services) + [extra]
    return updated, True


def select_viewer_port(value):
    """Reuse the one existing owned server, or find a new unreserved port.

    Includes disabled and legacy service entries. A previously configured
    SDRCC server is never silently moved, even if its port becomes occupied.
    This function runs only after the receiver ownership gate stops AIS.
    """
    if not isinstance(value, dict):
        raise ValueError("Invalid AIS configuration")
    services = value.get("services", [])
    legacy = value.get("server", [])
    if isinstance(legacy, dict):
        legacy = [legacy]
    if not isinstance(services, list) or not isinstance(legacy, list) or any(
            not isinstance(s, dict) for s in services + legacy):
        raise ValueError("Invalid AIS services list")
    owned = [s for s in services if s.get("description") == VIEWER_DESCRIPTION]
    if owned:
        if len(owned) != 1:
            raise ValueError("Multiple SDRCC plugin viewers; existing configuration preserved")
        port = port_number(owned[0].get("port"))
        viewer_config_plan(value, port=port)
        if not port_free(port):
            raise ValueError(f"Existing SDRCC viewer port {port} is occupied; configuration preserved")
        return port
    reserved = {port_number(s.get("port")) for s in services + legacy}
    for port in VIEWER_PORTS:
        if port not in reserved and port_free(port):
            return port
    raise ValueError("No free AIS plugin viewer port in 8120-8129; existing configuration preserved")


def ais_binary_identity():
    """Cheap executable identity; no execution or version guessing."""
    binary = shutil.which("AIS-catcher")
    if not binary:
        return None
    try:
        resolved = Path(binary).resolve(strict=True)
        info = resolved.stat()
        return {"path": str(resolved), "size": info.st_size, "mtime_ns": info.st_mtime_ns}
    except OSError:
        return None


def binary_needs_plugin_viewer():
    """Detect the upstream restriction instead of guessing an AIS version."""
    binary = shutil.which("AIS-catcher")
    if not binary:
        raise ValueError("AIS-Catcher executable unavailable")
    tail = b""
    with open(binary, "rb") as handle:
        while chunk := handle.read(65536):
            if MANAGED_RESTRICTION in tail + chunk:
                return True
            tail = chunk[-len(MANAGED_RESTRICTION):]
    return False


def port_free(port=VIEWER_PORT):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("0.0.0.0", port))
        except OSError:
            return False
    return True


def safe_config_bytes(config):
    if config.parent.is_symlink() or config.is_symlink() or not config.is_file():
        raise ValueError("Unsafe or missing managed AIS configuration")
    with config.open("rb") as handle:
        data = handle.read(2*1024*1024+1)
    if len(data) > 2*1024*1024:
        raise ValueError("AIS configuration exceeds safe migration limit")
    return data


def replace_config(config, expected, data):
    if safe_config_bytes(config) != expected:
        raise ValueError("AIS configuration changed during migration")
    original = config.stat()
    fd, name = tempfile.mkstemp(prefix=".sdrcc-viewer-", dir=config.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chown(name, original.st_uid, original.st_gid)
        # Keep existing permissions and extended attributes (including ACL).
        shutil.copystat(config, name)
        if safe_config_bytes(config) != expected:
            raise ValueError("AIS configuration changed during migration")
        os.replace(name, config)
    finally:
        if os.path.lexists(name):
            os.unlink(name)


def write_viewer_status(state, message, *, status_file=VIEWER_STATUS, port=VIEWER_PORT):
    if state in ("configured", "verified") and (type(port) is not int or port not in VIEWER_PORTS):
        raise ValueError("Invalid AIS plugin viewer status port")
    status_file.parent.mkdir(parents=True, exist_ok=True)
    data = {"state": state, "port": port if state in ("configured", "verified") else 8119,
            "message": message, "binary_identity": ais_binary_identity()}
    fd, name = tempfile.mkstemp(prefix=".ais-viewer-", dir=status_file.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
            handle.write("\n")
        os.chmod(name, 0o644)
        os.replace(name, status_file)
    finally:
        if os.path.lexists(name):
            os.unlink(name)
    return data


def configure_viewer(*, config=VIEWER_CONFIG, status_file=VIEWER_STATUS,
                     backup_dir=None, check_runtime=True):
    """Call only while the normal receiver ownership gate keeps AIS stopped."""
    rollback = None
    try:
        if check_runtime:
            unit = subprocess.run(["/usr/bin/systemctl", "show", "ais-catcher.service",
                                   "--property=ExecStart", "--value"],
                                  capture_output=True, text=True, timeout=10, check=True).stdout
            if "-E /etc/AIS-catcher/aiscatcher.json 0.0.0.0:8118" not in unit:
                return write_viewer_status("legacy", "Unchanged viewer; managed 8118 layout not detected.", status_file=status_file), None
            for service in ("ais-catcher.service", "ais-catcher-control.service"):
                active = subprocess.run(["/usr/bin/systemctl", "is-active", service],
                                        capture_output=True, text=True, timeout=10).stdout.strip()
                if active not in ("inactive", "failed", "unknown", "not-found"):
                    raise ValueError("AIS services must be stopped before viewer migration")
            if not binary_needs_plugin_viewer():
                return write_viewer_status("legacy", "Older AIS-Catcher viewer retained on 8119.", status_file=status_file), None
        before = safe_config_bytes(config)
        value = json.loads(before)
        port = select_viewer_port(value)
        updated, changed = viewer_config_plan(value, port=port)
        if not port_free(port):
            raise ValueError(f"Port {port} became occupied; existing configuration preserved")
        if changed:
            after = (json.dumps(updated, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
            backup_dir = backup_dir or status_file.parent / "ais-viewer-backups"
            backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            if backup_dir.is_symlink() or backup_dir.stat().st_mode & 0o077:
                raise ValueError("Private backup directory is unsafe")
            fd, backup = tempfile.mkstemp(prefix="aiscatcher-", suffix=".json", dir=backup_dir)
            with os.fdopen(fd, "wb") as handle:
                handle.write(before)
                handle.flush()
                os.fsync(handle.fileno())
            replace_config(config, before, after)
            rollback = (before, after)
        return write_viewer_status("configured", f"AIS plugin viewer configured on {port}; live verification pending.", status_file=status_file, port=port), rollback
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        if rollback:
            replace_config(config, rollback[1], rollback[0])
        return write_viewer_status("blocked", "AIS plugin viewer not configured: "+str(error)[:200], status_file=status_file), None


def rollback_viewer(change, *, config=VIEWER_CONFIG, status_file=VIEWER_STATUS):
    if change:
        before, after = change
        replace_config(config, after, before)
    return write_viewer_status("blocked", "Plugin viewer failed to start; previous AIS configuration restored.", status_file=status_file)


def verify_viewer(*, status_file=VIEWER_STATUS):
    """Loopback only: require served SDRCC bridge and native replay API."""
    # Read the persisted selected port, rather than a hard-coded default.
    # This also works when called by the already-running 0.80.67 updater.
    try:
        selected = json.loads(status_file.read_text(encoding="utf-8"))
        port = selected.get("port")
        if selected.get("state") not in ("configured", "verified") or type(port) is not int or port not in VIEWER_PORTS:
            raise ValueError("Invalid selected viewer")
    except (OSError, ValueError, AttributeError):
        return write_viewer_status("blocked", "No valid saved AIS plugin viewer port.", status_file=status_file)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(10):
        try:
            with opener.open(f"http://127.0.0.1:{port}/custom/plugins.js", timeout=2) as response:
                plugin = response.read(2*1024*1024)
            with opener.open(f"http://127.0.0.1:{port}/api/replay_info.json", timeout=2) as response:
                info = json.loads(response.read(4096))
            if MARKER in plugin and b"sdrccReplayMmsi" in plugin and isinstance(info, dict) and "oldest" in info:
                return write_viewer_status("verified", f"AIS-Catcher serves SDRCC plugins and native replay on {port}.", status_file=status_file, port=port)
        except (OSError, ValueError):
            pass
        time.sleep(1)
    return write_viewer_status("blocked", f"Port {port} did not serve the SDRCC plugin and replay API; standard viewer retained.", status_file=status_file)


def validated_source(source: Path) -> bytes:
    if source.is_symlink() or not source.is_file():
        raise RuntimeError(f"SDRCC plugin source missing or unsafe: {source}")
    data = source.read_bytes()
    if not data or len(data) > MAX_BYTES or MARKER not in data:
        raise RuntimeError("SDRCC AIS companion source marker/size verification failed")
    return data


def examine_target(target: Path, data: bytes) -> bool:
    """Return True when already installed. Reject unsafe paths or foreign files."""
    parent = target.parent
    if parent.is_symlink() or not parent.is_dir():
        raise RuntimeError(f"AIS-catcher plugin directory missing or unsafe: {parent}")
    if target.is_symlink():
        raise RuntimeError("Refusing to follow existing plugin symlink")
    if not target.exists():
        return False
    if not target.is_file():
        raise RuntimeError("Existing plugin target is not a regular file")
    old = target.read_bytes()
    if MARKER not in old:
        raise RuntimeError("Refusing to overwrite another author's AIS-catcher plugin")
    return old == data


def install(source: Path = DEFAULT_SOURCE, target: Path = DEFAULT_TARGET) -> str:
    data = validated_source(source)
    # Some clean upstream AIS installs do not create the optional plugins/
    # subdirectory. Create only that exact location and only beneath an
    # already-existing, non-symlinked AIS-catcher configuration directory.
    if (target == DEFAULT_TARGET and not target.parent.exists()):
        config_dir = target.parent.parent
        if not config_dir.is_dir() or config_dir.is_symlink():
            raise RuntimeError(f"AIS-catcher configuration directory missing or unsafe: {config_dir}")
        target.parent.mkdir(mode=0o755)
    if examine_target(target, data):
        return f"PASS: SDRCC AIS map plugin already installed: {target}"
    # Atomic replacement; do not disturb unrelated plugins or alter AIS services.
    parent = target.parent
    old_mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else 0o644
    fd, staging = tempfile.mkstemp(prefix=".sdrcc-atis-", dir=str(parent))
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(staging, old_mode)
        os.replace(staging, target)
    finally:
        if os.path.lexists(staging):
            os.unlink(staging)
    return f"PASS: SDRCC AIS map plugin restored: {target}"


def check(source: Path = DEFAULT_SOURCE, target: Path = DEFAULT_TARGET) -> bool:
    data = validated_source(source)
    if examine_target(target, data):
        print(f"PASS: SDRCC AIS-catcher plugin installed: {target}")
        return True
    print(f"MISSING: SDRCC AIS-catcher plugin at {target}")
    return False


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    task = parser.add_mutually_exclusive_group(required=True)
    task.add_argument("--install", action="store_true")
    task.add_argument("--check", action="store_true")
    task.add_argument("--configure-viewer", action="store_true")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    args = parser.parse_args(argv)
    try:
        if args.configure_viewer:
            if os.geteuid() != 0:
                parser.error("--configure-viewer requires root")
            result, _ = configure_viewer()
            print(json.dumps(result))
            return 0 if result["state"] in ("configured", "verified", "legacy") else 1
        if args.install:
            if os.geteuid() != 0:
                parser.error("--install requires sudo (only this plugin file is written)")
            print(install(args.source))
            print("Enable the SDRCC plugin in AIS-catcher's plugin selector if needed,")
            print("then refresh its map. No AIS service was restarted.")
            return 0
        return 0 if check(args.source) else 2
    except (OSError, RuntimeError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
