"""Offline checks for the optional 3DBAG overlay."""
import unittest
from core import traffic_map_nl_buildings as nl


class DutchBuildingsTests(unittest.TestCase):
    def test_extent_limits(self):
        self.assertEqual(nl.parse_extent("1736,20760,1738,20762"), (1736,20760,1738,20762))
        for bad in ("", "1736,20760,1900,20900", "https://example.com", "0,0,1,1"):
            with self.assertRaises(ValueError):
                nl.parse_extent(bad)

    def test_ground_relative_height_and_wgs84(self):
        row = {"type":"Feature", "properties":{"b3_h_maaiveld":-2, "b3_h_70p":12},
               "geometry":{"type":"Polygon","coordinates":[[[4.341,51.901],[4.342,51.901],
                            [4.342,51.902],[4.341,51.901]]]}}
        result = nl.normalize({"type":"FeatureCollection","features":[row]}, (1736,20760,1738,20762))
        self.assertEqual(result["features"][0]["properties"]["height_m"], 14)
        row["geometry"]["coordinates"] = [[[90000,440000],[90001,440000],[90001,440001],[90000,440000]]]
        with self.assertRaises(ValueError):
            nl.normalize({"type":"FeatureCollection","features":[row]}, (1736,20760,1738,20762))

    def test_incomplete_response_rejected(self):
        with self.assertRaises(ValueError):
            nl.normalize({"type":"FeatureCollection","features":[],"numberMatched":5000}, (1736,20760,1738,20762))


if __name__ == "__main__":
    unittest.main()
