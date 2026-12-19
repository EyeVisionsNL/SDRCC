# Intelligence & Local AI

<h2 id="setup">Optional Local AI</h2>

SDRCC runs its optional language model locally on the station computer. No cloud inference service is required. Install Local AI through the Intelligence settings when available. Model and engine downloads require internet access. Inference runs locally on CPU or a supported, tested Vulkan GPU. Reception has priority over AI tasks. Adjust CPU threads, Answer length and Address space limit conservatively; the latter is not a physical RAM reservation.

Available analyses depend on the features selected for your station. An AIS-only station does not need ADS-B or satellite analyses.

<h2 id="processing">CPU, Vulkan GPU and resource usage</h2>

Go to **Intelligence → Settings → Local AI management**. Install and enable Local AI first. If supported graphics hardware is detected, choose **Install &amp; test GPU engine** to install and benchmark the separate Vulkan engine using the existing Qwen3-4B model. A failed GPU test leaves the CPU engine unchanged.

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

*Earlier Local AI settings screenshot. Current v0.81.29 also includes separate GPU, Maritime Intelligence and Marine Speech controls described in this guide.*

<h2 id="maritime-learning">Maritime Intelligence: vessel behaviour learning</h2>

SDRCC learns from operator feedback on eligible, confirmed unusual course changes and circular manoeuvres. This is local, rule-based pattern learning, not retraining the language model. Review the AIS evidence and the vessel's replay if available before approving a manoeuvre. **Intelligence → Activity / Anomaly Detection** provides the alert actions with inline feedback.

- **Acknowledge:** mark the alert as seen. It remains open.
- **Reset alert:** close this alert. History and learnt examples remain; a new observation can trigger another alert.
- **Recheck now:** read fresh diagnostics without closing alerts or advancing scheduled checks.
- **Normal manoeuvre:** record operator feedback for the selected vessel. An eligible example is saved to local learning; the alert remains open. Missing context or other ineligible observations can be saved as notes without adding learning credit.

Three independent similar approvals are required to recognise a vessel-specific pattern, separated by at least 20 minutes. For a location pattern, three distinct vessels with similar manoeuvres in distinct observation windows are required. Duplicate feedback on the same window does not accelerate learning. SDRCC compares vessel type, location, direction and shape of turn, approach and speed; new or different behaviour still warns. Known patterns are informational, not an exemption for all movements. Water taxi feedback remains vessel-specific; it does not train a geographic pattern for other passenger vessels. Consistency and circular-movement checks remain independent.

<h3 id="passenger-context">Passenger services and nearby traffic</h3>

SDRCC recognises ferries, passenger vessels (including recognised Waterbus types) and recognised water taxis as passenger services. Open **Intelligence → Overview → View checks & alerts → Maritime Behaviour Awareness** for the current observation window and informational examples.

- **Possible traffic avoidance:** a sharp course change may be informational when distinct, closely time-matched AIS reports show another moving vessel ahead before the turn, closing and then increasing separation, and consistent ground movement. Optional regional map import is not required for this check.
- **Possible passenger stop:** a measured approach followed by at least three distinct stable stopped reports over at least 90 seconds within 75 m of the same imported ferry terminal may be informational. Enable regional map import and ensure the terminal is present in the map data. A generic dock or turning point alone does not qualify.

New or unexplained manoeuvres and independent AIS inconsistencies still warn. No vessel-type whitelist, complete route or timetable learning, collision prediction, verified intent or safety judgement is provided. The checks run locally on CPU without using the language model or GPU.

<h3 id="regional-map">Regional map import and learned zones</h3>

In **Intelligence → Settings → Local AI management → Maritime Intelligence**, set a valid Home Position and enable regional map import to download optional public OpenStreetMap features: turning basins/points, ferry terminals, berths and docks. Only a rounded regional bounding box is sent to public Overpass providers; never vessel identities or AIS reports. The service is free and results depend on coverage and availability. Imported context is advisory, not proof of normal or safe vessel behaviour.

- **Enable regional map import:** starts the background download. Watch the import status and mapped-feature count.
- **Pause map import:** stops using and refreshing imported map context. Downloaded features and learned behaviour are retained.
- **Resume map import:** reuses a saved matching-region cache immediately. A download is made only when due. Scheduled refresh is weekly; a failed refresh retains available previous data.
- **Refresh map:** request fresh regional data in the background. Requests are limited to once per hour; wait for the displayed retry period if a provider is temporarily unavailable.
- **Clear learned behaviour:** permanently removes vessel and location approvals, not downloaded map data, Station Memory or active alerts. Confirm by typing `CLEAR BEHAVIOUR` in the inline panel; Cancel changes nothing.

Map import is optional and independent of manoeuvre learning. Open the [2D/3D Traffic Map](traffic-map.html#intelligence-zones) and enable **Maritime intelligence zones** in the legend: blue points are mapped features, orange areas are learning zones and green areas are learned zones. The counts in the Maritime Intelligence settings show progress.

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
