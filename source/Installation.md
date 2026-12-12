# 🔧 Install SDRCC

**Requirements:** Ubuntu Linux x86-64, internet access and suitable RTL-SDR hardware. A Raspberry Pi is not the reference platform for full SDRCC.

## Hardware requirements — before you install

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

## 1. Launch the installer

Open a terminal as your normal Ubuntu user:

```bash
sudo apt-get update
sudo apt-get install -y git
git clone --depth 1 --branch main https://github.com/EyeVisionsNL/SDRCC.git ~/SDRCC
cd ~/SDRCC
bash install.sh
```

On fresh Ubuntu Desktop the graphical installer opens in your browser. Keep the terminal open for sudo prompts. Do **not** run the installer with sudo. Headless systems use the terminal installer.

## 2. Choose your SDRCC features

- **AIS** — AIS-catcher, maritime reception and vessel maps.
- **ADS-B** — readsb, aircraft reception and aviation maps.
- **Satellites** — SatDump, satellite reception and missions.
- **Traffic Voice** — Marine VHF, ATIS and aviation audio.
- **Radio Receiver** — direct tuning, spectrum and waterfall.
- **Local AI (Optional)** — Qwen3-4B, approximately 2.5 GB model download. Minimum 8 GB RAM and two CPU threads; 16 GB RAM recommended.

The five reception features are selected by default; Local AI is not. A marine-only station can select AIS and Traffic Voice, optionally Radio Receiver, and leave ADS-B and Satellites unchecked. Click **Install SDRCC** and follow the installation progress.

![Graphical SDRCC feature selection](screenshots/installer-feature-selection.webp)

## 3. Finish AIS setup (if selected)

From SDRCC v0.81.5 the AIS-catcher wizard opens in a separate browser tab. If necessary click **Open AIS wizard**.

1. When AIS-catcher requests a setup code, return to the installer and click **Copy setup code**, then paste it in the wizard. Never share your setup code or password.
2. Select one RTL-SDR input, or **NONE** without connected hardware. The serial number is optional; receiver binding can be completed later.
3. Set the password and desired outputs and click **Save & Close**.
4. Return to SDRCC and click **Verify AIS setup**. The installer finishes and the code is no longer shown by SDRCC.

![Actual installation test with setup code redacted](screenshots/installer-ais-setup.webp)

The terminal installer prints the current setup code when available. If needed, use `sudo journalctl -u ais-catcher -b --no-pager` to inspect the journal privately.

You can also choose **Finish without AIS setup** and resume later. No AIS wizard is needed if AIS was not selected. Installation without hardware is supported, but reception requires physical receivers.

## 4. Open the dashboard and configure the station

Visit `http://localhost:8080` or the station IP on your trusted network. SDRCC starts automatically at boot; receiver services start on demand. Set the real station location via **System → Advanced Maintenance → Home Position**. Connect your SDRs and assign receiver roles for the enabled features.

![SDRCC System dashboard](screenshots/system-overview.webp)

**AIS setup later?** Stop active missions and Radio Receiver, then run `cd ~/SDRCC && bash install.sh --ais-setup`. Existing stations update with **System → Advanced Maintenance**.

Next: [[First steps]].
