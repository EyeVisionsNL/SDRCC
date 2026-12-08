#!/usr/bin/env python3
"""Optional SDRCC feature selection.

Missing configuration enables legacy features but never enables optional Local AI.
"""
from pathlib import Path
import subprocess
import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FEATURES_CONFIG = PROJECT_ROOT / "config" / "features.yaml"
DEFAULT_FEATURES = {
    "ais": True,
    "adsb": True,
    "satellite": True,
    "traffic_voice": True,
    "radio_receiver": True,
    "local_ai": False,
}

def get_features():
    features = dict(DEFAULT_FEATURES)
    if not FEATURES_CONFIG.exists():
        return features
    data = yaml.safe_load(FEATURES_CONFIG.read_text(encoding="utf-8")) or {}
    configured = data.get("features", {}) if isinstance(data, dict) else {}
    if isinstance(configured, dict):
        for name in features:
            if name in configured:
                features[name] = (configured[name] is True if name == "local_ai"
                                  else bool(configured[name]))
    return features

def feature_enabled(name):
    return bool(get_features().get(name, True))


def decoder_available(role):
    """Intelligence presentation capability, not a running-state test.

    A confirmed missing readsb unit means ADS-B is not installed. Keep the
    UI available for stopped, masked or broken units and unknown probes,
    so a temporary failure cannot conceal controls needed for diagnosis.
    """
    unit = {"ais":"ais-catcher.service","adsb":"readsb.service"}[role]
    return feature_enabled(role) and _unit_available(unit)


def _unit_available(unit):
    try:
        result = subprocess.run(
            ["systemctl", "show", unit, "--property=LoadState", "--value"],
            capture_output=True, text=True, timeout=2, check=False,
        )
        return result.stdout.strip() != "not-found"
    except (OSError, subprocess.SubprocessError):
        return True


def adsb_available():
    return decoder_available("adsb")


def intelligence_features():
    flags=get_features()
    flags["ais"]=decoder_available("ais")
    flags["adsb"]=adsb_available()
    flags["atis"]=flags["ais"] and flags["traffic_voice"]
    flags["rf_reception"]=flags["ais"] or flags["adsb"]
    return flags
