#!/usr/bin/env python3
"""Bounded SDRCC log writer shared by the dashboard and core logger.

Lock a separate file across processes, and open the current log only while
holding the lock. A rotation must never leave another writer on an old inode.
No system logs, mission data or databases are modified.
"""
from pathlib import Path
import fcntl
import logging
import re
from datetime import datetime

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
LOG_FILE = LOG_DIR / "sdrcc.log"
LOG_MAX_BYTES = 10 * 1024 * 1024
LOG_BACKUP_COUNT = 3
MAX_RECORD_BYTES = 64 * 1024


def append_line(line, path=None):
    path = LOG_FILE if path is None else Path(path)
    path.parent.mkdir(exist_ok=True, parents=True)
    data = (str(line).rstrip("\n") + "\n").encode("utf-8", "replace")
    if len(data) > MAX_RECORD_BYTES:
        data = data[:MAX_RECORD_BYTES - 32].decode("utf-8", "ignore").encode("utf-8") + b" [record truncated]\n"
    with path.with_name(path.name + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists() and path.stat().st_size + len(data) > LOG_MAX_BYTES:
            # Drop only the oldest managed backup, never unrelated files.
            for index in range(LOG_BACKUP_COUNT - 1, 0, -1):
                source = path.with_name(f"{path.name}.{index}")
                if source.exists():
                    source.replace(path.with_name(f"{path.name}.{index + 1}"))
            path.replace(path.with_name(path.name + ".1"))
        with path.open("ab") as handle:
            handle.write(data)


def write(message, path=None):
    append_line(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {message}", path)


class StationLogHandler(logging.Handler):
    def emit(self, record):
        try:
            append_line(self.format(record))
        except Exception:
            self.handleError(record)


class QuietHTTPFilter(logging.Filter):
    """Hide routine successful polling, not writes, redirects or failures."""
    ANSI = re.compile(r"\x1b\[[0-9;]*m")
    POLL = re.compile(r'"(?:GET|HEAD) [^"\r\n]* HTTP/[0-9.]+" 2[0-9]{2}(?:\s|$)')

    def filter(self, record):
        if record.levelno != logging.INFO:
            return True
        return not self.POLL.search(self.ANSI.sub("", record.getMessage()))


logger = logging.getLogger("SDRCC")
logger.setLevel(logging.INFO)
logger.propagate = False

if not logger.handlers:
    handler = StationLogHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
    logger.addHandler(handler)


def info(message):
    logger.info(message)


def warning(message):
    logger.warning(message)


def error(message):
    logger.error(message)
