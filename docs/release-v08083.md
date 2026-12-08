# SDRCC 0.80.83 – release candidate

- Preserve independent AIS-Catcher runtime upgrades; no external binary installation or downgrade in this release.
- Saved AIS plugin viewer status now records the executable identity. A changed binary or pre-identity status requests guarded repair while retaining the last known port until repair.
- Dashboard and managed worker use the same read-only repair decision. The old 0.70.15 worker can deploy the new files, but cannot run its successor's new viewer migration in the same process. Use Repair AIS map if requested; then Repair RWS data if needed. No automatic external runtime reinstall.
- CI tests the exact published main commit with its actual source verifier, source preflight, code deployment, and copied rollback script in a temporary station, full and optional variants. Actual systemd/radio services and privileged installation are not exercised.
- All existing config and data paths remain excluded; historical approved hashes retained. Code rollback does not revert external decoder binaries, root helper versions or sudoers; this is not a full machine snapshot. Preserve an independent station backup before production upgrade. Do not claim live main-to-RC or complete root-level rollback validation based on this fixture.
