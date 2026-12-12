"""Optional offline Marine replay transcription; never controls a receiver."""
from __future__ import annotations

import logging
import os
from pathlib import Path
import subprocess
import tempfile
import time
from typing import Any

LOG = logging.getLogger(__name__)
RUNTIME = Path(__file__).resolve().parents[1] / "data" / "traffic_voice" / "whisper"
MODEL = RUNTIME / "ggml-small-q5_1.bin"
CLI = RUNTIME / "src" / "build" / "bin" / "whisper-cli"
ENABLED = RUNTIME / "enabled"
THREADS = 2
TIMEOUT = 180


def status() -> dict[str, Any]:
    installed = CLI.is_file() and os.access(CLI, os.X_OK) and MODEL.is_file()
    enabled = ENABLED.is_file()
    return {"installed": installed, "enabled": enabled,
            "available": installed and enabled, "model": "small-q5_1",
            "threads": THREADS}


def transcribe(wav: bytes) -> dict[str, str]:
    """Run one low-priority CPU inference; clean up temporary audio and text."""
    try:
        with tempfile.TemporaryDirectory(prefix="sdrcc-marine-asr-") as directory:
            source = Path(directory) / "clip.wav"
            output = Path(directory) / "transcript"
            source.write_bytes(wav)
            with (Path(directory) / "whisper.log").open("wb") as error_log:
                result = subprocess.run(
                    ["/usr/bin/nice", "-n", "10", str(CLI), "-m", str(MODEL),
                     "-f", str(source), "-t", str(THREADS), "-l", "auto",
                     "-ng", "-nt", "-otxt", "-of", str(output)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=error_log, timeout=TIMEOUT, check=False,
                )
            text_file = output.with_suffix(".txt")
            if result.returncode or not text_file.is_file():
                LOG.warning("Marine Whisper failed (exit %s)", result.returncode)
                return {"state": "error", "message": "Whisper failed; check the runtime."}
            text = " ".join(text_file.read_text(encoding="utf-8", errors="replace").split())[:4000]
            return {"state": "ready", "text": text} if text else {"state": "no_speech"}
    except subprocess.TimeoutExpired:
        LOG.warning("Marine Whisper timed out")
        return {"state": "error", "message": "Transcription timed out."}
    except Exception:
        LOG.exception("Marine Whisper error")
        return {"state": "error", "message": "Transcription unavailable."}


def run_worker(store: Any) -> None:
    """One worker, no extra queue; evicted clips are not retried or retained."""
    while True:
        try:
            if status()["available"]:
                job = store.claim_transcription()
                if job:
                    recording_id, wav = job
                    store.set_transcription(recording_id, transcribe(wav))
        except Exception:
            LOG.exception("Marine transcription worker")
        time.sleep(0.5)
