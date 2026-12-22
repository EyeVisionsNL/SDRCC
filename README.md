<!-- SDRCC Christmas 2026 -->
<p align="center">
  <img src="images/christmas-2026.webp" width="100%" alt="SDRCC Merry Christmas and Happy New Year">
</p>
<!-- End Christmas banner -->

<p align="center">
  <img src="dashboard/static/assets/sdrcc.png" alt="SDRCC logo" width="260">
</p>

<h1 align="center">SDRCC — SDR Control Center</h1>

<p align="center">
  <strong>Listen · Decode · Analyze · Share</strong><br>
  Your receivers, your choice — marine, aviation, radio and satellite reception in one flexible ground station.
</p>

<p align="center">
  <img src="images/sdrcc-banner.webp" alt="SDRCC: marine, aviation and satellite reception" width="100%">
</p>

<p align="center">
  <a href="https://eyevisionsnl.github.io/SDRCC/"><strong>📖 Documentation & Wiki</strong></a> ·
  <a href="https://eyevisionsnl.github.io/SDRCC/installation.html"><strong>🔧 Installation guide</strong></a> ·
  <a href="https://eyevisionsnl.github.io/SDRCC/android-companion.html"><strong>📱 Android guide</strong></a> ·
  <a href="https://github.com/EyeVisionsNL/SDRCC/discussions"><strong>💬 Discussions</strong></a>
</p>

## 📡 What is SDRCC?

**SDRCC** is a flexible, self-hosted ground station for RTL-SDR receivers, with a browser-based control center. Listen to marine and aviation radio, track vessels and aircraft, receive satellite signals and let **Receiver Manager** coordinate your configured radios.

Build a dedicated marine station, an aircraft receiver, a radio listening station or a full multi-receiver ground station. **You decide what to receive.** There is no need to install every reception component.

No cloud account is required for reception or local AI. Initial installation, updates and optional online map, photo and model downloads require internet access.

**Current stable release: v0.82.10** · **Android companion: v2.0.8**

### One station, several worlds

- **🚢 Marine VHF + AIS:** Listen or scan channels, decode validated ATIS identities, see a *Possible Speaker*, replay recent transmissions and optionally view credited ship photographs.
- **✈️ Airband + ADS-B:** Hear aviation traffic and follow aircraft data.
- **📻 Radio Receiver:** Direct tuning, spectrum, waterfall and live browser audio.
- **🛰️ Satellite missions:** Plan passes, automate supported receptions and browse received images and mission results.
- **🔌 Receiver Manager:** Assign SDRs by serial number and manage temporary receiver handovers.
- **🚁 Emergency Monitor:** Optional alerts for configured emergency aircraft and vessels, with Home Assistant MQTT integration.
- **🗺️ 2D & 3D traffic maps:** MapLibre vessel and aircraft views, configurable emergency rings, ATIS highlights and Own Fleet identification.
- **🧠 Local AI Intelligence (optional):** Station health, reception analysis, maritime and aviation observations, unusual vessel movements and local voice alerts.
- **⚓ Remote Display (optional):** A synchronized, read-only traffic map for an additional display, with operator authentication.
- **🛠️ Managed updates and recovery:** Stable/Beta updates, receiver diagnostics and guarded recovery for supported failures.

![SDRCC Radio View with aircraft, ships and satellites](https://eyevisionsnl.github.io/SDRCC/screenshots/radio-view.webp)

## 🔧 Hardware requirements — before you install

**SDRCC is a real radio reception station, not an online ship or aircraft tracker.** Live reception depends on your own SDR hardware, antennas and local RF conditions. Installing the software alone will not provide live radio signals.

- **Computer:** an Ubuntu x86-64 PC or mini-PC with available USB ports. Local AI is optional; 16 GB RAM is recommended for it.
- **Receivers:** at least one compatible RTL-SDR USB dongle for a single reception task; two receivers are recommended for simultaneous independent reception, for example AIS and Marine VHF or AIS and ADS-B.
- **Antennas:** use antennas suited to the frequencies you want to receive. For useful range, an outdoor antenna mounted high and clear of obstructions (ideally on the roof, with a clear view of the horizon) is strongly recommended. Small indoor antennas can be used for initial testing but generally offer less coverage.
- **RF connections:** either use two separate antennas for two receivers or share a suitable broadband antenna through a proper RF splitter. A splitter must cover the required frequencies and introduces signal loss; it does not turn one receiver into two.
- **Coax and accessories:** use low-loss coaxial cable, suitable connectors and, where needed, band-specific filters or a low-noise amplifier (LNA). An amplifier is optional and excessive gain can overload a receiver.

| Reception | Antenna / frequency considerations |
| --- | --- |
| AIS + Marine VHF / ATIS | VHF antenna suitable for the marine band (approximately 156–162 MHz); two SDRs for simultaneous AIS and voice |
| Aviation voice | VHF airband antenna (approximately 118–137 MHz) |
| ADS-B | Dedicated 1090 MHz antenna recommended |
| Satellite reception | Antenna matched to the selected satellite frequency and polarization |
| General radio | Antenna appropriate for the desired frequency range |

A broadband antenna with a suitable splitter can be a practical starting point, but dedicated antennas often give better results, especially for ADS-B and satellite reception. Actual reception range depends on antenna placement, cable loss, local interference and terrain. Follow local rules and safe roof mounting, grounding and lightning-protection practices; use a qualified installer where needed.

[Read the hardware and installation guide →](https://eyevisionsnl.github.io/SDRCC/installation.html#hardware-requirements)

## 🎛️ Choose your own ground station

The graphical installer on Ubuntu Desktop lets you choose which components to install. Ubuntu Server users can make the choices in the terminal installer.

| Installation option | What it provides |
| --- | --- |
| ⚓ AIS | AIS-catcher and live maritime reception and vessel maps |
| ✈️ ADS-B | readsb and aircraft reception and maps |
| 🛰️ Satellites | SatDump, supported satellite reception and mission planning |
| 🎙️ Traffic Voice | Marine VHF, ATIS and aviation audio |
| 📻 Radio Receiver | Direct tuning, spectrum, waterfall and live listening |
| 🧠 Local AI | Optional local intelligence and voice alerts; 16 GB RAM recommended |

For example, select **AIS + Traffic Voice** for a marine-only station, **ADS-B** for an aviation receiver, or select all reception components for a complete ground station. Local AI is optional and disabled by default. The dashboard adapts to the selected features.

Compatible antennas and receivers are required for your chosen frequencies. Simultaneous receptions on different frequencies may need separate SDRs; the Receiver Manager coordinates supported handovers instead of letting services compete for the same device.

**Using a Raspberry Pi?** Choose the lightweight [AIS-ATIS Bridge](https://github.com/EyeVisionsNL/AIS-ATIS-Bridge) for an existing AIS-catcher station and a spare RTL-SDR. Full SDRCC is intended for Ubuntu x86-64 PCs.

## 🗺️ Live traffic maps & Remote Display

Track ships and aircraft using 2D and 3D maps, with vessel geometry, aircraft symbols, ATIS highlights, configurable emergency rings and a separate Own Fleet overlay for selected vessels, whether moving or stationary.

![SDRCC 3D traffic map](https://eyevisionsnl.github.io/SDRCC/screenshots/map-3d.webp)

Enable **Remote Display** under System → Advanced Maintenance for a synchronized, read-only map on a second screen. The operator controls the view, map position and zoom; viewers do not receive station controls. Use a trusted network or HTTPS and restrict access to separate decoder service ports.

![SDRCC read-only Remote Display](https://eyevisionsnl.github.io/SDRCC/screenshots/bridge-view.webp)

## 🧠 Optional Local AI Intelligence

The Intelligence workspace uses a local Qwen3-4B model with llama.cpp on the station's CPU. It can help explain station observations, reception statistics, maritime and aviation activity and supported anomalies. Browse recent activity, maintain station memory and inspect the evidence behind observations.

- Optional monitoring and guarded receiver recovery based on confirmed technical conditions.
- Unusual vessel movement alerts with access to native AIS replay where historical data is available.
- Basic or Piper neural voice alerts, including supported vessel names when voice preparation and event data permit.
- Peak CPU and memory information for AI and voice synthesis in Settings.

Maritime course observations can use imported water and corroborating bank/quay geometry to explain plausible low-speed harbour turns when received AIS positions support the manoeuvre. Independent hazard checks remain active. In the 2D/3D map legend, mapped reference points, pending learning zones and learned zones can be shown separately; hiding an overlay does not alter saved learning or monitoring.

![SDRCC Local AI Intelligence overview](https://eyevisionsnl.github.io/SDRCC/screenshots/intelligence-overview.webp)

The model download is approximately 2.5 GB; 16 GB system RAM is recommended. Reception takes priority. AI inference is advisory, not a navigation system or a receiver-control authority.

## 🎙️ Which ship was speaking?

SDRCC can match a **validated marine ATIS identity** against current AIS vessel data. The result is labelled **Possible Speaker** because not every transmission can be identified with certainty.

![Marine Traffic Voice with possible speaker and vessel photograph](images/traffic-marine-photo.webp)

![ATIS match on the traffic map](https://eyevisionsnl.github.io/SDRCC/screenshots/map-atis-match.webp)

[Explore Marine Voice, ATIS and the AIS map →](https://eyevisionsnl.github.io/SDRCC/marine-and-atis.html)

## 📚 Guides — the details live in the Wiki

| Guide | What you'll find |
| --- | --- |
| [🔧 Installation](https://eyevisionsnl.github.io/SDRCC/installation.html) | Requirements, setup and first dashboard login |
| [🔌 First steps](https://eyevisionsnl.github.io/SDRCC/first-steps.html) | Receiver bindings and first reception |
| [🚢 Marine & ATIS](https://eyevisionsnl.github.io/SDRCC/marine-and-atis.html) | VHF, ATIS/AIS matching, recordings and vessel photos |
| [📻 Radio & aircraft](https://eyevisionsnl.github.io/SDRCC/radio-and-aircraft.html) | Radio Receiver, Airband and ADS-B |
| [🛰️ Satellite missions](https://eyevisionsnl.github.io/SDRCC/satellite-missions.html) | Mission Planner, reception and results |
| [📱 Android app](https://eyevisionsnl.github.io/SDRCC/android-companion.html) | Mobile installation, maps and remote access |
| [🛠️ Updates & help](https://eyevisionsnl.github.io/SDRCC/updates-and-troubleshooting.html) | Stable/Beta updates and troubleshooting |

**[Open the complete SDRCC Wiki →](https://eyevisionsnl.github.io/SDRCC/)**

## 🚀 Quick installation

SDRCC is developed and tested on **Ubuntu Linux x86-64** (Desktop or Server). A compatible PC or mini-PC, antennas and RTL-SDR receivers are required. For Raspberry Pi OS 64-bit, see [AIS-ATIS Bridge](https://github.com/EyeVisionsNL/AIS-ATIS-Bridge) instead.

Run these commands as your normal Ubuntu user:

```bash
sudo apt-get update
sudo apt-get install -y git
git clone --depth 1 --branch main https://github.com/EyeVisionsNL/SDRCC.git ~/SDRCC
cd ~/SDRCC
bash install.sh
```

**Run `bash install.sh` without `sudo`.** On a fresh Ubuntu Desktop installation the graphical SDRCC Installer opens automatically. Select only the features you want; on headless systems follow the terminal prompts.

If AIS is selected, the AIS-catcher wizard opens automatically. Use **Copy setup code** in the SDRCC Installer when the wizard asks for its setup code, choose an RTL-SDR input (or NONE without connected hardware), configure the password and outputs, and click **Save & Close**. Return to SDRCC and click **Verify AIS setup**. The serial number is optional; bind receivers later. If needed, use **Open AIS wizard**, or defer setup and resume later with `bash install.sh --ais-setup`. If AIS is not selected, the wizard is skipped.

<p align="center">
  <img src="https://eyevisionsnl.github.io/SDRCC/screenshots/installer-feature-selection.webp" alt="Graphical feature selection" width="475">
  <img src="https://eyevisionsnl.github.io/SDRCC/screenshots/installer-ais-setup.webp" alt="AIS setup and copy setup code (code redacted)" width="475">
</p>

SDRCC starts automatically at boot. Installation without SDR receivers is supported; actual reception requires connected hardware and valid bindings.

Set Home Position and check receiver bindings for the features you selected. No satellite or aircraft installation is required for a marine-only station.

Already installed? Use **System → Advanced Maintenance** for updates. [Installation details and troubleshooting →](https://eyevisionsnl.github.io/SDRCC/installation.html)

## 📱 SDRCC Mobile

The optional **Android companion** connects to your running SDRCC station over trusted Wi-Fi or private Tailscale. Follow AIS and ADS-B, use 2D/3D maps, listen to Marine Voice, replay recordings and view satellite and Intelligence information when the corresponding features are enabled. Full receiver configuration and mission planning remain on the desktop. Authenticated operator access via Remote Display is not supported by the Android app.

<p align="center">
  <img src="https://eyevisionsnl.github.io/SDRCC/screenshots/android-marine-control.webp" alt="SDRCC Mobile Marine controls" width="220">
  <img src="https://eyevisionsnl.github.io/SDRCC/screenshots/android-map-3d.webp" alt="SDRCC Mobile 3D map" width="220">
  <img src="https://eyevisionsnl.github.io/SDRCC/screenshots/android-intelligence.webp" alt="SDRCC Mobile Intelligence" width="220">
</p>

[📲 Download the signed Android APK](https://github.com/EyeVisionsNL/SDRCC/releases/download/sdrcc-mobile-v15/SDRCC-Mobile.apk) · [Android Wiki guide](https://eyevisionsnl.github.io/SDRCC/android-companion.html)

## 🍓 Raspberry Pi & existing AIS stations

For a marine-only **Ubuntu x86-64 PC**, select AIS and Traffic Voice directly in the SDRCC installer, optionally add Radio Receiver, and leave ADS-B and Satellites unchecked. Without ADS-B, Traffic Voice displays the full-width Marine Voice + AIS workspace rather than the aviation panel.

For **Raspberry Pi OS 64-bit**, or an existing lightweight AIS-catcher station on Ubuntu, use **[AIS-ATIS Bridge](https://github.com/EyeVisionsNL/AIS-ATIS-Bridge)**. It is a separate project for Marine VHF, ATIS decoding and AIS vessel matching. Keep your existing AIS-catcher receiver running and use a second RTL-SDR for simultaneous voice reception. It does not install AIS-catcher or require full SDRCC.

**[Explore the AIS-ATIS Bridge guide →](https://eyevisionsnl.github.io/AIS-ATIS-Bridge/)**

## ❤️ Credits & acknowledgements

SDRCC builds on excellent independent open-source projects: [AIS-catcher](https://github.com/jvde-github/AIS-catcher), [SatDump](https://github.com/SatDump/SatDump), [readsb](https://github.com/wiedehopf/readsb), [RTLSDR-Airband](https://github.com/rtl-airband/RTLSDR-Airband) and [librtlsdr](https://github.com/steve-m/librtlsdr). Each retains its own authors and license.

Additional thanks to [MapLibre](https://maplibre.org/), [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), [OpenFreeMap](https://openfreemap.org/), [Qwen](https://huggingface.co/Qwen/Qwen3-4B-GGUF), [llama.cpp](https://github.com/ggml-org/llama.cpp), [Piper](https://github.com/OHF-Voice/piper1-gpl) and the voice model contributors for their independent work. Map data, software and models retain their respective attribution and license requirements.

Thanks to the vessel photographers and photo providers, including [Mark & Chris Prummel](https://markprummel.nl/), [Binnenvaartspotter.nl](https://www.binnenvaartspotter.nl/), [Rensen-Driessen](https://www.rensendriessen.com/building/our-ships/), [Wikimedia Commons](https://commons.wikimedia.org/) and other credited photographers. Photos remain the property of their respective rights holders. Thumbnails require permission or an appropriate license; source links, photographer credits and existing watermarks are retained. Approved Rensen-Driessen images carry the company's logo.

Special thanks to **Mbruins** for extensive testing and feedback. ❤️

## 📜 License & community

**Original SDRCC software:** GNU GPL-3.0-only — see [LICENSE](LICENSE). © 2026 EyeVisionsNL. The SDRCC logo, project branding and original project graphics are EyeVisionsNL assets. Third-party software, data and photographs have their own rights: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

**Stable:** SDRCC v0.82.10 · **Android:** v2.0.8 · Development happens on `develop`; stable releases use `main`.

**For monitoring, learning and experimentation only.** SDRCC, its AI assessments and its traffic maps are not certified navigation or safety systems.

[💬 Questions and ideas](https://github.com/EyeVisionsNL/SDRCC/discussions) · [🐛 Report an issue](https://github.com/EyeVisionsNL/SDRCC/issues) · [📖 Wiki](https://eyevisionsnl.github.io/SDRCC/)
