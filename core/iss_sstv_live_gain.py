#!/usr/bin/env python3
"""Continuous ISS SSTV IQ capture with optional live, sync-protected tuner gain.

Only the SSTV Smart Gain path uses this subprocess. The RTL asynchronous
callback writes all samples; a bounded background monitor may adjust a tuner
that is already open. Monitoring failure disables adjustments, not recording.
No service ownership, retuning, buffer reset or mission end decisions occur
during capture.
"""
from __future__ import annotations

import argparse
import ctypes
from datetime import datetime
import json
from pathlib import Path
import queue
import threading
import time
from typing import Any, Callable

import numpy as np

from core.rtl_smart_gain import analyze_iq_samples, closest_gain, supported_smart_gains


TRANSMISSION_SECONDS = {"robot36": 36, "pd120": 120}
LINE_INTERVAL_SECONDS = {"robot36": .150, "pd120": .508}
READ_BYTES = 65536
GAIN_INTERVAL_SECONDS = 5.0
CLIP_LIMIT = .01


class SstvSyncGuard:
    """Conservative live tone guard, not an image decoder.

    A sustained 1900 Hz VIS leader protects a whole image. Repeated 1200 Hz
    line-sync pulses also protect an image already in progress. Short candidate
    tones inhibit gain changes while the guard is deciding.
    """
    def __init__(self, mode: str, sample_rate: int):
        self.transmission = TRANSMISSION_SECONDS[mode]
        self.line_interval = LINE_INTERVAL_SECONDS[mode]
        self.rate = int(sample_rate)
        self.width = round(self.rate * .005)
        if self.width < 20:
            raise ValueError("SSTV monitor sample rate too low")
        self.step = self.width / self.rate
        self.window = np.hanning(self.width)
        t = np.arange(self.width) / self.rate
        self.bins = np.exp(-2j * np.pi * t[:, None] * np.array([1200, 1500, 1900, 2300]))
        self.pending = np.empty(0)
        self.elapsed = 0.0
        self.lock_until = 0.0
        self.candidate_until = 0.0
        self.lock_count = 0
        self.leader = 0
        self.sync_active = False
        self.last_sync: float | None = None
        self.periodic_hits = 0

    @property
    def locked(self) -> bool:
        return self.elapsed < self.lock_until

    @property
    def protected(self) -> bool:
        return self.locked or self.elapsed < self.candidate_until

    def _lock(self) -> None:
        if not self.locked:
            self.lock_count += 1
            self.lock_until = self.elapsed + self.transmission + 2.0

    def feed(self, samples: np.ndarray) -> None:
        joined = np.concatenate((self.pending, np.asarray(samples, dtype=float)))
        count = joined.size // self.width
        self.pending = joined[count * self.width:].copy()
        if not count:
            return
        frames = joined[:count * self.width].reshape(count, self.width)
        frames = frames - frames.mean(axis=1, keepdims=True)
        weighted = frames * self.window
        energy = np.sum(frames * weighted, axis=1) * self.window.sum()
        ratios = 2 * np.abs(weighted @ self.bins) ** 2 / np.maximum(energy[:, None], 1e-14)
        # Compare with adjacent image tones as well as broadband energy. This
        # rejects noise, and the short windows still see Robot36's 9 ms sync.
        for r in ratios:
            self.elapsed += self.step
            leader = r[2] >= .72 and r[2] > 1.5 * max(r[0], r[1], r[3])
            sync = r[0] >= .72 and r[0] > 1.5 * max(r[1], r[2], r[3])
            if leader:
                self.leader += 1
                self.candidate_until = self.elapsed + .10
                if self.leader == 16:  # 80 ms of the 300 ms VIS leader
                    self._lock()
            else:
                self.leader = 0
            if sync and not self.sync_active:
                self.candidate_until = max(self.candidate_until, self.elapsed + self.line_interval + .05)
                interval = self.elapsed - self.last_sync if self.last_sync is not None else -1
                if abs(interval - self.line_interval) <= .020:
                    self.periodic_hits += 1
                else:
                    self.periodic_hits = 0
                self.last_sync = self.elapsed
                if self.periodic_hits >= 2:
                    self._lock()
            self.sync_active = bool(sync)


class LiveGainPolicy:
    """One supported step at a time, existing safe cap, and sync lock."""
    def __init__(self, gains: list[float], initial_gain: float):
        self.steps = supported_smart_gains(gains)
        self.gain = closest_gain(self.steps, initial_gain)
        self.next_change = GAIN_INTERVAL_SECONDS
        self.trial: tuple[float, float] | None = None

    def choose(self, measurement: dict[str, Any], *, now: float, protected: bool) -> float | None:
        if protected or now < self.next_change:
            return None
        snr = float(measurement["snr_db"])
        rms = float(measurement["iq_rms_dbfs"])
        clip = float(measurement["clip_fraction"])
        if not np.all(np.isfinite([snr, rms, clip])):
            return None
        old = self.gain
        index = self.steps.index(old)
        new = old
        # A previous upward trial is undone if channel quality actually fell.
        if self.trial is not None:
            previous_gain, previous_snr = self.trial
            self.trial = None
            if snr < previous_snr - 1.5:
                new = previous_gain
        if clip >= CLIP_LIMIT or rms >= -9:
            new = min(new, self.steps[max(0, index - 1)])
            self.trial = None
        elif new == old and rms < -28 and snr < 10 and index < len(self.steps) - 1:
            # Even without a visible carrier we may explore one safe gain step
            # when the ADC has ample headroom; noise alone cannot demand gain.
            new = self.steps[index + 1]
            self.trial = (old, snr)
        if new == old:
            return None
        self.gain = new
        self.next_change = now + (15.0 if new < old else GAIN_INTERVAL_SECONDS)
        return new


def record_async(device: Any, path: Path, expected_bytes: int, on_chunk: Callable[[bytes], None]) -> int:
    """Write all IQ bytes in order, and stop only at the requested sample count."""
    written = 0
    with path.open("wb") as file:
        def consume(raw: bytes) -> bool:
            nonlocal written
            remaining = expected_bytes - written
            chunk = raw[:remaining]
            if chunk:
                file.write(chunk)
                written += len(chunk)
                on_chunk(chunk)
            return written < expected_bytes
        device.stream(consume)
    if written != expected_bytes:
        raise RuntimeError(f"SSTV IQ capture incomplete ({written}/{expected_bytes} bytes)")
    return written


class AsyncRtlStream:
    """Existing librtlsdr binding plus an uninterrupted async read callback."""
    def __init__(self, serial: str, frequency: int, sample_rate: int):
        from core.hf_monitor_backend import _RtlSdrDevice
        self.rtl = _RtlSdrDevice(serial=serial, center_frequency_hz=frequency,
                                sample_rate_hz=sample_rate)
        self.callback_type = ctypes.CFUNCTYPE(None, ctypes.POINTER(ctypes.c_ubyte),
                                               ctypes.c_uint32, ctypes.c_void_p)
        lib = self.rtl.library
        lib.rtlsdr_read_async.argtypes = [ctypes.c_void_p, self.callback_type, ctypes.c_void_p,
                                         ctypes.c_uint32, ctypes.c_uint32]
        lib.rtlsdr_read_async.restype = ctypes.c_int
        lib.rtlsdr_cancel_async.argtypes = [ctypes.c_void_p]
        lib.rtlsdr_cancel_async.restype = ctypes.c_int
        lib.rtlsdr_set_freq_correction.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.rtlsdr_set_freq_correction.restype = ctypes.c_int

    def open(self, gain: float, ppm: int) -> list[float]:
        self.rtl.open(gain_mode="manual", gain_db=max(0.0, min(25.4, gain)))
        try:
            if ppm:
                self.rtl._check(self.rtl.library.rtlsdr_set_freq_correction(self.rtl.device, ppm), "PPM")
                self.rtl._check(self.rtl.library.rtlsdr_reset_buffer(self.rtl.device), "initial IQ buffer")
            return self.rtl.available_gains_db()
        except Exception:
            self.rtl.close()
            raise

    def set_gain(self, gain: float) -> None:
        # Never call reset_buffer, retune or reopen the dongle here.
        self.rtl._check(self.rtl.library.rtlsdr_set_tuner_gain(
            self.rtl.device, int(round(gain * 10))), "live SSTV tuner gain")

    def stream(self, consume: Callable[[bytes], bool]) -> None:
        failure: list[Exception] = []
        stopped = False
        lib = self.rtl.library

        @self.callback_type
        def callback(buffer, length, _context):
            nonlocal stopped
            if stopped:
                return
            try:
                stopped = not consume(ctypes.string_at(buffer, length))
            except Exception as exc:
                failure.append(exc)
                stopped = True
            if stopped:
                lib.rtlsdr_cancel_async(self.rtl.device)

        status = lib.rtlsdr_read_async(self.rtl.device, callback, None, 0, READ_BYTES)
        if failure:
            raise failure[0]
        self.rtl._check(status, "async SSTV IQ read")

    def close(self) -> None:
        self.rtl.close()


def run_capture(args: argparse.Namespace) -> None:
    from core.iss_voice_channel import NfmChannelDecoder
    from core.iss_voice_doppler import build_tracker
    config = json.loads(args.config_json)
    mode = config["sstv_mode"]
    device = AsyncRtlStream(args.serial, args.frequency, args.sample_rate)
    stop = threading.Event()
    disabled = threading.Event()
    blocks: queue.Queue[tuple[bytes, float]] = queue.Queue(maxsize=32)
    diagnostics: dict[str, Any] = {"enabled": True, "mode": mode, "gain_events": [],
                                   "sync_locks": 0, "monitor_error": None}
    worker: threading.Thread | None = None
    first_epoch: float | None = None

    def fail_monitor(message: str) -> None:
        diagnostics["monitor_error"] = message
        disabled.set()

    def enqueue(raw: bytes) -> None:
        nonlocal first_epoch
        if first_epoch is None:
            first_epoch = time.time() - len(raw) / (2 * args.sample_rate)
            diagnostics["capture_started_at"] = datetime.fromtimestamp(first_epoch).astimezone().isoformat()
        if not disabled.is_set():
            try:
                blocks.put_nowait((raw, time.monotonic()))
            except queue.Full:
                fail_monitor("Live monitor could not keep up; remaining capture uses fixed gain")

    def monitor(policy: LiveGainPolicy) -> None:
        try:
            tracker = build_tracker(config)
            # Cache integer-second orbital predictions; interpolate for the DSP.
            offsets: dict[int, float] = {}
            def doppler(epoch: float) -> float:
                whole = int(epoch)
                for sec in (whole, whole + 1):
                    if sec not in offsets:
                        offsets[sec] = tracker.offset_hz(sec)
                return offsets[whole] + (epoch - whole) * (offsets[whole + 1] - offsets[whole])
            guard = SstvSyncGuard(mode, int(config["audio_sample_rate_hz"]))
            decoder = None
            next_measurement = 1.0
            while not stop.is_set() and not disabled.is_set():
                try:
                    raw, queued = blocks.get(timeout=.2)
                except queue.Empty:
                    continue
                if decoder is None:
                    decoder = NfmChannelDecoder(
                        rf_sample_rate_hz=args.sample_rate,
                        audio_sample_rate_hz=guard.rate,
                        channel_bandwidth_hz=int(config["channel_bandwidth_hz"]),
                        deemphasis_us=float(config["audio_deemphasis_us"]),
                        capture_start_epoch=float(first_epoch),
                        doppler_offset_provider=doppler, squelch_enabled=False,
                    )
                guard.feed(decoder.process_float(raw))
                diagnostics["sync_locks"] = guard.lock_count
                if guard.elapsed < next_measurement:
                    continue
                next_measurement = guard.elapsed + 1.0
                # Never adjust on stale or unprocessed audio; keep capture intact.
                if (stop.is_set() or disabled.is_set() or not blocks.empty()
                        or time.monotonic() - queued > .30 or guard.protected or len(raw) < 8192):
                    continue
                measurement = analyze_iq_samples(raw, sample_rate_hz=args.sample_rate,
                                                 channel_bandwidth_hz=50_000)
                old = policy.gain
                new = policy.choose(measurement, now=guard.elapsed, protected=guard.protected)
                if new is not None:
                    if stop.is_set() or disabled.is_set() or not blocks.empty():
                        policy.gain = old
                        policy.trial = None
                        continue
                    device.set_gain(new)
                    diagnostics["gain_events"].append({"seconds": round(guard.elapsed, 2),
                        "from_db": old, "to_db": new, **measurement})
                    diagnostics["final_gain_db"] = new
        except Exception as exc:
            fail_monitor(str(exc)[:500])

    try:
        gains = device.open(args.gain, args.ppm)
        policy = LiveGainPolicy(gains, args.gain)
        device.set_gain(policy.gain)
        diagnostics["initial_gain_db"] = policy.gain
        diagnostics["final_gain_db"] = policy.gain
        worker = threading.Thread(target=monitor, args=(policy,), daemon=True)
        worker.start()
        record_async(device, Path(args.path), args.samples * 2, enqueue)
    finally:
        stop.set()
        if worker is not None:
            worker.join()
        device.close()
        Path(args.path).with_name("sstv_live_gain.json").write_text(
            json.dumps(diagnostics, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--frequency", type=int, required=True)
    parser.add_argument("--sample-rate", type=int, required=True)
    parser.add_argument("--samples", type=int, required=True)
    parser.add_argument("--gain", type=float, required=True)
    parser.add_argument("--ppm", type=int, required=True)
    parser.add_argument("--config-json", required=True)
    parser.add_argument("--path", required=True)
    run_capture(parser.parse_args())


if __name__ == "__main__":
    main()
