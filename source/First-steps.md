# 🔌 First steps

Before you start, connect the correct antenna and coax to each RTL-SDR. For two simultaneous reception tasks use two physical receivers with separate antennas or a suitable RF splitter. See [hardware requirements and antenna examples](installation.html#hardware-requirements).

## 1. Assign receivers

If you installed without dongles, connect your receivers now and assign the physical serial numbers before starting reception. AIS setup may already be verified; an AIS configuration completed with NONE does not mean hardware is connected.

Under **System → Receiver hardware + bindings**, assign detected device serial numbers to **SDR1 / SDR2**, or select **None** for unused slots. USB indexes can change; serial numbers identify the SDR.

![Receiver bindings](https://raw.githubusercontent.com/EyeVisionsNL/SDRCC/e807e4aa5ca56bb72dc76efbea117077be94ce0a/images/system-services.webp)

## 2. Check their jobs

Open **Radio Control**. Verify which receiver is assigned to AIS, ADS-B or temporary listening. Receiver Manager manages handovers between services.

![Radio Control](https://raw.githubusercontent.com/EyeVisionsNL/SDRCC/e807e4aa5ca56bb72dc76efbea117077be94ce0a/images/radio-control.webp)

## 3. Test reception

Start **one service** and confirm its status. For voice, click the audio control and check browser permission, tab volume and speakers. Add the next task after the first works.

**Explore:** [[Marine and ATIS]] · [[Radio and aircraft]] · [[Satellite missions]] · [[Android companion]]

For missing signals, see [[Updates and troubleshooting]].
