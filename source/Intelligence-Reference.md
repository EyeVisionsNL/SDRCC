# Advanced settings & reference

[← Intelligence overview](intelligence.html)

<h2 id="processing">CPU, Vulkan GPU and resource usage</h2>

Go to **Intelligence → Settings → Local AI management & AI Settings**. Install and enable Local AI first. If supported graphics hardware is detected, choose **Install &amp; test GPU engine** to install and benchmark the separate Vulkan engine using the existing Qwen3-4B model. A failed GPU test leaves the CPU engine unchanged.

- **Auto · tested Vulkan or CPU:** prefers the tested GPU; uses CPU when no verified GPU is available, a GPU startup error occurs or Marine Speech is already processing audio.
- **CPU:** runs inference without a GPU.
- **Vulkan GPU:** requires a successful GPU engine test. If Marine Speech is using the GPU, wait until it is idle or use Auto.

Set the processing device in **AI Settings** and save. Check the last analysis for the backend actually used. **Resource Usage** reports sampled peak CPU, resident RAM and, where available, GPU usage for the last Local AI inference, Voice Alerts synthesis and Marine Speech transcription. Very short jobs may not produce a measurement; peaks reset on a service restart. GPU usage is sampled per engine process, not total system GPU usage.

The optional model runs locally after installation. Reception has priority over inference. Adjust CPU threads, Answer length and Address space limit conservatively; the latter is not a physical RAM reservation.

<img src="screenshots/intelligence-settings.webp" alt="Earlier settings layout showing local AI management and monitoring controls." loading="lazy">

*Earlier settings layout. Current controls are grouped in collapsible sections.*

<h2 id="analysis">Ask AI and reception analysis</h2>

In **Ask AI**, choose the appropriate source. Live AIS supports a radius around Home Position; Vessel Search & History uses retained native AIS-catcher history. Reception history contains station-wide samples, not unique vessels or aircraft. Conversation memory is limited to three recent short question-answer pairs in the browser tab; **New Chat** clears it.

<img src="screenshots/intelligence-ask.webp" alt="Ask AI workspace and data source selector." loading="lazy">

Maritime Intelligence and Aviation Intelligence summarize received observations within a selected radius, not every vessel or aircraft in the area. Reception Performance compares the latest 24 hours with the preceding seven days. RF Optimization records an antenna, LNA or gain change and compares measurements; SDRCC does not change RF settings itself.

Mission Analyst reviews retained mission results; Mission Advisor provides pass advice, not reservations or automatic scheduling. Daily Briefing offers recent periods and available UTC archives.

<img src="screenshots/reception-analytics.webp" alt="Reception Analytics showing AIS and ADS-B trends." loading="lazy">

<img src="screenshots/reception-timeline.webp" alt="ATIS statistics and receiver activity timeline." loading="lazy">

<h2 id="learning-rules">Detailed maritime behaviour rules</h2>

Three independent similar approvals are required to recognise a vessel-specific pattern, separated by at least 20 minutes. For eligible turn and circle location patterns, three distinct vessels with similar manoeuvres in distinct observation windows are required. SDRCC compares vessel type, location, direction and shape of turn, approach and speed. Ineligible examples may be stored as notes without learning credit. Water taxi feedback remains vessel-specific; approved speed drops also train vessel-specific patterns only, comparing initial speed, report duration, approach and location.

- **Reported speed decreases:** AIS report timing matters. The speed-drop rule considers a decrease from at least 6 kn to at most 0.5 kn, confirmed by three distinct fresh low-speed reports over at least 90 seconds. A mean decrease below 0.06 knots per second can be informational; this is not a measurement of actual braking. Three independent eligible approvals can establish a similar vessel-specific speed-drop pattern.
- **Recognised water taxis:** an isolated corroborated sharp turn or confirmed speed drop is informational by itself. Plausible displacement and repeated stationary reports within 40 m of the first stop can add stop context, but missing approach or positional inconsistency does not by itself turn the reported taxi speed drop into a speed-drop alert. Independent navigation consistency and hazard checks remain active.
- **Possible traffic avoidance:** a sharp turn can be informational if closely time-matched AIS reports show another moving vessel ahead, closing and then increasing separation, with consistent ground movement. Map import is not required.
- **Possible passenger stop:** measured approach and at least three distinct stable stopped reports over at least 90 seconds within 75 m of the same imported ferry terminal or berth. Generic docks or turning points alone do not qualify.
- **Possible slow passenger turn:** a measured fast approach followed by two stable slow reports can be informational when ground legs agree with reported courses. Aligned low-speed turning near mapped berths or turning points/basins may add normal context.

These rules indicate context, not verified intent or assurance of safe operation.

<h2 id="hazard-rules">Detailed hazard evidence</h2>

Open **Intelligence → Overview → View checks & alerts → Maritime Hazard Awareness**. Independent checks use multiple distinct, plausible AIS observations and, where required, optional mapped geometry. They run locally on CPU without the language model or GPU.

- **Persistent circular movement:** two separately corroborated near-return turns in a continuous history spanning at least eight minutes.
- **Repeated alternating sharp course changes:** repeated extreme changes supported by measured moving ground legs, not an isolated turn.
- **Movement within mapped land:** multiple actual moving AIS positions inside explicitly mapped land, with plausible ground movement and no nearby or overlapping mapped water. A straight track line crossing land, or the absence of a mapped waterway, does not qualify. AIS/GPS errors, road transport and incomplete mapping can explain apparent movement on land.
- **Possible fixed-structure contact:** a measured approach towards a mapped bridge pier, quay or lock boundary/gate, rapid reported deceleration and repeated stable low-speed reports. Parallel passing is not contact evidence; normal passenger stops require additional caution. A separate water-edge stop pattern requires mapped water and excludes nearby ordinary stop context.
- **Possible vessel contact:** two time-matched, converging received tracks, previously moving and both abruptly stopping and remaining near each other in multiple reports.

These are retrospective indications for operator review, not confirmed collisions, steering faults, rudder failure or grounding diagnoses. Missing/sparse AIS and incomplete map geometry can miss real incidents or produce misleading observations. No prediction of future collision, water depth, bridge clearance or lock state is provided. Normal manoeuvre approvals do not suppress these hazard checks. Hazard alerts can be reviewed and reset; they cannot be marked as normal manoeuvres or trigger receiver recovery.

<h2 id="map-download-rules">Map extents and download rules</h2>

The regional point region is approximately 56 × 56 km around the rounded station region; separate hazard geometry is approximately 17 × 17 km. These are bounding regions, not reception radii. Bridge decks are not treated as piers. Scheduled refresh is weekly.

Land/water begins with four parts. An oversized part subdivides into four smaller parts, up to two additional subdivision levels (at most 64 leaves). The total displayed parts can grow. Validated parts are saved for up to seven days; only the complete validated set becomes active. During refresh, a previous complete matching cache can stay active. Downloads are bounded to protect reception and memory: up to 12 new part requests per attempt, with up to two providers per part and a 5 MB response limit. Large responses are subdivided rather than parsed as truncated JSON. Provider errors can include size limits, timeout or a non-JSON response; both provider errors can be retained for diagnosis. Base retries are normally hourly.

<h2 id="adaptive-rules">Adaptive coverage rules</h2>

With regional map import enabled, optionally select **Enable adaptive coverage** in Maritime Intelligence. SDRCC learns where the station repeatedly receives plausible fresh AIS reports, from coarse 0.125-degree cells (approximately 14 × 9 km at 52° latitude). A cell needs observations in at least three distinct ten-minute buckets within the preceding seven days. Up to 16 additional qualifying cells are selected by recurrence and recency; this is not a fixed circular range. Coverage starts collecting after opt-in and is not reconstructed retroactively.

SDRCC downloads structures and land/water geometry for the selected tiles, and extra mapped points outside the larger base point region. The same public providers receive only fixed padded tile bounds, not exact received positions, identities, times or observation counts. Base downloads have priority; at most one adaptive tile is downloaded per hour, with a six-hour per-tile failure retry, weekly refresh and 30-day cache validity. The adaptive status shows observed, selected and geometry-cached tiles. Allow time for coverage to grow.

**Disable adaptive coverage** retains the original regional map and cached tiles. **Pause map import** pauses both base and adaptive use.

Return to [Maritime Intelligence](intelligence-maritime.html) for the controls and status explanations.
