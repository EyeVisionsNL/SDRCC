# Intelligence & Local AI

<h2 id="setup">Optional Local AI</h2>

SDRCC runs its optional language model locally on the station computer. No cloud inference service is required. Install Local AI through the Intelligence settings when available. Model and engine downloads require internet access. Inference runs locally on CPU or a supported, tested Vulkan GPU. Reception has priority over AI tasks. Adjust CPU threads, Answer length and Address space limit conservatively; the latter is not a physical RAM reservation.

Available analyses depend on the features selected for your station. An AIS-only station does not need ADS-B or satellite analyses.

<h2 id="settings">Intelligence settings</h2>

Open **Intelligence → Settings**. Each full-width section can be expanded or collapsed independently; status summaries remain visible.

- **Local AI management & AI Settings:** install, enable, manage or retest the local model and configure CPU/GPU processing, answer length and memory limits.
- **Monitoring & recovery:** scheduled checks, optional AI analysis, MQTT and guarded receiver recovery.
- **Maritime Intelligence:** regional map, hazard geometry, adaptive map coverage and learned behaviour.
- **Voice alerts:** speech engine, language, voice, volume and alert categories.
- **Marine Speech Recognition:** optional Whisper setup and transcription settings when Traffic Voice is installed.
- **Resource Usage:** expanded by default; last recorded CPU, RAM and GPU peaks for each available engine.

The settings layout does not change saved preferences. Maritime behaviour and hazard checks use local CPU rules, independently of optional language-model inference.

<h2 id="processing">CPU, Vulkan GPU and resource usage</h2>

Go to **Intelligence → Settings → Local AI management & AI Settings**. Install and enable Local AI first. If supported graphics hardware is detected, choose **Install &amp; test GPU engine** to install and benchmark the separate Vulkan engine using the existing Qwen3-4B model. A failed GPU test leaves the CPU engine unchanged.

- **Auto · tested Vulkan or CPU:** prefers the tested GPU; uses CPU when no verified GPU is available, a GPU startup error occurs or Marine Speech is already processing audio.
- **CPU:** runs inference without a GPU.
- **Vulkan GPU:** requires a successful GPU engine test. If Marine Speech is using the GPU, wait until it is idle or use Auto.

Set the processing device in **AI Settings** and save. Check the last analysis for the backend actually used. **Resource Usage** reports sampled peak CPU, resident RAM and, where available, GPU usage for the last Local AI inference, Voice Alerts synthesis and Marine Speech transcription. Very short jobs may not produce a measurement; peaks reset on a service restart. GPU usage is sampled per engine process, not total system GPU usage.

<h2 id="overview">Overview and Ask AI</h2>

Open **Intelligence → Overview** for scheduled checks, open alerts and missing data. Select a row for details, or expand More analyses. Station Health provides a snapshot; Analyze with AI offers advice rather than performing repairs.

In **Ask AI**, select the appropriate data source for your question. Live AIS supports a radius around Home Position; Vessel Search &amp; History uses retained native AIS-catcher history. Reception history contains station-wide samples, not unique vessels or aircraft. Conversation memory is limited to three recent short question-answer pairs in the browser tab; New Chat clears it.

<img src="screenshots/intelligence-overview.webp" alt="Intelligence Overview: station status and recent activity." loading="lazy">

*Intelligence Overview: station status and recent activity.*

<img src="screenshots/intelligence-ask.webp" alt="Ask AI workspace and data source selector." loading="lazy">

*Ask AI workspace and data source selector.*

<h2 id="monitoring">Monitoring, activity and recovery</h2>

Use **Intelligence → Settings → Monitoring &amp; recovery** to enable Monitor every minute and Save. Activity groups alerts, recovery episodes and automatic AI assessments. Anomaly Detection presents technical observations; investigate before treating them as faults.

Optional MQTT alerts and automatic AI analysis can be enabled. Auto AIS restart and Auto ADS-B restart are guarded recovery options for confirmed decoder input stalls, once per incident with a 15-minute cooldown per decoder. Receiver ownership and update guards apply.

Voice alerts offers Basic TTS or Piper Neural TTS, language, voice and volume. Check that alerts are enabled in the browser tab and audio playback is allowed. Use **Prepare voice** if required for Piper and **Test voice** to verify the selected voice. Review relevant alerts and replay links when available; the retained history limits what can be replayed.

**Emergency Monitor Voice Alerts:** enable the Emergency Monitor and the required categories under System → Advanced Maintenance, then enable this separate checkbox in Intelligence → Settings → Voice alerts and enable voice alerts. The same confirmed nearby detection stream used for Home Assistant can now speak about Lifeliners (air ambulances), police helicopters, KNRM lifeboats and water police vessels where the corresponding receiver feature is installed. MQTT publishing is independent; HA schedules remain in HA. Test and clear events are not spoken as real detections. Restore voice alerts after reload can retain the selection; browser autoplay rules still apply.

<img src="screenshots/intelligence-activity.webp" alt="Activity feed with retained incident observations." loading="lazy">

*Activity feed with retained incident observations.*

<img src="screenshots/intelligence-settings.webp" alt="Local AI management, monitoring, recovery and voice alert settings." loading="lazy">

*Earlier Local AI settings screenshot, before the collapsible section layout. See Intelligence settings above for the current v0.82.0 sections.*

<h2 id="maritime-learning">Maritime Intelligence: vessel behaviour learning</h2>

SDRCC learns from operator feedback on eligible, confirmed unusual course changes and circular manoeuvres. This is local, rule-based pattern learning, not retraining the language model. Review the AIS evidence and the vessel's replay if available before approving a manoeuvre. Open the alert in **Intelligence → Overview** or review its history in **Activity**.

- **Replay manoeuvre:** opens retained AIS movement in a separate tab without changing the alert.
- **Acknowledge:** marks the alert as seen. It remains open.
- **Normal manoeuvre:** records feedback for the selected vessel example, saving an eligible approval to local learning. The alert closes automatically once every retained opening example is marked normal and no examples were omitted. If more examples remain, review them individually. Older fully reviewed alerts may offer **Close reviewed alert**.
- **Reset alert:** closes this episode without deleting history or learned approvals. Use it after reviewing an episode that cannot close automatically because examples were omitted. New observations can trigger another alert.
- **Recheck now:** reads fresh diagnostics without closing alerts or advancing scheduled checks.

Three independent similar approvals are required to recognise a vessel-specific pattern, separated by at least 20 minutes. For a location pattern, three distinct vessels with similar manoeuvres in distinct observation windows are required. Duplicate feedback on the same window does not accelerate learning. SDRCC compares vessel type, location, direction and shape of turn, approach and speed; new or different behaviour can still warn. Ineligible examples may be saved as notes without learning credit. Water taxi feedback remains vessel-specific; it does not train a geographic pattern for other passenger vessels. All independent hazard checks remain active.

<h3 id="passenger-context">Passenger services and nearby traffic</h3>

SDRCC recognises ferries, passenger vessels (including recognised Waterbus types) and recognised water taxis as passenger services. Open **Intelligence → Overview → View checks & alerts → Maritime Behaviour Awareness** for the current observation window and informational examples.

- **Water taxis:** an isolated sharp course change confirmed by another report is measured and retained as an informational observation for a recognised water taxi, not an alert by itself. Independent inconsistent speed or position reports, persistent circling, repeated extreme turns and potential contact patterns still warn.
- **Possible traffic avoidance:** a sharp turn may be informational when closely time-matched AIS reports support another moving vessel ahead, closing and then increasing separation, with consistent ground movement. Optional regional map import is not required.
- **Possible passenger stop:** a measured approach followed by at least three distinct stable stopped reports over at least 90 seconds within 75 m of the same imported ferry terminal may be informational. A generic dock or turning point alone does not qualify.
- **Possible slow passenger turn:** a fast approach followed by two stable slow reports may be informational only when measured position legs agree with the reported courses.

These rules use reported vessel profiles and received movement, rather than a hardcoded Rotterdam route or timetable. Coverage and identification vary by station. There is no blanket vessel exemption, verified intent or assurance of safe operation.

<h3 id="hazard-awareness">Maritime Hazard Awareness</h3>

Open **Intelligence → Overview → View checks & alerts → Maritime Hazard Awareness**. Independent checks use multiple distinct, plausible AIS observations and, where required, optional mapped geometry. They run locally on CPU without the language model or GPU.

- **Persistent circular movement:** two separately corroborated near-return turns in a continuous history spanning at least eight minutes.
- **Repeated alternating sharp course changes:** repeated extreme changes supported by measured moving ground legs, not an isolated turn.
- **Movement within mapped land:** multiple actual moving AIS positions inside explicitly mapped land, with plausible ground movement and no nearby or overlapping mapped water. A straight track line crossing land, or the absence of a mapped waterway, does not qualify. AIS/GPS errors, road transport and incomplete mapping can explain apparent movement on land.
- **Possible fixed-structure contact:** a measured approach towards a mapped bridge pier, quay or lock boundary/gate, rapid reported deceleration and repeated stable low-speed reports. Parallel passing is not contact evidence; normal passenger stops require additional caution. A separate water-edge stop pattern requires mapped water and excludes nearby ordinary stop context.
- **Possible vessel contact:** two time-matched, converging received tracks, previously moving and both abruptly stopping and remaining near each other in multiple reports.

These are retrospective indications for operator review, not confirmed collisions, steering faults, rudder failure or grounding diagnoses. Missing/sparse AIS and incomplete map geometry can miss real incidents or produce misleading observations. No prediction of future collision, water depth, bridge clearance or lock state is provided. Normal manoeuvre approvals do not suppress these hazard checks. Hazard alerts can be reviewed and reset; they cannot be marked as normal manoeuvres or trigger receiver recovery.

<h3 id="regional-map">Regional map import and learned zones</h3>

In **Intelligence → Settings → Maritime Intelligence**, set a valid Home Position and enable regional map import to download optional public OpenStreetMap features: turning basins/points, ferry terminals, berths and docks (approximately 56 × 56 km around the rounded station region). Separate hazard geometry covers approximately 17 × 17 km: explicitly mapped bridge piers, quays, lock boundaries/gates, selected land-use and water polygons. Bridge decks are not treated as piers. These are bounding regions, not reception radii.

- **Enable regional map import:** starts background downloads. Watch the separate regional point, structure and land/water statuses.
- **Pause map import:** stops using and refreshing base and adaptive map context, preserving downloaded data, saved download parts and learned behaviour.
- **Resume map import:** reuses usable matching-region caches and downloads when due. Scheduled refresh is weekly.
- **Refresh map:** requests fresh regional data in the background, at most once per hour. A failed refresh can retain a previous complete matching cache.
- **Clear learned behaviour:** permanently removes vessel and location approvals, not downloaded map data, Station Memory or active alerts. Confirm by typing `CLEAR BEHAVIOUR` in the inline panel; Cancel changes nothing.

Map import is optional and independent of manoeuvre learning. Public Overpass providers receive only the rounded regional bounds, never vessel identities or exact AIS reports. Availability and coverage vary. Imported geometry is incomplete and is not a navigation chart.

Open the [2D/3D Traffic Map](traffic-map.html#intelligence-zones) and enable **Maritime intelligence zones** in the legend: blue points are mapped features, orange areas are learning zones and green areas are learned zones. The layer shows mapped points and learning zones, not the complete imported hazard geometry.

<h3 id="adaptive-coverage">Adaptive coverage</h3>

With regional map import enabled, optionally select **Enable adaptive coverage** in Maritime Intelligence. SDRCC learns where the station repeatedly receives plausible fresh AIS reports, from coarse 0.125-degree cells (approximately 14 × 9 km at 52° latitude). A cell needs observations in at least three distinct ten-minute buckets within the preceding seven days. Up to 16 additional qualifying cells are selected by recurrence and recency; this is not a fixed circular range. Coverage starts collecting after opt-in and is not reconstructed retroactively.

SDRCC downloads structures and land/water geometry for the selected tiles, and extra mapped points outside the larger base point region. The same public providers receive only fixed padded tile bounds, not exact received positions, identities, times or observation counts. Base downloads have priority; at most one adaptive tile is downloaded per hour, with a six-hour per-tile failure retry, weekly refresh and 30-day cache validity. The adaptive status shows observed, selected and geometry-cached tiles. Allow time for coverage to grow.

**Disable adaptive coverage** retains the original regional map and cached tiles. **Pause map import** pauses both base and adaptive use.

<h3 id="map-status">Map status, partial downloads and retries</h3>

**Regional map import: Ready** means the regional map points are ready; it does not guarantee that the separate structures and land/water geometry have downloaded. Read the hazard geometry line and the Maritime Intelligence section status too.

- **Map geometry ready:** both required regional geometry groups have usable data. This does not guarantee geographic completeness.
- **Map data incomplete:** one or more geometry groups are missing. Other usable map data and independent AIS checks remain available.
- **Map refresh failed (cached):** a refresh failed, but previously downloaded usable matching geometry remains available.
- **Land/water parts saved: 3/4 · resumes automatically; partial data not active:** three of four subregion requests have been validated and saved locally. Wait for the next eligible retry; SDRCC resumes the first missing or invalid part, even after a restart. Only a complete validated set of four becomes active. A previous complete matching cache stays usable during the new download. Saved parts are retained for up to seven days.

The base retry delay is normally one hour; adaptive tiles have their own schedule. Diagnostics such as **Invalid map provider response**, HTTP errors or timeout describe the map download, not a radio or AI model fault. Keep map import enabled, check the retry countdown, and let the next attempt finish. Avoid repeatedly forcing refresh, deleting map files or clearing learned behaviour. Larger areas are split and bounded to protect reception and local memory. Public map data may remain incomplete even when all requests succeed.

<h2 id="marine-speech">Marine Speech Recognition (Whisper)</h2>

When Traffic Voice is installed, open **Intelligence → Settings → Marine Speech Recognition**. Optional offline transcription converts recent Marine Voice recordings to text with whisper.cpp. It is separate from ATIS decoding and does not change original recordings or replay.

If the status says the Whisper engine is not installed, prepare it on the SDRCC computer as the normal SDRCC service user (without sudo). The optional setup script downloads and tests the Small Q5 model and CPU engine, then tests Vulkan when the required hardware, drivers and build tools are available. It keeps the existing enable setting unchanged with `--prepare-only`:

```bash
cd ~/SDRCC
bash scripts/install/prepare_marine_whisper.sh --prepare-only
```

Use your actual SDRCC installation path if different. Refresh Intelligence after preparation.

1. Select a multilingual Whisper model (Base, Small, Medium or Large V3 / Turbo), language, CPU threads and **Processing device**. A small quantized model is a practical starting point for limited hardware; larger models require more resources and may not keep up with busy radio traffic.
2. Choose **Download selected model** if required. Select the downloaded model, enable **Enable automatic transcription**, and press **Save settings**. Downloading alone does not switch models.
3. Use Auto to prefer a usable Vulkan engine, or select CPU or Vulkan explicitly when available. Check the active model/backend and the Resource Usage card.
4. Optionally enable noise reduction, the hallucination filter, Maritime vocabulary and live AIS vessel context. Choose Rotterdam–Rijnmond or General marine, and add local reporting points in Custom vocabulary. AIS context may bias recognition; verify uncertain words against the audio.

Transcription is an aid for reviewing transmissions, not a confirmed transcript or identity. [Marine Voice guide →](marine-and-atis.html#speech-recognition)

<h2 id="analysis">Reception and mission analysis</h2>

Maritime Intelligence and Aviation Intelligence summarize received observations within a selected radius, not every vessel or aircraft in the area. Reception Performance compares the latest 24 hours with the preceding seven days. RF Optimization records a physical antenna, LNA or gain change and compares measurements; SDRCC does not change RF settings itself.

Mission Analyst reviews retained mission results; Mission Advisor provides pass advice, not reservations or automatic scheduling. Daily Briefing offers recent periods and available UTC archives. Station Memory stores notes and selected logs as reported observations, not verified diagnoses.

<img src="screenshots/intelligence-memory.webp" alt="Station Memory and stored observations." loading="lazy">

*Station Memory and stored observations.*

<img src="screenshots/reception-analytics.webp" alt="Reception Analytics showing AIS and ADS-B trends." loading="lazy">

*Reception Analytics showing AIS and ADS-B trends.*

<img src="screenshots/reception-timeline.webp" alt="ATIS statistics and receiver activity timeline." loading="lazy">

*ATIS statistics and receiver activity timeline.*
