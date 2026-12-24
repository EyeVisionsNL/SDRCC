"""METEOR Smart Gain: one live RTL-SDR stream feeding SatDump over loopback.

SatDump continues its existing LRPT/CADU pipeline. The bridge owns only the
receiver already reserved by SDRCC, and only binds to 127.0.0.1. Decoder logs
and CADU growth protect good reception. If the bridge cannot start, use the
original fixed-gain SatDump command for the remaining pass; never reopen a
receiver or restart decoding after IQ has begun flowing.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import queue
import re
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Any

from core.rtl_smart_gain import analyze_iq_samples
from core.satellite_live_gain import AsyncRtlStream, LiveGainPolicy

SUPPORTED_PIPELINES = {"meteor_m2-x_lrpt", "meteor_m2-x_lrpt_80k"}
SUPPORTED_RATES = {250000, 1024000, 1536000, 1792000, 1920000, 2048000,
                   2160000, 2400000, 2560000, 2880000, 3200000}
MAX_GAIN_DB = 49.6
GAIN_INTERVAL = 10.0
STATUS_TTL_SECONDS = 25.0
CADU_HOLD_SECONDS = 20.0
STOP_GRACE_SECONDS = 5.0
TELEMETRY_PREFIX = "SDRCC_WEATHER_GAIN="
LOCK_RE = re.compile(r"\b(?:Viterbi|Deframer|Lock)\s*:\s*(NOSYNC|SYNCING|SYNCED)\b", re.I)


def supported_pass(pipeline: str, sample_rate: int) -> bool:
    return pipeline in SUPPORTED_PIPELINES and sample_rate in SUPPORTED_RATES


class DecoderGuard:
    """Fail closed on unknown or stale decoder telemetry; protect usable frames."""
    def __init__(self):
        self._mutex = threading.Lock()
        self.last_report: float | None = None
        self.last_lock = False
        self.ever_locked = False
        self.no_sync_reports = 0
        self.lock_count = 0
        self.cadu_bytes = 0
        self.cadu_until = -1.0

    def observe_line(self, line: str, now: float) -> None:
        states = [state.upper() for state in LOCK_RE.findall(line)]
        if not states:
            return
        with self._mutex:
            self.last_report = now
            # A Viterbi lock or a deframer that is syncing is sufficient reason
            # to hold; do not require both to lock before protecting reception.
            if any(state != "NOSYNC" for state in states):
                if not self.last_lock:
                    self.lock_count += 1
                self.last_lock = True
                self.ever_locked = True
                self.no_sync_reports = 0
            else:
                self.no_sync_reports += 1
                if not self.ever_locked or self.no_sync_reports >= 2:
                    self.last_lock = False

    def cadu_progress(self, size: int, now: float) -> None:
        with self._mutex:
            if size > self.cadu_bytes:
                self.cadu_until = now + CADU_HOLD_SECONDS
            self.cadu_bytes = max(self.cadu_bytes, size)

    def protected(self, now: float) -> bool:
        with self._mutex:
            return (self.last_report is None or now - self.last_report > STATUS_TTL_SECONDS
                    or self.last_lock or now < self.cadu_until)


def _flag(command: list[str], name: str) -> str:
    index = command.index(name) + 1
    return command[index]


def _set_flag(command: list[str], name: str, value: str) -> None:
    if name in command:
        command[command.index(name) + 1] = str(value)
    else:
        command.extend([name, str(value)])


def loopback_command(command: list[str], *, port: int, remaining: int) -> list[str]:
    cmd = list(command)
    _set_flag(cmd, "--source", "rtltcp")
    _set_flag(cmd, "--source_id", "0")
    _set_flag(cmd, "--ip_address", "127.0.0.1")
    _set_flag(cmd, "--port", str(port))
    _set_flag(cmd, "--timeout", str(max(1, remaining)))
    _set_flag(cmd, "--lna_agc", "false")
    return cmd


def wrapper_command(command: list[str], *, deadline: int, gain_db: float) -> list[str]:
    return [sys.executable, "-m", "core.weather_live_gain", "--deadline", str(deadline),
            "--gain", str(gain_db), "--", *command]


class IqForwarder:
    def __init__(self, connection: socket.socket):
        self.connection = connection
        self.bytes_sent = 0
        self.started = False

    def header(self, *, tuner_type: int, gain_count: int) -> None:
        self.connection.sendall(struct.pack(">4sII", b"RTL0", tuner_type, gain_count))

    def send(self, raw: bytes) -> None:
        if not raw or len(raw) % 2:
            raise RuntimeError("Invalid RTL-SDR IQ block")
        # Mark before sendall: if the peer disconnects mid-block we may already
        # have delivered samples, and restarting would corrupt continuity.
        self.started = True
        self.connection.sendall(raw)
        self.bytes_sent += len(raw)


def _cadu_bytes(path: Path) -> int:
    total = 0
    for item in path.rglob("*.cadu"):
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError:
            pass
    return total


def _stop_child(process: subprocess.Popen, *, grace: float = STOP_GRACE_SECONDS) -> None:
    if process.poll() is not None:
        return
    process.send_signal(signal.SIGINT)
    try:
        process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def _remaining(deadline: int) -> int:
    return max(0, math.floor(deadline - time.time()))


def _emit(details: dict[str, Any]) -> None:
    print(TELEMETRY_PREFIX + json.dumps({
        "gain_mode": "smart", "gain_db": details.get("final_gain_db"),
        "smart_gain": {"enabled": True, "source": "weather_live",
                       "selected_gain_db": details.get("initial_gain_db"), "live": details},
    }, separators=(",", ":")), flush=True)


def run(command: list[str], *, deadline: int, gain: float, cancelled: threading.Event) -> int:
    if (len(command) < 4 or Path(command[0]).name != "satdump" or command[1] != "live"
            or _flag(command, "--source") != "rtlsdr"):
        raise ValueError("Expected the existing SatDump RTL-SDR live command")
    sample_rate = int(_flag(command, "--samplerate"))
    frequency = int(_flag(command, "--frequency"))
    serial = _flag(command, "--source_id")
    if not supported_pass(command[2], sample_rate):
        raise ValueError("Unsupported live gain pipeline/rate")
    if frequency <= 25_000_000 or not serial:
        raise ValueError("Unsupported RTL-SDR receiver settings")
    output = Path(command[3])
    output.mkdir(parents=True, exist_ok=True)
    diagnostics = {"protocol": "meteor_lrpt", "initial_gain_db": gain,
                   "final_gain_db": gain, "gain_events": [], "sync_locks": 0,
                   "iq_bytes_sent": 0, "monitor_error": None, "fallback_reason": None}
    guard = DecoderGuard()
    guard.cadu_bytes = _cadu_bytes(output)
    monitor_stop = threading.Event()
    stream_stop = threading.Event()
    samples: queue.Queue[tuple[bytes, float]] = queue.Queue(maxsize=1)
    threads: list[threading.Thread] = []
    forwarder = None
    device = None
    process = None
    conn = None
    listener = None
    stream_thread = None
    monitor_thread = None
    stream_errors: list[str] = []
    stream_finished = threading.Event()
    reason: str | None = None
    result = 1

    def forward_logs() -> None:
        if process.stdout is not None:
            for raw in process.stdout:
                line = raw.rstrip("\r\n")
                guard.observe_line(line, time.monotonic())
                print(line, flush=True)

    def drain_commands() -> None:
        # Only the internally started SatDump client can connect. Its initial
        # frequency/rate/gain commands describe our immutable, already-open
        # settings. Discard these so SatDump cannot override the gain policy
        # or retune/reset our single live receiver.
        while not stream_stop.is_set():
            try:
                if not conn.recv(4096):
                    return
            except socket.timeout:
                continue
            except OSError:
                return

    def monitor(policy: LiveGainPolicy) -> None:
        start = time.monotonic()
        try:
            while not monitor_stop.is_set():
                try:
                    raw, seen = samples.get(timeout=.25)
                except queue.Empty:
                    continue
                now = time.monotonic()
                guard.cadu_progress(_cadu_bytes(output), now)
                diagnostics["sync_locks"] = guard.lock_count
                if guard.protected(now) or now - seen > 1.5 or len(raw) < 8192:
                    continue
                measurement = analyze_iq_samples(raw, sample_rate_hz=sample_rate,
                    channel_bandwidth_hz=min(120000, int(sample_rate * .25)))
                old = policy.gain
                new = policy.choose(measurement, now=now-start, protected=guard.protected(now))
                if new is not None:
                    if monitor_stop.is_set() or guard.protected(time.monotonic()):
                        policy.gain = old
                        policy.trial = None
                        continue
                    device.set_gain(new)
                    diagnostics["gain_events"].append({"seconds": round(now-start, 2),
                        "from_db": old, "to_db": new, **measurement})
                    diagnostics["final_gain_db"] = new
                    # A gain record is emitted only after the actual hardware change.
                    _emit(dict(diagnostics))
        except Exception as exc:
            diagnostics["monitor_error"] = str(exc)[:500]
            print("Weather Smart Gain monitor disabled; fixed gain continues: "
                  + diagnostics["monitor_error"], flush=True)

    def stream() -> None:
        last_sample_at = 0.0
        def consume(raw: bytes) -> bool:
            nonlocal last_sample_at
            if stream_stop.is_set():
                return False
            forwarder.send(raw)
            now = time.monotonic()
            if now - last_sample_at >= 1.0 and not monitor_stop.is_set():
                last_sample_at = now
                try:
                    samples.put_nowait((raw, now))
                except queue.Full:
                    pass  # Only skip monitoring; never skip or discard IQ.
            return not stream_stop.is_set()
        try:
            device.stream(consume)
        except Exception as exc:
            stream_errors.append(str(exc)[:500])
        finally:
            stream_finished.set()

    def launch_thread(target, name):
        thread = threading.Thread(target=target, name=name, daemon=True)
        thread.start()
        threads.append(thread)
        return thread

    try:
        remaining = _remaining(deadline)
        if remaining <= 0 or cancelled.is_set():
            return 1
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(.2)
        bridged = loopback_command(command, port=listener.getsockname()[1], remaining=remaining)
        process = subprocess.Popen(bridged, text=True, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, bufsize=1)
        launch_thread(forward_logs, "weather-satdump-log")
        connect_until = min(time.time()+10.0, deadline)
        while time.time() < connect_until and process.poll() is None and not cancelled.is_set():
            try:
                conn, _ = listener.accept()
                break
            except socket.timeout:
                continue
        if conn is None:
            raise RuntimeError("SatDump RTL-TCP source did not connect")
        listener.close()
        listener = None
        conn.settimeout(1.0)
        device = AsyncRtlStream(serial, frequency, sample_rate)
        gains = device.open(gain, 0, maximum_gain_db=MAX_GAIN_DB)
        policy = LiveGainPolicy(gains, gain, maximum_gain_db=MAX_GAIN_DB,
                                interval_seconds=GAIN_INTERVAL)
        device.set_gain(policy.gain)
        diagnostics["initial_gain_db"] = diagnostics["final_gain_db"] = policy.gain
        forwarder = IqForwarder(conn)
        forwarder.header(tuner_type=device.tuner_type(), gain_count=len(gains))
        _emit(dict(diagnostics))
        launch_thread(drain_commands, "weather-rtltcp-command-drain")
        monitor_thread = launch_thread(lambda: monitor(policy), "weather-gain-monitor")
        stream_thread = launch_thread(stream, "weather-iq-stream")
        stop_at = None
        while process.poll() is None:
            now = time.time()
            ending = cancelled.is_set() or now >= deadline
            if ending and stop_at is None:
                # SatDump 1.2.x finishes its live pipeline on SIGINT. Keep
                # delivering samples while its source thread stops gracefully.
                monitor_stop.set()
                process.send_signal(signal.SIGINT)
                stop_at = time.monotonic()
            if stream_finished.is_set() and not ending and stop_at is None:
                # A disconnected source substantially before the falling edge
                # is a genuine failure, never a reason to restart a pass.
                if now < deadline-2:
                    reason = stream_errors[-1] if stream_errors else "IQ stream ended early"
                monitor_stop.set()
                process.send_signal(signal.SIGINT)
                stop_at = time.monotonic()
            if stop_at is not None and time.monotonic()-stop_at > STOP_GRACE_SECONDS:
                stream_stop.set()
                if not stream_finished.is_set():
                    try:
                        conn.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    device.cancel()
                if time.monotonic()-stop_at > STOP_GRACE_SECONDS+3 and (
                        cancelled.is_set() or reason or not stream_finished.is_set()):
                    if not stream_finished.is_set() and reason is None:
                        reason = "RTL source did not stop at the falling edge"
                    _stop_child(process)
                    break
            time.sleep(.1)
        result = int(process.wait())
        if forwarder.started and not cancelled.is_set() and time.time() < deadline-2 and reason is None:
            reason = "SatDump ended before the planned falling edge"
        if reason or not forwarder.started:
            result = 1
    except Exception as exc:
        reason = str(exc)[:500]
        print("Weather live gain: " + reason, flush=True)
        result = 1
    finally:
        monitor_stop.set()
        stream_stop.set()
        if conn is not None:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if stream_thread is not None and stream_thread.is_alive() and device is not None:
            device.cancel()
        if process is not None and process.poll() is None:
            _stop_child(process)
        for t in threads:
            t.join(timeout=3)
        if process is not None and process.stdout is not None:
            process.stdout.close()
        if any(t is not None and t.is_alive() for t in (stream_thread, monitor_thread)):
            # Never close a handle that a USB callback/gain worker might still
            # be using. Exiting this isolated process releases the descriptor.
            raise RuntimeError("RTL-SDR stream or gain worker failed to stop safely")
        if device is not None:
            device.close()
        if conn is not None:
            conn.close()
        if listener is not None:
            listener.close()
        diagnostics["iq_bytes_sent"] = forwarder.bytes_sent if forwarder is not None else 0
        diagnostics["sync_locks"] = guard.lock_count
        diagnostics["stream_error"] = reason
        if stream_errors and reason is None:
            diagnostics["shutdown_note"] = stream_errors[-1]

    # Fixed-gain fallback is safe ONLY before the first IQ block entered the
    # decoder. Do not retry at any time after the live stream has started.
    if (result != 0 and not cancelled.is_set() and _remaining(deadline) > 0
            and (forwarder is None or not forwarder.started)):
        diagnostics["fallback_reason"] = reason or "No live IQ delivered"
        print("Weather live gain unavailable before capture; using fixed gain for remaining pass.",
              flush=True)
        direct = list(command)
        _set_flag(direct, "--timeout", str(max(1, _remaining(deadline))))
        fallback_process = subprocess.Popen(direct)
        while fallback_process.poll() is None:
            if cancelled.is_set():
                _stop_child(fallback_process)
                break
            time.sleep(.1)
        result = int(fallback_process.wait())
    diagnostics["cancelled"] = cancelled.is_set()
    diagnostics["returncode"] = result
    try:
        (output / "satellite_live_gain.json").write_text(json.dumps(diagnostics, indent=2)+"\n",
                                                         encoding="utf-8")
    except OSError as exc:
        print("Weather gain diagnostics could not be saved: " + str(exc), flush=True)
    _emit(diagnostics)
    return 1 if cancelled.is_set() else result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deadline", type=int, required=True)
    parser.add_argument("--gain", type=float, required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command and args.command[0] == "--" else args.command
    cancelled = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: cancelled.set())
    raise SystemExit(run(command, deadline=args.deadline, gain=args.gain, cancelled=cancelled))


if __name__ == "__main__":
    main()
