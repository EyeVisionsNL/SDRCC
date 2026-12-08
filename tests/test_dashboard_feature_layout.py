"""Render real dashboard variants; no SDR hardware or systemd required."""
from collections import Counter
from html.parser import HTMLParser
from itertools import product
from pathlib import Path
from types import SimpleNamespace
import unittest
from jinja2 import Environment

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = Environment(autoescape=True).from_string(
    (ROOT / "dashboard/templates/index.html").read_text(encoding="utf-8")
)

class Markup(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.ids = []
        self.tabs = set()
        self.activity = set()
        self.actions = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if "id" in values:
            self.ids.append(values["id"])
        if tag == "button" and "data-tab" in values:
            self.tabs.add(values["data-tab"])
        if "data-activity-key" in values:
            self.activity.add(values["data-activity-key"])
        if "data-action" in values:
            self.actions.append(values["data-action"])

class DashboardFeatures(unittest.TestCase):
    def test_all_32_installation_combinations(self):
        names = ("ais", "adsb", "satellite", "traffic_voice", "radio_receiver")
        for flags in product((False, True), repeat=len(names)):
            features = dict(zip(names, flags))
            with self.subTest(features=features):
                html = TEMPLATE.render(features=features, asset_version="test",
                    request=SimpleNamespace(args={}), url_for=lambda _, filename: "/static/" + filename)
                page = Markup(html)
                ais, adsb, sat, voice, radio = flags
                expected = {
                    "radio-view-ais-frame": ais, "radio-view-adsb-frame": adsb,
                    "radio-view-satellite-map": sat, "system-service-ais": ais,
                    "system-service-adsb": adsb, "receiver-assignment-ais": ais,
                    "receiver-assignment-adsb": adsb, "receiver-assignment-weather": sat,
                    "receiver-assignment-iss-voice": sat, "weather-rf-form": sat,
                    "iss-voice-settings-form": sat, "rx-ais-count": ais,
                    "rx-adsb-count": adsb, "rx-atis-received": ais and voice,
                    "rx-activity-chart": any(flags), "rx-radio-coverage": radio,
                    "receiver-assignments-form": ais or adsb or sat,
                    "tab-radio-view": ais or adsb or sat,
                    "tab-reception-analytics": any(flags),
                }
                for ident, enabled in expected.items():
                    self.assertEqual(ident in page.ids, enabled, ident)
                self.assertEqual("radio-view" in page.tabs, ais or adsb or sat)
                self.assertEqual("reception-analytics" in page.tabs, any(flags))
                self.assertEqual("start_ais" in page.actions, ais)
                self.assertEqual("start_adsb" in page.actions, adsb)
                self.assertEqual(page.activity, {
                    key for key, enabled in (
                        ("ais_on", ais), ("adsb_on", adsb), ("mission_on", sat),
                        ("marine_on", voice), ("airband_on", voice), ("radio_receiver_on", radio)
                    ) if enabled
                })
                self.assertFalse([key for key, count in Counter(page.ids).items() if count > 1])

if __name__ == "__main__":
    unittest.main(verbosity=2)
