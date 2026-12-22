"""Offline Bridge Display state and access boundary tests."""
import tempfile
import unittest
from pathlib import Path
from core import bridge_display as bridge

try:
    from flask import Flask
    from werkzeug.security import generate_password_hash
except ImportError:
    Flask = None


def view():
    return dict(center=[4.2, 51.9], zoom=14, pitch=62, bearing=-22,
                mode3d=True, speaker=False, trackMinutes=15,
                layers={key: True for key in bridge.LAYERS})


class BridgeStateTests(unittest.TestCase):
    def test_persistence_and_claim(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / bridge.VIEW
            store = bridge.ViewStore(path)
            self.assertIsNone(store.snapshot()["view"])
            self.assertTrue(store.publish("operator-123", True, view()))
            self.assertFalse(store.publish("operator-456", False, view()))
            self.assertTrue(store.snapshot()["following"])
            self.assertEqual(bridge.ViewStore(path).snapshot()["view"], view())
            restored = bridge.ViewStore(path)
            self.assertFalse(restored.snapshot()["following"])
            self.assertTrue(restored.publish("operator-123", False, view()))
            self.assertTrue(restored.snapshot()["following"])

    def test_legend_and_retained_atis_roundtrip(self):
        legend = dict(open=True, traffic=False, colours=True, scroll=240,
                      autoFocus=True, focusZoom=16)
        match = dict(mmsi="244555000", atis_code="9244555000", event_id="9244555000|test",
                     latitude=51.9, longitude=4.2, expiresAt=1790000000000,
                     shipname="Test vessel", imo="", eni="")
        extended = {**view(), "legend":legend, "atis":match}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / bridge.VIEW
            store = bridge.ViewStore(path)
            self.assertTrue(store.publish("operator-123", True, extended))
            self.assertEqual(bridge.ViewStore(path).snapshot()["view"], extended)
            self.assertTrue(store.publish("operator-123", False, {**extended, "atis":None}))
            self.assertIsNone(store.snapshot()["view"]["atis"])
        for bad in ({"legend":{**legend, "scroll":-1}}, {"legend":{**legend,"focusZoom":99}},
                    {"atis":{**match,"mmsi":"bad"}}, {"atis":{**match,"latitude":91}},
                    {"atis":{**match,"shipname":"x"*161}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                bridge.validate_view({**extended, **bad})
        self.assertEqual(bridge.validate_view(view()), view())

    def test_geography_layer_roundtrip_and_legacy_view(self):
        self.assertEqual(bridge.validate_view(view()),view())
        for flag in (True,False):
            extended={**view(),"geography":flag}
            self.assertEqual(bridge.validate_view(extended),extended)
        with self.assertRaises(ValueError):
            bridge.validate_view({**view(),"geography":"true"})
        self.assertIn("api_traffic_map_intelligence_zones",bridge.PUBLIC_READ)

    def test_geography_filters_roundtrip_and_validation(self):
        filters={"mapped":True,"learning":False,"learned":True}
        extended={**view(),"geography":True,"geographyLayers":filters}
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/bridge.VIEW
            self.assertTrue(bridge.ViewStore(path).publish("operator-123",True,extended))
            self.assertEqual(bridge.ViewStore(path).snapshot()["view"],extended)
        for bad in ({"mapped":True,"learning":0,"learned":True},{"mapped":True},
                    {**filters,"unexpected":True},None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                bridge.validate_view({**extended,"geographyLayers":bad})

    def test_vessel_labels_roundtrip_and_validation(self):
        labels = dict(mode="selected", atis=True, fleet=True, emergency=False,
                      selectedMmsi="244555000")
        extended = {**view(), "vesselLabels": labels}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / bridge.VIEW
            self.assertTrue(bridge.ViewStore(path).publish("operator-123", True, extended))
            self.assertEqual(bridge.ViewStore(path).snapshot()["view"], extended)
        for bad in ({"mode":"invalid"}, {"atis":1}, {"selectedMmsi":"bad"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                bridge.validate_view({**view(),"vesselLabels":{**labels,**bad}})
        self.assertEqual(bridge.validate_view(view()),view())

    def test_retired_building_flag_is_ignored(self):
        for flag in (True, False, "true"):
            self.assertEqual(bridge.validate_view({**view(), "nlBuildings": flag}), view())
        self.assertNotIn("api_traffic_map_nl_buildings", bridge.PUBLIC_READ)

    def test_reject_invalid_values(self):
        for bad in ({"zoom":999}, {"pitch":float("nan")}, {"layers":{}},
                    {"trackMinutes":0}, {"center":[999,0]}, {"mode3d":"yes"}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    bridge.validate_view({**view(), **bad})


@unittest.skipIf(Flask is None, "Run with SDRCC's Flask dependency installed")
class BridgeAccessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def app(self, enabled=True):
        if enabled:
            bridge.atomic_json(self.root / bridge.CONFIG,
                dict(password_hash=generate_password_hash("test-strong-password"),
                     secret="a"*64, secure_cookie=False))
        app = Flask(__name__, template_folder=str(
            Path(__file__).resolve().parent.parent / "dashboard/templates"))
        bridge.register(app, self.root, lambda: "test")
        app.add_url_rule("/", "index", lambda: "operator")
        app.add_url_rule("/map-lab", "traffic_map_lab", lambda: "operator map")
        app.add_url_rule("/api/status", "api_status", lambda: "health")
        app.add_url_rule("/api/action", "action", lambda: "changed", methods=["POST"])
        app.add_url_rule("/api/map-lab/traffic", "api_traffic_map_lab", lambda: "traffic")
        return app

    def test_default_off(self):
        client = self.app(False).test_client()
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(client.post("/api/action").status_code, 200)
        self.assertEqual(client.get("/bridge").status_code, 404)

    def test_viewer_deny_by_default(self):
        client = self.app().test_client()
        remote = {"REMOTE_ADDR": "192.168.10.20"}
        self.assertEqual(client.get("/bridge", environ_overrides=remote).status_code, 200)
        self.assertEqual(client.get("/api/map-lab/traffic", environ_overrides=remote).status_code, 200)
        self.assertEqual(client.get("/api/status", environ_overrides=remote).status_code, 401)
        self.assertEqual(client.get("/api/status").status_code, 200)
        self.assertEqual(client.get("/", environ_overrides=remote).status_code, 302)
        self.assertEqual(client.get("/bridge/settings", environ_overrides=remote).status_code, 302)
        self.assertEqual(client.post("/api/action", environ_overrides=remote).status_code, 401)
        self.assertEqual(client.post("/api/bridge/state", json={"view":view()}, environ_overrides=remote).status_code, 401)
        self.assertIsNone(client.get("/api/bridge/state").json["view"])

    def test_mobile_embeds_require_operator_and_same_origin(self):
        app = self.app()
        operator = self.login(app)
        anonymous = app.test_client()
        remote = {"REMOTE_ADDR": "192.168.10.20"}
        # These are the exact iframe URLs used by the existing mobile app.
        mobile = (Path(__file__).resolve().parents[1] /
                  "dashboard/static/mobile/index.html").read_text()
        urls = ("/map-lab?mode=3d&mobile=1", "/?mobile_intelligence=1")
        for url in urls:
            self.assertIn(url, mobile)
            with self.subTest(url=url):
                denied = anonymous.get(url, environ_overrides=remote)
                self.assertEqual(denied.status_code, 302)
                self.assertEqual(denied.headers["X-Frame-Options"], "DENY")
                self.assertEqual(denied.headers["Content-Security-Policy"], "frame-ancestors 'none'")
                allowed = operator.get(url, environ_overrides=remote,
                    headers={"Sec-Fetch-Site":"same-origin", "Sec-Fetch-Dest":"iframe"})
                self.assertEqual(allowed.status_code, 200)
                self.assertEqual(allowed.headers["X-Frame-Options"], "SAMEORIGIN")
                self.assertEqual(allowed.headers["Content-Security-Policy"], "frame-ancestors 'self'")
                self.assertEqual(allowed.headers["Cache-Control"], "no-store")
        for url in ("/", "/map-lab", "/map-lab?mobile=1",
                    "/map-lab?mode=2d&mobile=1", "/bridge",
                    "/bridge/login?mobile_intelligence=1", "/api/status?mobile_intelligence=1"):
            with self.subTest(protected=url):
                response = operator.get(url, environ_overrides=remote)
                self.assertEqual(response.headers["X-Frame-Options"], "DENY")
                self.assertEqual(response.headers["Content-Security-Policy"], "frame-ancestors 'none'")
        self.assertEqual(anonymous.post("/api/action", environ_overrides=remote).status_code, 401)
        self.assertEqual(operator.post("/api/action", headers={
            "Origin":"https://other.example", "Sec-Fetch-Site":"cross-site"}).status_code, 403)

    def test_login_publish_and_persistence(self):
        app = self.app()
        operator, viewer = app.test_client(), app.test_client()
        self.assertEqual(operator.get("/bridge/login").status_code, 200)
        with operator.session_transaction() as session:
            csrf = session["bridge_login_token"]
        self.assertEqual(operator.post("/bridge/login", data={"csrf":csrf,
            "password":"test-strong-password"}).status_code, 302)
        self.assertEqual(operator.get("/").status_code, 200)
        payload = {"publisher":"operator-123", "claim":True, "view":view()}
        self.assertEqual(operator.post("/api/bridge/state", json=payload,
            headers={"Origin":"https://evil.example"}).status_code, 403)
        self.assertEqual(operator.post("/api/bridge/state", json=payload).status_code, 200)
        self.assertEqual(viewer.get("/api/bridge/state").json["view"], view())
        self.assertTrue(viewer.get("/api/bridge/state").json["following"])
        payload.update(publisher="operator-456", claim=False)
        self.assertEqual(operator.post("/api/bridge/state", json=payload).status_code, 409)
        payload.update(claim=True, view={**view(), "zoom":999})
        self.assertEqual(operator.post("/api/bridge/state", json=payload).status_code, 400)
        self.assertEqual(bridge.ViewStore(self.root / bridge.VIEW).snapshot()["view"], view())
        self.assertEqual(viewer.post("/api/action").status_code, 401)
        operator.get("/api/bridge/settings")
        with operator.session_transaction() as session:
            csrf = session["bridge_logout_token"]
        self.assertEqual(operator.post("/bridge/logout", data={"csrf":csrf}).status_code, 302)
        self.assertEqual(operator.post("/api/action").status_code, 401)

    def login(self, app, password="test-strong-password"):
        operator = app.test_client()
        operator.get("/bridge/login")
        with operator.session_transaction() as session:
            csrf = session["bridge_login_token"]
        self.assertEqual(operator.post("/bridge/login", data={"csrf":csrf, "password":password}).status_code, 302)
        return operator

    def test_local_activation_only_and_csrf(self):
        app = self.app(False)
        client = app.test_client()
        remote = {"REMOTE_ADDR":"192.168.10.20"}
        local = client.get("/api/bridge/settings").json
        self.assertTrue(local["editable"])
        self.assertFalse(local["enabled"])
        self.assertFalse(client.get("/api/bridge/settings", environ_overrides=remote).json["editable"])
        payload = {"action":"enable", "password":"new-strong-password",
                   "confirm_password":"new-strong-password", "csrf":local["csrf"]}
        self.assertEqual(client.post("/api/bridge/settings", json=payload, environ_overrides=remote).status_code, 403)
        self.assertEqual(client.post("/api/bridge/settings", json=payload, base_url="http://not-local.example").status_code, 403)
        self.assertEqual(client.post("/api/bridge/settings", json={**payload,"csrf":"wrong"}).status_code, 403)
        self.assertEqual(client.post("/api/bridge/settings", json=payload, headers={"Origin":"http://evil.example"}).status_code, 403)
        saved = client.post("/api/bridge/settings", json=payload)
        self.assertEqual(saved.status_code, 200)
        self.assertTrue(saved.json["login_required"])
        self.assertTrue(app.config["BRIDGE_DISPLAY_ENABLED"])
        self.assertEqual(client.post("/api/action").status_code, 401)
        self.assertEqual(client.get("/api/bridge/settings").status_code, 401)
        self.assertEqual(client.get("/bridge").status_code, 200)
        self.assertTrue(bridge.read_config(self.root)["generation"])
        operator = self.login(app, "new-strong-password")
        self.assertEqual(operator.get("/").status_code, 200)
        self.assertEqual(self.login(self.app(False), "new-strong-password").get("/").status_code, 200)

    def test_password_change_revokes_old_sessions_and_disable_is_protected(self):
        app = self.app()
        operator = self.login(app)
        second = app.test_client()
        with second.session_transaction() as session:
            session["bridge_operator"] = True
        self.assertEqual(second.get("/").status_code, 200)
        local = operator.get("/api/bridge/settings").json
        payload = {"action":"password", "current_password":"test-strong-password",
                   "password":"rotated-strong-password", "confirm_password":"rotated-strong-password",
                   "csrf":local["csrf"]}
        self.assertEqual(operator.post("/api/bridge/settings", json={**payload,"current_password":"wrong"}).status_code, 400)
        response = operator.post("/api/bridge/settings", json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["login_required"])
        self.assertEqual(second.post("/api/action").status_code, 401)
        self.assertEqual(operator.post("/api/action").status_code, 401)
        self.assertEqual(app.test_client().post("/api/bridge/settings", json=payload).status_code, 401)
        app = self.app(False)
        operator = self.login(app, "rotated-strong-password")
        status = operator.get("/api/bridge/settings").json
        disable = {"action":"disable", "csrf":status["csrf"],
                   "current_password":"rotated-strong-password", "confirm_disable":True}
        self.assertEqual(operator.post("/api/bridge/settings", json={**disable,"confirm_disable":False}).status_code, 400)
        self.assertEqual(operator.post("/api/bridge/settings", json={**disable,"current_password":"wrong"}).status_code, 400)
        self.assertEqual(operator.post("/api/bridge/settings", json=disable).status_code, 200)
        self.assertFalse(app.config["BRIDGE_DISPLAY_ENABLED"])
        self.assertFalse((self.root / bridge.CONFIG).exists())
        self.assertEqual(app.test_client().get("/bridge").status_code, 404)
        self.assertEqual(app.test_client().post("/api/action").status_code, 200)


if __name__ == "__main__":
    unittest.main()
