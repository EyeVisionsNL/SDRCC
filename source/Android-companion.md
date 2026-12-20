# SDRCC Mobile

SDRCC Mobile v2.0.8 — a companion to your running SDRCC station. Available tabs and controls depend on installed station features.

<h2 id="1-install-and-connect">1. Install and connect</h2>

Download the [official signed SDRCC Mobile APK (2.0.8)](https://github.com/EyeVisionsNL/SDRCC/releases/download/sdrcc-mobile-v15/SDRCC-Mobile.apk) on Android 8 or newer. Install it and enter your SDRCC computer's address, for example `192.168.1.50:8080`. Use the address of your own station.

The SDRCC computer runs the receivers and decoders. The Android app connects to that station for live maps, audio, selected controls and Intelligence. The ONLINE indicator shows the connection status.

<h2 id="2-turn-on-map-plugins">2. Marine traffic and 2D/3D maps</h2>

Open **Marine** and choose **2D AIS** or **3D Map**. In the 2D AIS map, enable the VTS sector and SDRCC ATIS plugins where installed. A validated ATIS/AIS match can highlight a possible speaker; not every transmission can be matched.

<img src="screenshots/android-ais-2d.webp" alt="Marine Traffic and the 2D AIS map with VTS sectors" width="240" loading="lazy"> <img src="screenshots/android-map-3d.webp" alt="Mobile 3D traffic map with vessel models, legend and photo panel" width="240" loading="lazy">

Use the 3D map to explore vessel models and labels at close range. The legend explains map layers and the Photo panel shows available information for a validated Marine ATIS match. See the [desktop traffic map guide](traffic-map.html) for more detail.

Marine Voice and AIS-catcher have separate start/stop controls. AIS can remain active while Marine Voice is off.

<img src="screenshots/android-marine-control.webp" alt="Independent Marine Voice and AIS-catcher controls" width="240" loading="lazy"> <img src="screenshots/android-audio.webp" alt="Audio filters, live audio, recent recordings and panel arrangement" width="240" loading="lazy">

Start Live Audio when Marine Voice is active. The Audio Filters panel offers listening options; the Last Four Recordings panel provides recent audio when available. Arrange panels to suit your preferred layout.

<h2 id="adsb">3. Aircraft tracking</h2>

Open **ADS-B** for the aircraft map and receiver status. Start or stop ADS-B reception using the available controls. The map shows received aircraft and available tracks; reception depends on your station and antenna.

<img src="screenshots/android-adsb.webp" alt="Live ADS-B aircraft map and active reception status" width="240" loading="lazy">

<h2 id="satellites-missions">4. Satellites and missions</h2>

**Sat** shows satellite tracking information, elevation, azimuth, range and upcoming planned passes. Check the TLE status: outdated orbital elements can reduce prediction accuracy.

**Missions** shows scheduler status, AUTO On/Off, active mission status and the latest successful satellite image when available. Mission planning and manual mission starts remain on the station computer. Receiver safety rules continue to apply.

<img src="screenshots/android-satellites.webp" alt="Satellite tracking and upcoming missions" width="240" loading="lazy"> <img src="screenshots/android-missions.webp" alt="Mission scheduler, reception status and latest satellite image" width="240" loading="lazy">

<h2 id="intelligence">5. Local AI Intelligence</h2>

When optional Local AI is enabled on the station, use the **Intelligence** tab to view the Overview, Ask AI, Activity, Station Memory and Settings. The model runs locally on the SDRCC station, using CPU or a tested Vulkan GPU in accordance with its settings, not on the Android phone. Cloud inference is not required.

Maritime Intelligence, vessel behaviour learning, adaptive map coverage and hazard awareness are station features; the phone uses the station’s Intelligence view. In v0.82.0, Normal manoeuvre closes a fully reviewed alert automatically; separate map geometry and retry progress are available in the reorganised Intelligence settings. The monitoring overview distinguishes open alerts from checks that are still collecting data or waiting for a baseline. See [Intelligence & Local AI](intelligence.html) for the available analyses and settings.

With station version 0.81.28 or newer, the last-24-hour ATIS / AIS correlation table in Maritime Intelligence fits all three columns (Stage, Recorded events and Ratio) at narrow mobile widths, wrapping long text. Update the station and refresh the app; no new APK is needed for this layout change.

<img src="screenshots/android-intelligence.webp" alt="Local AI status and Intelligence overview on Android" width="240" loading="lazy">

<h2 id="3-check-map-addresses">6. System and map connections</h2>

Open **System** for receiver and service status and the Available Components list. Installed components remain visible even if their services are stopped. Use Refresh to request current status.

<img src="screenshots/android-system.webp" alt="System Overview and available station components" width="240" loading="lazy"> <img src="screenshots/android-components.webp" alt="Available components and Map Connections settings" width="240" loading="lazy">

Go to **System → Settings → Map Connections** to configure reachable addresses for SDRCC, AIS-catcher and ADS-B. Open Desktop Dashboard for full station configuration. Authenticated operator access via Remote Display is not supported by the Android app.

Away from home? Connect your phone and SDRCC computer to the same private **Tailscale** network. Use the computer's Tailscale IP for the station and maps. See the [Tailscale setup instructions](https://github.com/EyeVisionsNL/SDRCC/blob/main/android/README.md#connect-from-outside-home-wi-fi-with-tailscale).

<h2 id="4-audio-and-updates">7. App updates</h2>

Tap the **↓** button in the Android header to check for updates to the signed APK (v2.0.8, version code 15). Choose Open APK and Update in Android; do not uninstall the existing app. The app checks the stable APK update feed, separately from the station software update.

Update SDRCC itself from the desktop dashboard under **System → Advanced Maintenance**. Web dashboard improvements reach the phone with the station update; use Refresh in the app afterwards. See [Updates & help](updates-and-troubleshooting.html).
