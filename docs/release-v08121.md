# SDRCC 0.81.21 — Emergency Monitor voice alerts

Enable **Emergency Monitor Voice Alerts** in Intelligence → Settings → Voice Alerts,
then enable voice alerts as usual. The existing browser-local speech settings and
selected language/voice are reused. The new category is off by default.

Confirmed nearby detections (air ambulance, police helicopter, KNRM and water police)
are spoken independently of anomaly monitoring. Existing distance, motion and repeat
rules remain authoritative. MQTT and Home Assistant are unchanged. No schedule is added.
Test and clear events are not spoken. Existing browser visibility and autoplay rules apply.

Previously prepared Piper voices retain their existing cache. New fixed phrases use
the retained Piper runtime and are cached in memory; legacy cache-only installations
can prepare named alerts to retain the runtime. If that runtime is unavailable or
busy, fixed Basic TTS is used for the emergency phrase. New voice preparations
include the new fixed WAV files.
