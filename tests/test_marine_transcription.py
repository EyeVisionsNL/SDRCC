"""No model download or SDR hardware required for these integration tests."""
import io
import json
import subprocess
import tempfile
import wave
import unittest
from pathlib import Path
from unittest.mock import patch

from core import marine_transcription as asr
from core import traffic_voice_audio as audio
from core.traffic_voice_audio import MarineRecordingStore


class MarineTranscriptionTests(unittest.TestCase):
    def test_completed_clips_only_and_single_claim(self):
        store = MarineRecordingStore()
        key, _ = store.observe_gated_chunk(b"\x00\x00" * 16000, 1)
        self.assertIsNone(store.claim_transcription())
        store.finish_if_idle(2)
        claimed, wav = store.claim_transcription()
        self.assertEqual(claimed, key)
        self.assertEqual(wav[:4], b"RIFF")
        self.assertIsNone(store.claim_transcription())
        store.set_transcription(key, {"state": "ready", "text": "Test"})
        self.assertEqual(store.list_recordings()[0]["transcription"]["text"], "Test")

    def test_evicted_result_does_not_reappear(self):
        store = MarineRecordingStore(recording_count=1)
        first, _ = store.observe_gated_chunk(b"\x00\x00" * 16000, 1)
        store.finish_if_idle(2)
        store.claim_transcription()
        second, _ = store.observe_gated_chunk(b"\x00\x00" * 16000, 3)
        store.finish_if_idle(4)
        store.set_transcription(first, {"state": "ready", "text": "Old"})
        self.assertEqual(store.list_recordings()[0]["id"], second)
        self.assertEqual(store.list_recordings()[0]["transcription"], {})

    def test_cli_output(self):
        def fake_run(args, **kwargs):
            self.assertEqual(args[:3], ["/usr/bin/nice", "-n", "10"])
            self.assertEqual(args[args.index("-t") + 1], "2")
            self.assertEqual(args[args.index("-l") + 1], "auto")
            self.assertEqual(args[args.index("--prompt") + 1], "VHF, Botlek.")
            self.assertEqual(kwargs["group"], "asr")
            Path(args[args.index("-of") + 1] + ".txt").write_text("Verkeerspost Rotterdam", encoding="utf-8")
            return subprocess.CompletedProcess(args, 0)
        with patch.object(asr.local_ai_resources, "run_tracked", side_effect=fake_run), patch.object(asr, "settings", return_value=dict(asr.DEFAULTS)), patch.object(asr, "spelling_prompt", return_value="VHF, Botlek."):
            self.assertEqual(asr.transcribe(b"RIFF"), {"state": "ready", "text": "Verkeerspost Rotterdam"})

    def test_default_settings_no_bias(self):
        self.assertFalse(asr.DEFAULTS["denoise"])
        self.assertFalse(asr.DEFAULTS["vocabulary"])
        self.assertFalse(asr.DEFAULTS["ais_context"])
        self.assertEqual(asr.spelling_prompt(asr.DEFAULTS), "")
        with self.assertRaises(ValueError):
            asr.normalize_settings({"threads": 99})
        with self.assertRaises(ValueError):
            asr.normalize_settings({"model": "../../wrong"})

    def test_settings_persist(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(asr, "RUNTIME", root), patch.object(asr, "SETTINGS", root/"settings.json"), patch.object(asr, "ENABLED", root/"enabled"):
                prefs = {**asr.DEFAULTS, "threads": 1, "language": "nl", "enabled": False}
                asr.save_settings(prefs)
                self.assertEqual(asr.settings()["language"], "nl")
                self.assertFalse(asr.settings()["denoise"])
                self.assertFalse(asr.ENABLED.exists())

    def test_cli_timeout(self):
        with patch.object(asr.local_ai_resources, "run_tracked", side_effect=subprocess.TimeoutExpired("whisper", 180)), patch.object(asr, "spelling_prompt", return_value="VHF."):
            self.assertEqual(asr.transcribe(b"RIFF")["state"], "error")

    def test_ais_context_only_validated_nearby(self):
        def vessel(name, distance, age=10, validated=1):
            return dict(shipname=name, distance_nm=distance, last_signal=age,
                        validated=validated, lat=51.9, lon=4.3, mmsi=244123456)
        payload = {"ships": [vessel("Nearby", 1), vessel("Far", 6),
                            vessel("Stale", 1, 999), vessel("Unvalidated", 1, validated=0)]}
        self.assertEqual(asr.ais_names(payload), ["NEARBY"])

    def test_denoise_preserves_duration_and_original(self):
        store = MarineRecordingStore()
        key, _ = store.observe_gated_chunk(b"\x01\x00" * 16001, 1)
        store.finish_if_idle(2)
        original = store.get_wav(key)
        class FakeDenoiser:
            frame_bytes = 640
            def process(self, data):
                return bytes(len(data))
            def close(self):
                pass
        with patch.object(asr.traffic_voice_denoise, "Denoiser", return_value=FakeDenoiser()):
            cleaned = asr.preprocess(original)
        self.assertNotEqual(cleaned, original)
        self.assertEqual(store.get_wav(key), original)
        with wave.open(io.BytesIO(cleaned), "rb") as handle:
            self.assertEqual(handle.getnframes(), 16001)
        with patch.object(asr.traffic_voice_denoise, "Denoiser", side_effect=RuntimeError("missing")):
            self.assertEqual(asr.preprocess(original), original)

    def test_save_uses_server_transcript(self):
        store = MarineRecordingStore()
        key, _ = store.observe_gated_chunk(b"\x00\x00" * 16000, 1)
        store.finish_if_idle(2)
        store.set_transcription(key, {"state": "ready", "text": "Sector Botlek"})
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(audio, "_marine_recordings", store), patch.object(audio, "SAVED_RECORDINGS_DIR", Path(directory)):
                result = audio.save_recording(key, {"transcription": {"text": "wrong"}})
                saved = json.loads((Path(directory) / result["metadata_filename"]).read_text())
                self.assertEqual(saved["transcription"]["text"], "Sector Botlek")
                self.assertIn("Sector Botlek", (Path(directory) / result["transcript_filename"]).read_text())


if __name__ == "__main__":
    unittest.main()
