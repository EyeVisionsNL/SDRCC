"""Offline regression tests for continuous SSTV Smart Gain."""
import argparse
import json
import unittest
from pathlib import Path
import tempfile
from unittest.mock import patch
import numpy as np

from core import iss_sstv_live_gain as live
from core import wideband_iq_recorder as recorder

class DetectorTests(unittest.TestCase):
    def tone(self, hz, seconds):
        return np.sin(2 * np.pi * hz * np.arange(round(seconds * 48000)) / 48000)

    def test_leader_locks_until_robot36_frame_finished(self):
        monitor = live.SstvSyncGuard("robot36", 48000)
        monitor.feed(self.tone(1900, .30))
        self.assertTrue(monitor.locked)
        self.assertEqual(monitor.lock_count, 1)
        monitor.feed(np.zeros(48000 * 35))
        self.assertTrue(monitor.locked)
        monitor.feed(np.zeros(48000 * 4))
        self.assertFalse(monitor.locked)
        monitor.feed(self.tone(1900, .30))
        self.assertEqual(monitor.lock_count, 2)

    def test_robot_line_sync_detects_mid_frame(self):
        monitor = live.SstvSyncGuard("robot36", 48000)
        for _ in range(5):
            monitor.feed(np.concatenate([self.tone(1200, .009), self.tone(2100, .141)]))
        self.assertTrue(monitor.locked)

    def test_doppler_shifted_fm_iq_reaches_live_guard(self):
        from core.iss_voice_channel import NfmChannelDecoder
        rf_rate = 240000
        offset = 8500
        t = np.arange(round(rf_rate * .35)) / rf_rate
        phase = 2 * np.pi * offset * t + (2500 / 1900) * np.sin(2 * np.pi * 1900 * t)
        iq = np.exp(1j * phase)
        raw = np.empty(2 * iq.size, dtype=np.uint8)
        raw[::2] = np.round(127.5 + 65 * iq.real).astype(np.uint8)
        raw[1::2] = np.round(127.5 + 65 * iq.imag).astype(np.uint8)
        dsp = NfmChannelDecoder(rf_sample_rate_hz=rf_rate, audio_sample_rate_hz=48000,
                               channel_bandwidth_hz=25000, deemphasis_us=75,
                               capture_start_epoch=0, doppler_offset_provider=lambda _: offset)
        guard = live.SstvSyncGuard("robot36", 48000)
        data = raw.tobytes()
        for start in range(0, len(data), 65536):
            guard.feed(dsp.process_float(data[start:start+65536]))
        self.assertTrue(guard.locked)

    def test_pd120_uses_its_own_frame_length(self):
        monitor = live.SstvSyncGuard("pd120", 48000)
        monitor.feed(self.tone(1900, .3))
        self.assertGreater(monitor.lock_until, 120)
        self.assertTrue(monitor.locked)

    def test_noise_and_silence_do_not_lock(self):
        monitor = live.SstvSyncGuard("robot36", 48000)
        monitor.feed(np.random.default_rng(42).normal(size=48000 * 3))
        monitor.feed(np.zeros(48000 * 2))
        self.assertEqual(monitor.lock_count, 0)
        self.assertFalse(monitor.locked)

class GainTests(unittest.TestCase):
    def test_no_signal_low_level_steps_up_but_is_bounded(self):
        policy = live.LiveGainPolicy([0, 9.9, 12.5, 14.4, 20.7, 25.4, 49.6], 12.5)
        low = {"snr_db": 0.1, "iq_rms_dbfs": -42, "clip_fraction": 0}
        self.assertEqual(policy.choose(low, now=5, protected=False), 14.4)
        self.assertIsNone(policy.choose(low, now=6, protected=False))
        for now in range(10, 65, 5):
            policy.choose(low, now=now, protected=False)
        self.assertLessEqual(policy.gain, 25.4)

    def test_sync_freezes_even_if_clipping(self):
        policy = live.LiveGainPolicy([0, 12.5, 14.4, 20.7, 25.4], 20.7)
        clip = {"snr_db": 20, "iq_rms_dbfs": -4, "clip_fraction": .02}
        self.assertIsNone(policy.choose(clip, now=5, protected=True))
        self.assertEqual(policy.gain, 20.7)
        self.assertEqual(policy.choose(clip, now=10, protected=False), 14.4)

    def test_no_gain_increase_with_high_noise_floor(self):
        policy = live.LiveGainPolicy([0, 12.5, 14.4, 20.7, 25.4], 12.5)
        self.assertIsNone(policy.choose({"snr_db": .5, "iq_rms_dbfs": -17,
                                         "clip_fraction": 0}, now=5, protected=False))

    def test_voice_carrier_is_protected_until_hang_time_passes(self):
        from core.satellite_live_gain import VoiceCarrierGuard
        guard = VoiceCarrierGuard(240000)
        guard.feed({"snr_db": 8}, 48000)
        self.assertTrue(guard.protected)
        guard.feed({"snr_db": 2}, 480000)
        self.assertTrue(guard.protected)
        guard.feed({"snr_db": 2}, 480000)
        self.assertFalse(guard.protected)
        self.assertEqual(guard.lock_count, 1)

    def test_falling_snr_reverses_trial(self):
        policy = live.LiveGainPolicy([0, 12.5, 14.4, 20.7, 25.4], 12.5)
        low = {"snr_db": 5, "iq_rms_dbfs": -42, "clip_fraction": 0}
        self.assertEqual(policy.choose(low, now=5, protected=False), 14.4)
        self.assertEqual(policy.choose({**low, "snr_db": 2}, now=10, protected=False), 12.5)

class IntegrationTests(unittest.TestCase):
    def test_legacy_backend_is_unchanged_and_sstv_is_explicit(self):
        args = dict(mission_id="test", receiver_serial="T1", frequency_hz=437550000,
                    sample_rate_hz=240000, duration_seconds=10, gain_db=20.7, gain_mode="smart")
        self.assertEqual(recorder.build_command(recorder.build_spec(**args))[0], "rtl_sdr")
        spec = recorder.build_spec(**args, sstv_live_config={"sstv_mode": "robot36"})
        command = recorder.build_command(spec)
        self.assertIn("core.iss_sstv_live_gain", command)
        self.assertIn("2400000", command)
        with self.assertRaises(ValueError):
            recorder.build_spec(**{**args, "gain_mode": "manual"}, sstv_live_config={"sstv_mode": "robot36"})

    def test_voice_smart_path_is_explicit_and_never_uses_image_guard(self):
        args = dict(mission_id="voice", receiver_serial="T1", frequency_hz=437800000,
                    sample_rate_hz=240000, duration_seconds=10, gain_db=20.7, gain_mode="smart")
        spec = recorder.build_spec(**args, iss_live_config={"protocol": "iss_voice"})
        self.assertIsNone(spec.sstv_live_config)
        self.assertEqual(spec.live_gain_config["protocol"], "iss_voice")
        self.assertTrue(recorder.describe_capture(spec)["iss_live_gain_enabled"])
        self.assertFalse(recorder.describe_capture(spec)["sstv_live_gain_enabled"])
        self.assertIn("core.iss_sstv_live_gain", recorder.build_command(spec))

    def test_live_diagnostics_survive_verified_capture(self):
        with tempfile.TemporaryDirectory() as temp:
            spec = recorder.CaptureSpec(mission_id="live", receiver_serial="T1", frequency_hz=437550000,
                sample_rate_hz=240000, duration_seconds=1, output_directory=Path(temp) / "capture",
                gain_db=12.5, gain_mode="smart", smart_gain={"source": "sstv_live"},
                sstv_live_config={"sstv_mode": "robot36"})
            def fake_popen(command, **kwargs):
                spec.iq_path.write_bytes(b"\x80" * (spec.sample_count * 2))
                (spec.output_directory / "sstv_live_gain.json").write_text(json.dumps({
                    "initial_gain_db": 12.5, "final_gain_db": 14.4, "sync_locks": 1,
                    "capture_started_at": "2026-12-24T12:00:00+00:00"}))
                class Process:
                    pid = 123
                    def poll(self): return None
                    def wait(self, timeout=None): return 0
                return Process()
            with patch.object(recorder, "validate_runtime", return_value={"ok": True}), patch.object(
                    recorder.subprocess, "Popen", side_effect=fake_popen):
                result = recorder.execute_capture(spec, services_confirmed_stopped=True)
            self.assertTrue(result["complete"])
            self.assertEqual(result["smart_gain"]["source"], "sstv_live")
            self.assertEqual(result["smart_gain"]["live"]["final_gain_db"], 14.4)
            self.assertEqual(result["capture_started_at"], "2026-12-24T12:00:00+00:00")

    def test_monitor_failure_continues_capture_with_fixed_gain(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "recording.iq"
            config = {"sstv_mode": "robot36"}
            args = argparse.Namespace(serial="TEST", frequency=437550000, sample_rate=240000,
                    samples=20000, gain=12.5, ppm=0, config_json=json.dumps(config), path=str(path))
            changes = []
            class FakeStream:
                def __init__(self, *unused): pass
                def open(self, gain, ppm): return [0, 12.5, 14.4, 25.4]
                def set_gain(self, gain): changes.append(gain)
                def stream(self, consume):
                    for _ in range(10):
                        if not consume(b"\x80" * 8192):
                            break
                def close(self): pass
            with patch.object(live, "AsyncRtlStream", FakeStream), patch(
                "core.iss_voice_doppler.build_tracker", side_effect=RuntimeError("test monitor disabled")
            ):
                live.run_capture(args)
            self.assertEqual(path.stat().st_size, 40000)
            self.assertEqual(changes, [12.5])
            diagnostics = json.loads(path.with_name("sstv_live_gain.json").read_text())
            self.assertIn("test monitor disabled", diagnostics["monitor_error"])
            self.assertEqual(diagnostics["final_gain_db"], 12.5)

    def test_async_recorder_writes_all_samples_and_clips_only_last_block(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "recording.iq"
            class FakeStream:
                def stream(self, consume):
                    for raw in [b"1234", b"5678", b"90ab", b"unused"]:
                        if not consume(raw):
                            break
            seen = []
            result = live.record_async(FakeStream(), path, 10, lambda raw: seen.append(raw))
            self.assertEqual(path.read_bytes(), b"1234567890")
            self.assertEqual(result, 10)
            self.assertEqual(b"".join(seen), b"1234567890")

if __name__ == "__main__":
    unittest.main()
