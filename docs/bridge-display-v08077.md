# SDRCC 0.80.77 — Bridge Display (optional)

Bridge Display reuses the 2D/3D Map Lab. There is no second receiver, decoder
or execution authority. Disabled by default: existing users are unaffected.

## Setup

On the SDRCC host as the installation user, in the installation directory:

    venv/bin/python -m core.bridge_display enable
    sudo systemctl restart sdrcc.service

Choose a unique strong operator password. Add `--secure-cookie` when serving
the operator over HTTPS. Use HTTPS (or an encrypted trusted network such as
Tailscale) for operator access: plain LAN HTTP does not protect credentials or
session cookies from network interception. Local configuration and the last
view live under data/state and are not overwritten by managed updates.

1. Open the dashboard and sign in as operator.
2. Open Map Lab / Bridge Display, then the operator map. Set the camera and
   layers and press Share to bridge. Only the explicitly selected map shares.
   Another authenticated operator can take over by pressing Share to bridge.
3. On the separate display, open http://SDRCC-IP:8080/bridge (or HTTPS URL).
   Use a separate browser profile in kiosk mode; never sign in there.
4. The viewer follows the operator every two seconds, keeps the last saved
   view if sharing stops, and reconnects automatically. A different screen
   aspect ratio can expose more or less area at the same center and zoom.
   Live reception uses the existing Map Lab refresh interval.

The viewer has no map gestures, navigation controls, popups or management API
access. A server-side default-deny gate protects the dashboard and all
non-allowlisted routes, not merely the UI. The updater's loopback
GET /api/status health probe remains available. Only the named read-only map
feeds, two map scripts, bridge state GET and login are public when enabled.

**Deployment boundary:** this protects port 8080 only. AIS-Catcher, readsb,
replay and other independent ports must be inaccessible from the display
network (firewall/VLAN/proxy allowlist). Kiosk mode is not network security.
Do not expose SDRCC directly to the internet. Existing Android/PWA/automation
clients do not yet have operator session support; keep Bridge Display disabled
on those installations unless they are adapted. The map is situational
awareness, not a certified navigation system.

For recovery or changing the password, repeat the local enable command and
restart. To return to the original unrestricted behavior:

    venv/bin/python -m core.bridge_display disable
    sudo systemctl restart sdrcc.service

Do not disable authentication while the untrusted display has network access.

Offline tests (in the existing SDRCC venv):
    venv/bin/python -m unittest scripts.test_bridge_display
    node scripts/validate_map_lab_boot.cjs
