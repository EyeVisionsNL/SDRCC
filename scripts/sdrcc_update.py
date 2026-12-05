#!/usr/bin/env python3
"""Root-owned managed SDRCC updater.

Dashboard use invokes this helper with no arguments. It launches a separate
transient systemd worker so stopping sdrcc.service cannot kill the update.
The sudoers rule permits only the no-argument launcher command.
"""

from __future__ import annotations

import base64
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import time

SELF = Path("/usr/local/sbin/sdrcc-update")
RECEIPT = Path("/var/lib/sdrcc/install-receipt")
STATUS_FILE = Path("/var/lib/sdrcc/update-status.json")
LOG_FILE = Path("/var/log/sdrcc-update.log")
LOCK_FILE = Path("/run/lock/sdrcc-update.lock")
REPOSITORY = "https://github.com/EyeVisionsNL/SDRCC.git"
DEFAULT_BRANCH = "main"
ALLOWED_BRANCHES = {"main", "develop"}
UPDATE_CHANNEL_RELATIVE = Path("data/state/update_channel.json")
UPDATE_SERVICE_STATE_RELATIVE = Path("data/state/update_service_state.json")
UPDATE_RESTORE_SERVICES = ("readsb.service", "ais-catcher.service", "ais-catcher-control.service")
VERSION_RE = re.compile(
    r"^(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
    r"(?P<suffix>[A-Za-z]*)(?:-r(?P<revision>\d+))?$"
)
UPDATE_UNIT = "sdrcc-update"


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def version_key(value: str):
    match = VERSION_RE.fullmatch(str(value or "").strip())
    if not match:
        return None
    return (
        int(match.group("major")),
        int(match.group("minor")),
        int(match.group("patch")),
        match.group("suffix").lower(),
        int(match.group("revision") or 0),
    )


def compare_versions(local: str, remote: str):
    left = version_key(local)
    right = version_key(remote)
    if left is None or right is None:
        raise RuntimeError(f"Unsupported version comparison: {local!r} -> {remote!r}")
    return -1 if left < right else (1 if left > right else 0)


def write_status(state: str, message: str, **extra) -> None:
    STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {"state": state, "message": message, "updated_at": now(), **extra}
    temporary = STATUS_FILE.with_name(STATUS_FILE.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o644)
    os.replace(temporary, STATUS_FILE)


def read_status() -> dict:
    try:
        data = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def log(message: str) -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOG_FILE.open("a", encoding="utf-8") as handle:
        handle.write(f"[{now()}] {message}\n")


def run(command, *, cwd=None, timeout=None, check=False, user=None, env=None):
    cmd = [str(item) for item in command]
    if user:
        cmd = ["/usr/sbin/runuser", "-u", user, "--", *cmd]
    completed = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
        env=env,
    )
    if completed.stdout:
        log(completed.stdout.rstrip())
    if completed.stderr:
        log(completed.stderr.rstrip())
    if check and completed.returncode:
        raise RuntimeError(
            (completed.stderr or completed.stdout or f"command failed: {' '.join(cmd)}").strip()
        )
    return completed


def receipt_value(key: str) -> str:
    if not RECEIPT.exists():
        raise RuntimeError(f"Installation receipt missing: {RECEIPT}")
    value = ""
    for line in RECEIPT.read_text(encoding="utf-8").splitlines():
        name, separator, raw = line.partition("=")
        if separator and name == key:
            value = raw
    return value


def installation() -> tuple[Path, str, str]:
    encoded = receipt_value("project_root_b64")
    try:
        project_root = Path(base64.b64decode(encoded).decode("utf-8")).resolve()
    except Exception as exc:
        raise RuntimeError("Invalid project_root_b64 in installation receipt") from exc
    install_user = receipt_value("install_user")
    if not re.fullmatch(r"[a-z_][a-z0-9_-]*[$]?", install_user or ""):
        raise RuntimeError("Unsafe install_user in installation receipt")
    if not project_root.is_dir() or not (project_root / "VERSION").is_file():
        raise RuntimeError(f"Installed SDRCC project not found: {project_root}")

    import pwd
    import grp
    stat = project_root.stat()
    try:
        owner = pwd.getpwuid(stat.st_uid).pw_name
        group = grp.getgrgid(stat.st_gid).gr_name
    except KeyError as exc:
        raise RuntimeError("Installed SDRCC owner/group cannot be resolved") from exc
    if owner != install_user:
        raise RuntimeError(
            f"Installation receipt user {install_user} does not own {project_root} (owner={owner})"
        )
    return project_root, install_user, group


def read_update_channel_state(project: Path) -> dict:
    state = {"selected": DEFAULT_BRANCH, "installed": DEFAULT_BRANCH}
    path = project / UPDATE_CHANNEL_RELATIVE
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError, TypeError):
        return state
    if not isinstance(payload, dict):
        return state
    selected = str(payload.get("selected") or DEFAULT_BRANCH).strip().lower()
    installed = str(payload.get("installed") or DEFAULT_BRANCH).strip().lower()
    state["selected"] = selected if selected in ALLOWED_BRANCHES else DEFAULT_BRANCH
    state["installed"] = installed if installed in ALLOWED_BRANCHES else DEFAULT_BRANCH
    return state


def mark_installed_channel(
    project: Path,
    branch: str,
    install_user: str,
    install_group: str,
) -> None:
    state = read_update_channel_state(project)
    state["selected"] = branch
    state["installed"] = branch
    path = project / UPDATE_CHANNEL_RELATIVE
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")

    import pwd
    import grp
    uid = pwd.getpwnam(install_user).pw_uid
    gid = grp.getgrnam(install_group).gr_gid
    os.chown(temporary, uid, gid)
    os.replace(temporary, path)


def read_update_service_plan(project: Path):
    path = project / UPDATE_SERVICE_STATE_RELATIVE
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError) as error:
        return {"path": path, "active_services": set(), "errors": [str(error)]}

    if not isinstance(payload, dict) or payload.get("version") != 1:
        return {"path": path, "active_services": set(), "errors": ["invalid service-state plan"]}

    raw = payload.get("active_services")
    if not isinstance(raw, list):
        return {"path": path, "active_services": set(), "errors": ["invalid active_services list"]}

    unknown = [service for service in raw if service not in UPDATE_RESTORE_SERVICES]
    if unknown:
        return {
            "path": path,
            "active_services": set(),
            "errors": ["unsupported services: " + ", ".join(map(str, unknown))],
        }

    return {"path": path, "active_services": set(raw), "errors": []}


def restore_update_service_plan(project: Path) -> dict:
    """Restore the exact AIS/ADS-B runtime state captured before the update."""
    plan = read_update_service_plan(project)
    if plan is None:
        return {"ok": True, "restored": False, "errors": []}

    errors = list(plan.get("errors") or [])
    wanted = set(plan.get("active_services") or [])
    path = plan["path"]

    def state(service: str) -> str:
        result = run(
            ["/usr/bin/systemctl", "is-active", service],
            timeout=10,
        )
        return (result.stdout or result.stderr or "unknown").strip().lower()

    def active(service: str) -> bool:
        return state(service) == "active"

    def needs_stop(service: str) -> bool:
        return state(service) not in {"inactive", "failed", "unknown", "not-found"}

    def wait_state(service: str, wanted_state: str, timeout: float = 20.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            current = state(service)
            if wanted_state == "inactive":
                if current in {"inactive", "failed", "unknown", "not-found"}:
                    return True
            elif current == wanted_state:
                return True
            time.sleep(0.5)
        return False

    for service in ("ais-catcher-control.service", "ais-catcher.service", "readsb.service"):
        if service in wanted or not needs_stop(service):
            continue
        result = run(
            ["/usr/bin/systemctl", "--no-block", "stop", service],
            timeout=10,
        )
        if result.returncode or not wait_state(service, "inactive"):
            errors.append(f"stop {service} failed")

    for service in ("readsb.service", "ais-catcher.service", "ais-catcher-control.service"):
        if service not in wanted or active(service):
            continue
        result = run(
            ["/usr/bin/systemctl", "--no-block", "start", service],
            timeout=10,
        )
        if result.returncode or not wait_state(service, "active"):
            errors.append(f"start {service} failed")

    if not errors:
        path.unlink(missing_ok=True)

    return {
        "ok": not errors,
        "restored": True,
        "active_services": sorted(wanted),
        "errors": errors,
    }


def safe_relative(name: str) -> Path:
    relative = Path(name)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise RuntimeError(f"Unsafe update manifest path: {name!r}")
    return relative


def verify_source_manifest(source: Path) -> None:
    manifest_path = source / "scripts/install/update_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise RuntimeError("Update manifest must be an object")

    for name, allowed in manifest.items():
        relative = safe_relative(name)
        if not isinstance(allowed, list) or not all(isinstance(value, str) for value in allowed):
            raise RuntimeError(f"Invalid update manifest hash list: {name}")
        if name == "scripts/install/update_manifest.json":
            continue
        source_file = source / relative
        if not source_file.is_file():
            raise RuntimeError(f"Update source missing: {relative}")
        digest = hashlib.sha256(source_file.read_bytes()).hexdigest()
        if digest not in allowed:
            raise RuntimeError(f"Update source hash is not approved: {relative}")


def source_preflight(source: Path, project: Path, install_user: str) -> None:
    checker = source / "scripts/install/check_update.py"
    python = project / "venv/bin/python"
    completed = run(
        [python, checker, source, project],
        timeout=60,
        user=install_user,
    )
    if completed.returncode:
        raise RuntimeError(
            (completed.stderr or completed.stdout or "Update compatibility check failed").strip()
        )

    venv_python = project / "venv/bin/python"
    flexibility = source / "scripts/validate_receiver_flexibility_v0560q.py"
    if venv_python.exists() and flexibility.exists():
        env = os.environ.copy()
        env["PYTHONPATH"] = str(source)
        completed = run(
            [venv_python, flexibility],
            timeout=120,
            user=install_user,
            env=env,
        )
        if completed.returncode:
            raise RuntimeError(
                (completed.stderr or completed.stdout or "Receiver flexibility validation failed").strip()
            )


def backup_install(project: Path, source: Path, current: str, install_user: str, install_group: str) -> Path:
    stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
    backup = project / ".rollback" / f"{current}-{stamp}"
    (backup / "files").mkdir(parents=True, exist_ok=False)
    shutil.copytree(project / "config", backup / "config", dirs_exist_ok=True)
    shutil.copy2(source / "scripts/install/rollback_code.py", backup / "rollback_code.py")
    state = project / "data/state/receiver_manager.json"
    if state.exists():
        shutil.copy2(state, backup / "receiver_manager.json")
    run(["/bin/chown", "-R", f"{install_user}:{install_group}", project / ".rollback"], check=True)
    return backup


def deploy_manifest(source: Path, project: Path, backup: Path, install_user: str, install_group: str) -> None:
    manifest = json.loads(
        (source / "scripts/install/update_manifest.json").read_text(encoding="utf-8")
    )
    if not isinstance(manifest, dict):
        raise RuntimeError("Update manifest must be an object")

    import pwd
    import grp
    uid = pwd.getpwnam(install_user).pw_uid
    gid = grp.getgrnam(install_group).gr_gid
    created = []
    source_root = source.resolve()
    project_root = project.resolve()

    for name in manifest:
        relative = safe_relative(name)
        src = (source / relative).resolve()
        dst = (project / relative).resolve()
        if source_root not in src.parents:
            raise RuntimeError(f"Source escaped update tree: {relative}")
        if project_root not in dst.parents:
            raise RuntimeError(f"Destination escaped project tree: {relative}")
        if not src.is_file():
            raise RuntimeError(f"Manifest source missing: {relative}")

        old = backup / "files" / relative
        if dst.exists():
            old.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dst, old)
        else:
            created.append(str(relative))

        dst.parent.mkdir(parents=True, exist_ok=True)
        temporary = dst.with_name(dst.name + ".update-tmp")
        shutil.copy2(src, temporary)
        os.chown(temporary, uid, gid)
        os.replace(temporary, dst)

    (backup / "created.json").write_text(json.dumps(created, indent=2) + "\n", encoding="utf-8")
    run(["/bin/chown", "-R", f"{install_user}:{install_group}", backup], check=True)


AIS_MOBILE_PLUGIN_RELATIVE = Path("dashboard/static/mobile/atis-highlight.pjs")
AIS_MOBILE_PLUGIN_DIR = Path("/etc/AIS-catcher/plugins")
AIS_MOBILE_PLUGIN_TARGET = AIS_MOBILE_PLUGIN_DIR / "sdrcc-mobile-atis.pjs"
AIS_MOBILE_PLUGIN_MARKER = b"SDRCC-ATIS-MOBILE-BRIDGE"


def install_optional_ais_mobile_plugin(project: Path, backup: Path) -> dict:
    """Install only our dedicated AIS-Catcher map bridge; never alter other plugins.

    The managed updater already stops AIS-Catcher prior to source deployment,
    and restores the exact prior service state after installation. Do not start
    AIS-Catcher here and do not change the Rijnmond VTS plugin.
    """
    src = project / AIS_MOBILE_PLUGIN_RELATIVE
    parent = AIS_MOBILE_PLUGIN_DIR
    target = AIS_MOBILE_PLUGIN_TARGET
    if not parent.is_dir() or parent.is_symlink():
        log("AIS Mobile bridge deferred: AIS-Catcher plugin directory missing or unsafe")
        return {"installed": False, "reason": "plugin directory unavailable"}
    if not src.is_file() or src.is_symlink():
        raise RuntimeError("SDRCC mobile AIS-Catcher companion source missing")
    data = src.read_bytes()
    if AIS_MOBILE_PLUGIN_MARKER not in data or len(data) > 25000:
        raise RuntimeError("Invalid SDRCC Mobile AIS companion plugin source")
    if target.is_symlink() or (target.exists() and not target.is_file()):
        log("AIS Mobile bridge deferred: external plugin target is not a regular file")
        return {"installed": False, "reason": "unsafe existing plugin target"}
    if target.exists():
        old = target.read_bytes()
        if AIS_MOBILE_PLUGIN_MARKER not in old:
            log("AIS Mobile bridge deferred: existing plugin is not owned by SDRCC")
            return {"installed": False, "reason": "plugin name conflict"}
        if old == data:
            return {"installed": True, "changed": False}
        previous = backup / "ais-mobile-plugin-previous.pjs"
        previous.write_bytes(old)
        os.chmod(previous, 0o644)
    else:
        (backup / "ais-mobile-plugin-created").write_text("1\n", encoding="utf-8")
    # Atomic write in the plugin directory. Never change other AIS plugins.
    fd, temp = tempfile.mkstemp(prefix=".sdrcc-atis-", dir=str(parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp, 0o644)
        os.replace(temp, target)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    log("AIS Mobile ATIS bridge installed: " + str(target))
    return {"installed": True, "changed": True}


def ais_viewer_setup_required(project, install_user):
    selection = run([project / "venv/bin/python", "-c",
                     'from core.features import feature_enabled; print("yes" if feature_enabled("ais") else "no")'],
                    cwd=project, user=install_user, timeout=30, check=True).stdout.strip()
    if selection != "yes":
        return False
    try:
        state = json.loads(Path("/var/lib/sdrcc/ais-plugin-viewer.json").read_text())
        if state.get("state") == "legacy":
            return False
        port = state.get("port")
        return state.get("state") not in ("configured", "verified") or type(port) is not int or not 8120 <= port <= 8129
    except (OSError, ValueError, AttributeError):
        return True


def repair_ais_viewer(source, project, install_user):
    """Execute only the manifest-verified downloaded helper."""
    if not ais_viewer_setup_required(project, install_user):
        return None, None, None
    plan = read_update_service_plan(project)
    if not plan or plan.get("errors"):
        log("AIS plugin viewer deferred: no verified stopped-receiver update plan")
        return {"state":"blocked", "message":"No stopped-receiver update plan."}, None, None
    helper = runpy.run_path(str(source / "scripts/install/install_ais_mobile_plugin.py"))
    result, change = helper["configure_viewer"]()
    log(result["message"])
    return result, change, helper


def finish_ais_viewer(project, viewer, change, helper):
    restored = restore_update_service_plan(project)
    if not helper or not viewer or viewer.get("state") != "configured":
        return restored, viewer
    wanted = restored.get("active_services", [])
    if any("ais-catcher" in error for error in restored.get("errors", [])) and change:
        for service in ("ais-catcher-control.service", "ais-catcher.service"):
            run(["/usr/bin/systemctl", "stop", service], timeout=30, check=True)
        viewer = helper["rollback_viewer"](change)
        restored = restore_update_service_plan(project)
    elif restored.get("ok") and "ais-catcher.service" in wanted:
        viewer = helper["verify_viewer"]()
    log(viewer["message"])
    return restored, viewer


def repair_optional_rws(source, project, install_user):
    """Use only the manifest-verified downloaded migration."""
    selected = run([project / "venv/bin/python", "-c",
                    'from core.features import feature_enabled; print("yes" if feature_enabled("ais") else "no")'],
                   cwd=project, user=install_user, timeout=30, check=True).stdout.strip()
    if selected != "yes":
        return {"ok": True, "state": "not_needed", "message": "AIS not selected."}
    helper = runpy.run_path(str(source / "scripts/install/repair_rws_relay.py"))
    result = helper["repair"]()
    log(result["message"])
    return result


def install_privileged_helpers(source: Path, install_user: str) -> None:
    helpers = {
        "scripts/sdrcc_apply_receiver_roles.py": "/usr/local/sbin/sdrcc-apply-receiver-roles",
        "scripts/sdrcc_disable_ais_autostart.py": "/usr/local/sbin/sdrcc-disable-ais-autostart",
        "scripts/sdrcc_disable_self_autostart.py": "/usr/local/sbin/sdrcc-disable-self-autostart",
        "scripts/sdrcc_sync_readsb_position.py": "/usr/local/sbin/sdrcc-sync-readsb-position",
        "scripts/sdrcc_update.py": "/usr/local/sbin/sdrcc-update",
    }
    for relative, target in helpers.items():
        run(
            ["/usr/bin/install", "-o", "root", "-g", "root", "-m", "0755", source / relative, target],
            check=True,
        )

    rules = {
        "/etc/sudoers.d/sdrcc-ais-autostart":
            f"{install_user} ALL=(root) NOPASSWD: /usr/local/sbin/sdrcc-disable-ais-autostart\n",
        "/etc/sudoers.d/sdrcc-self-autostart":
            f"{install_user} ALL=(root) NOPASSWD: /usr/local/sbin/sdrcc-disable-self-autostart\n",
        "/etc/sudoers.d/sdrcc-readsb-position":
            f"{install_user} ALL=(root) NOPASSWD: /usr/local/sbin/sdrcc-sync-readsb-position *\n",
        "/etc/sudoers.d/sdrcc-update":
            f'{install_user} ALL=(root) NOPASSWD: /usr/local/sbin/sdrcc-update ""\n',
    }
    rules["/etc/sudoers.d/sdrcc-update-services"] = "".join(
        f"{install_user} ALL=(root) NOPASSWD: /usr/bin/systemctl --no-block {action} {service}\n"
        for service in (*UPDATE_RESTORE_SERVICES, "sdrcc-traffic-voice.service")
        for action in ("start", "stop")
    )
    for target, text in rules.items():
        temporary = Path(target + ".tmp")
        temporary.write_text(text, encoding="utf-8")
        os.chmod(temporary, 0o440)
        run(["/usr/sbin/visudo", "-cf", temporary], check=True)
        os.replace(temporary, target)


def retire_legacy_external_updater() -> None:
    """Retire the old elevated helper after a successful SDRCC release update."""
    if run(["/usr/bin/systemctl", "is-active", "--quiet",
            "sdrcc-external-update.service"], timeout=10).returncode == 0:
        log("Legacy external update worker still active; cleanup deferred.")
        return
    for target in ("/etc/sudoers.d/sdrcc-external-update",
                   "/usr/local/sbin/sdrcc-external-update"):
        try:
            Path(target).unlink(missing_ok=True)
        except OSError as error:
            log(f"Legacy external updater cleanup failed for {target}: {error}")


def home_position(project: Path, install_user: str) -> tuple[str, str]:
    python = project / "venv/bin/python"
    code = (
        "from core.config import get_home_position;"
        "p=get_home_position();"
        "print(f\"{p['latitude']}\\t{p['longitude']}\")"
    )
    completed = run(
        [python, "-c", code],
        cwd=project,
        timeout=30,
        check=True,
        user=install_user,
    )
    pieces = completed.stdout.strip().split("\t")
    if len(pieces) != 2:
        raise RuntimeError("Could not read Home Position from installed configuration")
    return pieces[0], pieces[1]


def wait_dashboard(timeout: int = 75) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = run(
            [
                "/usr/bin/curl", "--max-time", "4", "-s", "-o", "/dev/null",
                "-w", "%{http_code}", "http://127.0.0.1:8080/api/status",
            ],
            timeout=8,
        )
        if result.stdout.strip() == "200":
            return
        time.sleep(1)
    raise RuntimeError("Dashboard did not return HTTP 200 after update")


def prepare_audio_dependencies(source: Path, project: Path) -> bool:
    """Runs in the root-owned worker, including a same-release repair pass."""
    try:
        result = run(["/bin/bash", source / "scripts/install/prepare_audio_comparison.sh",
                      project, "--install"], timeout=600)
        return result.returncode == 0
    except subprocess.TimeoutExpired:
        log("Audio/SSTV dependency setup timed out; speech filtering remains available and SSTV preflight will stay blocked.")
        return False


def worker() -> int:
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    lock_handle = LOCK_FILE.open("w", encoding="utf-8")
    try:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("Another SDRCC update worker already holds the update lock.")
        return 3

    project = None
    backup = None
    was_active = False
    current = None
    target = None

    try:
        project, install_user, install_group = installation()
        channel_state = read_update_channel_state(project)
        branch = channel_state["selected"]
        installed_branch = channel_state["installed"]
        current = (project / "VERSION").read_text(encoding="utf-8").strip()
        write_status(
            "starting",
            f"Preparing SDRCC update from {branch}.",
            current_version=current,
            source_channel=branch,
        )
        log(
            f"Managed update started from {current}; "
            f"selected channel={branch}, installed channel={installed_branch}"
        )

        with tempfile.TemporaryDirectory(prefix="sdrcc-update-", dir="/var/tmp") as temporary:
            os.chmod(temporary, 0o755)
            source = Path(temporary) / "source"
            write_status(
                "downloading",
                f"Downloading current SDRCC {branch} branch.",
                current_version=current,
                source_channel=branch,
            )
            run(
                [
                    "/usr/bin/git", "clone", "--quiet", "--depth", "1",
                    "--branch", branch, "--single-branch", REPOSITORY, source,
                ],
                timeout=180,
                check=True,
            )

            verify_source_manifest(source)
            # Validate the downloaded Python code before touching the installed
            # service. A syntax error must never stop a working SDRCC instance.
            source_compile = run(
                [project / "venv/bin/python", "-m", "compileall", "-q",
                 source / "core", source / "dashboard"],
                timeout=120,
            )
            if source_compile.returncode:
                raise RuntimeError(
                    "Update source has invalid Python code; aborting before "
                    "stopping SDRCC (see /var/log/sdrcc-update.log)."
                )
            target = (source / "VERSION").read_text(encoding="utf-8").strip()
            comparison = compare_versions(current, target)
            commit = run(
                ["/usr/bin/git", "-C", source, "rev-parse", "HEAD"],
                timeout=20,
                check=True,
            ).stdout.strip()

            channel_changed = branch != installed_branch

            if comparison == 0 and not channel_changed:
                # Older installed workers deploy the new helper but do not yet
                # prepare its new libraries. The dashboard can complete that
                # installation using this same-version pass, with all checks.
                source_preflight(source, project, install_user)
                if ais_viewer_setup_required(project, install_user):
                    write_status("installing", "Configuring AIS-Catcher plugin viewer.",
                                 current_version=current, target_version=target)
                    viewer, change, helper = repair_ais_viewer(source, project, install_user)
                    service_restore, viewer = finish_ais_viewer(project, viewer, change, helper)
                    ok = viewer and viewer.get("state") in ("configured", "verified", "legacy") and service_restore.get("ok")
                    message = (viewer or {}).get("message", "AIS plugin viewer repair deferred.")
                    if service_restore.get("errors"):
                        message += " Receiver service restore requires attention."
                    write_status("success" if ok else "failed", message,
                                 current_version=current, target_version=target, installed_version=current,
                                 source_channel=branch, audio_setup_attempted=True,
                                 ais_plugin_viewer=viewer, service_restore=service_restore)
                    return 0 if ok else 1
                rws_needed = run([project / "venv/bin/python", "-c",
                                  'from core.update_manager import rws_repair_required; print("yes" if rws_repair_required() else "no")'],
                                 cwd=project, user=install_user, timeout=30, check=True).stdout.strip() == "yes"
                if rws_needed:
                    write_status("installing", "Repairing optional RWS data relay.",
                                 current_version=current, target_version=target)
                    rws = repair_optional_rws(source, project, install_user)
                    service_restore = restore_update_service_plan(project)
                    ok = rws.get("ok") and service_restore.get("ok")
                    message = rws["message"]
                    if service_restore.get("errors"):
                        message += " Receiver service restore requires attention."
                    write_status("success" if ok else "failed", message,
                                 current_version=current, target_version=target, installed_version=current,
                                 source_channel=branch, audio_setup_attempted=True,
                                 rws_relay=rws, service_restore=service_restore)
                    return 0 if ok else 1
                write_status("installing", "Completing audio processing and ISS SSTV decoder setup.",
                             current_version=current, target_version=target)
                if not prepare_audio_dependencies(source, project):
                    raise RuntimeError("Audio processing or ISS SSTV decoder setup failed; see /var/log/sdrcc-update.log and retry Complete audio setup.")
                service_restore = restore_update_service_plan(project)
                message = "Audio processing and ISS SSTV decoder dependencies are ready."
                if service_restore.get("errors"):
                    message += " Receiver service restore requires attention."
                write_status("success", message,
                             current_version=current, target_version=target,
                             installed_version=current, audio_setup_attempted=True,
                             service_restore=service_restore)
                return 0

            if comparison > 0:
                message = (
                    f"Installed version {current} is ahead of {branch} ({target}); "
                    "no downgrade was installed."
                )
                service_restore = restore_update_service_plan(project)
                write_status(
                    "up_to_date",
                    message,
                    current_version=current,
                    target_version=target,
                    source_commit=commit,
                    source_channel=branch,
                    service_restore=service_restore,
                )
                return 0

            write_status(
                "validating",
                f"Validating update {current} -> {target}.",
                current_version=current,
                target_version=target,
                source_commit=commit,
                source_channel=branch,
            )
            source_preflight(source, project, install_user)

            audio_setup_ok = prepare_audio_dependencies(source, project)

            write_status(
                "backing_up",
                f"Creating rollback backup for {current}.",
                current_version=current,
                target_version=target,
                source_commit=commit,
            )
            backup = backup_install(project, source, current, install_user, install_group)

            was_active = run(
                ["/usr/bin/systemctl", "is-active", "--quiet", "sdrcc.service"],
                timeout=10,
            ).returncode == 0
            run(["/usr/bin/systemctl", "stop", "sdrcc.service"], timeout=45, check=True)

            source_preflight(source, project, install_user)

            write_status(
                "installing",
                f"Installing SDRCC {target}.",
                current_version=current,
                target_version=target,
                source_commit=commit,
                backup=str(backup),
            )
            deploy_manifest(source, project, backup, install_user, install_group)
            install_privileged_helpers(source, install_user)
            ais_mobile_bridge = install_optional_ais_mobile_plugin(project, backup)
            latitude, longitude = home_position(project, install_user)
            selected=run([project / "venv/bin/python","-c",
                          'from core.features import feature_enabled; print("yes" if feature_enabled("adsb") else "no")'],
                         cwd=project, user=install_user, timeout=30, check=True)
            if selected.stdout.strip()=="yes":
                run(
                    ["/usr/local/sbin/sdrcc-sync-readsb-position", latitude, longitude],
                    timeout=60,
                    check=True,
                )
            elif selected.stdout.strip()!="no":
                raise RuntimeError("Could not verify ADS-B installation selection")

            compile_result = run(
                [
                    project / "venv/bin/python", "-m", "compileall", "-q",
                    project / "core", project / "dashboard",
                ],
                timeout=120,
                user=install_user,
            )
            if compile_result.returncode:
                raise RuntimeError("Python compilation failed after update")

            write_status(
                "restarting",
                f"Restarting SDRCC {target}.",
                current_version=current,
                target_version=target,
                source_commit=commit,
                source_channel=branch,
                backup=str(backup),
            )
            run(["/usr/bin/systemctl", "start", "sdrcc.service"], timeout=45, check=True)
            wait_dashboard()

            installed = (project / "VERSION").read_text(encoding="utf-8").strip()
            if installed != target:
                raise RuntimeError(f"Installed VERSION mismatch: expected {target}, got {installed}")

            mark_installed_channel(project, branch, install_user, install_group)
            retire_legacy_external_updater()
            viewer, change, helper = repair_ais_viewer(source, project, install_user)
            service_restore, viewer = finish_ais_viewer(project, viewer, change, helper)
            rws = repair_optional_rws(source, project, install_user)
            success_message = (
                f"SDRCC updated successfully to {target}."
                + ("" if audio_setup_ok else " Audio/SSTV dependency setup needs completion; use Complete audio setup.")
            )
            if service_restore.get("errors"):
                success_message += " Receiver service restore requires attention."
            if not ais_mobile_bridge.get("installed"):
                success_message += " Optional Mobile AIS map bridge is not installed; inspect update log."
            if viewer and viewer.get("state") == "blocked":
                success_message += " AIS plugin viewer needs attention; standard viewer retained."
            if not rws.get("ok"):
                success_message += " Optional RWS relay needs attention; inspect update log."


            write_status(
                "success",
                success_message,
                current_version=current,
                target_version=target,
                installed_version=installed,
                audio_setup_attempted=True,
                source_commit=commit,
                source_channel=branch,
                backup=str(backup),
                service_restore=service_restore,
                ais_mobile_bridge=ais_mobile_bridge,
                ais_plugin_viewer=viewer,
                rws_relay=rws,
            )
            log(f"Managed update completed via {branch}: {current} -> {target}")
            return 0

    except Exception as exc:
        message = str(exc)
        log(f"Managed update failed: {message}")
        if project is not None and was_active:
            try:
                run(["/usr/bin/systemctl", "start", "sdrcc.service"], timeout=45)
            except Exception:
                pass
        service_restore = (
            restore_update_service_plan(project)
            if project is not None
            else {"ok": True, "restored": False, "errors": []}
        )
        if service_restore.get("errors"):
            message += "; receiver service restore requires attention"
        write_status(
            "failed",
            message,
            current_version=current,
            target_version=target,
            backup=str(backup) if backup else None,
            service_restore=service_restore,
        )
        return 1


def update_unit_active() -> bool:
    return run(
        ["/usr/bin/systemctl", "is-active", "--quiet", UPDATE_UNIT + ".service"],
        timeout=10,
    ).returncode == 0


def launch() -> int:
    if update_unit_active():
        print(json.dumps({
            "ok": False,
            "message": "An SDRCC update is already running.",
        }))
        return 3

    result = run(
        [
            "/usr/bin/systemd-run", "--quiet", "--no-block", "--collect",
            f"--unit={UPDATE_UNIT}", "--property=Type=exec", str(SELF), "--worker",
        ],
        timeout=30,
    )
    if result.returncode:
        if update_unit_active():
            print(json.dumps({
                "ok": False,
                "message": "An SDRCC update is already running.",
            }))
            return 3
        write_status("failed", "Could not start the detached SDRCC update worker.")
        print(json.dumps({
            "ok": False,
            "message": (result.stderr or result.stdout or "systemd-run failed").strip(),
        }))
        return 1

    print(json.dumps({
        "ok": True,
        "message": "SDRCC update started. The dashboard will restart during installation.",
        "unit": UPDATE_UNIT + ".service",
    }))
    return 0


def main() -> int:
    if os.geteuid() != 0:
        print(json.dumps({"ok": False, "message": "Root rights required."}))
        return 1
    if len(sys.argv) == 1:
        return launch()
    if sys.argv[1:] == ["--worker"]:
        return worker()
    print(json.dumps({"ok": False, "message": "Unsupported arguments."}))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
