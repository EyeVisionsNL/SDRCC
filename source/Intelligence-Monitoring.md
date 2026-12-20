# Monitoring, alerts & recovery

[← Intelligence overview](intelligence.html)

<h2 id="monitoring">Enable monitoring</h2>

Open **Intelligence → Settings → Monitoring & recovery**. Enable **Monitor every minute** and save. Use Overview for current checks and open alerts, and Activity for history, recovery episodes and automatic AI assessments. Expand More analyses when needed.

Optional MQTT alerts and automatic AI analysis can be enabled. Anomaly Detection presents observations, not verified diagnoses; investigate before treating them as faults.

<img src="screenshots/intelligence-activity.webp" alt="Activity feed with retained incident observations." loading="lazy">

<h2 id="alert-actions">What do the alert buttons do?</h2>

- **Replay manoeuvre:** opens retained AIS movement in a separate tab without changing the alert.
- **Acknowledge:** marks the alert as seen. It remains open.
- **Normal manoeuvre:** approves the selected eligible vessel example. Review the AIS evidence first; the approval can contribute to local learning. The alert closes automatically when every retained opening example is normal and none were omitted. Review remaining examples individually. Older fully reviewed alerts may offer **Close reviewed alert**.
- **Reset alert:** closes this episode without deleting history or learning. Use this after reviewing an episode that cannot close automatically because examples were omitted. New observations can trigger another alert.
- **Recheck now:** reads fresh diagnostics without closing alerts or advancing scheduled checks.

Retained history limits what can be replayed. Hazard alerts are reviewed and reset, not marked as normal manoeuvres. See [Maritime Intelligence](intelligence-maritime.html#maritime-learning) for behaviour learning.

<h2 id="recovery">Automatic recovery</h2>

Enable **Auto AIS restart** or **Auto ADS-B restart** only for the corresponding installed receiver. These are guarded recovery options for confirmed decoder input stalls, once per incident with a 15-minute cooldown per decoder. Receiver ownership and update guards apply; maritime alerts cannot trigger receiver recovery.

Station Health provides a snapshot. **Analyze with AI** offers advice rather than repairing the station. Review recovery episodes in Activity.

<h2 id="station-memory">Station Memory</h2>

Stored notes and selected logs are reported observations, not verified diagnoses. Informational normal manoeuvres can be retained as bounded notes. Learning from eligible approvals is independent of Station Memory retention.

<img src="screenshots/intelligence-memory.webp" alt="Station Memory and stored observations." loading="lazy">

For spoken alerts, see [Voice alerts & Marine Speech Recognition](intelligence-voice.html#voice-alerts).
