#!/usr/bin/env python3
"""Run the upstream managed-mode wizard, then return receivers to SDRCC.

This is an explicit install/setup operation, never part of ordinary updates.
The browser owns all device, password and sharing choices.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
CONFIG = Path('/etc/AIS-catcher/aiscatcher.json')
DROPIN = Path('/etc/systemd/system/ais-catcher.service.d/90-flexground-managed.conf')
SERVICES = ('ais-catcher-control.service', 'ais-catcher.service',
            'readsb.service', 'sdrcc-traffic-voice.service')


def run(*args, check=True):
    result = subprocess.run(args, text=True, capture_output=True, timeout=45)
    if check and result.returncode:
        raise RuntimeError(f"Command failed: {' '.join(args)}: {result.stderr.strip()}")
    return result


def state(service, prop):
    return run('systemctl', 'show', service, '--property=' + prop, '--value').stdout.strip()


def exists(service):
    return state(service, 'LoadState') not in ('', 'not-found')


def read_config():
    if not CONFIG.exists():
        return {}
    value = json.loads(CONFIG.read_text())
    if not isinstance(value, dict):
        raise RuntimeError('AIS configuration must be a JSON object; existing file preserved.')
    return value


def receiver_configured(value):
    """Require one selected RTL-SDR input, not a permanent serial binding.

    AIS-catcher can receive with its automatic RTL-SDR selection. SDRCC's
    Receiver Manager can assign/swap dongles after installation, so an empty
    or absent serial must not keep the wizard in a verification loop.
    Explicit UNBOUND placeholders are not an actual receiver selection.
    """
    receivers = value.get('receiver')
    if not isinstance(receivers, list):
        return False
    active = [r for r in receivers if isinstance(r, dict)
              and r.get('active') is not False
              and str(r.get('active', '')).strip().lower() not in ('off', 'false')]
    if len(active) != 1:
        return False
    receiver = active[0]
    serial = str(receiver.get('serial') or '').strip()
    return (str(receiver.get('input', '')).strip().upper() == 'RTLSDR'
            and not serial.upper().startswith('UNBOUND'))


def configured(value):
    """Return True only for a fully completed AIS setup."""
    control = value.get('control', {})
    return (isinstance(control, dict)
            and control.get('wizard') in (False, 'off', 'false')
            and receiver_configured(value))


def saved_without_receiver(value):
    """Recognize the upstream completed wizard with explicitly no input."""
    control = value.get('control', {})
    receivers = value.get('receiver')
    if not (isinstance(control, dict)
            and control.get('wizard') in (False, 'off', 'false')
            and str(value.get('engine') or '').strip().lower() == 'on'
            and isinstance(receivers, list) and len(receivers) == 1
            and isinstance(receivers[0], dict)):
        return False
    receiver = receivers[0]
    return (str(receiver.get('input') or '').strip().upper() == 'NONE'
            and not str(receiver.get('serial') or '').strip()
            and receiver.get('active') is not False
            and str(receiver.get('active', '')).strip().lower() not in ('off', 'false'))


def wizard_saved(value):
    """Detect Save & Close when upstream leaves wizard=true behind."""
    return (receiver_configured(value)
            and str(value.get('engine') or '').strip().lower() == 'on')


def save_config(value):
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    previous = CONFIG.stat() if CONFIG.exists() else None
    if previous:
        backup = CONFIG.with_name(CONFIG.name + '.before-flexground-initialization')
        if not backup.exists():
            shutil.copy2(CONFIG, backup)
            os.chown(backup, previous.st_uid, previous.st_gid)
    fd, name = tempfile.mkstemp(dir=CONFIG.parent)
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump(value, handle, indent=2)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        if previous:
            os.chmod(name, previous.st_mode & 0o777)
            os.chown(name, previous.st_uid, previous.st_gid)
        else:
            owner = pwd.getpwnam(state('ais-catcher.service', 'User') or 'root')
            os.chmod(name, 0o640)
            os.chown(name, owner.pw_uid, owner.pw_gid)
        os.replace(name, CONFIG)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def quiet_receivers():
    errors = []
    for service in SERVICES:
        try:
            if not exists(service):
                continue
            run('systemctl', 'disable', '--now', service)
            if state(service, 'ActiveState') not in ('inactive', 'failed'):
                raise RuntimeError(f'{service} did not stop')
            enabled = run('systemctl', 'is-enabled', service, check=False).stdout.strip()
            if enabled not in ('disabled', 'masked'):
                raise RuntimeError(f'{service} autostart is still {enabled or "unknown"}')
        except (RuntimeError, subprocess.SubprocessError) as error:
            errors.append(str(error))
    if errors:
        raise RuntimeError('; '.join(errors))


def check_reservations():
    path = ROOT / 'data/state/receiver_manager.json'
    if path.exists():
        value = json.loads(path.read_text())
        if value.get('reservations') or value.get('reservation'):
            raise RuntimeError('Stop active missions/Radio Receiver sessions in SDRCC before AIS setup.')


def prepare_managed_service():
    command = state('ais-catcher.service', 'ExecStart')
    if re.search(r'(?:^|\s)-E\s+/etc/AIS-catcher/aiscatcher\.json\s+', command):
        # Keep the site's existing managed listener and service options.
        return
    if re.search(r'(?:^|\s)-E(?:\s|$)', command):
        raise RuntimeError('AIS managed service uses another config path; preserved for manual review.')
    if DROPIN.exists():
        raise RuntimeError(f'Existing managed override is ineffective; inspect {DROPIN}.')
    binary = shutil.which('AIS-catcher')
    if not binary or not re.fullmatch(r'/[A-Za-z0-9_./-]+', binary):
        raise RuntimeError('AIS-catcher executable is missing or has an unsupported path.')
    help_result = run(binary, '-h', check=False)
    if not re.search(r'(?:^|\s|\[)-E(?:\s|,)', help_result.stdout + help_result.stderr):
        raise RuntimeError('Installed AIS-catcher lacks managed mode (-E). Update AIS-catcher before setup.')
    DROPIN.parent.mkdir(parents=True, exist_ok=True)
    DROPIN.write_text('[Service]\nExecStart=\n'
                      f'ExecStart={binary} -E /etc/AIS-catcher/aiscatcher.json 0.0.0.0:8118\n')
    DROPIN.chmod(0o644)
    run('systemctl', 'daemon-reload')
    if '-E /etc/AIS-catcher/aiscatcher.json 0.0.0.0:8118' not in state('ais-catcher.service', 'ExecStart'):
        raise RuntimeError('Managed service override was not applied; inspect systemctl cat ais-catcher.service.')


def listener():
    command = state('ais-catcher.service', 'ExecStart')
    match = re.search(r'-E\s+/etc/AIS-catcher/aiscatcher\.json\s+([^\s;]+)', command)
    if not match:
        raise RuntimeError('Cannot determine the AIS managed listener.')
    address = match[1]
    match = re.fullmatch(r'(?:(\d+\.\d+\.\d+\.\d+):)?(\d+)', address)
    if not match or not 1 <= int(match[2]) <= 65535:
        raise RuntimeError(f'Unsupported managed listener {address}; existing service preserved.')
    host, port = match[1] or '0.0.0.0', match[2]
    local = '127.0.0.1' if host == '0.0.0.0' else host
    print(f'AIS setup on this machine: http://{local}:{port}', flush=True)
    if host == '0.0.0.0':
        addresses = run('hostname', '-I', check=False).stdout.split()
        for ip in addresses:
            if re.fullmatch(r'\d+\.\d+\.\d+\.\d+', ip):
                print(f'AIS setup from your browser: http://{ip}:{port}', flush=True)
    elif host.startswith('127.'):
        print(f'Remote SSH: reconnect with ssh -L {port}:127.0.0.1:{port} USER@STATION, '
              f'then open http://127.0.0.1:{port} on your own computer.', flush=True)
    return f'http://{local}:{port}/'


def open_local_wizard(url):
    """Best-effort browser launch as the original login user, never as root."""
    login = os.environ.get('SUDO_USER', '')
    if not login or login == 'root' or os.environ.get('SSH_CONNECTION') or os.environ.get('SSH_TTY'):
        print('AIS wizard: open the address above in your browser (remote/server session).', flush=True)
        return False
    display = os.environ.get('SDRCC_SETUP_DISPLAY') or os.environ.get('DISPLAY')
    wayland = os.environ.get('SDRCC_SETUP_WAYLAND') or os.environ.get('WAYLAND_DISPLAY')
    if not (display or wayland):
        print('AIS wizard: open the address above in your browser.', flush=True)
        return False
    # xdg-open can hand an HTTP response to a text editor in a sudo-launched
    # desktop session. Prefer a real browser executable when available.
    browser = next((path for name in ('firefox', 'google-chrome', 'chromium', 'chromium-browser', 'xdg-open')
                    if (path := shutil.which(name))), None)
    if not browser or not shutil.which('runuser'):
        print('AIS wizard: open the address above in your browser.', flush=True)
        return False
    try:
        account = pwd.getpwnam(login)
        env = dict(os.environ)
        env['HOME'], env['USER'], env['LOGNAME'] = account.pw_dir, login, login
        if display:
            env['DISPLAY'] = display
        if wayland:
            env['WAYLAND_DISPLAY'] = wayland
        xauth = os.environ.get('SDRCC_SETUP_XAUTHORITY') or os.environ.get('XAUTHORITY')
        if xauth:
            env['XAUTHORITY'] = xauth
        runtime = f'/run/user/{account.pw_uid}'
        if Path(runtime).is_dir():
            env['XDG_RUNTIME_DIR'] = runtime
            if (Path(runtime) / 'bus').exists():
                env['DBUS_SESSION_BUS_ADDRESS'] = f'unix:path={runtime}/bus'
        else:
            env.pop('XDG_RUNTIME_DIR', None)
        subprocess.Popen(
            ['runuser', '-u', login, '--', browser, url],
            env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        print(f'Opening the AIS-catcher wizard in the desktop browser: {url}', flush=True)
        print('If it does not open, use the printed URL.', flush=True)
        return True
    except (OSError, KeyError, ValueError) as error:
        print(f'Browser launch unavailable ({error}). Open {url} manually.', flush=True)
        return False


def wait_for_http(url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(30):
        try:
            with opener.open(url, timeout=2) as response:
                if response.status == 200:
                    return
        except urllib.error.URLError:
            pass
        time.sleep(1)
    raise RuntimeError('AIS wizard did not become reachable; inspect journalctl -u ais-catcher.service.')


def current_setup_code():
    """Only accept the upstream code from the currently running AIS invocation."""
    try:
        invocation = state('ais-catcher.service', 'InvocationID')
        if not re.fullmatch(r'[0-9a-fA-F]{32}', invocation) or invocation == '0' * 32:
            return None
        result = run('journalctl', '-b', '-u', 'ais-catcher.service',
                     '_SYSTEMD_INVOCATION_ID=' + invocation, '--no-pager',
                     '-o', 'cat', '--grep=setup code', check=False)
        if result.returncode:
            return None
        matches = re.findall(
            r'^Control: to set the password, use setup code ([A-Z2-9]{8})\s*$',
            result.stdout, flags=re.MULTILINE)
        return matches[-1] if matches else None
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return None


def show_setup_code():
    # GUI consumes this dedicated line before it enters the installation log.
    # In a terminal it remains directly readable, with the journal as fallback.
    code = current_setup_code()
    print('AIS setup code: ' + (code or 'unavailable'), flush=True)


# Existing standalone AIS installations are a separate adoption path. Only
# the already-supported managed layout is accepted; never silently migrate a
# working legacy or multi-receiver station during a new SDRCC installation.
ADOPTION_ROOT = Path('/var/lib/sdrcc/ais-adoption')
AIS_UNITS = ('ais-catcher.service', 'ais-catcher-control.service')


def existing_installation():
    if shutil.which('AIS-catcher') or CONFIG.parent.exists():
        return True
    for unit in AIS_UNITS:
        result = run('systemctl', 'show', unit, '--property=LoadState', '--value', check=False)
        load = result.stdout.strip()
        if load == 'not-found':
            continue
        if result.returncode or not load:
            raise RuntimeError('Cannot safely determine whether an AIS systemd unit exists.')
        return True
    return False


def validate_existing():
    if not shutil.which('AIS-catcher') or not exists(AIS_UNITS[0]):
        raise RuntimeError('Existing AIS files or service detected, but the AIS executable/service is missing. Repair manually before installing SDRCC.')
    if CONFIG.parent.is_symlink() or CONFIG.is_symlink() or not CONFIG.is_file():
        raise RuntimeError('Existing AIS uses a legacy or unsupported configuration path. No migration attempted; use a supported managed configuration first.')
    if CONFIG.stat().st_nlink != 1:
        raise RuntimeError('Existing AIS configuration is hard-linked; manual review required.')
    command = state(AIS_UNITS[0], 'ExecStart')
    if not re.search(r'(?:^|\s)-E\s+/etc/AIS-catcher/aiscatcher\.json\s+(?:(?:127\.0\.0\.1|0\.0\.0\.0):)?8118(?:\s|;|$)', command):
        raise RuntimeError('Existing AIS service is not the supported managed 8118 layout. No automatic service conversion performed.')
    binary = shutil.which('AIS-catcher')
    help_result = run(binary, '-h', check=False)
    if not re.search(r'(?:^|\s|\[)-E(?:\s|,)', help_result.stdout + help_result.stderr):
        raise RuntimeError('Existing AIS version does not advertise managed mode (-E). Update AIS-catcher separately first.')
    if not configured(read_config()):
        raise RuntimeError('Existing AIS must have a completed wizard and one active RTL-SDR receiver. Configuration preserved; review manually.')
    services = {}
    for unit in AIS_UNITS:
        if not exists(unit):
            services[unit] = None
            continue
        enabled = state(unit, 'UnitFileState')
        active = state(unit, 'ActiveState')
        if enabled not in ('enabled', 'disabled') or active not in ('active', 'inactive', 'failed'):
            raise RuntimeError('Existing AIS service has an unsupported or transitional systemd state. Review manually.')
        services[unit] = {'enabled': enabled == 'enabled', 'active': active == 'active'}
    return services


def backup_existing():
    """Root-only preflight and private snapshot, before receiver provisioning."""
    if not existing_installation():
        return None
    services = validate_existing()
    ADOPTION_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = ADOPTION_ROOT.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise RuntimeError('Unsafe AIS adoption backup directory.')
    folder = Path(tempfile.mkdtemp(prefix='before-', dir=ADOPTION_ROOT))
    try:
        # cp -a keeps ownership, permissions, symlinks, ACLs and xattrs. The
        # parent is private; never print config content or setup credentials.
        run('/usr/bin/cp', '-a', '--', str(CONFIG.parent), str(folder / 'config'))
        if (folder / 'config' / CONFIG.name).read_bytes() != CONFIG.read_bytes():
            raise RuntimeError('AIS configuration changed during backup; retry when stable.')
        if validate_existing() != services:
            raise RuntimeError('AIS service state changed during backup; retry when stable.')
        (folder / 'services.json').write_text(json.dumps(services), encoding='utf-8')
        return folder
    except BaseException:
        shutil.rmtree(folder)
        raise


def restore_existing(folder):
    """Restore only the prior AIS configuration and service state on failure."""
    folder = Path(folder)
    if folder.parent != ADOPTION_ROOT or not folder.name.startswith('before-') or folder.is_symlink():
        raise RuntimeError('Invalid AIS adoption backup path.')
    info = folder.stat()
    if info.st_uid != 0 or info.st_mode & 0o077:
        raise RuntimeError('Unsafe AIS adoption backup.')
    services = json.loads((folder / 'services.json').read_text())
    if set(services) != set(AIS_UNITS):
        raise RuntimeError('Invalid AIS adoption service snapshot.')
    if exists('sdrcc.service'):
        run('systemctl', 'disable', '--now', 'sdrcc.service')
    for unit in reversed(AIS_UNITS):
        if exists(unit):
            run('systemctl', 'stop', unit)
    # Stage on the same filesystem; keep the failed configuration private
    # until the original has been restored. Do not follow directory symlinks.
    stage = Path(tempfile.mkdtemp(prefix='.sdrcc-ais-restore-', dir=CONFIG.parent.parent))
    run('/usr/bin/cp', '-a', '--', str(folder / 'config'), str(stage / 'original'))
    if CONFIG.parent.exists() or CONFIG.parent.is_symlink():
        os.replace(CONFIG.parent, stage / 'failed')
    try:
        os.replace(stage / 'original', CONFIG.parent)
    except BaseException:
        if (stage / 'failed').exists() or (stage / 'failed').is_symlink():
            os.replace(stage / 'failed', CONFIG.parent)
        raise
    shutil.rmtree(stage)
    run('systemctl', 'daemon-reload')
    for unit in AIS_UNITS:
        saved = services[unit]
        if saved is None:
            if exists(unit):
                run('systemctl', 'disable', '--now', unit)
            continue
        if not exists(unit):
            raise RuntimeError('Original AIS systemd unit is missing: ' + unit)
        run('systemctl', 'enable' if saved['enabled'] else 'disable', unit)
        if saved['active']:
            run('systemctl', 'start', unit)
        if (state(unit, 'ActiveState') == 'active') != saved['active']:
            raise RuntimeError('Original AIS active state not restored: ' + unit)
        if (state(unit, 'UnitFileState') == 'enabled') != saved['enabled']:
            raise RuntimeError('Original AIS boot state not restored: ' + unit)
    print('PASS: original AIS configuration and service state restored.', flush=True)


def setup(non_interactive=False, adopt_existing=False):
    check_reservations()
    # Fail before changing services if a stored config cannot be read safely.
    value = read_config()
    if adopt_existing and not configured(value):
        raise RuntimeError('Existing AIS configuration changed before handover; refusing to launch wizard.')
    was_active = state('sdrcc.service', 'ActiveState') == 'active'
    run('systemctl', 'stop', 'sdrcc.service')
    try:
        check_reservations()
    except BaseException:
        if was_active:
            run('systemctl', 'start', 'sdrcc.service')
        raise
    try:
        quiet_receivers()
        value = read_config()
        if adopt_existing and not configured(value):
            raise RuntimeError('Existing AIS configuration changed during handover; refusing to launch wizard.')
        if non_interactive and not (configured(value) or saved_without_receiver(value)):
            print('DEFERRED: AIS wizard requires a browser. Resume with bash install.sh --ais-setup.')
            return False
        prepare_managed_service()
        if not (configured(value) or saved_without_receiver(value)):
            value.setdefault('config', 'aiscatcher')
            value.setdefault('version', 1)
            value['engine'] = 'off'
            control = value.setdefault('control', {})
            if not isinstance(control, dict):
                raise RuntimeError('AIS control section is not an object; existing configuration preserved.')
            control['wizard'] = True
            control.setdefault('legacy_config', '/etc/AIS-catcher/config.json')
            save_config(value)
            run('systemctl', 'start', 'ais-catcher.service')
            url = listener()
            wait_for_http(url)
            open_local_wizard(url)
            print('Complete the AIS-catcher wizard: choose RTL-SDR (or NONE without hardware), your password and desired outputs.\n'
                  'Use Save & Close. If necessary reopen Setup Wizard in the System panel.\n'
                  'The SDR serial number is optional; assign/swap receivers later in SDRCC.\n'
                  'Return here after saving. An unsaved wizard or UNBOUND input is not completion.', flush=True)
            while True:
                show_setup_code()
                answer = input('Enter = check saved configuration; d = defer AIS setup: ').strip().lower()
                if answer == 'd':
                    print('DEFERRED: AIS is not ready. Resume with bash install.sh --ais-setup.')
                    return False
                value = read_config()
                if configured(value) or saved_without_receiver(value):
                    break
                if wizard_saved(value):
                    control = value.setdefault('control', {})
                    if not isinstance(control, dict):
                        raise RuntimeError('AIS control section is not an object; existing configuration preserved.')
                    control['wizard'] = False
                    save_config(value)
                    print('PASS: AIS wizard saved; normalized lingering wizard flag.')
                    break
                print('AIS setup is incomplete: Save & Close with one active RTL-SDR input or NONE. '
                      'A serial number is optional; UNBOUND placeholders are not supported.')
        # Stop before saving engine=on: systemd start/stop must control reception.
        quiet_receivers()
        value = read_config()
        if saved_without_receiver(value):
            # Receiver assignment tooling expects one RTLSDR input. Prepare
            # that input only after stopping every receiver service. Leave
            # its serial empty for a later explicit SDRCC binding.
            value['receiver'][0]['input'] = 'RTLSDR'
            value['receiver'][0].pop('serial', None)
            print('PASS: AIS wizard saved without hardware; RTL-SDR binding pending.')
        if not configured(value):
            raise RuntimeError('AIS configuration changed before final verification; rerun --ais-setup.')
        if not adopt_existing or value.get('engine') != 'on':
            value['engine'] = 'on'
            save_config(value)
        elif adopt_existing:
            print('KEEP existing AIS receiver, sharing and managed configuration.', flush=True)
        # Configure the additional map while the wizard still owns stopped receivers.
        viewer = run('/usr/bin/python3', str(ROOT/'scripts/install/install_ais_mobile_plugin.py'),
                     '--configure-viewer', check=False)
        if viewer.stdout:
            print(viewer.stdout.strip())
        if viewer.returncode:
            print('WARNING: Additional plugin viewer deferred; standard AIS viewer preserved.')
        print('PASS: AIS configured. Receiver services stopped, autostart disabled.')
        return True
    finally:
        # Also executed on browser failure, EOF, Ctrl-C and a normal termination.
        # Do not restart SDRCC if service cleanup could not be verified.
        quiet_receivers()
        if was_active:
            run('systemctl', 'start', 'sdrcc.service')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--non-interactive', action='store_true')
    parser.add_argument('--check', action='store_true', help='read-only configuration check')
    parser.add_argument('--adopt-existing', action='store_true', help='never open the wizard for an adopted station')
    parser.add_argument('--backup-existing', action='store_true', help='validate and snapshot a standalone AIS installation')
    parser.add_argument('--restore-existing', type=Path, help='restore an adoption snapshot after failed install')
    args = parser.parse_args()
    if args.check:
        ready = configured(read_config())
        print('PASS: AIS configured' if ready else 'DEFERRED: AIS setup incomplete')
        return 0 if ready else 2
    if os.geteuid() != 0:
        parser.error('run through bash install.sh --ais-setup, or use sudo')
    def interrupted(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    try:
        if args.backup_existing:
            folder = backup_existing()
            if folder is not None:
                print(folder)
        elif args.restore_existing:
            restore_existing(args.restore_existing)
        else:
            setup(args.non_interactive, adopt_existing=args.adopt_existing)
        return 0
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError, EOFError) as error:
        print(f'FAIL: {error}')
        return 1
    except KeyboardInterrupt:
        print('\nAIS setup interrupted. Resume with bash install.sh --ais-setup.')
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
