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

## 1. Install

Open a terminal as your normal Ubuntu user:

```bash
sudo apt-get update
sudo apt-get install -y git
git clone --depth 1 --branch main https://github.com/EyeVisionsNL/SDRCC.git ~/SDRCC
cd ~/SDRCC
./install.sh
```

Do **not** use `sudo ./install.sh`: the installer asks for permissions when needed.

## 2. Configure

Enter your station name, coordinates and altitude. Follow the AIS-catcher prompts. Receivers can be connected and assigned later.

## 3. Open the dashboard

Visit `http://localhost:8080` on the SDRCC computer, or use its IP address on your trusted network. Open **System**.

![SDRCC System dashboard](https://raw.githubusercontent.com/EyeVisionsNL/SDRCC/e807e4aa5ca56bb72dc76efbea117077be94ce0a/images/system.webp)

**AIS setup later?** Stop active missions and Radio Receiver, then run `~/SDRCC/install.sh --ais-setup`. For existing stations, update with **System → Advanced Maintenance**.

Next: [[First steps]].
