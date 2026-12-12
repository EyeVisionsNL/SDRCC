"""Optional offline Marine replay transcription; never controls a receiver."""
from __future__ import annotations

import io
import logging
import re
import wave
import os
from pathlib import Path
import subprocess
import tempfile
import time
from typing import Any

from core import local_ai_resources, traffic_voice_denoise

LOG = logging.getLogger(__name__)
RUNTIME = Path(__file__).resolve().parents[1] / "data" / "traffic_voice" / "whisper"
MODEL = RUNTIME / "ggml-small-q5_1.bin"
CLI = RUNTIME / "src" / "build" / "bin" / "whisper-cli"
ENABLED = RUNTIME / "enabled"
THREADS = 2
TIMEOUT = 180
MARITIME_TERMS = "VHF, ATIS, VTS, verkeerspost, sector, stuurboord, bakboord, opvarend, afvarend, loods, sluis, pilot, port side, starboard, over."
MAX_AIS_NAMES = 6
MAX_AIS_AGE = 120
MAX_AIS_DISTANCE_NM = 5


def status() -> dict[str, Any]:
    installed = CLI.is_file() and os.access(CLI, os.X_OK) and MODEL.is_file()
    enabled = ENABLED.is_file()
    return {"installed": installed, "enabled": enabled,
            "available": installed and enabled, "model": "small-q5_1",
            "threads": THREADS}


def ais_names(payload: Any) -> list[str]:
    """Bounded spelling hints only; never infer or assign a speaker."""
    from core import receiver_monitor as monitor

    candidates = []
    for ship in monitor._extract_list(payload, ("ships", "vessels", "targets", "data")):
        match = monitor._complete_ais_match({}, ship, max_age_seconds=MAX_AIS_AGE)
        distance = match.get("distance_nm")
        name = str(match.get("shipname") or "").strip()
        if not match.get("matched") or distance is None or not 0 <= distance <= MAX_AIS_DISTANCE_NM:
            continue
        if not 2 <= len(name) <= 32 or not re.fullmatch(r"[\w .&'/-]+", name):
            continue
        candidates.append((distance, name.upper()))
    names = []
    for _, name in sorted(candidates):
        if name not in names:
            names.append(name)
        if len(names) >= MAX_AIS_NAMES:
            break
    return names


def spelling_prompt() -> str:
    try:
        from core import receiver_monitor
        payload, _ = receiver_monitor._read_ais_ships()
        names = ais_names(payload)
    except Exception:
        LOG.debug("AIS spelling context unavailable", exc_info=True)
        names = []
    return MARITIME_TERMS + (" " + ", ".join(names) + "." if names else "")


def preprocess(wav: bytes) -> bytes:
    """Apply existing SpeexDSP to a private 16-kHz copy, never replay/ATIS."""
    processor = None
    try:
        with wave.open(io.BytesIO(wav), "rb") as source:
            if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, 16000):
                return wav
            pcm = source.readframes(source.getnframes())
        processor = traffic_voice_denoise.Denoiser("speex")
        frame = processor.frame_bytes
        padded = pcm + b"\x00" * ((-len(pcm)) % frame)
        # Keep each call small; the existing processor maintains frame state.
        step = frame * 10
        cleaned = b"".join(processor.process(padded[i:i + step]) for i in range(0, len(padded), step))[:len(pcm)]
        if len(cleaned) != len(pcm):
            return wav
        target = io.BytesIO()
        with wave.open(target, "wb") as output:
            output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            output.writeframes(cleaned)
        return target.getvalue()
    except Exception:
        LOG.debug("Marine denoise unavailable; using original audio", exc_info=True)
        return wav
    finally:
        if processor is not None:
            try:
                processor.close()
            except Exception:
                LOG.debug("Marine denoise cleanup failed", exc_info=True)


def transcribe(wav: bytes) -> dict[str, str]:
    """Run one low-priority CPU inference; clean up temporary audio and text."""
    try:
        with tempfile.TemporaryDirectory(prefix="sdrcc-marine-asr-") as directory:
            source = Path(directory) / "clip.wav"
            output = Path(directory) / "transcript"
            source.write_bytes(preprocess(wav))
            with (Path(directory) / "whisper.log").open("wb") as error_log:
                result = local_ai_resources.run_tracked(
                    ["/usr/bin/nice", "-n", "10", str(CLI), "-m", str(MODEL),
                     "-f", str(source), "-t", str(THREADS), "-l", "auto",
                     "-ng", "-nt", "--prompt", spelling_prompt(), "-otxt", "-of", str(output)],
                    group="asr",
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
