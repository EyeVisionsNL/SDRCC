import subprocess
import sys
import time
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
from core import local_ai_resources as resources


class ResourceTests(unittest.TestCase):
    def test_idle_and_owned_process(self):
        with resources._LOCK:
            resources._LAST["ai"] = None
        self.assertEqual(resources.snapshot()["ai"]["cpu_percent"], 0)
        with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(2)"]) as process:
            sample = resources.start(process, "ai")
            try:
                time.sleep(0.7)
                data = resources.snapshot()["ai"]
                self.assertTrue(data["active"])
                self.assertGreater(data["rss_bytes"], 0)
                self.assertIsNotNone(data["cpu_percent"])
            finally:
                process.terminate()
                process.wait()
                resources.finish(sample)
        data = resources.snapshot()["ai"]
        self.assertFalse(data["active"])
        self.assertEqual(data["rss_bytes"], 0)
        self.assertGreater(data["last_peak"]["rss_bytes"], 0)

    def test_voice_capture_and_timeout(self):
        result = resources.run_voice([sys.executable, "-c", "print('ok')"],
                                     timeout=5, check=True, stdout=subprocess.PIPE)
        self.assertEqual(result.stdout.strip(), b"ok")
        with self.assertRaises(subprocess.TimeoutExpired):
            resources.run_voice([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.1)
        self.assertFalse(resources.snapshot()["voice"]["active"])

    def test_asr_peaks_are_separate(self):
        with resources._LOCK:
            resources._LAST["asr"] = None
        result = resources.run_tracked([sys.executable, "-c", "import time; time.sleep(0.7)"],
                                       group="asr", timeout=5)
        self.assertEqual(result.returncode, 0)
        data = resources.snapshot()["asr"]
        self.assertFalse(data["active"])
        self.assertGreater(data["last_peak"]["rss_bytes"], 0)

    def test_drm_counters_deduplicate_and_normalize(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fdinfo = root / "42" / "fdinfo"
            fdinfo.mkdir(parents=True)
            data = ("drm-driver: i915\n"
                    "drm-pdev: 0000:00:02.0\n"
                    "drm-client-id: 7\n"
                    "drm-engine-render: 100000000 ns\n"
                    "drm-engine-video: 200000000 ns\n"
                    "drm-engine-capacity-video: 2\n")
            (fdinfo / "3").write_text(data)
            (fdinfo / "4").write_text(data)
            old = resources._gpu_counters(42, root)
            self.assertEqual(len(old), 2)
            updated = data.replace("100000000 ns", "400000000 ns").replace("200000000 ns", "600000000 ns")
            (fdinfo / "3").write_text(updated)
            (fdinfo / "4").write_text(updated)
            new = resources._gpu_counters(42, root)
            self.assertAlmostEqual(resources._gpu_percent(old, new, 0.5), 60)
            self.assertIsNone(resources._gpu_percent({}, new, 0.5))
            self.assertIsNone(resources._gpu_percent(new, old, 0.5))
            self.assertEqual(resources._gpu_counters(99, root), {})

    def test_gpu_peak_retained_after_transcription(self):
        from types import SimpleNamespace
        key = ("i915", "0000:00:02.0", "7", "render")
        with patch.object(resources, "_read", return_value=(1, 0, 100, 100)), patch.object(resources, "_gpu_counters", side_effect=[{key: (0, 1)}, {key: (400000000, 1)}, {key: (500000000, 1)}]), patch.object(resources.time, "monotonic", side_effect=[0, 0, 0.5, 0.5, 1.0, 1.0]):
            sample = resources.Sample(SimpleNamespace(pid=42), "asr")
            sample.read()
            sample.read()
            sample.read()
        self.assertAlmostEqual(sample.peak_gpu, 80)
        self.assertAlmostEqual(sample.gpu, 20)
        resources.finish(sample)
        self.assertEqual(resources.snapshot()["asr"]["last_peak"]["gpu_percent"], 80)
        self.assertIsNone(resources.snapshot()["asr"]["gpu_percent"])

    def test_missing_procfs(self):
        with patch.object(resources, "_read", return_value=None):
            with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1)"]) as process:
                sample = resources.start(process, "voice")
                try:
                    self.assertIsNone(resources.snapshot()["voice"]["rss_bytes"])
                finally:
                    process.terminate()
                    process.wait()
                    resources.finish(sample)


if __name__ == "__main__":
    unittest.main()
