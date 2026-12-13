#!/usr/bin/env python3
"""Regression tests for station Home Position -> readsb synchronisation."""

import importlib.util
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

spec = importlib.util.spec_from_file_location(
    "readsb_position",
    ROOT / "scripts/sdrcc_sync_readsb_position.py",
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def check(label, condition):
    if not condition:
        raise SystemExit(f"FAIL: {label}")
    print(f"PASS: {label}")


with tempfile.TemporaryDirectory() as directory:
    path = Path(directory) / "readsb"
    path.write_text(
        'RECEIVER_OPTIONS="--device-type rtlsdr --device 24006572 --gain auto"\n'
        'DECODER_OPTIONS="--max-range 300 --lat 1.000000 --lon 2.000000 --write-json-every 1"\n'
    )

    before_receiver = path.read_text().splitlines()[0]

    changed = module.sync_file(path, 51.9126, 4.3417)
    text = path.read_text()

    check("existing readsb configuration changed", changed)
    check(
        "ADS-B dongle serial preserved",
        text.splitlines()[0] == before_receiver,
    )
    check("--lat synchronized", "--lat 51.912600" in text)
    check("--lon synchronized", "--lon 4.341700" in text)
    check("old latitude removed", "--lat 1.000000" not in text)
    check("old longitude removed", "--lon 2.000000" not in text)
    check("other decoder options preserved", "--max-range 300" in text)
    check("JSON option preserved", "--write-json-every 1" in text)


with tempfile.TemporaryDirectory() as directory:
    path = Path(directory) / "readsb"
    path.write_text(
        'RECEIVER_OPTIONS="--device-type rtlsdr --device UNBOUND_ADSB --gain auto"\n'
    )

    module.sync_file(path, 51.0, 4.0)
    text = path.read_text()

    check(
        "DECODER_OPTIONS created when missing",
        'DECODER_OPTIONS="--lat 51.000000 --lon 4.000000"' in text,
    )
    check("UNBOUND_ADSB preserved", "--device UNBOUND_ADSB" in text)


# Diagnostic changes must preserve manual gain, serial and other options.
for gain in ("--gain auto", "--gain=auto", "--gain auto-verbose", "--gain 38.6"):
    original = f'RECEIVER_OPTIONS="--device 24006572 {gain} --ppm 0"\n'
    expected = original.replace(gain, "--gain auto-verbose") if gain in ("--gain auto", "--gain=auto") else original
    actual = module.render_diagnostics(original)
    check(f"diagnostic gain: {gain}", actual == expected)
    check("diagnostics idempotent", module.render_diagnostics(actual) == actual)

check("packaged quiet command recognised",
      module.diagnostic_exec_action("[Service]\nExecStart=" + module.VENDOR_EXEC) == "install")
check("diagnostic drop-in recognised",
      module.diagnostic_exec_action("[Service]\nExecStart=" + module.VENDOR_EXEC + "\n" + module.DIAGNOSTIC_UNIT) == "already")
check("custom service preserved",
      module.diagnostic_exec_action("[Service]\nExecStart=/custom/readsb --quiet") == "custom")
check("quiet removed without changing other options",
      "--quiet" not in module.VERBOSE_EXEC and module.VERBOSE_EXEC == module.VENDOR_EXEC.replace(" --quiet ", " "))

check("gain config supports alternate variable and quotes",
      module.replace_gain("DEVICE_OPTIONS='--device 24006572 --gain=auto --ppm 0'\n", "auto-verbose")
      == "DEVICE_OPTIONS='--device 24006572 --gain auto-verbose --ppm 0'\n")
check("manual gain accepted", module.gain_value("manual", "38.6", True) == "38.6")
check("automatic logging off", module.gain_value("auto", "0", False) == "auto")
check("logging removal preserves options", module.logging_command("/usr/bin/readsb --quiet $RECEIVER_OPTIONS --net", True).split()
      == ["/usr/bin/readsb", "$RECEIVER_OPTIONS", "--net"])
check("logging can be disabled again", module.logging_command("/usr/bin/readsb $RECEIVER_OPTIONS", False).endswith(" --quiet"))
check("runtime verification", module.runtime_matches(["/usr/bin/readsb", "--gain", "auto-verbose"], "auto-verbose", True))
check("quiet mismatch detected", not module.runtime_matches(["/usr/bin/readsb", "--quiet", "--gain", "auto-verbose"], "auto-verbose", True))
try:
    module.gain_value("manual", "nan", True)
except module.SyncError:
    pass
else:
    raise AssertionError("Invalid gain accepted")
with tempfile.TemporaryDirectory() as temporary:
    original_dropin = module.DIAGNOSTIC_DROPIN
    module.DIAGNOSTIC_DROPIN = Path(temporary) / "90-sdrcc-diagnostics.conf"
    try:
        check("legacy diagnostics without deadline expire", module.diagnostic_deadline() == 0)
        module.set_diagnostic_deadline(True)
        check("15-minute diagnostics deadline persisted", 890 <= module.diagnostic_deadline() - module.time.time() <= 900)
        module.set_diagnostic_deadline(False)
        check("disabling logging removes deadline", not module.deadline_path().exists())
    finally:
        module.DIAGNOSTIC_DROPIN = original_dropin
print("PASS: readsb Home Position regression suite")
