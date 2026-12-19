#!/usr/bin/env bash
set -euo pipefail

# SDRCC v1.0 clean-machine installer (v0.56.0k provisioning stage)
SOURCE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_USER="${SUDO_USER:-${USER:-}}"
if [[ -z "$INSTALL_USER" || "$INSTALL_USER" == root ]]; then
  echo "FAIL: run this installer as the normal SDRCC user (sudo is requested only when needed)."
  exit 1
fi
INSTALL_HOME="$(getent passwd "$INSTALL_USER" | cut -d: -f6)"
PROJECT_ROOT="${SDRCC_ROOT:-$INSTALL_HOME/SDRCC}"
PROJECT_GROUP="$(id -gn "$INSTALL_USER")"
PYTHON="$PROJECT_ROOT/venv/bin/python"
CHECK_ONLY=0
NON_INTERACTIVE=0
GUI_CHOICES=0
FORCE_CLI=0
ORIGINAL_ARG_COUNT=$#
SKIP_THIRD_PARTY=0
AIS_SETUP_ONLY=0
AUDIO_COMPARISON_ONLY=0
FEATURE_AIS="${SDRCC_FEATURE_AIS:-1}"
FEATURE_ADSB="${SDRCC_FEATURE_ADSB:-1}"
FEATURE_SATELLITE=1
FEATURE_TRAFFIC_VOICE=1
FEATURE_RADIO_RECEIVER=1
FEATURE_LOCAL_AI=0
INSTALL_RECEIPT="/var/lib/sdrcc/install-receipt"
[[ "${SDRCC_INSTALL_TEST_MODE:-0}" == 1 ]] && INSTALL_RECEIPT="${SDRCC_INSTALL_RECEIPT:-$INSTALL_RECEIPT}"

while (($#)); do
  case "$1" in
    --check) CHECK_ONLY=1 ;;
    --non-interactive) NON_INTERACTIVE=1 ;;
    --gui-choices) GUI_CHOICES=1 ;;
    --cli) FORCE_CLI=1 ;;
    --skip-third-party) SKIP_THIRD_PARTY=1 ;;
    --ais-setup) AIS_SETUP_ONLY=1 ;;
    --audio-comparison|--audio-processing) AUDIO_COMPARISON_ONLY=1 ;;
    --destination) shift; PROJECT_ROOT="$1"; PYTHON="$PROJECT_ROOT/venv/bin/python" ;;
    *) echo "Unknown option: $1"; exit 2 ;;
  esac
  shift
done
PROJECT_ROOT="$(realpath -m "$PROJECT_ROOT")"
PYTHON="$PROJECT_ROOT/venv/bin/python"

# A fresh installation on an Ubuntu desktop opens the local GUI. Explicit
# CLI arguments, existing installations and headless servers retain the old
# terminal installer. The GUI child uses --gui-choices to avoid recursion.
if ((ORIGINAL_ARG_COUNT == 0)) && [[ "${SDRCC_INSTALLER_NO_GUI:-0}" != 1 ]] \
  && [[ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]] \
  && command -v xdg-open >/dev/null 2>&1 \
  && command -v python3 >/dev/null 2>&1 \
  && [[ ! -e "$PROJECT_ROOT/venv/bin/python" || ! -f "$PROJECT_ROOT/VERSION" ]]; then
  exec python3 "$SOURCE_ROOT/scripts/install/gui_installer.py"
fi

for value in "$FEATURE_AIS" "$FEATURE_ADSB"; do
  [[ "$value" =~ ^[01]$ ]] || { echo "FAIL: invalid decoder selection"; exit 2; }
done
if ((GUI_CHOICES)); then
  for key in SDRCC_FEATURE_SATELLITE SDRCC_FEATURE_TRAFFIC_VOICE SDRCC_FEATURE_RADIO_RECEIVER; do
    [[ "${!key:-}" =~ ^[01]$ ]] || { echo "FAIL: invalid GUI selection for $key"; exit 2; }
  done
fi

say(){ printf '\n==> %s\n' "$*"; }
show_rtlsdr_choices(){
  say "RTL-SDR receivers available for AIS setup"
  "$PYTHON" "$PROJECT_ROOT/scripts/install/detect_receivers.py" || true
  echo "Choose the intended RTL-SDR serial in the AIS-catcher wizard below."
}
need_sudo(){ sudo -v; }
install_ais_map_bridge(){
  # Dedicated SDRCC AIS-Catcher companion; do not touch the Rijnmond plugin.
  # Installing the plugin file never starts/stops radio services.
  say "SDRCC AIS-Catcher map plugin"
  if ! sudo python3 "$PROJECT_ROOT/scripts/install/install_ais_mobile_plugin.py" --install; then
    echo "WARNING: SDRCC AIS map plugin was not installed."
    echo "         Fix plugin folder/permissions and run:"
    echo "         sudo python3 $PROJECT_ROOT/scripts/install/install_ais_mobile_plugin.py --install"
    return 1
  fi
}
repair_ais_config_access(){
  # Do not expose the full decoder directory or make credentials world-readable.
  # The root-owned adapter derives the account from the installed systemd unit.
  if ! sudo /usr/local/sbin/sdrcc-disable-ais-autostart --repair-config-access; then
    echo "WARNING: AIS config read access could not be restored; check ACL package and permissions."
  fi
}
run_ais_wizard(){
  # Pass only desktop display hints across sudo; launch the local browser as
  # the normal login user from setup_ais.py. Headless mode prints the URL.
  sudo env SDRCC_SETUP_DISPLAY="${DISPLAY:-}" \
    SDRCC_SETUP_WAYLAND="${WAYLAND_DISPLAY:-}" \
    SDRCC_SETUP_XAUTHORITY="${XAUTHORITY:-}" \
    "$PYTHON" "$PROJECT_ROOT/scripts/install/setup_ais.py" "$@"
  repair_ais_config_access
}
receipt_set(){ printf '%s=%s\n' "$1" "$2" | sudo tee -a "$INSTALL_RECEIPT" >/dev/null; }
receipt_value(){
  [[ -r "$INSTALL_RECEIPT" ]] || return 0
  awk -F= -v key="$1" '$1 == key { value=substr($0, index($0, "=")+1) } END { print value }' "$INSTALL_RECEIPT"
}
receipt_default(){ [[ -n "$(receipt_value "$1")" ]] || receipt_set "$1" "$2"; }

# Standalone opt-in: no SDR installation, service restart or config rewrite.
if ((AUDIO_COMPARISON_ONLY)); then
  ((AIS_SETUP_ONLY == 0)) || { echo "FAIL: choose one setup mode"; exit 2; }
  AUDIO_MODE=--install
  ((CHECK_ONLY)) && AUDIO_MODE=--check
  exec bash "$SOURCE_ROOT/scripts/install/prepare_audio_comparison.sh" "$PROJECT_ROOT" "$AUDIO_MODE"
fi

# Explicit resume path: no reinstall, update, or station configuration rewrite.
if ((AIS_SETUP_ONLY)); then
  ((CHECK_ONLY == 0 && NON_INTERACTIVE == 0)) || { echo "FAIL: --ais-setup requires interactive setup, without --check."; exit 2; }
  [[ -x "$PYTHON" && -f "$PROJECT_ROOT/VERSION" ]] || { echo "FAIL: install SDRCC before resuming AIS setup."; exit 2; }
  if ! PYTHONPATH="$PROJECT_ROOT" "$PYTHON" -c 'from core.features import feature_enabled; raise SystemExit(0 if feature_enabled("ais") else 1)'; then
    echo "FAIL: AIS was not selected for this installation."; exit 2
  fi
  need_sudo
  if ! command -v setfacl >/dev/null 2>&1; then
    sudo apt-get install -y acl
  fi
  show_rtlsdr_choices
  run_ais_wizard
  install_ais_map_bridge || true
  sudo systemctl enable --now sdrcc.service
  HTTP=000
  for attempt in {1..60}; do
    HTTP="$(curl --max-time 5 -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/api/status || true)"
    [[ "$HTTP" == 200 ]] && break
    sleep 1
  done
  [[ "$HTTP" == 200 ]] || { echo "FAIL: dashboard HTTP $HTTP; inspect journalctl -u sdrcc.service."; exit 4; }
  echo "SDRCC autostart enabled; dashboard HTTP 200 on port 8080."
  exit 0
fi

# Existing legacy installs use the package updater. Current installs use the
# managed updater so receiver checks, rollback and service restoration stay in
# the same path as System -> Advanced Maintenance.
if [[ -x "$PYTHON" && -f "$PROJECT_ROOT/VERSION" && "$CHECK_ONLY" == 0 ]]; then
  CURRENT_VERSION="$(tr -d '[:space:]' < "$PROJECT_ROOT/VERSION")"
  LEGACY_UPDATE_SOURCE_SUPPORTED=0
  case "$CURRENT_VERSION" in
    0.56.0p|0.56.0q|0.56.0r|0.56.0s|0.56.0t|0.56.0x|0.56.0x-r[1-9]|0.56.0x-r10)
      LEGACY_UPDATE_SOURCE_SUPPORTED=1
      ;;
  esac
  if [[ "$CURRENT_VERSION" =~ ^0\.(57|58|59)\.[0-9]+(-r[0-9]+)?$ ]]; then
    LEGACY_UPDATE_SOURCE_SUPPORTED=1
  fi

  if ((LEGACY_UPDATE_SOURCE_SUPPORTED)) && [[ "$SOURCE_ROOT" != "$PROJECT_ROOT" ]]; then
    exec bash "$SOURCE_ROOT/scripts/install/update_existing.sh" "$SOURCE_ROOT" "$PROJECT_ROOT"
  fi

  UPDATE_HELPER="/usr/local/sbin/sdrcc-update"
  if [[ -x "$UPDATE_HELPER" ]]; then
    echo "Existing SDRCC $CURRENT_VERSION detected; starting the managed updater."
    if sudo -n "$UPDATE_HELPER"; then
      exit 0
    fi
    echo "FAIL: could not start the managed updater. Check Advanced Maintenance and update status before retrying."
    exit 3
  fi

  if ((LEGACY_UPDATE_SOURCE_SUPPORTED)); then
    echo "FAIL: SDRCC $CURRENT_VERSION needs a separate update source. Extract the update package beside SDRCC, then run its install.sh."
  else
    echo "FAIL: SDRCC $CURRENT_VERSION is already installed, but /usr/local/sbin/sdrcc-update is missing. Repair the managed updater before retrying the installer."
  fi
  exit 3
fi
say "Preflight"
python3 "$SOURCE_ROOT/scripts/install/preflight.py" || {
  ((CHECK_ONLY)) && exit 2
  echo "Missing dependencies will be installed below."
}
if ((CHECK_ONLY)); then
  SDRCC_FEATURE_AIS="$FEATURE_AIS" SDRCC_FEATURE_ADSB="$FEATURE_ADSB" SDRCC_FEATURE_SATELLITE="$FEATURE_SATELLITE" SDRCC_FEATURE_TRAFFIC_VOICE="$FEATURE_TRAFFIC_VOICE" "$SOURCE_ROOT/scripts/install/provision_external.sh" --check || true
  exit 0
fi

say "Base Ubuntu dependencies"
need_sudo
sudo install -d -o root -g root -m 0755 "$(dirname "$INSTALL_RECEIPT")"
if [[ ! -f "$INSTALL_RECEIPT" ]]; then
  {
    printf 'receipt_version=1\n'
    printf 'project_root_b64=%s\n' "$(printf '%s' "$PROJECT_ROOT" | base64 -w0)"
    printf 'install_user=%s\n' "$INSTALL_USER"
    printf 'legacy_install=0\n'
  } | sudo tee "$INSTALL_RECEIPT" >/dev/null
fi
sudo chmod 0644 "$INSTALL_RECEIPT"
recorded_root="$(printf '%s' "$(receipt_value project_root_b64)" | base64 -d 2>/dev/null || true)"
[[ "$recorded_root" == "$PROJECT_ROOT" ]] || { echo "FAIL: installation receipt belongs to $recorded_root"; exit 3; }
id -nG "$INSTALL_USER" | tr ' ' '\n' | grep -Fxq plugdev && receipt_default group_plugdev_preexisting 1 || receipt_default group_plugdev_preexisting 0
id -nG "$INSTALL_USER" | tr ' ' '\n' | grep -Fxq dialout && receipt_default group_dialout_preexisting 1 || receipt_default group_dialout_preexisting 0
[[ -e /etc/AIS-catcher ]] && receipt_default ais_config_preexisting 1 || receipt_default ais_config_preexisting 0
[[ -e /etc/default/readsb ]] && receipt_default readsb_config_preexisting 1 || receipt_default readsb_config_preexisting 0
sudo apt-get update
sudo apt-get install -y \
  python3 python3-venv python3-pip git curl ca-certificates rsync \
  build-essential cmake pkg-config rtl-sdr librtlsdr-dev acl

if ((NON_INTERACTIVE || GUI_CHOICES)); then
  say "Optional SDRCC features"
  FEATURE_SATELLITE="${SDRCC_FEATURE_SATELLITE:-1}"
  FEATURE_TRAFFIC_VOICE="${SDRCC_FEATURE_TRAFFIC_VOICE:-1}"
  FEATURE_RADIO_RECEIVER="${SDRCC_FEATURE_RADIO_RECEIVER:-1}"
  FEATURE_LOCAL_AI="${SDRCC_FEATURE_LOCAL_AI:-0}"
  [[ "$FEATURE_LOCAL_AI" =~ ^[01]$ ]] || { echo "FAIL: invalid Local AI selection"; exit 2; }
  echo "AIS=$FEATURE_AIS ADS-B=$FEATURE_ADSB Satellites=$FEATURE_SATELLITE Traffic Voice=$FEATURE_TRAFFIC_VOICE Radio Receiver=$FEATURE_RADIO_RECEIVER Local AI=$FEATURE_LOCAL_AI"
else
  say "Optional SDRCC features"
  read -r -p "Install AIS reception (AIS-catcher)? [Y/n] " ANSWER
  [[ "$ANSWER" =~ ^[Nn]$ ]] && FEATURE_AIS=0
  read -r -p "Install ADS-B reception (readsb)? [Y/n] " ANSWER
  [[ "$ANSWER" =~ ^[Nn]$ ]] && FEATURE_ADSB=0
  read -r -p "Install satellite reception (SatDump + Mission tabs)? [Y/n] " ANSWER
  [[ "$ANSWER" =~ ^[Nn]$ ]] && FEATURE_SATELLITE=0
  read -r -p "Install Traffic Voice (including ATIS support)? [Y/n] " ANSWER
  [[ "$ANSWER" =~ ^[Nn]$ ]] && FEATURE_TRAFFIC_VOICE=0
  read -r -p "Enable Radio Receiver? [Y/n] " ANSWER
  [[ "$ANSWER" =~ ^[Nn]$ ]] && FEATURE_RADIO_RECEIVER=0
  if [[ -t 0 ]] && read -r -p "Install optional Local AI (Qwen3-4B, ~2.5 GB download)? [y/N] " ANSWER; then
    [[ "$ANSWER" =~ ^[Yy]$ ]] && FEATURE_LOCAL_AI=1
  fi
fi

# Snapshot a pre-existing standalone AIS station before provisioning can stop
# it or change configuration. The root helper fails closed for unsupported
# legacy layouts. The EXIT trap covers any later installation failure.
AIS_ADOPTION_BACKUP=""
if ((FEATURE_AIS)); then
  say "Check existing AIS-catcher installation"
  if ! AIS_ADOPTION_BACKUP="$(sudo /usr/bin/python3 "$SOURCE_ROOT/scripts/install/setup_ais.py" --backup-existing)"; then
    echo "$AIS_ADOPTION_BACKUP"
    echo "FAIL: existing AIS adoption preflight failed; receiver services were not changed by SDRCC."
    exit 3
  fi
  if [[ -n "$AIS_ADOPTION_BACKUP" ]]; then
    echo "Existing AIS-catcher installation detected. Keeping receiver, passwords, outputs and viewer settings."
    echo "Private AIS backup: $AIS_ADOPTION_BACKUP"
    restore_ais_on_failure(){
      local rc=$?
      trap - EXIT INT TERM
      if ((rc != 0)); then
        echo "Installation failed; restoring previous AIS reception."
        if ! sudo /usr/bin/python3 "$SOURCE_ROOT/scripts/install/setup_ais.py" --restore-existing "$AIS_ADOPTION_BACKUP"; then
          echo "FAIL: automatic AIS restoration incomplete. Private backup: $AIS_ADOPTION_BACKUP"
        fi
      fi
      exit "$rc"
    }
    trap restore_ais_on_failure EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
  fi
fi

if ((SKIP_THIRD_PARTY)); then
  say "External runtime dependency check"
  SDRCC_FEATURE_AIS="$FEATURE_AIS" SDRCC_FEATURE_ADSB="$FEATURE_ADSB" SDRCC_FEATURE_SATELLITE="$FEATURE_SATELLITE" SDRCC_FEATURE_TRAFFIC_VOICE="$FEATURE_TRAFFIC_VOICE" "$SOURCE_ROOT/scripts/install/provision_external.sh" --check
else
  SDRCC_FEATURE_AIS="$FEATURE_AIS" SDRCC_FEATURE_ADSB="$FEATURE_ADSB" SDRCC_FEATURE_SATELLITE="$FEATURE_SATELLITE" SDRCC_FEATURE_TRAFFIC_VOICE="$FEATURE_TRAFFIC_VOICE" SDRCC_INSTALL_RECEIPT="$INSTALL_RECEIPT" SDRCC_INSTALL_TEST_MODE="${SDRCC_INSTALL_TEST_MODE:-0}" SDRCC_ADOPT_EXISTING="$([[ -n "$AIS_ADOPTION_BACKUP" ]] && echo 1 || echo 0)" "$SOURCE_ROOT/scripts/install/provision_external.sh"
fi

say "Install SDRCC source"
if [[ "$SOURCE_ROOT" != "$PROJECT_ROOT" ]]; then
  mkdir -p "$PROJECT_ROOT"
  rsync -a --delete \
    --exclude '.git/' --exclude 'venv/' --exclude 'data/' --exclude 'logs/' \
    "$SOURCE_ROOT/" "$PROJECT_ROOT/"
fi
sudo chown -R "$INSTALL_USER:$PROJECT_GROUP" "$PROJECT_ROOT"
mkdir -p "$PROJECT_ROOT/data" "$PROJECT_ROOT/logs"
cat >"$PROJECT_ROOT/config/features.yaml" <<EOF
features:
  ais: $([[ "$FEATURE_AIS" == 1 ]] && echo true || echo false)
  adsb: $([[ "$FEATURE_ADSB" == 1 ]] && echo true || echo false)
  satellite: $([[ "$FEATURE_SATELLITE" == 1 ]] && echo true || echo false)
  traffic_voice: $([[ "$FEATURE_TRAFFIC_VOICE" == 1 ]] && echo true || echo false)
  radio_receiver: $([[ "$FEATURE_RADIO_RECEIVER" == 1 ]] && echo true || echo false)
  local_ai: false
EOF

say "Python environment"
if [[ ! -x "$PYTHON" ]]; then python3 -m venv "$PROJECT_ROOT/venv"; fi
"$PYTHON" -m pip install --upgrade pip
"$PYTHON" -m pip install -r "$PROJECT_ROOT/requirements.txt"

# Local AI failure is independent of the reception installation.
if [[ "$FEATURE_LOCAL_AI" == 1 && "${SDRCC_INSTALL_TEST_MODE:-0}" != 1 ]]; then
  say "Optional Local AI"
  if ! PYTHONPATH="$PROJECT_ROOT" "$PYTHON" -m core.local_ai --install; then
    echo "WARNING: Local AI not installed. Reception setup continues; retry in System -> Advanced Maintenance -> Local AI."
  fi
fi

# The SSTV decoder is installed into SDRCC's venv; audio setup must run
# AFTER creating that environment. Previously this failed on clean installs.
if ((FEATURE_TRAFFIC_VOICE || FEATURE_SATELLITE)); then
  say "Audio processing and ISS SSTV decoder"
  if ! bash "$SOURCE_ROOT/scripts/install/prepare_audio_comparison.sh" "$PROJECT_ROOT" --install; then
    echo "WARNING: Audio processing or ISS SSTV setup is incomplete."
    echo "         SDRCC can run, but optional audio/SSTV functions are not ready."
    echo "         Inspect installer output, then use System -> Advanced Maintenance -> Complete audio setup."
  fi
fi

say "Groups"
sudo usermod -a -G plugdev,dialout "$INSTALL_USER"

# Optional Local AI GPU engine. Drivers are never required for reception.
if [[ "$FEATURE_LOCAL_AI" == 1 && "${SDRCC_INSTALL_TEST_MODE:-0}" != 1 ]] && (( ! SKIP_THIRD_PARTY )) && compgen -G '/dev/dri/renderD*' >/dev/null; then
  say "Optional Local AI Vulkan support"
  if getent group render >/dev/null; then
    sudo usermod -a -G render "$INSTALL_USER" || echo "WARNING: Could not grant GPU render access."
  fi
  if sudo apt-get install -y --no-install-recommends libvulkan1 mesa-vulkan-drivers; then
    if ! sudo -u "$INSTALL_USER" env PYTHONPATH="$PROJECT_ROOT" "$PYTHON" -m core.local_ai --install-gpu; then
      echo "WARNING: Vulkan test failed. Local AI CPU engine remains available."
    fi
  else
    echo "WARNING: Vulkan drivers unavailable. CPU installation continues."
  fi
fi

# Marine speech is optional and is never enabled merely by installing Local AI.
if [[ "$FEATURE_LOCAL_AI" == 1 && "$FEATURE_TRAFFIC_VOICE" == 1 && "${SDRCC_INSTALL_TEST_MODE:-0}" != 1 ]] && (( ! SKIP_THIRD_PARTY )); then
  say "Optional Marine Speech engine and GPU detection"
  if compgen -G '/dev/dri/renderD*' >/dev/null; then
    if getent group render >/dev/null; then
      sudo usermod -a -G render "$INSTALL_USER" || echo "WARNING: Could not grant GPU render access."
    fi
    if ! sudo apt-get install -y --no-install-recommends libvulkan-dev glslc glslang-tools mesa-vulkan-drivers; then
      echo "WARNING: Vulkan dependencies unavailable; CPU installation continues."
    fi
  fi
  if ! sudo -u "$INSTALL_USER" bash "$PROJECT_ROOT/scripts/install/prepare_marine_whisper.sh" --prepare-only; then
    echo "WARNING: Optional Marine Speech setup incomplete; SDRCC reception setup continues."
  fi
fi

say "Install privileged receiver helper"
sudo install -o root -g root -m 0755 "$PROJECT_ROOT/scripts/sdrcc_apply_receiver_roles.py" /usr/local/sbin/sdrcc-apply-receiver-roles
sudo install -o root -g root -m 0755 "$PROJECT_ROOT/scripts/sdrcc_disable_ais_autostart.py" /usr/local/sbin/sdrcc-disable-ais-autostart
sudo install -o root -g root -m 0755 "$PROJECT_ROOT/scripts/sdrcc_disable_self_autostart.py" /usr/local/sbin/sdrcc-disable-self-autostart
sudo install -o root -g root -m 0755 "$PROJECT_ROOT/scripts/sdrcc_sync_readsb_position.py" /usr/local/sbin/sdrcc-sync-readsb-position
sudo install -o root -g root -m 0755 "$PROJECT_ROOT/scripts/sdrcc_update.py" /usr/local/sbin/sdrcc-update

say "Install sudoers boundaries"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
cat >"$tmp/sdrcc-readsb" <<EOF
eyeuser ALL=(root) NOPASSWD: /usr/bin/systemctl start readsb.service, /usr/bin/systemctl stop readsb.service, /usr/bin/systemctl is-active readsb.service
EOF
cat >"$tmp/sdrcc-receiver-roles" <<EOF
eyeuser ALL=(root) NOPASSWD: /usr/local/sbin/sdrcc-apply-receiver-roles *
EOF
cat >"$tmp/sdrcc-readsb-position" <<EOF
eyeuser ALL=(root) NOPASSWD: /usr/local/sbin/sdrcc-sync-readsb-position *
EOF
cat >"$tmp/sdrcc-service-handover" <<EOF
# SDRCC controlled receiver-service handover only.
eyeuser ALL=(root) NOPASSWD: /usr/bin/systemctl stop ais-catcher-control.service
eyeuser ALL=(root) NOPASSWD: /usr/bin/systemctl stop ais-catcher.service
eyeuser ALL=(root) NOPASSWD: /usr/bin/systemctl stop readsb.service
eyeuser ALL=(root) NOPASSWD: /usr/bin/systemctl start ais-catcher.service
eyeuser ALL=(root) NOPASSWD: /usr/bin/systemctl start ais-catcher-control.service
eyeuser ALL=(root) NOPASSWD: /usr/bin/systemctl start readsb.service
EOF
cat >"$tmp/sdrcc-services" <<EOF
eyeuser ALL=NOPASSWD: /usr/bin/systemctl start ais-catcher.service
eyeuser ALL=NOPASSWD: /usr/bin/systemctl stop ais-catcher.service
eyeuser ALL=NOPASSWD: /usr/bin/systemctl restart ais-catcher.service
eyeuser ALL=NOPASSWD: /usr/bin/systemctl start readsb.service
eyeuser ALL=NOPASSWD: /usr/bin/systemctl stop readsb.service
eyeuser ALL=NOPASSWD: /usr/bin/systemctl restart readsb.service
EOF
cat >"$tmp/sdrcc-traffic-voice" <<EOF
Cmnd_Alias SDRCC_TRAFFIC_VOICE = /usr/bin/systemctl start sdrcc-traffic-voice.service, /usr/bin/systemctl stop sdrcc-traffic-voice.service
eyeuser ALL=(root) NOPASSWD: SDRCC_TRAFFIC_VOICE
EOF
cat >"$tmp/sdrcc-ais-autostart" <<EOF
eyeuser ALL=(root) NOPASSWD: /usr/local/sbin/sdrcc-disable-ais-autostart
EOF
cat >"$tmp/sdrcc-self-autostart" <<EOF
eyeuser ALL=(root) NOPASSWD: /usr/local/sbin/sdrcc-disable-self-autostart
EOF
cat >"$tmp/sdrcc-update" <<EOF
eyeuser ALL=(root) NOPASSWD: /usr/local/sbin/sdrcc-update ""
EOF
cat >"$tmp/sdrcc-update-services" <<EOF
eyeuser ALL=(root) NOPASSWD: /usr/bin/systemctl --no-block start readsb.service
eyeuser ALL=(root) NOPASSWD: /usr/bin/systemctl --no-block stop readsb.service
eyeuser ALL=(root) NOPASSWD: /usr/bin/systemctl --no-block start ais-catcher.service
eyeuser ALL=(root) NOPASSWD: /usr/bin/systemctl --no-block stop ais-catcher.service
eyeuser ALL=(root) NOPASSWD: /usr/bin/systemctl --no-block start ais-catcher-control.service
eyeuser ALL=(root) NOPASSWD: /usr/bin/systemctl --no-block stop ais-catcher-control.service
eyeuser ALL=(root) NOPASSWD: /usr/bin/systemctl --no-block start sdrcc-traffic-voice.service
eyeuser ALL=(root) NOPASSWD: /usr/bin/systemctl --no-block stop sdrcc-traffic-voice.service
EOF
for f in "$tmp"/sdrcc-*; do
  sed -i "s/^eyeuser /$INSTALL_USER /" "$f"
  sudo visudo -cf "$f" >/dev/null
  sudo install -o root -g root -m 0440 "$f" "/etc/sudoers.d/$(basename "$f")"
done

say "Install systemd units"
render_unit(){
  local src="$1" dst="$2"
  sed -e "s|@PROJECT_USER@|$INSTALL_USER|g" \
      -e "s|@PROJECT_GROUP@|$PROJECT_GROUP|g" \
      -e "s|@PROJECT_ROOT@|$PROJECT_ROOT|g" \
      -e "s|@PYTHON@|$PYTHON|g" "$src" | sudo tee "$dst" >/dev/null
  sudo chmod 0644 "$dst"
}
render_unit "$PROJECT_ROOT/systemd/sdrcc.service.in" /etc/systemd/system/sdrcc.service
render_unit "$PROJECT_ROOT/systemd/sdrcc-traffic-voice.service.in" /etc/systemd/system/sdrcc-traffic-voice.service
sudo systemctl daemon-reload
sudo systemctl enable sdrcc.service
# Continuous receiver services deliberately remain disabled until SDRCC asks for them.
services=(sdrcc-traffic-voice.service)
if ((FEATURE_ADSB)); then services+=(readsb.service); fi
if ((FEATURE_AIS)) && [[ -z "$AIS_ADOPTION_BACKUP" ]]; then services+=(ais-catcher.service ais-catcher-control.service); fi
for svc in "${services[@]}"; do
  sudo systemctl disable "$svc" >/dev/null 2>&1 || true
done

say "Station setup"
# Fresh installs do not treat the repository's sample coordinates as real.
# Advanced unattended installs may explicitly provide all coordinates.
STATION_NAME="${SDRCC_STATION_NAME:-SDRCC}"
POSITION_VARS_SET=0
for key in SDRCC_LOCATION SDRCC_LATITUDE SDRCC_LONGITUDE SDRCC_ALTITUDE_M; do
  [[ -z "${!key:-}" ]] || POSITION_VARS_SET=1
done
say "Initialise external service configs"
if ((FEATURE_ADSB)); then
  sudo "$PYTHON" "$PROJECT_ROOT/scripts/install/initialize_external.py"
fi
if ((POSITION_VARS_SET)); then
  : "${SDRCC_LOCATION:?Set SDRCC_LOCATION when providing explicit coordinates}"
  : "${SDRCC_LATITUDE:?Set SDRCC_LATITUDE when providing explicit coordinates}"
  : "${SDRCC_LONGITUDE:?Set SDRCC_LONGITUDE when providing explicit coordinates}"
  "$PYTHON" "$PROJECT_ROOT/scripts/install/configure_station.py" \
    --station-name "$STATION_NAME" --location "$SDRCC_LOCATION" \
    --latitude "$SDRCC_LATITUDE" --longitude "$SDRCC_LONGITUDE" \
    --altitude-m "${SDRCC_ALTITUDE_M:-0}" --apply
else
  "$PYTHON" "$PROJECT_ROOT/scripts/install/configure_station.py" \
    --station-name "$STATION_NAME" --defer --apply
  echo "HOME POSITION NOT SET: open SDRCC -> System -> Advanced Maintenance -> Home Position."
  echo "Satellite passes, scheduler AUTO and station-relative positioning wait until a real location is saved."
fi

say "Detect receivers"
"$PYTHON" "$PROJECT_ROOT/scripts/install/detect_receivers.py" || true
echo "Later receiver role and binding changes are handled by Receiver Manager in SDRCC."

say "Start and validate SDRCC"
if [[ -n "$AIS_ADOPTION_BACKUP" ]]; then
  say "Hand over existing AIS services to SDRCC"
  # Stop only now, after provisioning and station setup are complete.
  sudo systemctl disable --now ais-catcher-control.service ais-catcher.service
fi
sudo systemctl restart sdrcc.service
"$PYTHON" "$PROJECT_ROOT/scripts/install/validate_install.py"
HTTP=000
for attempt in {1..60}; do
  HTTP="$(curl --max-time 5 -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/api/status || true)"
  [[ "$HTTP" == 200 ]] && break
  sleep 1
done
echo "Dashboard API: HTTP $HTTP"
[[ "$HTTP" == 200 ]] || exit 4

if ((FEATURE_AIS)); then
  say "Final AIS-catcher setup"
  show_rtlsdr_choices
  ais_setup_args=()
  ((NON_INTERACTIVE)) && ais_setup_args+=(--non-interactive)
  [[ -n "$AIS_ADOPTION_BACKUP" ]] && ais_setup_args+=(--adopt-existing)
  run_ais_wizard "${ais_setup_args[@]}"
  install_ais_map_bridge || true
else
  echo "SKIP AIS-catcher wizard: AIS reception not selected"
fi

# setup_ais.py temporarily stops SDRCC while the AIS configuration page owns
# the receiver. It restores SDRCC afterwards when it was already running.
HTTP=000
for attempt in {1..60}; do
  HTTP="$(curl --max-time 5 -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/api/status || true)"
  [[ "$HTTP" == 200 ]] && break
  sleep 1
done
echo "Dashboard API after AIS setup: HTTP $HTTP"
[[ "$HTTP" == 200 ]] || exit 4

echo
echo "SDRCC clean-machine provisioning stage complete in $PROJECT_ROOT"
if ((FEATURE_AIS)) && ! sudo "$PYTHON" "$PROJECT_ROOT/scripts/install/setup_ais.py" --check; then
  if [[ -n "$AIS_ADOPTION_BACKUP" ]]; then
    echo "FAIL: adopted AIS configuration did not pass final validation."
    exit 3
  fi
  echo "AIS setup deferred. Resume with: bash $PROJECT_ROOT/install.sh --ais-setup"
fi
if [[ -n "$AIS_ADOPTION_BACKUP" ]]; then
  echo "PASS: existing AIS installation adopted. Original backup retained: $AIS_ADOPTION_BACKUP"
  echo "Review Receiver Manager and Home Position before starting missions."
fi
echo "SDRCC starts automatically at boot. Receiver services are started on demand by SDRCC."
