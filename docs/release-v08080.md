# SDRCC 0.80.80 – Cleanup & Compatibility

- Retire the unused External Software version panel, API and dedicated assets.
- Preserve managed decoder installation and the legacy updater safety guard.
- Keep internal Bridge Display documentation on develop, outside the deployment manifest.
- Reject internal documentation in update preflight and retain all historical hashes for retained paths.
- Use release-based cache keys for Radio Control, Radio View and System CSS.
- Exercise optional AIS viewer setup and failure with stopped receiver services in the installer regression.

Existing manifest-based updaters copy files, not delete them. An upgraded station may retain inert retired Python/JS/test files until a separately validated cleanup migration; no active code loads them. Clean installs do not include those files. No local station data/configuration changes are included. Receiver assignment behavior is intentionally unchanged in this release.
