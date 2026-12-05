"""Updater must distinguish an empty hardware observation from a live recovery intent."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from core import receiver_manager

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "scripts/install/check_update.py"


class SourcePreflightTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.source = root / "source"
        self.project = root / "installed"
        (self.source / "scripts/install").mkdir(parents=True)
        self.project.mkdir()
        (self.source / "VERSION").write_text("0.70.9\\n")
        digest = hashlib.sha256((self.source / "VERSION").read_bytes()).hexdigest()
        (self.source / "scripts/install/update_manifest.json").write_text(
            json.dumps({"VERSION": [digest]})
        )
        self.state = self.project / "data/state/receiver_manager.json"
        self.state.parent.mkdir(parents=True)

    def check(self, state=None):
        if state is not None:
            self.state.write_text(json.dumps(state))
        return subprocess.run(
            [sys.executable, str(CHECK), str(self.source), str(self.project)],
            capture_output=True, text=True, timeout=10, check=False,
        )

    def test_empty_hardware_recovery_waiting_does_not_block(self):
        result = self.check({"hardware_recovery": {
            "receiver02": {"services": [], "status": "WAITING", "runtime_generation": "old"}
        }})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PASS:", result.stdout)

    def test_real_service_recovery_remains_blocked(self):
        result = self.check({"hardware_recovery": {
            "receiver02": {"services": ["readsb.service"], "status": "WAITING"}
        }})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("hardware_recovery: receiver02", result.stderr)

    def test_action_required_recovery_even_empty_stays_blocked(self):
        result = self.check({"hardware_recovery": {
            "receiver02": {"services": [], "status": "ACTION_REQUIRED"}
        }})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("hardware_recovery", result.stderr)

    def test_invalid_recovery_record_fails_closed(self):
        result = self.check({"hardware_recovery": {
            "receiver02": {"services": "invalid", "status": "WAITING"}
        }})
        self.assertNotEqual(result.returncode, 0)

    def test_receiver_reservation_cannot_be_bypassed(self):
        result = self.check({"reservations": {
            "receiver02": {"mission_key": "weather"}
        }, "hardware_recovery": {
            "receiver02": {"services": [], "status": "WAITING"}
        }})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("reservations", result.stderr)

    def test_pending_binding_transaction_cannot_be_bypassed(self):
        result = self.check({"binding_transaction": {"mapping": {"receiver02": "NEW"}}})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("binding_transaction", result.stderr)

    def test_locally_modified_source_remains_blocked(self):
        (self.project / "VERSION").write_text("tampered\\n")
        result = self.check({})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("locally modified source VERSION", result.stderr)


class HardwareTickTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / "receiver_manager.json"
        self.previous = receiver_manager._previous_active
        self.addCleanup(setattr, receiver_manager, "_previous_active", self.previous)
        receiver_manager._previous_active = {}

    def tick_missing(self):
        with (
            patch.object(receiver_manager, "STATE_FILE", self.state),
            patch("core.receiver_hardware.scan", return_value={"ok": True, "ambiguous": False, "receivers": [], "error": ""}),
            patch.object(receiver_manager, "get_devices", return_value=[
                {"registry_id": "receiver02", "presence": "MISSING"}
            ]),
            patch.object(receiver_manager, "get_device", return_value={"registry_id": "receiver02", "present": False}),
            patch("core.device_manager.get_conflicting_services", return_value=["readsb.service"]),
            patch.object(receiver_manager, "bind_hardware", return_value={"ok": True}),
        ):
            receiver_manager.hardware_tick(
                service_state=lambda _: {"state": "inactive", "active": False},
                service_action=lambda *_: True,
                wait_for_service=lambda *_: True,
                stop_receiver=lambda *_: None,
                privileged_apply=lambda *_: {"ok": True},
            )
            return receiver_manager._load_state()

    def test_missing_usb_does_not_create_empty_recovery(self):
        state = self.tick_missing()
        self.assertFalse(state.get("hardware_recovery"))

    def test_previous_empty_recovery_is_cleared_during_tick(self):
        self.state.write_text(json.dumps({"hardware_recovery": {
            "receiver02": {"status": "WAITING", "services": []}
        }}))
        state = self.tick_missing()
        self.assertFalse(state.get("hardware_recovery"))

    def test_missing_usb_with_previous_live_service_retains_intent(self):
        receiver_manager._previous_active = {"receiver02": ["readsb.service"]}
        state = self.tick_missing()
        self.assertEqual(
            state["hardware_recovery"]["receiver02"]["services"], ["readsb.service"]
        )

    def test_dashboard_gate_matches_source_preflight_semantics(self):
        self.assertFalse(receiver_manager.has_pending_hardware_recovery({
            "receiver02": {"services": [], "status": "WAITING"}
        }))
        self.assertTrue(receiver_manager.has_pending_hardware_recovery({
            "receiver02": {"services": ["readsb.service"], "status": "WAITING"}
        }))
        self.assertTrue(receiver_manager.has_pending_hardware_recovery({
            "receiver02": {"services": [], "status": "ACTION_REQUIRED"}
        }))


class AISPluginViewerTests(unittest.TestCase):
    def setUp(self):
        import runpy
        self.helper = runpy.run_path(str(ROOT/"scripts/install/install_ais_mobile_plugin.py"))
        self.plan = self.helper["viewer_config_plan"]

    def test_additive_migration_and_idempotence(self):
        config={"control":{"viewer":{"plugin_dir":"/custom/plugins","about":"/custom/about","share_loc":False,
                                     "plugin":"/custom/example.pjs","context":"existing"}},
                "receiver":[{"serial":"abc"}],"output":[{"host":"private"}],
                "tracking":{"track_time":3600},"services":[{"port":8200,"keys":[{"name":"existing"}]}]}
        updated,changed=self.plan(config)
        self.assertTrue(changed)
        self.assertEqual({k:v for k,v in updated.items() if k!="services"},{k:v for k,v in config.items() if k!="services"})
        self.assertEqual(updated["services"][:-1],config["services"])
        entry=updated["services"][-1]
        self.assertEqual(entry["port"],8120)
        self.assertIn("/custom/plugins",entry["plugin_dir"])
        self.assertIn("/etc/AIS-catcher/plugins",entry["plugin_dir"])
        self.assertEqual(entry["plugin"],"/custom/example.pjs")
        self.assertFalse(entry["share_loc"])
        self.assertTrue(entry["ui"] and entry["replay"])
        self.assertFalse(entry["system"] or entry["api"] or entry["mcp"])
        self.assertNotIn("keys",entry)
        self.assertEqual(self.plan(updated),(updated,False))
        self.assertEqual(len(config["services"]),1)

    def test_collision_and_main_schema(self):
        for config in ({"control":{},"services":[{"port":"8120"}]},
                       {"control":{},"server":{"port":8120}},
                       {"control":{"viewer":{"tls":{"cert":"test"}}}}):
            with self.assertRaises(ValueError):
                self.plan(config)
        config={"control":{},"services":[{"main":True,"plugin_dir":"/etc/AIS-catcher/plugins","replay":True}]}
        result,changed=self.plan(config)
        self.assertTrue(changed)
        self.assertEqual(result["services"][0],config["services"][0])
        self.assertEqual(result["services"][1]["plugin_dir"],"/etc/AIS-catcher/plugins")

    def test_dynamic_port_selection_and_reuse(self):
        select=self.helper["select_viewer_port"]
        namespace=select.__globals__
        config={"control":{},"services":[{"port":8121,"active":False}],
                "server":{"port":"8122"}}
        with patch.dict(namespace, {"port_free":lambda port: port!=8120}):
            port=select(config)
            self.assertEqual(port,8123)
            updated,changed=self.plan(config,port=port)
            self.assertTrue(changed)
            self.assertEqual(updated["services"][:-1],config["services"])
            self.assertEqual(updated["server"],config["server"])
            self.assertEqual(updated["services"][-1]["port"],8123)
        with patch.dict(namespace, {"port_free":lambda port:True}):
            self.assertEqual(select(updated),8123)
            self.assertEqual(self.plan(updated,port=8123),(updated,False))
            with self.assertRaises(ValueError):
                self.plan(updated,port=8120)
        with patch.dict(namespace, {"port_free":lambda port:port!=8123}):
            with self.assertRaisesRegex(ValueError,"Existing SDRCC viewer port 8123"):
                select(updated)
        with patch.dict(namespace, {"port_free":lambda port:False}):
            with self.assertRaisesRegex(ValueError,"No free"):
                select(config)

    def test_selected_port_persistence_and_verification(self):
        from io import BytesIO
        from types import SimpleNamespace
        from core import update_manager
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"aiscatcher.json"; status=Path(temp)/"status.json"
            path.write_text('{"control":{}}')
            namespace=self.helper["configure_viewer"].__globals__
            with patch.dict(namespace, {"port_free":lambda port:port!=8120}):
                result,change=self.helper["configure_viewer"](config=path,status_file=status,check_runtime=False)
            self.assertEqual(result["port"],8121)
            self.assertIsNotNone(change)
            self.assertEqual(json.loads(path.read_text())["services"][0]["port"],8121)
            calls=[]
            def fetch(url,timeout):
                calls.append(url)
                return BytesIO(b"SDRCC-ATIS-MOBILE-BRIDGE sdrccReplayMmsi" if url.endswith("plugins.js") else b'{"oldest":123}')
            with patch("urllib.request.build_opener",return_value=SimpleNamespace(open=fetch)):
                verified=self.helper["verify_viewer"](status_file=status)
            self.assertEqual(verified["state"],"verified")
            self.assertEqual(verified["port"],8121)
            self.assertTrue(all(url.startswith("http://127.0.0.1:8121/") for url in calls))
            with patch.object(update_manager,"AIS_VIEWER_STATUS_FILE",status):
                self.assertEqual(update_manager.ais_viewer_status()["port"],8121)
                status.write_text('{"state":"verified","port":9999}')
                self.assertEqual(update_manager.ais_viewer_status()["state"],"blocked")
                self.assertEqual(update_manager.ais_viewer_status()["port"],8119)

    def test_file_backup_and_rollback(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"aiscatcher.json"; status=Path(temp)/"status.json"
            original=b'{"control":{},"receiver":[{"serial":"secret"}]}'
            path.write_bytes(original);path.chmod(0o640)
            namespace=self.helper["configure_viewer"].__globals__
            with patch.dict(namespace, {"port_free":lambda port:True}):
                result,change=self.helper["configure_viewer"](config=path,status_file=status,check_runtime=False)
                self.assertEqual(result["port"],8120)
                self.assertIsNotNone(change)
                backups=list((Path(temp)/"ais-viewer-backups").glob("*.json"))
                self.assertEqual(len(backups),1)
                self.assertEqual(backups[0].read_bytes(),original)
                self.assertEqual(backups[0].stat().st_mode & 0o777,0o600)
                self.assertEqual(path.stat().st_mode & 0o777,0o640)
                self.helper["rollback_viewer"](change,config=path,status_file=status)
                self.assertEqual(path.read_bytes(),original)
                self.assertEqual(json.loads(status.read_text())["port"],8119)
            with patch.dict(namespace, {"port_free":lambda port:False}):
                result,change=self.helper["configure_viewer"](config=path,status_file=status,check_runtime=False)
                self.assertEqual(result["state"],"blocked")
                self.assertIsNone(change)
                self.assertEqual(path.read_bytes(),original)


class RWSRelayOriginTests(unittest.TestCase):
    def setUp(self):
        import runpy
        self.helper = runpy.run_path(str(ROOT/"scripts/install/repair_rws_relay.py"))

    def test_only_selected_port_and_legacy_allowed(self):
        from io import BytesIO
        from types import SimpleNamespace
        import os
        class StatusFile(BytesIO):
            def fileno(self):
                return 5
        ns={"os":os,"json":json,"PORT":8120}
        exec(self.helper["ORIGIN_FUNCTION"],ns)
        for payload,owner,mode,expected in (
            ({"state":"verified","port":8121},0,0o100644,{8119,8121}),
            ({"state":"configured","port":8129},0,0o100644,{8119,8129}),
            ({"state":"blocked","port":8121},0,0o100644,{8119}),
            ({"state":"verified","port":8120},0,0o100644,{8119}),
            ({"state":"verified","port":9999},0,0o100644,{8119}),
            ({"state":"verified","port":8121},1000,0o100644,{8119}),
            ({"state":"verified","port":8121},0,0o100666,{8119}),
        ):
            with patch("builtins.open",return_value=StatusFile(json.dumps(payload).encode())), \
                 patch("os.fstat",return_value=SimpleNamespace(st_uid=owner,st_mode=mode)):
                self.assertEqual(ns["allowed_viewer_ports"](),expected)
        with patch("builtins.open",side_effect=FileNotFoundError):
            self.assertEqual(ns["allowed_viewer_ports"](),{8119})

    def test_unknown_relay_not_patched(self):
        with self.assertRaisesRegex(ValueError,"Unrecognized"):
            self.helper["patch_source"](b"foreign relay")

    def test_local_preflight_selected_port(self):
        from types import SimpleNamespace
        from io import BytesIO
        calls=[]
        class Response(BytesIO):
            status=204
            headers={"Access-Control-Allow-Origin":"http://127.0.0.1:8121"}
        def fetch(request,timeout):
            calls.append(request)
            return Response()
        with patch("urllib.request.build_opener",return_value=SimpleNamespace(open=fetch)):
            self.assertTrue(self.helper["verify"](8121))
        self.assertEqual(calls[0].get_method(),"OPTIONS")
        self.assertEqual(calls[0].get_header("Origin"),"http://127.0.0.1:8121")
        self.assertTrue(calls[0].full_url.startswith("http://127.0.0.1:8120/"))


if __name__ == "__main__":
    unittest.main()
