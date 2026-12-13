"""Optional offline Marine replay transcription; never controls a receiver."""
from __future__ import annotations

import hashlib
import io
import json
import shutil
import threading
import urllib.request
import logging
import re
import wave
import unicodedata
import os
from pathlib import Path
import subprocess
import tempfile
import time
from typing import Any

from core import local_ai_resources, traffic_voice_denoise, marine_vocabulary

LOG = logging.getLogger(__name__)
RUNTIME = Path(__file__).resolve().parents[1] / "data" / "traffic_voice" / "whisper"
SETTINGS = RUNTIME / "settings.json"
# Multilingual GGML weights from the official whisper.cpp model repository.
# Published SHA-1 checksums; rounded MiB budgets for download and disk checks.
MODELS = {
    "base": ("ggml-base.bin", "465707469ff3a37a2b9b8d8f89f2f99de7299dac", 142),
    "small-q5_1": ("ggml-small-q5_1.bin", "6fe57ddcfdd1c6b07cdcc73aaf620810ce5fc771", 182),
    "small-q8_0": ("ggml-small-q8_0.bin", "bcad8a2083f4e53d648d586b7dbc0cd673d8afad", 252),
    "small": ("ggml-small.bin", "55356645c2b361a969dfd0ef2c5a50d530afd8d5", 466),
    "medium-q5_0": ("ggml-medium-q5_0.bin", "7718d4c1ec62ca96998f058114db98236937490e", 514),
    "medium-q8_0": ("ggml-medium-q8_0.bin", "e66645948aff4bebbec71b3485c576f3d63af5d6", 785),
    "medium": ("ggml-medium.bin", "fd9727b6e1217c2f614f9b698455c4ffd82463b4", 1536),
    "large-v3-turbo-q5_0": ("ggml-large-v3-turbo-q5_0.bin", "e050f7970618a659205450ad97eb95a18d69c9ee", 547),
    "large-v3-turbo-q8_0": ("ggml-large-v3-turbo-q8_0.bin", "01bf15bedffe9f39d65c1b6ff9b687ea91f59e0e", 834),
    "large-v3-turbo": ("ggml-large-v3-turbo.bin", "4af2b29d7ec73d781377bfd1758ca957a807e941", 1536),
    "large-v3-q5_0": ("ggml-large-v3-q5_0.bin", "e6e2ed78495d403bef4b7cff42ef4aaadcfea8de", 1152),
    "large-v3": ("ggml-large-v3.bin", "ad82bf6a9043ceed055076d0fd39f5f186ff8062", 3072),
}
DEFAULTS = {"model": "small-q5_1", "threads": 2, "language": "auto", "device": "auto",
            "denoise": False, "vocabulary": False, "ais_context": False,
            "hallucination_filter": True,
            "vocabulary_profile": "rotterdam_rijnmond", "custom_vocabulary": ""}
_LOCK = threading.RLock()
_download = None

def max_threads():
    # Keep two logical CPUs available for SDR reception on larger hosts.
    # Respect CPU affinity (including systemd CPUAffinity); never require a GPU.
    try:
        count = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        count = os.cpu_count() or 1
    return min(32, max(1, count - 2))


def default_settings():
    return {**DEFAULTS, "threads": min(DEFAULTS["threads"], max_threads())}

def normalize_settings(data):
    if not isinstance(data, dict):
        raise ValueError("Invalid settings.")
    result = default_settings()
    result.update(data)
    if set(result) != set(DEFAULTS):
        raise ValueError("Unknown speech recognition setting.")
    if not isinstance(result["model"], str) or result["model"] not in MODELS:
        raise ValueError("Unknown Whisper model.")
    if type(result["threads"]) is not int or not 1 <= result["threads"] <= max_threads():
        raise ValueError("Invalid CPU thread count.")
    if result["device"] not in ("auto", "cpu", "vulkan"):
        raise ValueError("Invalid processing device.")
    if result["language"] not in ("auto", "nl", "en", "de"):
        raise ValueError("Invalid language.")
    if any(type(result[key]) is not bool for key in ("denoise", "vocabulary", "ais_context", "hallucination_filter")):
        raise ValueError("Invalid toggle.")
    if result["vocabulary_profile"] not in marine_vocabulary.PROFILES:
        raise ValueError("Unknown vocabulary profile.")
    marine_vocabulary.custom_terms(result["custom_vocabulary"])
    return result

def settings():
    try:
        data = json.loads(SETTINGS.read_text(encoding="utf-8"))
        # A saved model and device survive a CPU-affinity or hardware change.
        if isinstance(data, dict) and type(data.get("threads")) is int and data["threads"] > max_threads():
            data["threads"] = max_threads()
        return normalize_settings(data)
    except (OSError, ValueError):
        return default_settings()

def model_path(model):
    return RUNTIME / MODELS[model][0]

def save_settings(data):
    if not isinstance(data, dict) or type(data.get("enabled")) is not bool:
        raise ValueError("Invalid enabled setting.")
    enabled = data["enabled"]
    prefs = normalize_settings({k: v for k, v in data.items() if k != "enabled"})
    with _LOCK:
        if enabled and (not backend_available(prefs) or not model_path(prefs["model"]).is_file()):
            raise ValueError("Install the selected model and Whisper engine first.")
        RUNTIME.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=RUNTIME, delete=False) as handle:
            temp = Path(handle.name)
            try:
                json.dump(prefs, handle, indent=2)
                handle.flush()
                os.replace(temp, SETTINGS)
            finally:
                temp.unlink(missing_ok=True)
        if enabled:
            ENABLED.touch()
        else:
            ENABLED.unlink(missing_ok=True)

def model_status():
    with _LOCK:
        return {"settings": settings(), "enabled": ENABLED.is_file(),
                "engine_installed": executable(CLI),
                "gpu_available": gpu_available(),
                "selected_backend": select_backend(settings())[0],
                "max_threads": max_threads(),
                "models": {key: {"installed": model_path(key).is_file(), "mib": row[2]}
                           for key, row in MODELS.items()},
                "download": dict(_download) if _download else None,
                "regional_terms": list(marine_vocabulary.ALL_REGIONAL)}

def start_download(model):
    global _download
    if not isinstance(model, str) or model not in MODELS:
        raise ValueError("Unknown model.")
    with _LOCK:
        if not CLI.is_file() or not os.access(CLI, os.X_OK):
            raise ValueError("Install the Whisper engine first.")
        if _download and _download["state"] == "downloading":
            raise ValueError("A model is already downloading.")
        if model_path(model).is_file():
            raise ValueError("Model is already installed.")
        if shutil.disk_usage(RUNTIME).free < (MODELS[model][2] + 128 + 256) * 1024**2:
            raise ValueError("Insufficient free disk space.")
        _download = {"model": model, "state": "downloading", "percent": 0}
        try:
            threading.Thread(target=_download_model, args=(model,), daemon=True,
                             name="marine-model-download").start()
        except RuntimeError:
            _download = None
            raise

def _download_model(model):
    filename, expected, mib = MODELS[model]
    target = model_path(model)
    part = target.with_suffix(".bin.part")
    try:
        digest = hashlib.sha1()
        count = 0
        limit = (mib + 128) * 1024**2
        url = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/" + filename
        with urllib.request.urlopen(url, timeout=30) as response, part.open("wb") as out:
            total = int(response.headers.get("Content-Length") or mib * 1024**2)
            deadline = time.monotonic() + 3600
            while True:
                block = response.read(1024 * 1024)
                if not block:
                    break
                count += len(block)
                if count > limit or time.monotonic() > deadline:
                    raise RuntimeError("Model download exceeded limit.")
                # Keep a free-space margin even if other station data grows during transfer.
                if shutil.disk_usage(RUNTIME).free < 256 * 1024**2 + len(block):
                    raise RuntimeError("Insufficient free disk space during model download.")
                digest.update(block)
                out.write(block)
                with _LOCK:
                    _download["percent"] = min(99, int(100 * count / max(1, total)))
        if digest.hexdigest() != expected:
            raise RuntimeError("Model checksum mismatch.")
        os.replace(part, target)
        with _LOCK:
            _download.update(state="ready", percent=100)
    except Exception as error:
        LOG.warning("Whisper model download failed: %s", error)
        with _LOCK:
            _download.update(state="error", error=str(error)[:200])
    finally:
        part.unlink(missing_ok=True)

CLI = RUNTIME / "src" / "build" / "bin" / "whisper-cli"
VULKAN_CLI = RUNTIME / "src" / "build-vulkan" / "bin" / "whisper-cli"
ENABLED = RUNTIME / "enabled"
THREADS = 2
TIMEOUT = 180
MAX_AIS_NAMES = 6
MAX_AIS_AGE = 120
MAX_AIS_DISTANCE_NM = 5


def executable(path):
    return path.is_file() and os.access(path, os.X_OK)


def gpu_available():
    """Only advertise a Vulkan build with an accessible hardware render node."""
    return (executable(VULKAN_CLI)
            and not (RUNTIME / "vulkan-unavailable").exists()
            and any(os.access(node, os.R_OK | os.W_OK)
                    for node in Path("/dev/dri").glob("renderD*")))


def select_backend(prefs):
    device = prefs.get("device", "auto")
    if device == "vulkan" or (device == "auto" and gpu_available()):
        return "vulkan", VULKAN_CLI
    return "cpu", CLI


def backend_available(prefs):
    backend, cli = select_backend(prefs)
    return gpu_available() if backend == "vulkan" else executable(cli)


def status() -> dict[str, Any]:
    prefs = settings()
    installed = backend_available(prefs) and model_path(prefs["model"]).is_file()
    enabled = ENABLED.is_file()
    return {"installed": installed, "enabled": enabled,
            "available": installed and enabled, "model": prefs["model"],
            "threads": prefs["threads"], "device": prefs["device"],
            "selected_backend": select_backend(prefs)[0]}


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


def spelling_prompt(prefs, channel=None, recording_id="") -> str:
    names = []
    if prefs["ais_context"]:
        try:
            from core import receiver_monitor
            payload, _ = receiver_monitor._read_ais_ships()
            names = ais_names(payload)
        except Exception:
            LOG.debug("AIS spelling context unavailable", exc_info=True)
    return marine_vocabulary.build_prompt(prefs, channel, recording_id, names)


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


# Conservative whole-transcript signatures only. Do not remove words or
# substrings from actual marine calls (including ship names and acknowledgements).
_HALLUCINATION_PATTERNS = tuple(re.compile(pattern) for pattern in (
    r"(?:c |copyright )?(?:tv|omroep) gelderland (?:19|20)\d{2}",
    r"(?:c|copyright) (?:tv|omroep) gelderland",
    r"ondertitels (?:ingediend|gemaakt|verzorgd) door (?:de )?amara org(?: gemeenschap)?",
    r"ondertiteling (?:door|van) (?:de )?amara org(?: gemeenschap)?",
    r"subtitles (?:by|provided by|created by) (?:the )?amara org(?: community)?",
    r"bedankt voor het kijken(?: en (?:vergeet niet te abonneren|tot de volgende keer))?",
    r"dank (?:je|u) voor het kijken",
    r"vergeet niet (?:om )?te abonneren",
    r"thanks for watching",
    r"thank you for watching",
    r"don t forget to subscribe",
    r"vielen dank (?:fürs|für das) zuschauen",
    r"danke (?:fürs|für das) zuschauen",
))


def known_hallucination(text: str) -> bool:
    normalized = unicodedata.normalize("NFKC", text).casefold().replace("©", " c ")
    normalized = " ".join(re.sub(r"[^\w]+", " ", normalized).split())
    return any(pattern.fullmatch(normalized) for pattern in _HALLUCINATION_PATTERNS)


def transcript_result(text: str, prefs) -> dict[str, str]:
    if not text:
        return {"state": "no_speech"}
    if prefs.get("hallucination_filter", True) and known_hallucination(text):
        # Keep replay and original audio available. Never assert there was no
        # actual speech merely because the model produced a known artefact.
        return {"state": "no_speech", "message": "Possible hallucination filtered. Replay audio to verify."}
    return {"state": "ready", "text": text}


def transcribe(wav: bytes, channel=None, recording_id="") -> dict[str, str]:
    """Run one low-priority inference; preserve CPU fallback and private audio."""
    try:
        with tempfile.TemporaryDirectory(prefix="sdrcc-marine-asr-") as directory:
            source = Path(directory) / "clip.wav"
            output = Path(directory) / "transcript"
            prefs = settings()
            source.write_bytes(preprocess(wav) if prefs["denoise"] else wav)
            prompt = spelling_prompt(prefs, channel, recording_id)
            prompt_args = ["--prompt", prompt] if prompt else []
            backend, cli = select_backend(prefs)
            if backend == "vulkan" and not gpu_available():
                return {"state": "error", "message": "Vulkan GPU unavailable; select CPU or Auto."}
            log_file = Path(directory) / "whisper.log"
            text_file = output.with_suffix(".txt")

            def infer(engine, use_gpu):
                text_file.unlink(missing_ok=True)
                with log_file.open("wb") as error_log:
                    return local_ai_resources.run_tracked(
                        ["/usr/bin/nice", "-n", "10", str(engine), "-m", str(model_path(prefs["model"])),
                         "-f", str(source), "-t", str(prefs["threads"]), "-l", prefs["language"],
                         *([] if use_gpu else ["-ng"]), "-nt", *prompt_args, "-otxt", "-of", str(output)],
                        group="asr",
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=error_log, timeout=TIMEOUT, check=False,
                    )

            result = infer(cli, backend == "vulkan")
            if backend == "vulkan":
                diagnostics = log_file.read_text(encoding="utf-8", errors="replace")
                gpu_used = bool(re.search(r"using Vulkan\d+ backend", diagnostics))
                if not gpu_used or result.returncode or not text_file.is_file():
                    LOG.warning("Marine Vulkan inference failed or GPU not used (exit %s)", result.returncode)
                    if prefs["device"] != "auto":
                        return {"state": "error", "message": "Vulkan inference failed; check GPU runtime."}
                    if result.returncode or not text_file.is_file():
                        # Auto retries only a failed job, never a timed-out job.
                        result = infer(CLI, False)
                    # If the Vulkan executable already completed on CPU, keep its text.

            if result.returncode or not text_file.is_file():
                LOG.warning("Marine Whisper failed (exit %s)", result.returncode)
                return {"state": "error", "message": "Whisper failed; check the runtime."}
            text = " ".join(text_file.read_text(encoding="utf-8", errors="replace").split())[:4000]
            return transcript_result(text, prefs)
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
                    channel = store.get_recording_channel(recording_id)
                    store.set_transcription(recording_id, transcribe(wav, channel, recording_id))
        except Exception:
            LOG.exception("Marine transcription worker")
        time.sleep(0.5)
