"""Offline release-candidate checks with actual published 0.70.15 code."""
import getpass
import grp
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core import update_manager
from scripts.install import install_ais_mobile_plugin as ais

class MainUpgrade(unittest.TestCase):
    def test_exact_main_preflight_deploy_and_code_rollback(self):
        legacy_env = os.environ.get("SDRCC_LEGACY_MAIN")
        if not legacy_env:
            self.skipTest("Requires pinned main checkout supplied by release CI")
        legacy = Path(legacy_env).resolve()
        self.assertEqual((legacy / "VERSION").read_text().strip(), "0.70.15")
        revision = subprocess.check_output(["git", "-C", str(legacy), "rev-parse", "HEAD"], text=True).strip()
        self.assertEqual(revision, "d223a13e1fe1a1ad627d3e6378283bdc35fa0fc0")
        spec = importlib.util.spec_from_file_location("legacy_worker", legacy / "scripts/sdrcc_update.py")
        worker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(worker)
        manifest = json.loads((ROOT / "scripts/install/update_manifest.json").read_text())
        self.assertFalse(any(p.startswith(("config/", "data/", "docs/", ".github/")) for p in manifest))
        worker.verify_source_manifest(ROOT)
        user = getpass.getuser()
        group = grp.getgrgid(os.getgid()).gr_name

        def local_run(command, **kwargs):
            cmd = list(map(str, command))
            if cmd[0] == "/bin/chown":
                return subprocess.CompletedProcess(cmd, 0, "", "")
            # Only actual preflight Python subprocesses; never touch host services.
            self.assertTrue(cmd[0].endswith("/venv/bin/python"), cmd)
            return subprocess.run(cmd, cwd=kwargs.get("cwd"), env=kwargs.get("env"),
                timeout=kwargs.get("timeout"), text=True, capture_output=True,
                check=kwargs.get("check", False))

        for optional in (False, True):
            with self.subTest(optional=optional), tempfile.TemporaryDirectory() as temp:
                project = Path(temp) / "station"
                shutil.copytree(legacy, project, ignore=shutil.ignore_patterns(".git", "__pycache__"))
                (project / "venv/bin").mkdir(parents=True, exist_ok=True)
                (project / "venv/bin/python").symlink_to(sys.executable)
                features = project / "config/features.yaml"
                features.write_text("features:\n  ais: true\n  adsb: " + ("false" if optional else "true") +
                    "\n  satellite: " + ("false" if optional else "true") + "\n  traffic_voice: true\n")
                # Real old source, with optional absent files as allowed by preflight.
                if optional:
                    (project / "core/satellite_view.py").unlink(missing_ok=True)
                state = project / "data/state/receiver_manager.json"
                state.parent.mkdir(parents=True, exist_ok=True)
                state.write_text("{}\n")
                history = project / "data/reception-test-sentinel"
                history.write_bytes(b"existing history")
                config_before = {p.relative_to(project): p.read_bytes() for p in (project/"config").rglob("*") if p.is_file()}
                previous = {p: (project/p).read_bytes() for p in manifest if (project/p).is_file()}
                with patch.object(worker, "run", side_effect=local_run), patch.object(worker.os,"chown"):
                    worker.source_preflight(ROOT, project, user)
                    backup = worker.backup_install(project, ROOT, "0.70.15", user, group)
                    worker.deploy_manifest(ROOT, project, backup, user, group)
                for p, approved in manifest.items():
                    self.assertEqual((project/p).read_bytes(), (ROOT/p).read_bytes(), p)
                    if p != "scripts/install/update_manifest.json":
                        self.assertIn(hashlib.sha256((project/p).read_bytes()).hexdigest(), approved)
                self.assertEqual(history.read_bytes(), b"existing history")
                for path, content in config_before.items():
                    self.assertEqual((project/path).read_bytes(), content)
                # The actual copied rollback script; systemd commands mocked only.
                with patch.object(sys, "argv", [str(backup/"rollback_code.py"),str(project),str(backup)]), patch.object(subprocess,"run") as system:
                    runpy.run_path(str(backup/"rollback_code.py"),run_name="__main__")
                self.assertEqual(system.call_count,2)
                for path, content in previous.items():
                    self.assertEqual((project/path).read_bytes(),content,path)
                for path in set(manifest)-set(previous):
                    self.assertFalse((project/path).exists(),path)
                for path, content in config_before.items():
                    self.assertEqual((project/path).read_bytes(),content)
                self.assertEqual(history.read_bytes(),b"existing history")
                self.assertEqual((project/"VERSION").read_text().strip(),"0.70.15")

    def test_ais_binary_change_invalidates_cached_verification_without_moving_port(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"ais-plugin-viewer.json"
            first={"path":"/usr/local/bin/AIS-catcher","size":100,"mtime_ns":10}
            second={**first,"size":120,"mtime_ns":20}
            with patch.object(ais,"ais_binary_identity",return_value=first):
                ais.write_viewer_status("verified","OK",status_file=path,port=8121)
            with patch.object(update_manager,"AIS_VIEWER_STATUS_FILE",path):
                with patch.object(ais,"ais_binary_identity",return_value=first):
                    self.assertEqual(update_manager.ais_viewer_status()["state"],"verified")
                with patch.object(ais,"ais_binary_identity",return_value=second):
                    result=update_manager.ais_viewer_status()
                    self.assertEqual((result["state"],result["port"]),("pending",8121))
                with patch.object(ais,"ais_binary_identity",return_value=None):
                    self.assertEqual(update_manager.ais_viewer_status()["port"],8121)
                path.write_text(json.dumps({"state":"legacy","port":8119}))
                with patch.object(ais,"ais_binary_identity",return_value=second):
                    self.assertEqual(update_manager.ais_viewer_status()["state"],"pending")
                with patch.object(ais,"ais_binary_identity",return_value=second):
                    ais.write_viewer_status("legacy","OK",status_file=path)
                    self.assertEqual(update_manager.ais_viewer_status()["state"],"legacy")
                path.write_text(json.dumps({"state":"verified","port":9999}))
                self.assertEqual(update_manager.ais_viewer_status()["state"],"blocked")

if __name__ == "__main__":
    unittest.main(verbosity=2)
