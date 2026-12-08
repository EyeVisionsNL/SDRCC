"""Optional operator authentication and read-only Bridge Display.

Local configuration and camera state are outside the managed update manifest.
No receiver or mission execution authority is introduced.
"""
from __future__ import annotations

import argparse
import getpass
import json
import math
import os
import secrets
import tempfile
import threading
import time
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

CONFIG = Path("data/state/bridge_display_config.json")
VIEW = Path("data/state/bridge_display_view.json")
LAYERS = ("layer-ais", "layer-adsb", "layer-tracks", "show-names",
          "layer-station", "layer-vts", "layer-emergency", "layer-atis")
PUBLIC_READ = frozenset({
    "bridge_view", "bridge_state", "api_traffic_map_lab",
    "api_traffic_map_all_ais_tracks", "api_traffic_map_highlights",
    "api_traffic_map_vts_sectors", "api_traffic_map_rws",
    "api_traffic_voice_vessel_photo", "api_traffic_voice_rensen_driessen_photo",
})
PUBLIC_STATIC = frozenset({"js/traffic_map_lab.js", "js/traffic_map_rws.js"})


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".bridge-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def validate_view(value):
    """Allow only bounded camera and display preferences."""
    if not isinstance(value, dict):
        raise ValueError("Invalid view")

    def number(x, low, high):
        if type(x) not in (int, float) or not math.isfinite(x) or not low <= x <= high:
            raise ValueError("Invalid camera")
        return float(x)

    center, layers = value.get("center"), value.get("layers")
    if not isinstance(center, list) or len(center) != 2:
        raise ValueError("Invalid center")
    if not isinstance(layers, dict) or set(layers) != set(LAYERS):
        raise ValueError("Invalid layers")
    if any(type(x) is not bool for x in layers.values()):
        raise ValueError("Invalid layer flag")
    if type(value.get("mode3d")) is not bool or type(value.get("speaker")) is not bool:
        raise ValueError("Invalid display mode")
    minutes = value.get("trackMinutes")
    if type(minutes) is not int or not 1 <= minutes <= 60:
        raise ValueError("Invalid track duration")
    return {
        "center": [number(center[0], -180, 180), number(center[1], -85.051129, 85.051129)],
        "zoom": number(value.get("zoom"), 0, 24),
        "pitch": number(value.get("pitch"), 0, 85),
        "bearing": number(value.get("bearing"), -180, 180),
        "mode3d": value["mode3d"], "speaker": value["speaker"],
        "trackMinutes": minutes, "layers": {key: layers[key] for key in LAYERS},
    }


def read_config(root):
    path = root / CONFIG
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or not isinstance(data.get("password_hash"), str)
            or not data["password_hash"] or not isinstance(data.get("secret"), str)
            or len(data["secret"]) < 48 or type(data.get("secure_cookie")) is not bool):
        raise RuntimeError("Invalid Bridge Display configuration; repair locally")
    return data


class ViewStore:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.publisher = None
        self.last_seen = 0.0
        self.view = None
        try:
            self.view = validate_view(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError, OverflowError):
            pass

    def snapshot(self):
        with self.lock:
            return {"view": self.view, "following": bool(
                self.publisher and time.monotonic() - self.last_seen < 15)}

    def publish(self, publisher, claim, view):
        view = validate_view(view)
        if not isinstance(publisher, str) or not 8 <= len(publisher) <= 80:
            raise ValueError("Invalid publisher")
        if type(claim) is not bool:
            raise ValueError("Invalid claim")
        with self.lock:
            if self.publisher is not None and self.publisher != publisher and not claim:
                return False
            if self.view != view:
                atomic_json(self.path, view)
                self.view = view
            self.publisher = publisher
            self.last_seen = time.monotonic()
            return True


def register(app, root, asset_version):
    """One deny-by-default access gate, only when locally enabled."""
    from flask import abort, jsonify, redirect, render_template, request, session, url_for
    from werkzeug.security import check_password_hash

    root = Path(root)
    config = read_config(root)
    enabled = config is not None
    app.config["BRIDGE_DISPLAY_ENABLED"] = enabled
    store = ViewStore(root / VIEW)
    login_lock = threading.Lock()
    last_attempt = {}
    if enabled:
        app.config.update(
            SECRET_KEY=config["secret"], SESSION_COOKIE_NAME="sdrcc_operator",
            SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
            SESSION_COOKIE_SECURE=config["secure_cookie"],
            PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        )

    def same_origin():
        if request.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            return False
        origin = request.headers.get("Origin")
        if origin:
            parsed = urlsplit(origin)
            return parsed.scheme in ("https", "http") and parsed.netloc == request.host
        return True

    @app.before_request
    def bridge_access_gate():
        if not enabled:
            return None
        endpoint = request.endpoint
        safe = request.method in ("GET", "HEAD")
        # Managed installer/updater health check only, no general loopback bypass.
        if (safe and endpoint == "api_status" and
                request.remote_addr in ("127.0.0.1", "::1")):
            return None
        if not safe and not same_origin():
            abort(403)
        if endpoint == "bridge_login":
            return None
        if safe and (endpoint in PUBLIC_READ or (
                endpoint == "static" and
                (request.view_args or {}).get("filename") in PUBLIC_STATIC)):
            return None
        if session.get("bridge_operator") is True:
            return None
        if safe and not request.path.startswith("/api/"):
            return redirect(url_for("bridge_login"))
        return jsonify({"ok": False, "error": "operator_login_required"}), 401

    @app.after_request
    def bridge_no_cache(response):
        if enabled and request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.route("/bridge/login", methods=["GET", "POST"])
    def bridge_login():
        if not enabled:
            return redirect("/")
        error, status = "", 200
        if request.method == "POST":
            if (request.content_length or 0) > 8192:
                abort(413)
            token = session.get("bridge_login_token", "")
            if not token or not secrets.compare_digest(token, request.form.get("csrf", "")):
                abort(403)
            address, now = request.remote_addr or "unknown", time.monotonic()
            with login_lock:
                for key in list(last_attempt):
                    if now - last_attempt[key] > 60:
                        del last_attempt[key]
                if (now - last_attempt.get(address, -1000) < 2 or
                        (address not in last_attempt and len(last_attempt) >= 512)):
                    return "Please retry shortly.", 429
                last_attempt[address] = now
            password = request.form.get("password", "")
            if len(password) <= 256 and check_password_hash(config["password_hash"], password):
                session.clear()
                session["bridge_operator"] = True
                session.permanent = True
                return redirect("/")
            error, status = "Incorrect operator password.", 401
        if "bridge_login_token" not in session:
            session["bridge_login_token"] = secrets.token_urlsafe(24)
        return render_template("bridge_display.html", page="login", enabled=True,
                               csrf=session["bridge_login_token"], error=error), status

    @app.route("/bridge/logout", methods=["POST"])
    def bridge_logout():
        if not enabled:
            abort(404)
        token = session.get("bridge_logout_token")
        if not token or not secrets.compare_digest(token, request.form.get("csrf", "")):
            abort(403)
        session.clear()
        return redirect(url_for("bridge_login"))

    @app.route("/bridge/settings")
    def bridge_settings():
        csrf = ""
        if enabled:
            if "bridge_logout_token" not in session:
                session["bridge_logout_token"] = secrets.token_urlsafe(24)
            csrf = session["bridge_logout_token"]
        return render_template("bridge_display.html", page="settings", enabled=enabled,
                               csrf=csrf, error="")

    @app.route("/bridge")
    def bridge_view():
        if not enabled:
            abort(404)
        return render_template("traffic_map_lab.html", asset_version=asset_version(),
                               bridge_view=True, bridge_enabled=True)

    @app.route("/api/bridge/state", methods=["GET", "POST"])
    def bridge_state():
        if not enabled:
            abort(404)
        if request.method == "POST":
            if not request.is_json or (request.content_length or 0) > 8192:
                abort(400)
            data = request.get_json(silent=True)
            if not isinstance(data, dict):
                abort(400)
            try:
                accepted = store.publish(data.get("publisher"), data.get("claim"),
                                         data.get("view"))
            except (ValueError, TypeError, OverflowError):
                return jsonify({"ok": False, "error": "invalid_view"}), 400
            if not accepted:
                return jsonify({"ok": False, "error": "another_publisher"}), 409
        return jsonify({"ok": True, **store.snapshot()})


def main():
    from werkzeug.security import generate_password_hash
    parser = argparse.ArgumentParser(description="Configure SDRCC Bridge Display locally")
    parser.add_argument("action", choices=("enable", "disable", "status"))
    parser.add_argument("--secure-cookie", action="store_true",
                        help="Require HTTPS for the operator login cookie")
    args = parser.parse_args()
    path = Path(__file__).resolve().parent.parent / CONFIG
    if args.action == "status":
        print("Enabled" if path.exists() else "Disabled")
        return
    if args.action == "disable":
        path.unlink(missing_ok=True)
        print("Disabled. Restart sdrcc.service. Operator access will be unrestricted.")
        return
    password = getpass.getpass("New operator password (minimum 14 characters): ")
    if not 14 <= len(password) <= 256 or password != getpass.getpass("Repeat password: "):
        parser.error("Passwords must match and contain 14–256 characters")
    atomic_json(path, {"password_hash": generate_password_hash(password),
                       "secret": secrets.token_hex(32),
                       "secure_cookie": args.secure_cookie})
    print("Bridge Display enabled locally. Restart sdrcc.service to apply.")


if __name__ == "__main__":
    main()
