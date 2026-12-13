"""Low-overhead Linux process accounting for owned AI and voice subprocesses.

CPU is a sampled percentage of total logical host CPU capacity. RSS is
resident process memory (not the configured address-space limit). Peaks are
retained in memory until the next completed subprocess or service restart.
Only explicitly tracked engine processes are measured, not the dashboard.
Local AI and Marine Speech GPU peaks use Linux DRM per-client engine busy-time counters,
not global GPU load; unsupported drivers report no measurement.
"""
from __future__ import annotations

import os
import re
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

def _gpu_counters(pid, proc_root=Path("/proc")):
    """Read cumulative nanosecond engine counters, deduplicating shared DRM FDs."""
    result = {}
    try:
        entries = list((proc_root / str(pid) / "fdinfo").iterdir())
    except OSError:
        return result
    for entry in entries:
        try:
            fields = dict(line.split(":", 1) for line in entry.read_text().splitlines() if ":" in line)
            client = fields.get("drm-client-id", "").strip()
            driver = fields.get("drm-driver", "").strip()
            device = fields.get("drm-pdev", "").strip() or driver
            if not client or not driver:
                continue
            for key, raw in fields.items():
                if not key.startswith("drm-engine-") or key.startswith("drm-engine-capacity-"):
                    continue
                match = re.fullmatch(r"\s*(\d+)\s+ns\s*", raw)
                if not match:
                    continue
                engine = key[len("drm-engine-"):]
                capacity = int(fields.get("drm-engine-capacity-" + engine, "1").strip())
                if capacity < 1:
                    continue
                ident = (driver, device, client, engine)
                busy = int(match.group(1))
                if ident not in result or busy > result[ident][0]:
                    result[ident] = (busy, capacity)
        except (OSError, ValueError):
            continue
    return result


def _gpu_percent(previous, current, elapsed):
    """Busiest engine class as a percent of that class's capacity."""
    if elapsed < 0.05:
        return None
    engines = {}
    for key, (busy, capacity) in current.items():
        old = previous.get(key)
        if old is None or old[1] != capacity or busy < old[0]:
            continue
        engine = (key[0], key[1], key[3])
        engines[engine] = engines.get(engine, 0.0) + (busy - old[0]) / (elapsed * 1e9 * capacity)
    return min(100.0, 100.0 * max(engines.values())) if engines else None


class Sample:
    def __init__(self, process, group):
        self.pid = process.pid
        self.group = group
        self.stop = threading.Event()
        self.previous = None
        self.cpu = self.rss = None
        self.peak_cpu = self.peak_rss = None
        self.gpu = self.peak_gpu = None
        self.gpu_previous = None
        self.thread = None

    def read(self):
        row = _read(self.pid)
        if row is None:
            return
        identity, ticks, rss, hwm = row
        now = time.monotonic()
        counters = _gpu_counters(self.pid) if self.group in ("ai", "asr") else {}
        gpu_now = time.monotonic()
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
            if self.group in ("ai", "asr"):
                if self.gpu_previous is not None:
                    old_counters, old_time = self.gpu_previous
                    self.gpu = _gpu_percent(old_counters, counters, gpu_now - old_time)
                    if self.gpu is not None:
                        self.peak_gpu = max(self.peak_gpu or 0, self.gpu)
                self.gpu_previous = counters, gpu_now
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
            "gpu_percent": round(sample.peak_gpu, 1) if sample.peak_gpu is not None else None,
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
                "gpu_percent": round(max(s.gpu for s in samples if s.gpu is not None), 1)
                    if any(s.gpu is not None for s in samples) else None,
                "gpu_peak_active": round(max(s.peak_gpu for s in samples if s.peak_gpu is not None), 1)
                    if any(s.peak_gpu is not None for s in samples) else None,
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
