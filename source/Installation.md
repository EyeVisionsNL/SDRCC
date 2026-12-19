# Install SDRCC

**Requirements:** Ubuntu Linux x86-64, internet access and suitable RTL-SDR hardware. A Raspberry Pi is not the reference platform for full SDRCC.

<h2 id="hardware-requirements">Hardware requirements — before you install</h2>

**SDRCC is a real radio reception station. Installing software alone does not provide live signals: you need physical SDR receivers, suitable antennas and a working RF connection.**

- **Computer:** Ubuntu x86-64 PC or mini-PC, internet access and free USB ports. Local AI is optional (16 GB RAM recommended).
- **RTL-SDR receivers:** One compatible USB dongle is enough for one reception task. Use two receivers for simultaneous independent tasks, such as AIS plus Marine VHF or AIS plus ADS-B. Receiver Manager can share receivers over time, but cannot create extra hardware.
- **Outdoor antennas:** For useful range, install suitable antennas high and clear of obstructions, preferably on the roof with a clear view of the horizon. An indoor antenna is fine for initial testing but generally gives less coverage.
- **Two antennas or an RF splitter:** Connect each SDR to its own antenna, or share a suitable broadband antenna through a proper RF splitter covering the required frequencies. A splitter divides the signal, introduces loss and does not replace a second SDR.
- **Coax and accessories:** Use low-loss coax, appropriate connectors and, if needed, a band-specific filter or low-noise amplifier (LNA). An LNA is optional; excessive gain may overload the receiver.

### Choose antennas for your reception

- **AIS / Marine VHF / ATIS:** Marine VHF antenna, approximately 156–162 MHz; two SDRs for simultaneous AIS and voice.
- **Aviation voice:** VHF airband antenna, approximately 118–137 MHz.
- **ADS-B:** Dedicated 1090 MHz antenna recommended.
- **Satellites:** Antenna suitable for the selected frequency and polarization.
- **General radio:** Antenna suitable for the frequencies of interest.

### Two receiver examples

```text
Option A: separate antennas
Antenna A → SDR 1 → PC
Antenna B → SDR 2 → PC

Option B: shared broadband antenna
Antenna → RF splitter ┬→ SDR 1 → PC
                      └→ SDR 2 → PC
```

A broadband antenna with a suitable splitter can be a practical starting point. Dedicated antennas often give better results, especially at 1090 MHz and for satellite reception. Coverage depends on antenna height, terrain, interference and cable loss. Observe local rules and safe roof mounting, grounding and lightning-protection practices; use a qualified installer where needed.

For Raspberry Pi OS 64-bit, use [AIS-ATIS Bridge](https://eyevisionsnl.github.io/AIS-ATIS-Bridge/) with an existing AIS-catcher installation and a second RTL-SDR for simultaneous marine voice and AIS. Full SDRCC targets Ubuntu x86-64 PCs.

<h2 id="1-install">1. Launch the installer</h2>

Open a terminal as your normal Ubuntu user:

```text
sudo apt-get update
sudo apt-get install -y git
git clone --depth 1 --branch main https://github.com/EyeVisionsNL/SDRCC.git ~/SDRCC
cd ~/SDRCC
bash install.sh
```

On a fresh Ubuntu Desktop installation, SDRCC automatically opens its graphical installer in your local web browser. Keep the terminal open: Ubuntu may ask for your sudo password there. Do **not** run `sudo bash install.sh`.

On a headless Ubuntu Server, the terminal installer remains available. Existing SDRCC installations use **System → Advanced Maintenance** for updates.

<h2 id="optional-features">2. Choose your SDRCC features</h2>

The graphical **SDRCC Installer** lets you select the functions you want before installing. You do not need to install every receiver or decoder.

- **AIS:** AIS-catcher, maritime reception and vessel maps.
- **ADS-B:** readsb, aircraft reception and aviation maps.
- **Satellites:** SatDump, satellite reception and missions.
- **Traffic Voice:** Marine VHF, ATIS and aviation audio.
- **Radio Receiver:** Direct tuning, spectrum and waterfall.
- **Local AI (Optional):** Qwen3-4B, approximately 2.5 GB model download; 16 GB RAM recommended. Reception does not require AI.

The five reception features are selected by default; Local AI is not. For example, a marine-only station can select AIS and Traffic Voice, optionally Radio Receiver, and leave ADS-B and Satellites unchecked. A full ground station can select all reception features and optionally Local AI.

<img src="screenshots/installer-feature-selection.webp" alt="SDRCC graphical installer showing all six optional feature selections." loading="lazy">

*Choose the features for your station. Local AI is optional and requires at least 8 GB RAM and two CPU threads; 16 GB RAM is recommended.*

Choose **Install SDRCC**. The installer displays the current installation stage, progress bar and live installer output. The progress percentage represents installation stages, not an exact time estimate. See [Intelligence & Local AI](intelligence.html) for AI features.

<h2 id="2-configure">3. Finish AIS setup (if selected)</h2>

<h3 id="existing-ais">Already running AIS-catcher?</h3>

SDRCC v0.81.27 can adopt a supported existing managed AIS-catcher station when AIS is selected. The graphical installer shows a notice if an existing installation is detected. Before taking over, SDRCC checks compatibility and creates a private backup of the current configuration and service state.

- Supported setup: a completed AIS-catcher managed configuration using `/etc/AIS-catcher/aiscatcher.json`, managed port 8118 and one active RTL-SDR receiver in the configuration.
- The existing receiver configuration, passwords, outputs and viewer settings are retained; the completed AIS wizard is not repeated. The installer hands AIS reception over to SDRCC near the end, so plan for a brief reception interruption.
- Unsupported or incomplete configurations stop before SDRCC takes over. If a later installation step fails, the installer attempts to restore the previous AIS configuration and service state from the private backup. Retain the backup path printed in the installer; never share its contents.

After adoption, review Receiver Manager and Home Position, then start reception from SDRCC. Do not separately start AIS-catcher on the same assigned receiver.

<h3 id="new-ais">Fresh AIS-catcher installation</h3>

From SDRCC v0.81.5, the AIS-catcher wizard opens in a separate browser tab near the end of installation. If it does not open automatically, click **Open AIS wizard** in the installer.

1. When AIS-catcher asks for a setup code to set its password, return to the SDRCC Installer and click **Copy setup code**. Paste the code into the wizard. Never share your setup code or password.
2. Choose one RTL-SDR input, or **NONE** if no receiver is connected. The serial number is optional; bind the physical receiver later in SDRCC.
3. Configure the password and desired outputs, then choose **Save &amp; Close** in AIS-catcher.
4. Return to the SDRCC Installer, click **Verify AIS setup**, and wait for installation to complete. The code is no longer displayed by SDRCC after verification.

<img src="screenshots/installer-ais-setup.webp" alt="AIS setup stage with a redacted setup code, Copy setup code, Open AIS wizard and Verify AIS setup controls." loading="lazy">

*Actual SDRCC v0.81.5 installation test; the setup code has been deliberately redacted.*

The terminal installer prints the current setup code too, when available. If no code is shown but AIS-catcher requires one, inspect the current AIS-catcher service journal with `sudo journalctl -u ais-catcher -b --no-pager`. Do not share that log publicly.

If necessary, choose **Finish without AIS setup** and resume later. AIS setup is skipped entirely when AIS is not selected. Installation without SDR hardware is supported, but live reception requires connected receivers and correct bindings.

<h2 id="3-open-the-dashboard">4. Open the dashboard and configure the station</h2>

Visit `http://localhost:8080` on the SDRCC computer, or use its IP address on your trusted network. Open **System**. SDRCC starts automatically at boot; receiver services start on demand under SDRCC control.

Set the station name and real location, coordinates and altitude under **System → Advanced Maintenance → Home Position**. Satellite pass predictions and scheduler AUTO need a valid saved Home Position. Check the detected RTL-SDR serial numbers and assign receiver roles for the enabled features.

<img src="screenshots/system-overview.webp" alt="System overview: live host metrics, receiver inventory and service controls." loading="lazy">

*System overview: live host metrics, receiver inventory and service controls.*

**AIS setup later?** Stop active missions and Radio Receiver, then run `cd ~/SDRCC && bash install.sh --ais-setup`. For existing stations, update with **System → Advanced Maintenance**.

Next: [First steps](first-steps.html).
