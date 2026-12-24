"""Regression tests: shared gain policy, real loopback transport, no hardware."""
import ast
from datetime import datetime, timezone
import json
from pathlib import Path
import socket
import struct
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from core import weather_live_gain as weather
from core.satellite_live_gain import LiveGainPolicy

class DecoderGuardTests(unittest.TestCase):
    def test_unknown_stale_and_syncing_are_protected(self):
        guard = weather.DecoderGuard()
        self.assertTrue(guard.protected(0))
        guard.observe_line("Progress 0%, Viterbi : NOSYNC BER : 0.6, Deframer : NOSYNC", 1)
        self.assertFalse(guard.protected(2))
        self.assertTrue(guard.protected(27))
        guard.observe_line("Progress 0%, Viterbi : NOSYNC BER : 0.3, Deframer : SYNCING", 28)
        self.assertTrue(guard.protected(29))

    def test_lock_loss_requires_repeated_reports_and_cadu_silence(self):
        guard = weather.DecoderGuard()
        guard.observe_line("Viterbi : SYNCED BER : 0.11, Deframer : NOSYNC", 0)
        self.assertTrue(guard.protected(1))
        guard.cadu_progress(100, 1)
        guard.observe_line("Viterbi BER : 60.00%, Lock : NOSYNC", 10)
        self.assertTrue(guard.protected(10))
        guard.observe_line("Viterbi BER : 60.00%, Lock : NOSYNC", 20)
        self.assertTrue(guard.protected(20))
        self.assertFalse(guard.protected(22))
        guard.observe_line("Viterbi BER : 5%, Lock : SYNCED", 23)
        self.assertTrue(guard.protected(23))

    def test_weather_supports_its_own_tuner_gain_range(self):
        policy = LiveGainPolicy([12.5, 25.4, 38.6, 40.2, 43.4, 49.6], 38.6,
                                maximum_gain_db=49.6, interval_seconds=10)
        weak = {"snr_db": 2, "iq_rms_dbfs": -42, "clip_fraction": 0}
        self.assertIsNone(policy.choose(weak, now=9, protected=False))
        self.assertEqual(policy.choose(weak, now=10, protected=False), 40.2)
        self.assertIsNone(policy.choose(weak, now=20, protected=True))
        self.assertEqual(policy.gain, 40.2)

class PlanningIntegrationTests(unittest.TestCase):
    def isolated_planner_functions(self):
        # Exercise the actual SatDump routing functions without importing
        # unrelated Skyfield, systemd or receiver-management runtime code.
        from core import config
        source = Path(__file__).resolve().parents[1] / "core/satdump.py"
        names = {"resolve_record_gain", "prepare_live_record_command", "align_timeout_to_pass_end"}
        tree = ast.parse(source.read_text())
        module = ast.Module(body=[node for node in tree.body
                                 if isinstance(node, ast.FunctionDef) and node.name in names],
                            type_ignores=[])
        namespace = {"config_core": config, "datetime": datetime, "timezone": timezone}
        exec(compile(module, str(source), "exec"), namespace)
        return namespace

    def test_smart_meteor_uses_initial_gain_and_wraps_only_after_alignment(self):
        from core import weather_smart_gain
        functions = self.isolated_planner_functions()
        cmd = ["satdump", "live", "meteor_m2-x_lrpt", "/tmp/out", "--source", "rtlsdr",
               "--source_id", "T1", "--frequency", "137900000", "--samplerate", "1024000",
               "--timeout", "300", "--gain", "38.6"]
        data = {"rf": {"gain_mode": "smart", "gain_db": 38.6},
                "pass": {"pipeline": "meteor_m2-x_lrpt", "sample_rate": 1024000,
                         "frequency": 137900000, "end_epoch": 1000},
                "device": {"serial": "T1"}, "command": cmd.copy()}
        with patch.object(weather_smart_gain, "resolve_capture_gain", side_effect=AssertionError("no pre-probe")):
            result = functions["resolve_record_gain"](data)
        self.assertEqual(result["smart_gain"]["source"], "weather_live")
        self.assertEqual(data["command"], cmd)
        functions["align_timeout_to_pass_end"](data, now_epoch=800)
        self.assertEqual(data["timeout_seconds"], 200)
        self.assertIn("core.weather_live_gain", data["command"])
        self.assertIn("--deadline", data["command"])
        self.assertEqual(data["direct_command"][data["direct_command"].index("--timeout")+1], "200")
        # A second alignment must update the original command, never nest a wrapper.
        functions["align_timeout_to_pass_end"](data, now_epoch=810)
        self.assertEqual(data["timeout_seconds"], 190)
        self.assertEqual(data["command"].count("core.weather_live_gain"), 1)

    def test_manual_and_unknown_protocols_use_existing_command(self):
        from core import weather_smart_gain
        functions = self.isolated_planner_functions()
        for mode, pipeline in [("manual", "meteor_m2-x_lrpt"), ("smart", "unknown")]:
            data = {"rf": {"gain_mode": mode, "gain_db": 38.6},
                    "pass": {"pipeline": pipeline, "sample_rate": 1024000, "frequency": 137900000,
                             "end_epoch": 1000},
                    "device": {"serial": "T1"}, "command": ["satdump", "live", pipeline,
                              "/tmp/out", "--timeout", "300", "--gain", "38.6"]}
            selection = {"gain_mode": mode, "gain_db": 38.6, "smart_gain": {"source": "configured_fallback"}}
            with patch.object(weather_smart_gain, "resolve_capture_gain", return_value=selection) as legacy:
                functions["resolve_record_gain"](data)
                legacy.assert_called_once()
            functions["align_timeout_to_pass_end"](data, now_epoch=800)
            self.assertEqual(data["command"][0], "satdump")
            self.assertNotIn("direct_command", data)


class BridgeTests(unittest.TestCase):
    def command(self):
        return ["satdump", "live", "meteor_m2-x_lrpt", "/tmp/output", "--source", "rtlsdr",
                "--source_id", "T1", "--frequency", "137900000", "--samplerate", "1024000",
                "--timeout", "300", "--gain", "38.6", "--dc_block", "--iq_swap",
                "--fill_missing", "true", "--rs_usecheck", "true"]

    def test_change_only_source_not_decoder_or_rf_pipeline_options(self):
        cmd = weather.loopback_command(self.command(), port=12345, remaining=299)
        self.assertEqual(cmd[:4], self.command()[:4])
        self.assertEqual(cmd[cmd.index("--source") + 1], "rtltcp")
        self.assertEqual(cmd[cmd.index("--source_id") + 1], "0")
        self.assertEqual(cmd[cmd.index("--ip_address") + 1], "127.0.0.1")
        self.assertEqual(cmd[cmd.index("--port") + 1], "12345")
        self.assertEqual(cmd[cmd.index("--timeout") + 1], "299")
        for flag in ["--dc_block", "--iq_swap", "--fill_missing", "--rs_usecheck"]:
            self.assertIn(flag, cmd)

    def test_bridge_sends_header_and_every_sample_over_loopback(self):
        received = bytearray()
        chunks = [b"\x80\x81"*2048, b"\x7f\x7e"*2048, b"\x01\x02"*2048]
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            with socket.create_connection(listener.getsockname(), timeout=2) as client:
                connection, _ = listener.accept()
                with connection:
                    client.sendall(struct.pack(">BI", 1, 137900000))
                    def reader():
                        while len(received) < 12 + sum(map(len, chunks)):
                            data = client.recv(4096)
                            if not data:
                                break
                            received.extend(data)
                    thread = threading.Thread(target=reader)
                    thread.start()
                    bridge = weather.IqForwarder(connection)
                    bridge.header(tuner_type=5, gain_count=29)
                    for chunk in chunks:
                        bridge.send(chunk)
                    thread.join(2)
                    self.assertFalse(thread.is_alive())
                    self.assertEqual(received[:12], struct.pack(">4sII", b"RTL0", 5, 29))
                    self.assertEqual(received[12:], b"".join(chunks))
                    self.assertEqual(bridge.bytes_sent, sum(map(len, chunks)))

    def simulated_satdump(self, temp, *, outcome):
        binary = Path(temp) / "satdump"
        script = """#!/usr/bin/env python3
import pathlib, signal, socket, sys, time
args = sys.argv[1:]
def flag(key): return args[args.index(key)+1]
output = pathlib.Path(args[2])
output.mkdir(parents=True, exist_ok=True)
if flag("--source") == "rtlsdr":
    (output / "fixed-fallback").write_text("yes")
    raise SystemExit(0)
outcome = %r
if outcome == "no_plugin":
    raise SystemExit(1)
stop = False
def end(*args):
    global stop
    stop = True
signal.signal(signal.SIGINT, end)
signal.signal(signal.SIGTERM, end)
with socket.create_connection((flag("--ip_address"), int(flag("--port"))), timeout=2) as sock:
    sock.settimeout(.25)
    print("Viterbi : NOSYNC BER : 0.6, Deframer : NOSYNC", flush=True)
    total = 0
    while not stop:
        try:
            raw = sock.recv(65536)
            if not raw:
                break
            total += len(raw)
            if outcome == "early_exit" and total > 12:
                break
        except socket.timeout:
            continue
    (output / "iq-received").write_text(str(total))
""" % outcome
        binary.write_text(script)
        binary.chmod(0o755)
        return binary

    def execute_simulated(self, outcome, duration):
        class FakeRtl:
            def __init__(self, *args):
                self.stopped = threading.Event()
            def open(self, gain, ppm, *, maximum_gain_db):
                return [12.5, 25.4, 38.6, 40.2, 49.6]
            def tuner_type(self): return 5
            def set_gain(self, gain): pass
            def close(self): pass
            def cancel(self): self.stopped.set()
            def stream(self, consume):
                while not self.stopped.is_set():
                    if not consume(b"\x80\x81" * 32768):
                        return
                    time.sleep(.025)
        with tempfile.TemporaryDirectory() as temp:
            cmd = self.command()
            cmd[0] = str(self.simulated_satdump(temp, outcome=outcome))
            cmd[3] = str(Path(temp) / "out")
            out = Path(cmd[3])
            with patch.object(weather, "AsyncRtlStream", FakeRtl):
                result = weather.run(cmd, deadline=int(time.time())+duration,
                                     gain=38.6, cancelled=threading.Event())
            diagnostics = json.loads((out / "satellite_live_gain.json").read_text())
            return result, diagnostics, (out / "fixed-fallback").exists()

    def test_normal_loopback_capture_is_continuous_until_deadline(self):
        result, diagnostics, fallback = self.execute_simulated("normal", 3)
        self.assertEqual(result, 0)
        self.assertFalse(fallback)
        self.assertGreater(diagnostics["iq_bytes_sent"], 65536)
        self.assertIsNone(diagnostics["fallback_reason"])

    def test_missing_satdump_tcp_plugin_falls_back_before_capture_only(self):
        result, diagnostics, fallback = self.execute_simulated("no_plugin", 4)
        self.assertEqual(result, 0)
        self.assertTrue(fallback)
        self.assertEqual(diagnostics["iq_bytes_sent"], 0)
        self.assertIsNotNone(diagnostics["fallback_reason"])

    def test_decoder_exit_after_receiving_iq_never_restarts_mission(self):
        result, diagnostics, fallback = self.execute_simulated("early_exit", 5)
        self.assertNotEqual(result, 0)
        self.assertFalse(fallback)
        self.assertGreater(diagnostics["iq_bytes_sent"], 0)

    def test_deadline_wrapper_keeps_direct_command_for_fallback(self):
        cmd = weather.wrapper_command(self.command(), deadline=12345, gain_db=38.6)
        self.assertIn("core.weather_live_gain", cmd)
        self.assertEqual(cmd[cmd.index("--") + 1:], self.command())
        self.assertEqual(cmd[cmd.index("--deadline") + 1], "12345")

if __name__ == "__main__":
    unittest.main()
