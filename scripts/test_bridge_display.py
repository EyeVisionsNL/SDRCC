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
        operator.get("/bridge/settings")
        with operator.session_transaction() as session:
            csrf = session["bridge_logout_token"]
        self.assertEqual(operator.post("/bridge/logout", data={"csrf":csrf}).status_code, 302)
        self.assertEqual(operator.post("/api/action").status_code, 401)


if __name__ == "__main__":
    unittest.main()
