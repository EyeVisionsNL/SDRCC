"""Shared satellite RF Smart Gain policy and continuous RTL-SDR stream.
Protocol-specific protection (SSTV, voice or LRPT decoder state) stays in the
calling mission backend. This module owns no scheduling/service authority.
"""
from __future__ import annotations

import ctypes
from typing import Any, Callable

import numpy as np

from core.rtl_smart_gain import closest_gain, supported_smart_gains

READ_BYTES = 65536
CLIP_LIMIT = .01


class LiveGainPolicy:
    """One supported step at a time, existing safe cap, and sync lock."""
    def __init__(self, gains: list[float], initial_gain: float, *,
                 maximum_gain_db: float = 25.4, interval_seconds: float = 5.0):
        self.steps = supported_smart_gains(gains, maximum_gain_db=maximum_gain_db)
        self.gain = closest_gain(self.steps, initial_gain, maximum_gain_db=maximum_gain_db)
        self.interval_seconds = float(interval_seconds)
        self.next_change = self.interval_seconds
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
        self.next_change = now + (15.0 if new < old else self.interval_seconds)
        return new



class VoiceCarrierGuard:
    """Hold gain during an RF carrier and for a short hang time afterward.

    This uses measured RF SNR, not speech recognition or audio content. A
    strong carrier is protected even before its speech becomes intelligible.
    """
    def __init__(self, sample_rate: int):
        self.rate = int(sample_rate)
        self.elapsed = 0.0
        self.lock_until = 0.0
        self.lock_count = 0

    @property
    def protected(self) -> bool:
        return self.elapsed < self.lock_until

    def feed(self, measurement: dict[str, Any], byte_count: int) -> None:
        self.elapsed += int(byte_count) / (2 * self.rate)
        snr = float(measurement["snr_db"])
        if np.isfinite(snr) and snr >= 6.0:
            if not self.protected:
                self.lock_count += 1
            self.lock_until = self.elapsed + 2.0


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

    def open(self, gain: float, ppm: int, *, maximum_gain_db: float = 25.4) -> list[float]:
        self.rtl.open(gain_mode="manual", gain_db=max(0.0, min(maximum_gain_db, gain)))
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
            self.rtl.device, int(round(gain * 10))), "live satellite tuner gain")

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
        self.rtl._check(status, "async satellite IQ read")

    def tuner_type(self) -> int:
        lib = self.rtl.library
        lib.rtlsdr_get_tuner_type.argtypes = [ctypes.c_void_p]
        lib.rtlsdr_get_tuner_type.restype = ctypes.c_int
        return max(0, int(lib.rtlsdr_get_tuner_type(self.rtl.device)))

    def cancel(self) -> None:
        if self.rtl.device:
            self.rtl.library.rtlsdr_cancel_async(self.rtl.device)

    def close(self) -> None:
        self.rtl.close()


