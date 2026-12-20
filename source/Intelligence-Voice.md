# Voice alerts & Marine Speech Recognition

[← Intelligence overview](intelligence.html)

<h2 id="voice-alerts">Hear alerts from your station</h2>

1. Open **Intelligence → Settings → Voice alerts**.
2. Select Basic TTS or Piper Neural TTS, language, voice, volume and alert categories.
3. Use **Prepare voice** if required for Piper, then **Test voice**.
4. Enable voice alerts and allow audio playback in the browser tab.

Restore voice alerts after reload can retain the selection; browser autoplay rules still apply. Review alerts and replay links in Activity when available.

<h2 id="emergency-voice">Emergency Monitor voice alerts</h2>

Enable Emergency Monitor and the required categories under **System → Advanced Maintenance**. Then enable **Emergency Monitor Voice Alerts** and voice alerts under Intelligence → Settings → Voice alerts.

This speaks confirmed nearby detections of Lifeliners (air ambulances), police helicopters, KNRM lifeboats and water police vessels where the corresponding receiver feature is installed. MQTT publishing to Home Assistant is independent; HA schedules remain in HA. Test and clear events are not spoken as real detections.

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

Check the [CPU, Vulkan and usage guide](intelligence-reference.html#processing) if transcription is too slow or resource use is too high.
