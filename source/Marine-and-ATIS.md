# Marine voice & ATIS

<h2 id="listen-to-marine-vhf">Listen to marine VHF</h2>

Open **Traffic Voice → Marine Voice + AIS**. Choose a fixed channel or scan list, then adjust **Smart Gain** or manual gain and the **dB squelch**.

On an installation without ADS-B, Traffic Voice displays Marine Voice + AIS across the full width; the aviation panel and Airband + ADS-B start action are unavailable. General Radio Receiver can still be used for manual airband listening if installed.

The Marine channel filter and optional voice processing affect listening, not the separate ATIS decoding input. Excel channel-list import/export is available.

<img src="screenshots/marine-voice.webp" alt="Marine Voice and shared audio controls." loading="lazy">

*Marine Voice and shared audio controls.*

<img src="screenshots/traffic-voice.webp" alt="Traffic Voice monitor on a full installation showing marine and aviation reception panels." loading="lazy">

*Traffic Voice monitor on a full installation showing marine and aviation reception panels.*

<h2 id="which-ship-was-that">Which ship was that?</h2>

SDRCC validates the received **ATIS** identity and compares it with current AIS data. **Possible Speaker** shows a candidate vessel only when a suitable match exists; it is not a guaranteed identification.

<img src="screenshots/marine-recordings.webp" alt="Recent transmissions and vessel information; attribution remains visible." loading="lazy">

*Recent transmissions and vessel information; attribution remains visible.*

<h2 id="recordings-map-photos">Recordings, map &amp; photos</h2>

- **Replay or save** up to four recent Marine transmissions.
- **Desktop Auto** can follow a matched vessel while keeping the map's zoom.
- **Android** highlights the vessel but does **not** re-centre the map. Tap it for details.
- Optional ship photos show the photographer and a link to the original.

The separate **VTS Rijnmond** overlay requires the map plugins. Enable **VTS sector** and **SDRCC ATIS** in the AIS map plugin selector, where installed.

More: [Android app](android-companion.html).

For the integrated 2D/3D traffic display, vessel details, legend and read-only map sharing, see [2D / 3D Traffic Map](traffic-map.html) and [Remote Display](bridge-view.html). For AIS reception analysis and retained vessel history, see [Intelligence](intelligence.html).

<img src="screenshots/map-marine.webp" alt="Marine traffic in the 3D map with a vessel photo panel." loading="lazy">

*Marine traffic in the 3D map with a vessel photo panel.*

<h2 id="speech-recognition">Optional Marine Speech Recognition</h2>

SDRCC can transcribe recent Marine recordings locally using Whisper. In **Intelligence → Settings → Marine Speech Recognition**, choose the model, language and CPU or Vulkan processing device, download the selected model if needed, enable automatic transcription and save. Original audio and ATIS decoding are unchanged. Use Maritime vocabulary, the Rotterdam–Rijnmond profile or your own terms for local reporting points; verify uncertain words by replaying the recording.

See [Marine Speech Recognition setup and resources](intelligence-voice.html#marine-speech).
