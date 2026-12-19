# Remote Display

<h2 id="enable">Enable Remote Display</h2>

Remote Display was previously called Bridge View. The existing viewer URL remains unchanged.

On the operator computer, open **System → Advanced Maintenance → Remote Display**. For first activation, use a browser on the SDRCC host at `http://127.0.0.1:8080`. Configure the operator password (at least 14 characters) and enable the display. Keep the operator credentials private. Once enabled, sign in as operator on the control computer to manage it remotely. The Android app does not support operator login.

<img src="screenshots/remote-display-maintenance.webp" alt="Remote Display in the Advanced Maintenance menu." loading="lazy">

*Remote Display in System → Advanced Maintenance.*

Copy the Remote Display URL or use Open Remote Display. Open the viewer on the additional screen in a separate browser profile. Never sign in as operator on that display.

<img src="screenshots/bridge-settings.webp" alt="Remote Display configuration in System Advanced Maintenance." loading="lazy">

*Remote Display settings: copy the viewer URL, open the additional display or manage operator access. The password field has been obscured.*

<h2 id="sync">Share the operator map</h2>

On the operator computer, use **Share to Remote Display** in the 2D/3D map to choose the shared map position, zoom and layers. The viewer follows the shared view without receiver or station controls. Available presentation elements depend on the shared map and enabled features. In SDRCC v0.81.27, the [Maritime intelligence zones](traffic-map.html#intelligence-zones) layer can also follow the operator’s shared view.

<img src="screenshots/remote-display-share.webp" alt="Operator 2D traffic map with the Share to Remote Display button." loading="lazy">

*Operator map: select Share to Remote Display in the top-left corner.*

Check that position and zoom follow the operator map and that the viewer cannot operate station settings. Use HTTPS or a trusted encrypted network for operator access; restrict separate AIS-catcher, readsb and other decoder service ports from the viewer network.

<img src="screenshots/bridge-view.webp" alt="Read-only Remote Display following the operator, with 3D vessels and buildings." loading="lazy">

*Read-only viewer following the operator, with 3D vessels and buildings (earlier screenshot may show the former Bridge View label).*

<h2 id="help">Troubleshooting</h2>

If the viewer does not follow, check Remote Display status, Map synchronization, the viewer URL and connectivity. Confirm the operator is sharing the intended map. Use the operator computer to change settings; never distribute its password to viewers.

Remote Display is a supplementary awareness display and is not certified marine navigation equipment.
