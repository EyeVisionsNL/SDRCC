import subprocess
import sys
import time
import unittest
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
