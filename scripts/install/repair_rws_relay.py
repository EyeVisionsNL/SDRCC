#!/usr/bin/env python3
"""Compatibility migration of the optional Rijnmond RWS relay.

Original source: EyeVisionsNL/AIS-catcher-VTS-rijnmond-blok-layer,
GPL-3.0-only, commit 39ae6c2128c49cd5db2123c57ac26bec3d940bff.
Only its known byte-exact release is patched. No new service, broad CORS,
remote downloads or modification of unknown local code.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import time
import urllib.request

TARGET = Path("/opt/ais-catcher-rws-relay/rws_proxy.py")
STATUS = Path("/var/lib/sdrcc/ais-plugin-viewer.json")
BACKUPS = Path("/var/lib/sdrcc/rws-relay-backups")
UNIT = "ais-catcher-rws-relay.service"
MARKER = b"SDRCC-RWS-VIEWER-ORIGIN-v1"
ORIGINAL_SHA256 = "62fe2509a8657990842179a1ef0a722a6cbbf243f6209b5296a0dd4a82b97755"
PATCHED_SHA256 = "e817465a351b255573aec5934758c73956297dee6373a82b19a5caa94d9ae2c1"
ORIGIN_FUNCTION = "# SDRCC-RWS-VIEWER-ORIGIN-v1\ndef allowed_viewer_ports():\n    \"\"\"Preserve standalone AIS-Catcher 8119; trust one saved SDRCC port.\"\"\"\n    ports = {8119}\n    try:\n        # Only the root-managed status file can grant the additional origin.\n        with open(\"/var/lib/sdrcc/ais-plugin-viewer.json\", \"rb\", opener=lambda path, flags:\n                  os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as handle:\n            info = os.fstat(handle.fileno())\n            if info.st_uid != 0 or info.st_mode & 0o022 or info.st_mode & 0o170000 != 0o100000:\n                return ports\n            raw = json.loads(handle.read(4096))\n        port = raw.get(\"port\")\n        if raw.get(\"state\") in (\"configured\", \"verified\") and type(port) is int and 8120 <= port <= 8129 and port != PORT:\n            ports.add(port)\n    except (OSError, ValueError, AttributeError):\n        pass\n    return ports\n\n\n"
MAX_BYTES = 65536


def digest(data):
    return hashlib.sha256(data).hexdigest()


def patch_source(data):
    if digest(data) == PATCHED_SHA256:
        return data
    if digest(data) != ORIGINAL_SHA256:
        raise ValueError("Unrecognized RWS relay release; no file changed")
    source = data.decode("utf-8")
    source = source.replace("class Handler(BaseHTTPRequestHandler):",
                            ORIGIN_FUNCTION + "class Handler(BaseHTTPRequestHandler):", 1)
    source = source.replace("and parsed_origin.port == 8119",
                            "and parsed_origin.port in allowed_viewer_ports()", 1)
    source = source.replace("Origin must match AIS-Catcher on port 8119",
                            "Origin must match an allowed AIS-Catcher viewer")
    result = source.encode("utf-8")
    if digest(result) != PATCHED_SHA256:
        raise ValueError("RWS migration source verification failed")
    compile(source, str(TARGET), "exec")
    return result


def selected_port(status=STATUS):
    try:
        info = status.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            return None
        with status.open("rb") as handle:
            value = json.loads(handle.read(4096))
        port = value.get("port")
        if value.get("state") in ("configured", "verified") and type(port) is int and 8120 <= port <= 8129:
            return port
    except (OSError, ValueError, AttributeError):
        pass
    return None


def secure_dir(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError("Unsafe RWS relay or backup directory")


def read_target(target):
    secure_dir(target.parent)
    secure_dir(target.parent.parent)
    info = target.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError("Unsafe existing RWS relay file")
    with target.open("rb") as handle:
        data = handle.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("RWS relay exceeds expected size")
    return data, info


def replace_target(target, expected, data):
    before, info = read_target(target)
    if before != expected:
        raise ValueError("RWS relay changed during migration")
    fd, name = tempfile.mkstemp(prefix=".sdrcc-rws-", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chown(name, info.st_uid, info.st_gid)
        os.chmod(name, stat.S_IMODE(info.st_mode))
        if read_target(target)[0] != expected:
            raise ValueError("RWS relay changed during migration")
        os.replace(name, target)
    finally:
        if os.path.lexists(name):
            os.unlink(name)


def systemctl(*args):
    return subprocess.run(["/usr/bin/systemctl", *args], capture_output=True,
                          text=True, timeout=30, check=True).stdout.strip()


def verify(port):
    """No RWS network requests: only local CORS preflight."""
    origin = f"http://127.0.0.1:{port}"
    request = urllib.request.Request(
        "http://127.0.0.1:8120/ONLINEWAARNEMINGENSERVICES/OphalenWaarnemingen",
        headers={"Origin": origin, "Access-Control-Request-Method": "POST",
                 "Access-Control-Request-Headers": "Content-Type"}, method="OPTIONS")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(10):
        try:
            with opener.open(request, timeout=2) as response:
                if response.status == 204 and response.headers.get("Access-Control-Allow-Origin") == origin:
                    return True
        except OSError:
            pass
        time.sleep(1)
    return False


def repair(*, target=TARGET, status=STATUS, backups=BACKUPS):
    """Patch an installed known relay, never create or enable one."""
    port = selected_port(status)
    if port is None or not target.exists():
        return {"ok": True, "state": "not_needed", "message": "No managed viewer or optional RWS relay to migrate."}
    if port == 8120:
        return {"ok": False, "state": "blocked", "message": "Viewer conflicts with RWS relay port; no file changed."}
    changed = False
    active = False
    before = after = None
    try:
        before, _ = read_target(target)
        after = patch_source(before)
        cmd = systemctl("show", UNIT, "--property=ExecStart", "--value")
        if "/usr/bin/python3 /opt/ais-catcher-rws-relay/rws_proxy.py" not in cmd:
            raise ValueError("Unrecognized RWS service command; no file changed")
        state = systemctl("show", UNIT, "--property=ActiveState", "--value")
        if state not in ("active", "inactive", "failed"):
            raise ValueError("RWS relay is transitioning; retry later")
        active = state == "active"
        if before == after and (not active or verify(port)):
            return {"ok": True, "state": "verified" if active else "configured",
                    "message": f"RWS relay already accepts selected viewer {port}.", "port": port}
        if before != after:
            secure_dir(backups.parent)
            backups.mkdir(mode=0o700, exist_ok=True)
            secure_dir(backups)
            if backups.stat().st_mode & 0o077:
                raise ValueError("RWS backup directory must be private")
            fd, name = tempfile.mkstemp(prefix="rws-proxy-", suffix=".py", dir=backups)
            with os.fdopen(fd, "wb") as handle:
                handle.write(before)
                handle.flush()
                os.fsync(handle.fileno())
            replace_target(target, before, after)
            changed = True
        if active:
            systemctl("restart", UNIT)
            if not verify(port):
                raise RuntimeError("Local RWS CORS preflight failed")
        return {"ok": True, "state": "verified" if active else "configured",
                "message": f"RWS relay accepts selected viewer {port}; standalone 8119 retained.", "port": port}
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        restored = False
        if changed:
            try:
                replace_target(target, after, before)
                restored = True
                if active:
                    systemctl("restart", UNIT)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                return {"ok": False, "state": "blocked",
                        "message": "RWS repair and rollback require attention; inspect the private backup."}
        return {"ok": False, "state": "blocked",
                "message": "RWS repair failed: " + str(error)[:180] + ("; previous relay restored." if restored else ".")}
