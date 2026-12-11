"""Regression checks for retirement of the optional building overlay."""
import unittest
from pathlib import Path
from core import traffic_map_nl_buildings as retired
from core import bridge_display

ROOT = Path(__file__).resolve().parents[1]


class RetiredBuildingsTests(unittest.TestCase):
    def test_no_external_fetch(self):
        self.assertFalse(hasattr(retired, "fetch"))
        self.assertFalse(hasattr(retired, "UPSTREAM"))

    def test_no_route_or_bridge_access(self):
        app = (ROOT / "dashboard/app.py").read_text(encoding="utf-8")
        self.assertNotIn("/api/map-lab/nl-buildings", app)
        self.assertNotIn("from core import traffic_map_nl_buildings", app)
        self.assertNotIn("api_traffic_map_nl_buildings", bridge_display.PUBLIC_READ)


if __name__ == "__main__":
    unittest.main()
