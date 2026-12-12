"""No model download or SDR hardware required for these integration tests."""
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from core import marine_transcription as asr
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
            Path(args[args.index("-of") + 1] + ".txt").write_text("Verkeerspost Rotterdam", encoding="utf-8")
            return subprocess.CompletedProcess(args, 0)
        with patch.object(asr.subprocess, "run", side_effect=fake_run):
            self.assertEqual(asr.transcribe(b"RIFF"), {"state": "ready", "text": "Verkeerspost Rotterdam"})

    def test_cli_timeout(self):
        with patch.object(asr.subprocess, "run", side_effect=subprocess.TimeoutExpired("whisper", 180)):
            self.assertEqual(asr.transcribe(b"RIFF")["state"], "error")


if __name__ == "__main__":
    unittest.main()
