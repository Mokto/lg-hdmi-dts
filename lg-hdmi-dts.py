from __future__ import print_function

import binascii
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

import watcher as w

HERE = os.path.dirname(os.path.realpath(__file__))
BASE = '/var/lib/webosbrew/lg-hdmi-dts'
HOOK = '/var/lib/webosbrew/init.d/40-lg-hdmi-dts'
UNIT = 'lg-hdmi-dts.service'
UNIT_PATH = '/run/systemd/system/' + UNIT
DISABLED = os.path.join(BASE, 'disabled')
RESTART = os.path.join(w.RUN, 'restart-needed')
SERVICES = ('extinput-integration.service', 'arccontroller.service')
FILES = ('lg-hdmi-dts.py', 'watcher.py', 'patches.json', UNIT)
SPECS = json.loads(w.read(os.path.join(HERE, 'patches.json')))


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def patch(spec, original):
    require(sha(original) == spec['stock'], 'wrong stock hash: ' + spec['path'])
    data = bytearray(original)
    last = 0
    for offset, old, new in spec['hunks']:
        old, new = binascii.unhexlify(old), binascii.unhexlify(new)
        end = offset + len(old)
        require(last <= offset < end <= len(data) and len(old) == len(new) and data[offset:end] == old,
                'invalid patch at %#x in %s' % (offset, spec['path']))
        data[offset:end] = new
        last = end
    require(sha(data) == spec['patched'], 'wrong patched hash: ' + spec['path'])
    return data


def mounts():
    return {line.split()[4].decode('ascii', 'replace') for line in w.read('/proc/self/mountinfo').splitlines()}


def verify_stock():
    mounted = mounts()
    for spec in SPECS:
        path = spec['path']
        require(path not in mounted, 'system file already bind-mounted: ' + path)
        require(sha(w.read(path)) == spec['stock'], 'unrecognized stock file: ' + path)


def check():
    require(os.geteuid() == 0, 'run as root on the TV')
    require(os.uname()[2] == '4.4.84-229.kcl4tv.6', 'unsupported kernel: ' + os.uname()[2])
    info = w.luna('com.webos.service.tv.systemproperty/getSystemInfo', {'keys': ['modelName', 'firmwareVersion']})
    model, version = info.get('modelName', ''), info.get('firmwareVersion', '')
    require(re.match(r'^OLED(?:48|55|65|77|83)C1[A-Z0-9]*$', model) and version == '03.53.45',
            'unsupported model or firmware: %s %s' % (model, version))
    require(os.path.isdir(os.path.dirname(HOOK)), 'Homebrew Channel boot directory is missing')
    verify_stock()
    require(w.force_value() == 0, 'HDMI audio override already in use')
    for spec in (w.GATE, w.GRAPH):
        w.mixer(spec)
    w.OutputControl().close()
    for socket, port in sorted(w.PORTS.items()):
        address, _ = w.edid(port)
        require(address == socket * 4096, 'unexpected EDID address for HDMI %d' % socket)
    for path in (w.HDMI, w.EARC, w.INCTRL, '/proc/aaudio/processors/dsp0/HDMI_IN_0/cmd',
                 '/proc/aaudio/processors/dsp1/INCTRL_11/cmd', '/dev/kmsg'):
        require(os.path.exists(path), 'missing TV interface: ' + path)
    print('Profile matched: %s %s (HDMI 1, 3, 4)' % (model, version))


def run_systemctl(*args):
    subprocess.check_call(['systemctl'] + list(args))


def staged(path):
    return os.path.join(w.RUN, os.path.basename(path))


def bind():
    verify_stock()
    os.mkdir(w.RUN, 0o700)
    for spec in SPECS:
        path = spec['path']
        with open(staged(path), 'wb') as f:
            f.write(patch(spec, w.read(path)))
        os.chmod(staged(path), stat.S_IMODE(os.stat(path).st_mode))
    w.record('restart-needed', '1')
    for spec in SPECS:
        path = spec['path']
        subprocess.check_call(['mount', '--bind', staged(path), path])
        require(os.path.samefile(staged(path), path) and sha(w.read(path)) == spec['patched'],
                'failed bind readback: ' + path)
    run_systemctl('restart', *SERVICES)
    print('Patched audio services active')


def restore():
    if not os.path.isdir(w.RUN):
        return
    errors = []
    try:
        w.release()
    except Exception as e:
        errors.append(str(e))
    mounted = mounts()
    for spec in reversed(SPECS):
        path = spec['path']
        if path not in mounted:
            continue
        try:
            require(os.path.exists(staged(path)) and os.path.samefile(staged(path), path),
                    'not unmounting a foreign bind: ' + path)
            subprocess.check_call(['umount', '-l', path])
        except Exception as e:
            errors.append(str(e))
    verify_stock()
    if os.path.exists(RESTART):
        state = subprocess.Popen(['systemctl', 'is-system-running'], stdout=subprocess.PIPE).communicate()[0].strip()
        if state != b'stopping':
            run_systemctl('restart', *SERVICES)
    require(not errors, '; '.join(errors))
    shutil.rmtree(w.RUN)
    print('Stock audio files restored')


def serve():
    w.signals()
    require(not os.path.exists(DISABLED), 'disabled')
    require(not os.path.exists(w.RUN), 'restore the previous activation first')
    print('Waiting for the webOS audio services and a DTS-capable eARC receiver')
    while True:
        try:
            if w.receiver_ok(w.arc()) and w.mixer(w.GATE) == (1,):
                break
        except (OSError, ValueError, subprocess.CalledProcessError):
            pass
        time.sleep(2)
    require(not os.path.exists(DISABLED), 'disabled')
    check()
    bind()
    w.run()


def atomic_copy(source, destination):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(destination))
    os.close(fd)
    try:
        shutil.copyfile(source, tmp)
        os.chmod(tmp, 0o644)
        os.rename(tmp, destination)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@contextlib.contextmanager
def setup_lock():
    with open('/run/lock/lg-hdmi-dts.lock', 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def install():
    require(not os.path.lexists(BASE) and not os.path.lexists(HOOK), 'already installed; remove it first')
    require(not os.path.exists(w.RUN), 'restore the previous activation first')
    check()
    tmp = tempfile.mkdtemp(prefix='.lg-hdmi-dts.', dir=os.path.dirname(BASE))
    try:
        for name in FILES:
            shutil.copyfile(os.path.join(HERE, name), os.path.join(tmp, name))
        w.write(os.path.join(tmp, 'disabled'), '1')
        os.rename(tmp, BASE)
        try:
            w.write(HOOK, '#!/bin/sh\nexec /usr/bin/python -B ' + BASE + '/lg-hdmi-dts.py boot')
            os.chmod(HOOK, 0o755)
        except Exception:
            if os.path.isfile(HOOK):
                os.unlink(HOOK)
            shutil.rmtree(BASE)
            raise
    finally:
        if os.path.isdir(tmp):
            shutil.rmtree(tmp)
    print('Installed, disabled. Use on when you can interrupt TV audio.')


def start(enable=False):
    if not enable and os.path.exists(DISABLED):
        return
    source = os.path.join(BASE, UNIT)
    require(os.path.isfile(source) and os.path.isfile(HOOK), 'not installed')
    if not os.path.exists(UNIT_PATH) or w.read(UNIT_PATH) != w.read(source):
        atomic_copy(source, UNIT_PATH)
        run_systemctl('daemon-reload')
    if enable and os.path.exists(DISABLED):
        os.unlink(DISABLED)
    try:
        run_systemctl('start', '--no-block', UNIT)
    except Exception:
        w.write(DISABLED, '1')
        raise
    print('Start requested; use status to check the watcher')


def stop():
    if os.path.isdir(BASE):
        w.write(DISABLED, '1')
    if os.path.exists(UNIT_PATH):
        run_systemctl('stop', UNIT)
    restore()


def wait_stock_edids():
    until = w.uptime() + 26
    stable = 0
    while True:
        ports = [socket for socket, port in sorted(w.PORTS.items()) if w.edid(port)[1] & {7, 11}]
        if not ports:
            stable += 1
            if stable == 3:
                print('Stock HDMI audio advertisements verified')
                return
        else:
            stable = 0
        if w.uptime() >= until:
            raise RuntimeError('EDID not verified stock; switch to each affected HDMI input or reboot with the service off')
        time.sleep(1)


def remove():
    stop()
    if os.path.isfile(HOOK):
        os.unlink(HOOK)
    if os.path.isdir(BASE):
        shutil.rmtree(BASE)
    if os.path.isfile(UNIT_PATH):
        os.unlink(UNIT_PATH)
        run_systemctl('daemon-reload')
    print('Removed')
    wait_stock_edids()


def status():
    print('installed=%s' % os.path.isfile(HOOK))
    print('enabled_at_boot=%s' % (os.path.isfile(HOOK) and not os.path.exists(DISABLED)))
    subprocess.call(['systemctl', 'show', '-p', 'ActiveState', '-p', 'SubState', '-p', 'Result', UNIT])
    mounted = mounts()
    for spec in SPECS:
        print('%s=%s' % (spec['path'], 'mounted' if spec['path'] in mounted else 'unmounted'))
    for socket, port in sorted(w.PORTS.items()):
        _, formats = w.edid(port)
        print('hdmi%d_dts=%s hdmi%d_dtshd=%s' % (socket, 7 in formats, socket, 11 in formats))


def main(args):
    actions = {'check': check, 'status': status, 'install': install, 'boot': start, 'on': lambda: start(True),
               'off': lambda: (stop(), wait_stock_edids()), 'remove': remove}
    require(len(args) == 1 and args[0] in list(actions) + ['serve', 'restore'],
            'usage: lg-hdmi-dts.py check|install|on|off|status|remove')
    action = args[0]
    if action in ('serve', 'restore'):
        require(HERE == BASE and os.geteuid() == 0, 'internal service action')
        if action == 'serve':
            serve()
        else:
            try:
                if os.environ.get('SERVICE_RESULT') not in (None, 'success'):
                    w.write(DISABLED, '1')
            finally:
                restore()
    elif action in ('check', 'status'):
        actions[action]()
    else:
        require(os.geteuid() == 0, 'run as root on the TV')
        with setup_lock():
            actions[action]()


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as err:
        sys.exit('lg-hdmi-dts: ' + str(err))
