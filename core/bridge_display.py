"""Optional operator authentication and read-only Remote Display.

Local configuration and camera state are outside the managed update manifest.
No receiver or mission execution authority is introduced.
"""
from __future__ import annotations

import argparse
import getpass
import json
import math
import os
import re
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
    "api_traffic_map_intelligence_zones", "api_traffic_map_all_ais_tracks", "api_traffic_map_highlights",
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
    result = {
        "center": [number(center[0], -180, 180), number(center[1], -85.051129, 85.051129)],
        "zoom": number(value.get("zoom"), 0, 24),
        "pitch": number(value.get("pitch"), 0, 85),
        "bearing": number(value.get("bearing"), -180, 180),
        "mode3d": value["mode3d"], "speaker": value["speaker"],
        "trackMinutes": minutes, "layers": {key: layers[key] for key in LAYERS},
    }
    # Optional extensions keep 0.80.77/78 stored views and older operator tabs
    # readable. No URL, HTML, or command is accepted from a publisher.
    # Ignore retired optional fields from saved views or older operator tabs.
    if "geography" in value:
        if type(value["geography"]) is not bool:
            raise ValueError("Invalid geography layer flag")
        result["geography"] = value["geography"]
    if "geographyLayers" in value:
        geo = value["geographyLayers"]
        if (not isinstance(geo, dict) or set(geo) != {"mapped", "learning", "learned"}
                or any(type(flag) is not bool for flag in geo.values())):
            raise ValueError("Invalid geography layer filters")
        result["geographyLayers"] = dict(geo)
    if "vesselLabels" in value:
        labels = value["vesselLabels"]
        if not isinstance(labels, dict) or set(labels) != {
                "mode", "atis", "fleet", "emergency", "selectedMmsi"}:
            raise ValueError("Invalid vessel labels")
        if labels["mode"] not in ("all", "selected", "off"):
            raise ValueError("Invalid vessel label mode")
        if any(type(labels[key]) is not bool for key in ("atis", "fleet", "emergency")):
            raise ValueError("Invalid vessel label flag")
        mmsi = labels["selectedMmsi"]
        if not isinstance(mmsi, str) or (mmsi and not re.fullmatch(r"[0-9]{9}", mmsi)):
            raise ValueError("Invalid selected vessel")
        result["vesselLabels"] = dict(labels)
    if "legend" in value:
        legend = value["legend"]
        if not isinstance(legend, dict) or set(legend) != {
                "open", "traffic", "colours", "scroll", "autoFocus", "focusZoom"}:
            raise ValueError("Invalid legend")
        for key in ("open", "traffic", "colours", "autoFocus"):
            if type(legend[key]) is not bool:
                raise ValueError("Invalid legend flag")
        if type(legend["focusZoom"]) is not int or not 11 <= legend["focusZoom"] <= 18:
            raise ValueError("Invalid focus zoom")
        result["legend"] = {**legend, "scroll": number(legend["scroll"], 0, 100000)}
    if "atis" in value:
        match = value["atis"]
        if match is None:
            result["atis"] = None
        else:
            if not isinstance(match, dict):
                raise ValueError("Invalid ATIS match")
            def string(key, maximum):
                val = match.get(key, "")
                if not isinstance(val, str) or len(val) > maximum:
                    raise ValueError("Invalid ATIS field")
                return val
            mmsi = string("mmsi", 9)
            code = string("atis_code", 10)
            event = string("event_id", 100)
            if not re.fullmatch(r"[0-9]{9}", mmsi) or not re.fullmatch(r"9[0-9]{9}", code) or not event:
                raise ValueError("Invalid ATIS identity")
            result["atis"] = {
                "mmsi": mmsi, "atis_code": code, "event_id": event,
                "latitude": number(match.get("latitude"), -90, 90),
                "longitude": number(match.get("longitude"), -180, 180),
                "expiresAt": number(match.get("expiresAt"), 0, 4102444800000),
                "shipname": string("shipname", 160), "imo": string("imo", 20),
                "eni": string("eni", 20),
            }
    return result


def read_config(root):
    path = root / CONFIG
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or not isinstance(data.get("password_hash"), str)
            or not data["password_hash"] or not isinstance(data.get("secret"), str)
            or len(data["secret"]) < 48 or type(data.get("secure_cookie")) is not bool
            or not isinstance(data.get("generation", ""), str)):
        raise RuntimeError("Invalid Remote Display configuration; repair locally")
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
    from werkzeug.security import check_password_hash, generate_password_hash

    root = Path(root)
    config = read_config(root)
    app.config["BRIDGE_DISPLAY_ENABLED"] = config is not None
    store = ViewStore(root / VIEW)
    login_lock = threading.Lock()
    config_lock = threading.RLock()
    last_attempt = {}
    # Persist the signing secret on first activation; a new generation
    # invalidates all older sessions without rotating Flask's live secret.
    # Older 0.80.77 configs and logins have the empty legacy generation.
    app.config.update(
        SECRET_KEY=config["secret"] if config else secrets.token_hex(32),
        SESSION_COOKIE_NAME="sdrcc_operator",
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=config["secure_cookie"] if config else False,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    )

    def authorized(active):
        return (active is not None and session.get("bridge_operator") is True
                and session.get("bridge_generation", "") == active.get("generation", ""))

    def local_setup():
        # No LAN visitor can claim an unrestricted station; check actual peer
        # and Host, not forwarded headers (including DNS rebinding protection).
        host = urlsplit("//" + request.host).hostname
        return (request.remote_addr in ("127.0.0.1", "::1")
                and host in ("127.0.0.1", "::1", "localhost"))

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
        active = config
        if active is None:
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
        if authorized(active):
            return None
        if safe and not request.path.startswith("/api/"):
            return redirect(url_for("bridge_login"))
        return jsonify({"ok": False, "error": "operator_login_required"}), 401

    @app.after_request
    def bridge_no_cache(response):
        if config is not None and request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            # The mobile shell embeds exactly these two same-origin operator
            # views. Keep login, desktop dashboard, public Bridge and all
            # other responses unframeable, including unauthenticated redirects.
            mobile_embed = (
                request.method in ("GET", "HEAD")
                and response.status_code == 200
                and authorized(config)
                and (
                    (request.endpoint == "index"
                     and request.args.get("mobile_intelligence") == "1")
                    or (request.endpoint == "traffic_map_lab"
                        and request.args.get("mobile") == "1"
                        and request.args.get("mode") == "3d")
                )
            )
            response.headers["X-Frame-Options"] = "SAMEORIGIN" if mobile_embed else "DENY"
            response.headers["Content-Security-Policy"] = (
                "frame-ancestors 'self'" if mobile_embed else "frame-ancestors 'none'"
            )
        return response

    @app.route("/bridge/login", methods=["GET", "POST"])
    def bridge_login():
        active = config
        if active is None:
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
            if len(password) <= 256 and check_password_hash(active["password_hash"], password):
                session.clear()
                session["bridge_operator"] = True
                session["bridge_generation"] = active.get("generation", "")
                session.permanent = True
                return redirect("/")
            error, status = "Incorrect operator password.", 401
        if "bridge_login_token" not in session:
            session["bridge_login_token"] = secrets.token_urlsafe(24)
        return render_template("bridge_display.html", page="login", enabled=True,
                               csrf=session["bridge_login_token"], error=error), status

    @app.route("/bridge/logout", methods=["POST"])
    def bridge_logout():
        if config is None:
            abort(404)
        token = session.get("bridge_logout_token")
        if not token or not secrets.compare_digest(token, request.form.get("csrf", "")):
            abort(403)
        session.clear()
        return redirect(url_for("bridge_login"))

    @app.route("/bridge/settings")
    def bridge_settings():
        return redirect("/#bridge-display")

    @app.route("/api/bridge/settings", methods=["GET", "POST"])
    def bridge_settings_api():
        nonlocal config

        def result(**extra):
            active = config
            editable = authorized(active) if active else local_setup()
            payload = {"ok": True, "enabled": active is not None,
                       "editable": editable, "following": store.snapshot()["following"]
                       if active else False, "viewer_path": "/bridge"}
            if editable:
                if "bridge_settings_token" not in session:
                    session["bridge_settings_token"] = secrets.token_urlsafe(24)
                payload["csrf"] = session["bridge_settings_token"]
                if active:
                    if "bridge_logout_token" not in session:
                        session["bridge_logout_token"] = secrets.token_urlsafe(24)
                    payload["logout_csrf"] = session["bridge_logout_token"]
            payload.update(extra)
            response = jsonify(payload)
            response.headers["Cache-Control"] = "no-store"
            return response

        if request.method == "GET":
            return result()
        if not same_origin():
            abort(403)
        if not request.is_json or (request.content_length or 0) > 8192:
            abort(400)
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            abort(400)
        with config_lock:
            active = config
            if (active and not authorized(active)) or (active is None and not local_setup()):
                abort(403)
            token, supplied = session.get("bridge_settings_token"), data.get("csrf")
            if not token or not isinstance(supplied, str) or not secrets.compare_digest(token, supplied):
                abort(403)
            action = data.get("action")
            if action not in ("enable", "disable", "password"):
                return jsonify(ok=False, error="Unknown action."), 400
            if (active is None and action != "enable") or (active and action == "enable"):
                return jsonify(ok=False, error="Remote Display status changed. Refresh and retry."), 409
            if active:
                current = data.get("current_password")
                if (not isinstance(current, str) or not 1 <= len(current) <= 256
                        or not check_password_hash(active["password_hash"], current)):
                    return jsonify(ok=False, error="Current operator password is incorrect."), 400
            if action == "disable":
                if data.get("confirm_disable") is not True:
                    return jsonify(ok=False, error="Confirm that operator access will be unrestricted."), 400
                (root / CONFIG).unlink(missing_ok=True)
                config = None
                app.config["BRIDGE_DISPLAY_ENABLED"] = False
                app.config["SESSION_COOKIE_SECURE"] = False
                session.clear()
                return result(reload=True)
            password = data.get("password")
            if (not isinstance(password, str) or not 14 <= len(password) <= 256
                    or password != data.get("confirm_password")):
                return jsonify(ok=False, error="New passwords must match and contain 14–256 characters."), 400
            next_config = {
                "password_hash": generate_password_hash(password),
                "secret": app.config["SECRET_KEY"],
                "secure_cookie": active["secure_cookie"] if active else request.is_secure,
                "generation": secrets.token_hex(24),
            }
            atomic_json(root / CONFIG, next_config)
            config = next_config
            app.config["BRIDGE_DISPLAY_ENABLED"] = True
            app.config["SESSION_COOKIE_SECURE"] = next_config["secure_cookie"]
            session.clear()
            return result(login_required=True)

    @app.route("/bridge")
    def bridge_view():
        if config is None:
            abort(404)
        return render_template("traffic_map_lab.html", asset_version=asset_version(),
                               bridge_view=True, bridge_enabled=True)

    @app.route("/api/bridge/state", methods=["GET", "POST"])
    def bridge_state():
        if config is None:
            abort(404)
        if request.method == "POST":
            if not authorized(config):
                abort(403)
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
    parser = argparse.ArgumentParser(description="Configure SDRCC Remote Display locally")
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
    print("Remote Display enabled locally. Restart sdrcc.service to apply.")


if __name__ == "__main__":
    main()
