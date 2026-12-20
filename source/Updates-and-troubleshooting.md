# Updates & help

<h2 id="update-from-sdrcc">Update from SDRCC</h2>

In **System → Advanced Maintenance**, check the offered version and notes. Finish active reception before starting a managed update.

**Stable = main; Beta = develop.** Current documented stable version: **SDRCC v0.82.6** (20 December 2026). Local station settings and receiver bindings are kept. Android has a separate [v2.0.8 update channel](android-companion.html#4-audio-and-updates).

<img src="screenshots/maintenance.webp" alt="Advanced Maintenance: SDRCC Update, AIS update protection and UI sound settings (operator password field obscured)." loading="lazy">

*Advanced Maintenance: SDRCC Update, AIS update protection and UI sound settings (operator password field obscured).*

<h2 id="release-highlights">Stable release highlights</h2>

- [Resumable map downloads](intelligence-maritime.html#map-status): land/water downloads preserve verified parts, subdivide oversized parts and resume after failures or restarts, retaining previous usable complete geometry.
- [Adaptive maritime coverage](intelligence-maritime.html#adaptive-coverage): optional additional map tiles based on repeated AIS reception, with bridge pier, quay, lock and land/water geometry.
- [Maritime Hazard Awareness](intelligence-maritime.html#hazard-awareness): independent indications of persistent circles, repeated extreme turns, mapped-land movement and possible fixed-structure or vessel contact. Advisory only.
- [Maritime behaviour learning](intelligence-maritime.html#maritime-learning): Normal manoeuvre closes a fully reviewed alert while preserving feedback and history; eligible approved speed drops can also contribute to vessel-specific learning.
- [Passenger-service behaviour context](intelligence-maritime.html#passenger-context): recognised water taxi isolated turns and confirmed speed drops are informational on their own; report timing, mapped berths and passenger-service profiles provide context. Independent hazard checks remain active.
- [Intelligence settings](intelligence.html#settings): full-width collapsible sections, grouped local AI management and model settings, and a dedicated Maritime Intelligence section.
- [Mobile Intelligence](android-companion.html#intelligence): responsive ATIS / AIS correlation table. Station dashboard improvements do not require a new APK.
- [Emergency Monitor Voice Alerts](intelligence-voice.html#emergency-voice): optional local Basic/Piper speech for confirmed emergency detections in addition to MQTT.
- [Local AI CPU and Vulkan GPU](intelligence-reference.html#processing) and [Marine Speech Recognition](intelligence-voice.html#marine-speech): choose a supported backend, optional Whisper model and review resource peaks.
- [Existing AIS-catcher installation](installation.html#existing-ais): detect and back up a supported configuration before handover, preserving settings and skipping the completed wizard.
- [Remote Display](bridge-view.html): synchronized operator-selected layers and read-only viewer.

This guide covers stable main; beta-only features are not included. Screenshots from earlier stable releases illustrate the workflow and may show older labels or layouts.

<h2 id="quick-checks">Quick checks</h2>

- **No dashboard:** Computer powered on, service running, correct IP and port.
- **Receiver missing/busy:** Check USB serial, System bindings, Traffic Voice and active missions.
- **No sound:** Browser audio permission, playback control, volume and squelch.
- **No vessel match:** A valid ATIS decode and current AIS data are needed; not every call matches.
- **Android maps blank:** Correct map URLs and enabled VTS sector / SDRCC ATIS plugins.
- **Satellite reception missing:** Mission status and logs, antenna, receiver and activity.
- **Remote access fails:** Tailscale connected on both computer and phone.
- **Regional map data incomplete or refresh failed:** open Intelligence → Settings → Maritime Intelligence and check the independent Structures, Land/water areas and retry countdown. Regional map import: Ready only describes the map points. If parts are saved (for example 3/4), leave map import enabled and wait. Oversized parts subdivide automatically, so the total can increase (for example 3/7). Previously complete matching geometry remains available if present. See [map status and retries](intelligence-maritime.html#map-status). Do not clear learned behaviour or delete the cache to retry a provider failure.
- **AI GPU unavailable:** check the GPU engine test status and use Auto or CPU if necessary.

<h2 id="update-failed">Update failed?</h2>

For **“Update source hash is not approved”**, report the exact file, version and channel. Do **not** change hashes or bypass the safety check.

For a bug report, include the version, reproduction steps, expected/actual result and a screenshot or relevant log. Remove private data first.

<img src="screenshots/logs.webp" alt="Live SDRCC logs, including service updates and receiver recovery events." loading="lazy">

*Live SDRCC logs, including service updates and receiver recovery events.*

[Report a bug](https://github.com/EyeVisionsNL/SDRCC/issues) · [Questions and ideas](https://github.com/EyeVisionsNL/SDRCC/discussions)

To remove SDRCC, run `~/SDRCC/uninstall.sh` and follow its prompts.

<h2 id="station-monitoring">Station monitoring and recovery</h2>

Review Receiver Inventory and runtime diagnostics in System. Recover receiver requires confirmation, sets the scheduler to MANUAL and resets the identified USB receiver only when allowed; review its status afterwards. Services do not automatically restart as part of this manual recovery.

For monitoring, guarded automatic decoder recovery and voice alerts, see [Intelligence](intelligence.html). Emergency Monitor in Advanced Maintenance can detect configured nearby emergency aircraft and vessels from received data and optionally send Home Assistant MQTT alerts or [local voice alerts](intelligence-voice.html#emergency-voice); it needs no additional SDR. For viewer connectivity, see [Remote Display](bridge-view.html).

<img src="screenshots/emergency-monitor.webp" alt="Emergency Monitor settings and recent emergency traffic detections." loading="lazy">

*Emergency Monitor settings and recent emergency traffic detections.*
