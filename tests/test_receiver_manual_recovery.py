"""Guarded one-receiver recovery must never erase an active owner or another RX."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import os
import sys
import subprocess

from core import receiver_manager


class AISConfigAccessTests(unittest.TestCase):
    def test_scoped_acl_and_unsafe_paths(self):
        from scripts import sdrcc_disable_ais_autostart as helper
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)/"ais"
            directory.mkdir()
            config=directory/"aiscatcher.json"
            config.write_text('{"password":"preserved"}')
            calls=[]
            def run(args, **kw):
                fd=kw["pass_fds"][0]
                self.assertEqual(args[-1], f"/proc/self/fd/{fd}")
                calls.append((args[2], Path(os.readlink(args[-1]))))
                self.assertTrue(kw["check"])
            helper.grant_config_access(1234,config=config,owners={os.getuid()},run=run)
            self.assertEqual(calls,[("u:1234:--x",directory),("u:1234:r--",config)])
            self.assertEqual(config.read_text(),'{"password":"preserved"}')
            self.assertRaises(ValueError,helper.grant_config_access,0,config=config,owners={os.getuid()},run=run)
            calls.clear()
            config.unlink()
            target=Path(tmp)/"outside"
            target.write_text("unchanged")
            config.symlink_to(target)
            with self.assertRaises(OSError):
                helper.grant_config_access(1234,config=config,owners={os.getuid()},run=run)
            config.unlink()
            os.link(target,config)
            with self.assertRaises(ValueError):
                helper.grant_config_access(1234,config=config,owners={os.getuid()},run=run)
            self.assertEqual(calls,[])
            self.assertEqual(target.read_text(),"unchanged")

    def test_access_mode_uses_only_service_account(self):
        from scripts import sdrcc_disable_ais_autostart as helper
        with patch.object(helper.os,"geteuid",return_value=0),patch.object(helper,"_run",return_value=subprocess.CompletedProcess([],0,"stationuser\n","")) as run,patch.object(helper.pwd,"getpwnam",return_value=SimpleNamespace(pw_uid=1234)) as account,patch.object(helper,"grant_config_access") as grant:
            self.assertTrue(helper.repair_config_access()["ok"])
            account.assert_called_once_with("stationuser")
            grant.assert_called_once_with(1234)
            self.assertEqual(run.call_args.args[0],["/usr/bin/systemctl","show","sdrcc.service","--property=User","--value"])
            with patch.object(sys,"argv",["helper","--repair-config-access","other"]),patch.object(helper,"disable_ais_autostart") as disable:
                self.assertEqual(helper.main(),1)
                disable.assert_not_called()
            self.assertEqual(grant.call_count,1)

    def test_stable_installer_and_existing_helper_deployment(self):
        root=Path(__file__).resolve().parents[1]
        provision=(root/"scripts/install/provision_external.sh").read_text()
        self.assertIn('AIS_TAG="v0.71"',provision)
        self.assertIn('AIS-catcher/v0.71/scripts/aiscatcher-install',provision)
        self.assertIn('sudo bash "$WORK/aiscatcher-install" --branch "$AIS_TAG"',provision)
        self.assertNotIn('sudo bash "$WORK/aiscatcher-install" -p',provision)
        self.assertIn('KEEP existing AIS-catcher',provision)
        install=(root/"install.sh").read_text()
        self.assertIn("librtlsdr-dev acl",install)
        self.assertIn("sdrcc-disable-ais-autostart --repair-config-access",install)
        update=(root/"scripts/sdrcc_update.py").read_text()
        self.assertIn('"scripts/sdrcc_disable_ais_autostart.py": "/usr/local/sbin/sdrcc-disable-ais-autostart"',update)

    def test_manager_only_repairs_on_permission_error(self):
        from core import receiver_authority
        from unittest.mock import MagicMock
        helper="/usr/local/sbin/sdrcc-disable-ais-autostart"
        run=MagicMock(return_value=subprocess.CompletedProcess([],0,"",""))
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"aiscatcher.json"
            with patch.object(receiver_authority,"AIS_CONFIG",path):
                self.assertIsNone(receiver_manager.repair_ais_config_read_access(run,helper))
                path.write_text("{}")
                self.assertIsNone(receiver_manager.repair_ais_config_read_access(run,helper))
                run.assert_not_called()
            path=MagicMock()
            path.open.side_effect=[PermissionError(),MagicMock()]
            with patch.object(receiver_authority,"AIS_CONFIG",path):
                self.assertEqual(receiver_manager.repair_ais_config_read_access(run,helper),"AIS configuration read access restored")
                self.assertEqual(run.call_args.args[0],["sudo","-n",helper,"--repair-config-access"])
            path.open.side_effect=PermissionError()
            run.return_value=subprocess.CompletedProcess([],1,"","ACL utility unavailable")
            with patch.object(receiver_authority,"AIS_CONFIG",path):
                self.assertIn("ACL utility unavailable",receiver_manager.repair_ais_config_read_access(run,helper))

    def test_real_acl_on_temporary_files_when_available(self):
        import shutil
        from scripts import sdrcc_disable_ais_autostart as helper
        if not shutil.which("setfacl") or not shutil.which("getfacl"):
            self.skipTest("ACL tools not installed on test host")
        uid=12345 if os.getuid()!=12345 else 12346
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)/"ais"
            directory.mkdir(mode=0o750)
            config=directory/"aiscatcher.json"
            config.write_text('{"password":"preserved"}')
            config.chmod(0o640)
            helper.grant_config_access(uid,config=config,owners={os.getuid()})
            acl=lambda path: subprocess.check_output(["getfacl","-cn",str(path)],text=True)
            self.assertIn(f"user:{uid}:--x",acl(directory))
            self.assertIn(f"user:{uid}:r--",acl(config))
            self.assertIn("other::---",acl(config))
            self.assertEqual(config.read_text(),'{"password":"preserved"}')
            replacement=directory/"new-config"
            replacement.write_text("{}")
            replacement.chmod(0o640)
            replacement.replace(config)
            self.assertNotIn(f"user:{uid}:",acl(config))
            helper.grant_config_access(uid,config=config,owners={os.getuid()})
            self.assertIn(f"user:{uid}:r--",acl(config))
            self.assertEqual(config.read_text(),"{}")


class OptionalDecoderTests(unittest.TestCase):
    def test_single_decoder_adapter_never_touches_omitted_config(self):
        from scripts import sdrcc_apply_receiver_roles as adapter
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)
            readsb=directory/"readsb"
            readsb.write_text('RECEIVER_OPTIONS="--device OLD"\n')
            ais=directory/"aiscatcher.json"
            with patch.object(adapter,"READSB_CONFIG",readsb),patch.object(adapter,"AIS_CONFIG",ais),patch.object(adapter,"BACKUP_ROOT",directory/"backup"),patch.object(adapter,"service_active",return_value=False),patch.object(adapter,"run",return_value=subprocess.CompletedProcess([],3,"inactive\n","")),patch.object(adapter,"read_ais_serial",side_effect=AssertionError("omitted AIS read")),patch.object(adapter,"write_ais_serial",side_effect=AssertionError("omitted AIS write")):
                result=adapter.apply("","NEW")
                self.assertTrue(result["ok"])
                self.assertEqual(adapter.read_readsb_serial(),"NEW")
                self.assertFalse(ais.exists())
                self.assertFalse((Path(result["backup"])/"aiscatcher.json").exists())
            with patch.object(adapter,"run",return_value=subprocess.CompletedProcess([],0,"active\n","")),patch.object(adapter,"read_readsb_serial",side_effect=AssertionError("must fail before configuration read")):
                with self.assertRaisesRegex(adapter.ApplyError,"not confirmed stopped"):
                    adapter.apply("","NEW")

    def test_disabled_roles_do_not_require_serials(self):
        from core import receiver_authority,features
        with patch.object(features,"feature_enabled",side_effect=lambda role:role!="adsb"),patch.object(receiver_authority,"_identity",return_value={"serial":"A"}):
            self.assertEqual(receiver_authority.service_serials({"ais":"sdr1","adsb":None}),("A",""))
        with patch.object(features,"feature_enabled",return_value=False):
            self.assertEqual(receiver_authority.service_serials({}),("",""))

    def test_external_check_without_selected_decoders(self):
        env={**os.environ,"SDRCC_FEATURE_AIS":"0","SDRCC_FEATURE_ADSB":"0","SDRCC_FEATURE_SATELLITE":"0","SDRCC_FEATURE_TRAFFIC_VOICE":"0"}
        root=Path(__file__).resolve().parents[1]
        result=subprocess.run(["bash",str(root/"scripts/install/provision_external.sh"),"--check"],env=env,capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertNotIn("MISS external",result.stdout)


class ReceiverManualRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.state_file = Path(self.tempdir.name) / "receiver_manager.json"
        self.patches = [
            patch.object(receiver_manager, "STATE_FILE", self.state_file),
            patch.object(receiver_manager, "get_device", side_effect=self.device),
            patch("core.device_manager.get_conflicting_services", return_value=["readsb.service"]),
            patch("core.receiver_hardware.scan", return_value={
                "ok": True, "ambiguous": False,
                "receivers": [{"serial": "24006572"}],
            }),
            patch("core.receiver_hardware.presence", return_value="PRESENT"),
            patch.object(receiver_manager.event_bus, "publish_receiver"),
        ]
        for helper in self.patches:
            helper.start()
            self.addCleanup(helper.stop)

    @staticmethod
    def device(receiver_id):
        if receiver_id in {"receiver02", "sdr2"}:
            return {
                "registry_id": "receiver02", "runtime_id": "sdr2",
                "serial": "24006572", "number": "RX02",
            }
        return None

    def write(self, document):
        self.state_file.write_text(json.dumps(document), encoding="utf-8")

    @staticmethod
    def stopped(_service):
        return {"active": False, "state": "failed"}

    def test_stale_owner_and_hardware_recovery_are_removed_only_from_rx02(self):
        self.write({
            "reservations": {
                "receiver02": {
                    "receiver_id": "receiver02", "mission_key": "old:weather",
                    "status": "ATTENTION", "handover": {"status": "ATTENTION", "services": []},
                },
                "receiver01": {
                    "receiver_id": "receiver01", "mission_key": "other:session",
                    "status": "RESERVED",
                },
            },
            "hardware_recovery": {
                "receiver02": {"status": "ACTION_REQUIRED", "services": ["readsb.service"]},
                "receiver01": {"status": "WAITING", "services": []},
            },
        })
        result = receiver_manager.recover_idle_receiver("receiver02", service_state=self.stopped)
        state = receiver_manager._load_state()
        self.assertTrue(result["ok"])
        self.assertTrue(result["released_stale_reservation"])
        self.assertTrue(result["cleared_hardware_recovery"])
        self.assertNotIn("receiver02", state["reservations"])
        self.assertNotIn("receiver02", state["hardware_recovery"])
        self.assertIn("receiver01", state["reservations"])
        self.assertIn("receiver01", state["hardware_recovery"])
        released = state["last_releases"]["receiver02"]
        self.assertEqual(released["handover"]["status"], "ABANDONED_OPERATOR_RECOVERY")

    def test_no_live_service_is_stopped_or_overwritten(self):
        self.write({"reservations": {
            "receiver02": {"receiver_id": "receiver02", "mission_key": "old:weather"}
        }})
        with self.assertRaisesRegex(RuntimeError, "not confirmed stopped"):
            receiver_manager.recover_idle_receiver(
                "sdr2", service_state=lambda _: {"active": True, "state": "active"}
            )
        self.assertIn("receiver02", receiver_manager._load_state()["reservations"])

    def test_missing_usb_refuses_to_clear_ownership(self):
        self.write({"hardware_recovery": {"receiver02": {"services": []}}})
        with patch("core.receiver_hardware.presence", return_value="MISSING"):
            with self.assertRaisesRegex(RuntimeError, "USB hardware missing"):
                receiver_manager.recover_idle_receiver("sdr2", service_state=self.stopped)
        self.assertIn("receiver02", receiver_manager._load_state()["hardware_recovery"])

    def test_pending_binding_transaction_is_not_overwritten(self):
        self.write({"binding_transaction": {"mapping": {"receiver02": "24006572"}},
                    "hardware_recovery": {"receiver02": {"services": []}}})
        with self.assertRaisesRegex(RuntimeError, "binding transaction"):
            receiver_manager.recover_idle_receiver("sdr2", service_state=self.stopped)
        self.assertIn("receiver02", receiver_manager._load_state()["hardware_recovery"])

    def test_manual_recovery_stops_only_confirmed_restart_loop(self):
        self.write({})
        state = {"active": False, "state": "activating", "sub_state": "auto-restart"}
        actions = []

        def action(operation, service):
            actions.append((operation, service))
            state.update(state="inactive", sub_state="dead")
            return True

        result = receiver_manager.recover_idle_receiver(
            "sdr2", service_state=lambda _: dict(state), service_action=action,
            wait_for_service=lambda *_: state["state"] == "inactive",
        )
        self.assertEqual(actions, [("stop", "readsb.service")])
        self.assertEqual(result["stopped_restart_loops"], ["readsb.service"])

    def test_manual_recovery_does_not_stop_loop_if_another_service_is_active(self):
        self.write({})
        def observe(service):
            if service == "readsb.service":
                return {"active": False, "state": "activating", "sub_state": "auto-restart"}
            return {"active": True, "state": "active"}
        with patch("core.device_manager.get_conflicting_services", return_value=["readsb.service", "voice.service"]):
            with patch.object(receiver_manager, "_result_ok") as action:
                with self.assertRaisesRegex(RuntimeError, "not confirmed stopped"):
                    receiver_manager.recover_idle_receiver(
                        "sdr2", service_state=observe, service_action=action, wait_for_service=lambda *_: True,
                    )
                action.assert_not_called()

    def _run_crash_worker(self, *, healthy=False, other_busy=False, reserved=False, idle=False, usb=False, reset_fails=False):
        self.write({})
        state = {"active": False, "state": "inactive" if idle else "activating",
                 "sub_state": "dead" if idle else "auto-restart", "restart_count": 3}
        actions = []
        logs = []

        def observe(service):
            if service == "readsb.service":
                return dict(state)
            return {"active": other_busy, "state": "active" if other_busy else "inactive"}

        def action(operation, service):
            actions.append((operation, service))
            if operation == "stop":
                state.update(active=False, state="inactive", sub_state="dead")
            elif healthy:
                state.update(active=True, state="active", sub_state="running")
            else:
                state.update(active=False, state="activating", sub_state="auto-restart")
            return True

        with patch.object(receiver_manager, "_crash_budgets", {}), \
             patch.object(receiver_manager, "get_assigned_device", side_effect=lambda plugin: self.device("sdr2") if plugin == "adsb" else None), \
             patch.object(receiver_manager, "hardware_ready", return_value=True), \
             patch.object(receiver_manager, "service_action_block", return_value={"reason": "reserved"} if reserved else None), \
             patch("core.device_manager.get_conflicting_services", return_value=["readsb.service", "voice.service"]):
            kwargs = dict(service_state=observe, service_action=action,
                          wait_for_service=lambda _, expected, __: state["state"] == expected,
                          verify=lambda _: {"healthy": healthy}, observe=lambda _: {"healthy": healthy},
                          log=logs.append)
            if usb:
                def reset(device):
                    self.assertEqual(device["serial"], "24006572")
                    self.assertEqual(state["state"], "inactive")
                    actions.append(("usb-reset", device["serial"]))
                    if reset_fails:
                        raise RuntimeError("test failure")
                    return "USB reset OK"
                kwargs["usb_reset"] = reset
            receiver_manager.recover_crashed_services(**kwargs)
            receiver_manager.recover_crashed_services(**kwargs)
            exhausted = receiver_manager.crash_recovery_exhausted("readsb.service")
        return actions, exhausted, logs

    def test_confirmed_stall_restart_respects_authority_and_verifies_new_runtime(self):
        self.write({})
        candidate={"id":"episode","window_start_epoch":940,"window_end_epoch":1000}
        for mode in ("success","reserved","conflict","idle","missing","unverified","positive","old","not_claimed","update","failed"):
            with self.subTest(mode=mode):
                actions=[]; logs=[]; claims=[]
                state={"active":mode!="idle","state":"inactive" if mode=="idle" else "active",
                       "sub_state":"running","main_pid":10,"started_epoch":700,"active_age_seconds":300}
                def service_state(service):
                    if service=="readsb.service":
                        return dict(state)
                    return {"active":mode=="conflict","state":"active" if mode=="conflict" else "inactive"}
                def action(op,service):
                    actions.append((op,service))
                    state.update(main_pid=11,started_epoch=1001)
                    return mode!="failed"
                def claim(ident):
                    claims.append(ident)
                    return mode!="not_claimed"
                with patch.object(receiver_manager,"_crash_budgets",{}),patch.object(receiver_manager,"get_assigned_device",return_value=self.device("sdr2")),patch.object(receiver_manager,"hardware_ready",return_value=mode!="missing"),patch.object(receiver_manager,"service_action_block",return_value={"reason":"reserved"} if mode=="reserved" else None),patch("core.device_manager.get_conflicting_services",return_value=["readsb.service","voice.service"]):
                    result=receiver_manager.recover_confirmed_adsb_stall(candidate,service_state=service_state,service_action=action,
                        observe=lambda _:{"runtime_verified":mode!="unverified"},
                        verify=lambda _:{"healthy":True,"runtime_verified":True,"metrics":{"runtime_files_fresh":True,"samples_processed":100}},
                        read_window=lambda:{"status":"ok","start_epoch":600 if mode=="old" else 940,"end_epoch":1000,
                                            "samples_processed":10 if mode=="positive" else 0,"messages":0},
                        claim=claim,log=logs.append,allowed=lambda:mode!="update")
                if mode in ("success","failed"):
                    self.assertEqual(actions,[("restart","readsb.service")])
                    self.assertEqual(claims,["episode"])
                    self.assertEqual(result,mode=="success")
                    self.assertIn("attempt 1/1",logs[0])
                    self.assertIn("runtime verified" if mode=="success" else "not verified",logs[-1])
                else:
                    self.assertFalse(result)
                    self.assertEqual(actions,[])

    def test_confirmed_ais_stall_uses_shared_guard_and_verifies_native_input(self):
        self.write({})
        sample={"status":"ok","main_pid":10,"started_epoch":700,"engine_started_epoch":710,
                "observed_epoch":1000,"raw_bytes":2000,"messages":10,"source":"native","streaming":True}
        candidate={"id":"episode","window_start_epoch":940,"window_end_epoch":1000,"input_sample":sample}
        for mode in ("success","reserved","conflict","idle","unverified","advancing","missing","changed_pid","update","not_claimed","failed_verify"):
            with self.subTest(mode=mode):
                actions=[];logs=[]
                state={"active":mode!="idle","state":"active" if mode!="idle" else "inactive",
                       "sub_state":"running","main_pid":11 if mode=="changed_pid" else 10,"started_epoch":700,"active_age_seconds":300}
                def service_state(service):
                    return dict(state) if service=="ais-catcher.service" else {"active":mode=="conflict","state":"active" if mode=="conflict" else "inactive"}
                def action(op,service):
                    actions.append((op,service))
                    state.update(main_pid=12,started_epoch=1001)
                    return True
                def read():
                    if actions:
                        return dict(sample,main_pid=12,started_epoch=1001,engine_started_epoch=1002,raw_bytes=0 if mode=="failed_verify" else 100)
                    return dict(sample,status="unavailable" if mode=="missing" else "ok",
                                raw_bytes=2001 if mode=="advancing" else 2000)
                with patch.object(receiver_manager,"_crash_budgets",{}),patch.object(receiver_manager,"get_assigned_device",return_value=self.device("sdr2")),patch.object(receiver_manager,"hardware_ready",return_value=True),patch.object(receiver_manager,"service_action_block",return_value={"reason":"reserved"} if mode=="reserved" else None),patch("core.device_manager.get_conflicting_services",return_value=["ais-catcher.service","voice.service"]):
                    result=receiver_manager.recover_confirmed_ais_stall(candidate,service_state=service_state,service_action=action,
                        observe=lambda _ :{"runtime_verified":mode!="unverified"},verify=lambda _ :{"healthy":True,"runtime_verified":True},
                        read_window=read,claim=lambda _:mode!="not_claimed",log=logs.append,allowed=lambda:mode!="update")
                if mode in ("success","failed_verify"):
                    self.assertEqual(actions,[("restart","ais-catcher.service")])
                    self.assertEqual(result,mode=="success")
                    self.assertIn("attempt 1/1",logs[0])
                else:
                    self.assertFalse(result)
                    self.assertEqual(actions,[])

    def test_auto_recovery_restores_only_assigned_receiver(self):
        actions, exhausted, logs = self._run_crash_worker(healthy=True)
        self.assertEqual(actions, [("stop", "readsb.service"), ("start", "readsb.service")])
        self.assertFalse(exhausted)
        self.assertTrue(any("runtime verified" in item for item in logs))

    def test_auto_recovery_stops_after_two_unsuccessful_attempts(self):
        actions, exhausted, logs = self._run_crash_worker()
        self.assertEqual(actions, [
            ("stop", "readsb.service"), ("start", "readsb.service"),
            ("stop", "readsb.service"), ("start", "readsb.service"),
            ("stop", "readsb.service"),
        ])
        self.assertTrue(exhausted)
        self.assertTrue(any("retry budget exhausted" in item for item in logs))

    def test_auto_recovery_respects_other_services_reservation_and_manual_stop(self):
        for args in ({"other_busy": True}, {"reserved": True}, {"idle": True}):
            with self.subTest(args=args):
                actions, exhausted, _ = self._run_crash_worker(**args)
                self.assertEqual(actions, [])
                self.assertFalse(exhausted)

    def test_usb_auto_recovery_is_ordered_and_bounded(self):
        actions, exhausted, logs = self._run_crash_worker(usb=True, healthy=True)
        self.assertEqual(actions, [("stop", "readsb.service"), ("usb-reset", "24006572"), ("start", "readsb.service")])
        self.assertFalse(exhausted)
        actions, exhausted, logs = self._run_crash_worker(usb=True, reset_fails=True)
        self.assertEqual(actions.count(("usb-reset", "24006572")), 2)
        self.assertNotIn(("start", "readsb.service"), actions)
        self.assertTrue(exhausted)
        for args in ({"other_busy": True}, {"reserved": True}, {"idle": True}):
            self.assertEqual(self._run_crash_worker(usb=True, **args)[0], [])

    def test_manual_usb_reset_only_idle_receiver(self):
        self.write({})
        calls = []
        result = receiver_manager.recover_idle_receiver(
            "sdr2", service_state=self.stopped,
            usb_reset=lambda device: calls.append(device["serial"]) or "USB reset OK",
        )
        self.assertEqual(calls, ["24006572"])
        self.assertEqual(result["usb_reset"], "USB reset OK")
        with self.assertRaisesRegex(RuntimeError, "not confirmed stopped"):
            receiver_manager.recover_idle_receiver(
                "sdr2", service_state=lambda _: {"active": True, "state": "active"},
                usb_reset=lambda device: self.fail("live receiver reset"),
            )

    def test_failed_manual_usb_reset_preserves_recovery_evidence(self):
        self.write({"hardware_recovery": {"receiver02": {"services": ["readsb.service"]}}})
        def fail(device):
            raise RuntimeError("USB reset failed")
        with self.assertRaisesRegex(RuntimeError, "USB reset failed"):
            receiver_manager.recover_idle_receiver("sdr2", service_state=self.stopped, usb_reset=fail)
        self.assertIn("receiver02", receiver_manager._load_state()["hardware_recovery"])

    def test_idle_receiver_recovery_is_idempotent(self):
        self.write({})
        first = receiver_manager.recover_idle_receiver("sdr2", service_state=self.stopped)
        second = receiver_manager.recover_idle_receiver("sdr2", service_state=self.stopped)
        self.assertTrue(first["ok"] and second["ok"])
        self.assertFalse(second["released_stale_reservation"])
        self.assertFalse(second["cleared_hardware_recovery"])


if __name__ == "__main__":
    unittest.main()
