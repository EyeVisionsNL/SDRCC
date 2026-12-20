# Intelligence & Local AI

<h2 id="setup">Start here</h2>

Intelligence helps you understand what your SDRCC station receives and how it is performing. The optional language model runs on your own computer, not in the cloud. Automatic maritime checks use local rules and do not require the model or a GPU.

1. Open **Intelligence → Settings**.
2. Install and enable Local AI if you want to ask questions or request AI analysis. Downloads require internet access; inference is local.
3. Enable **Monitor every minute** under **Monitoring & recovery** and save.
4. Open **Overview** to see station health, checks and alerts. For AIS stations, optionally enable regional map import under Maritime Intelligence.

You only need features that match your station. An AIS-only station does not need ADS-B or satellite analyses.

<h2 id="overview">What can I do?</h2>

- **Overview:** view the health of the station and open alerts. Select an observation to investigate it.
- **Ask AI:** choose the appropriate data source and ask a question, such as “Which vessels are currently within 10 km?” or “How has my AIS reception changed?”
- **Activity:** review observations, recovery attempts and past alerts.
- **Station Memory:** review retained notes and observations.
- **Settings:** manage the optional model, monitoring, map context, voice and transcription.

<h2 id="settings">Choose the guide you need</h2>

- <a id="monitoring" href="intelligence-monitoring.html">Monitoring, alerts & recovery</a> — understand alerts, review manoeuvres, and configure automatic recovery.
- <a id="maritime-learning" href="intelligence-maritime.html">Maritime Intelligence</a> — vessel behaviour learning, <a id="passenger-context" href="intelligence-maritime.html#passenger-context">passenger services and watertaxis</a>, <a id="hazard-awareness" href="intelligence-maritime.html#hazard-awareness">hazard awareness</a>, <a id="regional-map" href="intelligence-maritime.html#regional-map">map import</a>, <a id="adaptive-coverage" href="intelligence-maritime.html#adaptive-coverage">adaptive coverage</a> and <a id="map-status" href="intelligence-maritime.html#map-status">download status</a>.
- <a id="marine-speech" href="intelligence-voice.html">Voice alerts & Marine Speech Recognition</a> — enable spoken alerts, Piper and optional Whisper transcription.
- <a id="processing" href="intelligence-reference.html">Advanced settings & reference</a> — CPU/Vulkan, resource usage, <a id="analysis" href="intelligence-reference.html#analysis">reception and mission analysis</a>, and technical behaviour and map rules.

Intelligence is an aid for reviewing received data. Its observations and map geometry are not safety guarantees or navigation guidance. Reviewed for SDRCC v0.82.6; screenshots may show earlier releases.

<img src="screenshots/intelligence-overview.webp" alt="Intelligence Overview with station status and recent activity." loading="lazy">
