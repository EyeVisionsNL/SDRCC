# SDRCC 0.80.78 — Bridge Display maintenance

Bridge Display is now a collapsed section in System → Advanced Maintenance.
The former Radio View link and standalone map settings link are removed;
the operator map retains Share to bridge when enabled. The old
/bridge/settings URL redirects to the maintenance section.

First activation: open http://127.0.0.1:8080 on the SDRCC host itself.
Expand Bridge Display and enter/confirm a new strong operator password.
Activation is limited to the local browser (both peer and Host must be
loopback). Sign in afterwards. No service restart is needed.
Existing 0.80.77 settings and the saved map position remain intact.

Once enabled, an authenticated operator can change the password or disable
Bridge Display. Both actions require the current password. Changing the
password revokes previous operator sessions. Disabling restores legacy
unrestricted operator access and must not be used while the untrusted
display can reach the host. A confirmation is required.

The maintenance card shows operator authentication and synchronization
status, the viewer URL, copy/open actions and sign out. If accessed from
localhost, substitute the station's LAN IP on a second device.
Use a separate browser profile in kiosk mode on the display. Do not sign in
there. Direct AIS-Catcher, readsb and other separate service ports still need
their own network restrictions. Use HTTPS or an encrypted trusted network
for operator access. Android/PWA/API clients without operator authentication
remain incompatible with the enabled mode.

The local CLI from 0.80.77 remains available for emergency password recovery.
CLI changes still require a restart. No receiver logic or map rendering
algorithm was changed by this maintenance revision.
