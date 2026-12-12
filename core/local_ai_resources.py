"""Low-overhead Linux process accounting for owned AI and voice subprocesses.

CPU is a sampled percentage of total logical host CPU capacity. RSS is
resident process memory (not the configured address-space limit). Peaks are
retained in memory until the next completed subprocess or service restart.
Only explicitly tracked engine processes are measured, not the dashboard.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import threading
import time

_LOCK = threading.Lock()
_ACTIVE = {"ai": {}, "voice": {}, "asr": {}}
_LAST = {"ai": None, "voice": None, "asr": None}
_INTERVAL = 0.5


def _read(pid):
    try:
        root = Path("/proc") / str(pid)
        fields = (root / "stat").read_text().rsplit(")", 1)[1].split()
        ticks = int(fields[11]) + int(fields[12])
        identity = int(fields[19])
        memory = {}
        for line in (root / "status").read_text().splitlines():
            if line.startswith(("VmRSS:", "VmHWM:")):
                key, value = line.split(":", 1)
                memory[key] = int(value.split()[0]) * 1024
        return identity, ticks, memory.get("VmRSS"), memory.get("VmHWM")
    except (OSError, ValueError, IndexError):
        return None


class Sample:
    def __init__(self, process, group):
        self.pid = process.pid
        self.group = group
        self.stop = threading.Event()
        self.previous = None
        self.cpu = self.rss = None
        self.peak_cpu = self.peak_rss = None
        self.thread = None

    def read(self):
        row = _read(self.pid)
        if row is None:
            return
        identity, ticks, rss, hwm = row
        now = time.monotonic()
        with _LOCK:
            if self.previous is not None:
                old_id, old_ticks, old_time = self.previous
                if identity != old_id:
                    return
                elapsed = now - old_time
                if elapsed >= 0.05 and ticks >= old_ticks:
                    self.cpu = min(100.0, 100.0 * (ticks - old_ticks) /
                                   (os.sysconf("SC_CLK_TCK") * elapsed * (os.cpu_count() or 1)))
                    self.peak_cpu = max(self.peak_cpu or 0, self.cpu)
                elif elapsed < 0.05:
                    now, ticks = old_time, old_ticks
            self.previous = identity, ticks, now
            self.rss = rss
            if rss is not None:
                self.peak_rss = max(self.peak_rss or 0, rss, hwm or 0)

    def loop(self):
        while not self.stop.wait(0.1 if self.group == "voice" else _INTERVAL):
            self.read()


def start(process, group):
    # Test doubles or unavailable procfs must not affect engine execution.
    if type(getattr(process, "pid", None)) is not int:
        return None
    sample = Sample(process, group)
    try:
        sample.read()
        with _LOCK:
            _ACTIVE[group][sample] = sample
        sample.thread = threading.Thread(target=sample.loop, daemon=True,
                                         name="sdrcc-" + group + "-resources")
        sample.thread.start()
        return sample
    except (OSError, RuntimeError, ValueError):
        with _LOCK:
            _ACTIVE[group].pop(sample, None)
        return None


def finish(sample):
    if sample is None:
        return
    sample.stop.set()
    if sample.thread is not None:
        sample.thread.join(timeout=1)
    with _LOCK:
        _ACTIVE[sample.group].pop(sample, None)
        _LAST[sample.group] = {
            "cpu_percent": round(sample.peak_cpu, 1) if sample.peak_cpu is not None else None,
            "rss_bytes": sample.peak_rss,
        }


def snapshot():
    with _LOCK:
        result = {}
        for group, items in _ACTIVE.items():
            samples = list(items.values())
            cpu = [s.cpu for s in samples]
            rss = [s.rss for s in samples]
            result[group] = {
                "active": bool(samples),
                "cpu_percent": round(min(100.0, sum(cpu)), 1) if all(v is not None for v in cpu) else None,
                "rss_bytes": sum(rss) if all(v is not None for v in rss) else None,
                "last_peak": dict(_LAST[group]) if _LAST[group] is not None else None,
            }
        return result


def run_voice(args, *, timeout, check=False, input=None, **kwargs):
    """Equivalent to the existing bounded subprocess.run calls, with sampling."""
    return run_tracked(args, group="voice", timeout=timeout, check=check, input=input, **kwargs)


def run_tracked(args, *, group, timeout, check=False, input=None, **kwargs):
    if group not in _ACTIVE:
        raise ValueError("Unknown resource group")
    with subprocess.Popen(args, **kwargs) as process:
        sample = start(process, group)
        try:
            try:
                stdout, stderr = process.communicate(input=input, timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                process.kill()
                exc.stdout, exc.stderr = process.communicate()
                raise
            if check and process.returncode:
                raise subprocess.CalledProcessError(process.returncode, args, stdout, stderr)
            return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
        finally:
            finish(sample)
