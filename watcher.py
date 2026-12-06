from __future__ import print_function

import binascii
import ctypes
import errno
import json
import os
import re
import select
import signal
import subprocess
import time

RUN = '/run/lg-hdmi-dts'
FORCE = '/proc/lg/hdmi20/devctrl/audio'
HDMI = '/proc/aaudio/module/HDMI_IN_0/status'
INCTRL = '/proc/aaudio/module/INCTRL_11/status'
EARC = '/proc/aaudio/module/OUTES_ARC/status'
PORTS = {1: 3, 3: 1, 4: 0}
PCM = (2, 1, 0, 0, 0)
CORE = (2, 2, 0, 0, 0)
HBR = (2, 6, 0, 0, 0)
FALLBACK = (PCM, (2, 1, 0, 0, 1))
CONNECT = (32, 1, 1, 16, 7, 16, 6, 16, 5)
OUTPUT = (85, 'Sndout EARC Outputtype', 5)
GATE = (84, 'Sndout EARC OnOff', 1)
GRAPH = (67, 'Sndout Connect', 9)
EDGE = re.compile(br'HDMI21_HAL_Rx_Get_AudioInfo\s+\d+: HDMI\[(\d+)\] Audio (type|Fs) change\(\d+ -> (\d+)\)')
PORT = re.compile(br'decoder_hdmi_audiomode_get\s+\d+: hdmi audio type changed, hdmi port (\d+)')
DECODER = re.compile(br' decoder_config\s+1034: decoder_codec (21|35) \(LX_AUD_CODEC_\w+\) link 3 freq 192000 ')
EDID_WRITE = re.compile(br'V4L2_CID_EXT_HDMI_EDID\s*: Size\[\d+\] Port\[\d+\] isGet\[0\]')
PCM_REPORT = re.compile(br'sndout_earc_output_type\s+\d+: Earc Output Type: st\(\d+\), ct\(1\)')


def read(path):
    with open(path, 'rb') as f:
        return f.read()


def write(path, value):
    with open(path, 'w') as f:
        f.write(value + '\n')


def command(*args):
    with open(os.devnull, 'rb') as null:
        return subprocess.check_output(['timeout', '-t', '2'] + list(args), stdin=null)


def luna(path, payload):
    return json.loads(command('luna-send', '-n', '1', '-w', '1500', 'luna://' + path, json.dumps(payload)))


def fields(path):
    return dict((k.strip(), v.strip()) for k, v in re.findall(br'^=\s*(.+?)\s*:\s*(.*)$', read(path), re.M))


def mixer(spec):
    number, name, count = spec
    data = command('/usr/bin/amixer', '-c', '0', 'cget', 'numid=%d' % number)
    m = re.search(br'^\s*: values=(\d+(?:,\d+)*)$', data, re.M)
    if not m or ("name='%s'" % name).encode('ascii') not in data:
        raise RuntimeError('unexpected mixer control: ' + name)
    value = tuple(map(int, m.group(1).split(b',')))
    if len(value) != count:
        raise RuntimeError('unexpected mixer width: ' + name)
    return value


class OutputControl(object):
    def __init__(self):
        expected = mixer(OUTPUT)
        self.lib = ctypes.CDLL('libasound.so.2')
        self.lib.snd_ctl_elem_value_get_integer.restype = ctypes.c_long
        self.ctl, self.elem = ctypes.c_void_p(), ctypes.c_void_p()
        self.check(self.lib.snd_ctl_open(ctypes.byref(self.ctl), b'hw:0', 0))
        try:
            self.check(self.lib.snd_ctl_elem_value_malloc(ctypes.byref(self.elem)))
            self.lib.snd_ctl_elem_value_set_numid(self.elem, OUTPUT[0])
            if self.read() != expected:
                raise RuntimeError('ALSA read disagrees with amixer')
        except Exception:
            self.close()
            raise

    @staticmethod
    def check(result):
        if result < 0:
            raise OSError(-result, os.strerror(-result))

    def read(self):
        self.check(self.lib.snd_ctl_elem_read(self.ctl, self.elem))
        return tuple(self.lib.snd_ctl_elem_value_get_integer(self.elem, i) for i in range(5))

    def write(self, values):
        for i, n in enumerate(values):
            self.lib.snd_ctl_elem_value_set_integer(self.elem, i, ctypes.c_long(n))
        self.check(self.lib.snd_ctl_elem_write(self.ctl, self.elem))

    def close(self):
        if self.elem:
            self.lib.snd_ctl_elem_value_free(self.elem)
        self.lib.snd_ctl_close(self.ctl)


def edid(port):
    raw = read('/proc/lg/hdmi20/port%d/edid' % port).split(b'EDID Block 0', 1)[-1]
    rows = (line.split(b'|', 1)[1] for line in raw.splitlines() if re.match(br'^\[0x[0-9a-f]{2}\] \|', line))
    data = bytearray(binascii.unhexlify(b''.join(b''.join(re.findall(br'\[0x([0-9a-f]{2})\]', row)[:16]) for row in rows)))
    if data[:8] != bytearray(b'\0\xff\xff\xff\xff\xff\xff\0'):
        raise RuntimeError('bad EDID header on port %d' % port)
    address, formats = None, set()
    count = 1 + data[126]
    if count * 128 > len(data):
        raise RuntimeError('truncated EDID on port %d' % port)
    for offset in range(0, count * 128, 128):
        block = data[offset:offset + 128]
        if sum(block) % 256:
            raise RuntimeError('bad EDID checksum on port %d' % port)
        if not offset or block[0] != 2 or not block[2]:
            continue
        i, end = 4, block[2]
        if not 4 <= end <= 127:
            raise RuntimeError('invalid CTA extension')
        while i < end:
            size, tag = block[i] & 31, block[i] >> 5
            if i + size >= end or (tag == 1 and size % 3):
                raise RuntimeError('invalid CTA data block')
            if tag == 1:
                formats.update(block[j] >> 3 & 15 for j in range(i + 1, i + 1 + size, 3))
            elif tag == 3 and size >= 5 and block[i + 1:i + 4] == bytearray(b'\x03\x0c\x00'):
                address = block[i + 4] * 256 + block[i + 5]
            i += size + 1
    return address, formats


def active_input():
    info = luna('com.webos.applicationManager/getForegroundAppInfo', {})
    app = re.match(r'^com\.webos\.app\.hdmi([134])$', info.get('appId') or '')
    return int(app.group(1)) if app else None


def linked(port):
    return bool(re.search(br'PHY\s+TMDS\[[0-9a-fA-F]*[1-9a-fA-F][0-9a-fA-F]*\]',
                          read('/proc/lg/hdmi20/port%d/status' % port)))


def arc():
    return luna('com.webos.service.arccontroller/getARCState', {'subscribe': False})


def receiver_ok(info):
    codecs = {v.get('audioCodingType') for v in info.get('advancedEarcCapability', [])}
    return info.get('arcActivation') == 'eARC' and bool({'DTS', 'DTSHD'} & codecs)


def ready(port):
    h, e = fields(HDMI), fields(EARC)
    pointer = h.get(b'HDMI output bypass buffer', b'')
    return (h.get(b'Hdmi Port No.') == str(port).encode('ascii') and h.get(b'State') == b'2' and
            h.get(b'Hdmi mode') == b'0' and h.get(b'ES data type') == b'0' and h.get(b'Data drop flag') == b'1' and
            re.match(br'^0x[0-9a-fA-F]{8}$', pointer) and int(pointer, 16) and
            tuple(e.get(k) for k in (b'Module State', b'Freq', b'Ch', b'Bypass Mode')) == (b'2', b'48000', b'2', b'1'))


def uptime():
    return float(read('/proc/uptime').split()[0])


def force_value():
    m = re.search(br'^\[#28\].*?HDMI21__AUDIO_FORCE_TYPE.*?=> \[(0x[0-9a-fA-F]+)\]', read(FORCE), re.M)
    if not m:
        raise RuntimeError('missing HDMI force control')
    return int(m.group(1), 16)


def set_force(value):
    write(FORCE, '28 0x%x' % value)
    if force_value() != value:
        raise RuntimeError('HDMI override failed readback')


def record(name, value):
    path = os.path.join(RUN, name)
    write(path + '.new', value)
    os.rename(path + '.new', path)


def own_force(value):
    if force_value():
        raise RuntimeError('HDMI override already in use')
    record('force', str(value))
    set_force(value)


def own_core(output):
    stock = output.read()
    if stock in FALLBACK:
        record('output', ','.join(map(str, stock)))
        output.write(CORE)
    elif stock != CORE:
        raise RuntimeError('not replacing a non-PCM eARC route')


def release(output=None):
    force = os.path.join(RUN, 'force')
    marker = os.path.join(RUN, 'output')
    try:
        if os.path.exists(force):
            value = force_value()
            if value and value != int(read(force)):
                raise RuntimeError('another process changed HDMI override')
            if value:
                set_force(0)
            os.unlink(force)
    finally:
        if os.path.exists(marker):
            stock = tuple(map(int, read(marker).split(b',')))
            if stock not in FALLBACK:
                raise RuntimeError('invalid saved eARC route')
            if (output.read() if output else mixer(OUTPUT)) == CORE:
                if output:
                    output.write(stock)
                else:
                    command('/usr/bin/amixer', '-c', '0', 'cset', 'numid=85', ','.join(map(str, stock)))
            if (output.read() if output else mixer(OUTPUT)) == CORE:
                raise RuntimeError('eARC route failed readback')
            os.unlink(marker)


def pipeline():
    result = luna('com.webos.service.audiooutput/quality/getSettings', {'category': 'videoLatencyTime'})
    return result['settings'][0]['value']['pipelineId']


def report_truehd(socket, pipeline_id):
    # The stock service opens HBR for this label; the IEC bitstream itself stays DTS-HD.
    result = luna('com.webos.service.audio/tv/setQualityAttribute', {
        'requestType': 'setAudioInputInfo', 'categoryInfo': {'codec': 'truehd', 'immersive': 'none'},
        'categoryType': 'audioInputInfo', 'pipelineInfo': {
            'resource': 'ADEC1', 'sourceType': 'HDMI', 'reset': False, 'streamType': 'none',
            'contentType': 'hdmi%d' % socket, 'sourceAttribute': 'HDMI', 'pipelinetype': 'audiovideo',
            'pipelinePurpose': '', 'pipelineId': pipeline_id}})
    if not result.get('returnValue'):
        raise RuntimeError('codec report rejected')


def unblock(port):
    h = fields(HDMI)
    if (h.get(b'State'), h.get(b'Hdmi Port No.'), h.get(b'Data drop flag')) != (b'2', str(port).encode('ascii'), b'2'):
        return False
    write('/proc/aaudio/processors/dsp0/HDMI_IN_0/cmd', '0x43040008 1 0x100')
    return True


def start_inputctrl(hz):
    h = fields(INCTRL)
    if h.get(b'input steam type') != b'0x100':
        return False
    cmd = '/proc/aaudio/processors/dsp1/INCTRL_11/cmd'
    if h.get(b'Module State') in (b'1', b'3'):
        write(cmd, '0x52040004 %d' % hz)
        write(cmd, '0x53030004 0')
        write(cmd, '0x10010000')
        return True
    if h.get(b'Module State') == b'2' and h.get(b'Mute') == b'1':
        write(cmd, '0x53030004 0')
        return True
    return False


class Route(object):
    def __init__(self, socket, output, pipeline_id, formats):
        self.socket, self.port, self.output, self.pipeline_id = socket, PORTS[socket], output, pipeline_id
        self.formats = formats
        self.kind = self.raw4 = self.clock48 = self.arm = self.held = None
        self.closed48 = self.late = self.configured = self.confirmed = False
        self.reports = self.unblocks = self.starts = self.routes = 0

    def tick(self, now):
        if not linked(self.port):
            return False
        if self.arm is not None and not self.kind and now > self.arm + 0.8:
            self.arm = None
        if not self.kind:
            if 7 in self.formats and fields(HDMI).get(b'Det. DTS mode') == b'1' and self.output.read() in FALLBACK:
                own_force(2)
                self.kind, self.held, self.late = 'core', now, True
                print('HDMI %d: DTS core (status)' % self.socket)
                own_core(self.output)
                unblock(self.port)
                start_inputctrl(48000)
                return True
            return not self.closed48 or now <= self.clock48 + 1
        if self.kind == 'hd' and not self.confirmed and now > self.held + 1.5:
            return False
        out = self.output.read()
        if self.kind == 'core':
            if self.late and out in FALLBACK and self.routes < 3:
                own_core(self.output)
                self.routes += 1
                out = self.output.read()
            if out != CORE:
                return self.late and out in FALLBACK and self.routes < 3
            if self.late and self.unblocks < 3 and unblock(self.port):
                self.unblocks += 1
            if self.late and self.starts < 3 and start_inputctrl(48000):
                self.starts += 1
        elif out == HBR:
            if self.reports and self.unblocks < 3 and unblock(self.port):
                self.unblocks += 1
            elif self.reports > 1 and self.unblocks and self.starts < 2 and start_inputctrl(192000):
                self.starts += 1
        return True

    def event(self, message, stamp, now):
        edge, port = EDGE.search(message), PORT.search(message)
        if (port and int(port.group(1)) != self.port) or EDID_WRITE.search(message):
            return False
        event, value = (edge.group(2), int(edge.group(3))) if edge and int(edge.group(1)) == self.port else (None, None)
        if edge and event is None:
            return True
        close = b' kcontrol_decoder_close' in message
        fresh = -0.02 <= now - stamp <= 0.03
        if self.kind == 'hd':
            if (event == b'Fs' and value != 192000) or (self.confirmed and event == b'type' and value not in (6, 202)):
                return False
            self.configured = self.configured or bool(DECODER.search(message))
            if not self.confirmed and event == b'type' and value == 202:
                self.confirmed = True
                print('HDMI %d: confirmed DTS-HD carrier' % self.socket)
            if self.configured and self.confirmed and (not self.reports or (self.reports < 4 and PCM_REPORT.search(message))):
                report_truehd(self.socket, self.pipeline_id)
                self.reports += 1
            return True
        if self.kind == 'core':
            if now - self.held < 2.0:
                return True
            return not (close or event == b'Fs' and value != 48000 or event == b'type' and value != 4)
        if close:
            if self.arm is not None and 0 <= stamp - self.arm <= 0.8:
                time.sleep(max(0, self.arm + 0.15 - now))
                if not fresh or not linked(self.port):
                    return False
                own_force(0x3f8)
                self.kind, self.held = 'hd', uptime()
                print('HDMI %d: armed HBR at %.2f' % (self.socket, self.held))
                return True
            if self.clock48 is not None and 0 <= stamp - self.clock48 <= 1:
                self.closed48 = True
                return True
            return False
        if event == b'Fs':
            self.arm = stamp if value == 192000 and fresh and 11 in self.formats and self.output.read() == PCM else None
            self.clock48 = stamp if value == 48000 and fresh else None
            self.closed48 = False
        if 7 not in self.formats:
            return True
        if event == b'type':
            self.raw4 = stamp if value == 4 else None
        cold = event == b'Fs' and value == 48000 and self.raw4 is not None and 0 <= stamp - self.raw4 <= 0.03
        late = event == b'type' and value == 4 and self.clock48 is not None and 0.03 < stamp - self.clock48 <= 1
        if self.arm is None and (cold or late) and fresh and linked(self.port) and (late or self.output.read() == PCM):
            own_force(2)
            self.kind, self.held, self.late = 'core', now, late
            print('HDMI %d: DTS core%s' % (self.socket, ' (late)' if late else ''))
            if cold:
                own_core(self.output)
        return True


def run():
    output = OutputControl()
    fd = None
    try:
        fd = os.open('/dev/kmsg', os.O_RDONLY | os.O_NONBLOCK)
        os.lseek(fd, 0, os.SEEK_END)
        route, sequence, next_check = None, None, 0
        while True:
            now = uptime()
            if now >= next_check:
                socket = active_input()
                if route and (socket != route.socket or mixer(GATE) != (1,) or not route.tick(now)):
                    release(output)
                    route = None
                if not route and socket is not None:
                    port = PORTS[socket]
                    if linked(port) and output.read() in FALLBACK and (ready(port) or fields(HDMI).get(b'Det. DTS mode') == b'1') and mixer(GRAPH) == CONNECT and receiver_ok(arc()):
                        address, formats = edid(port)
                        if address == socket * 4096 and formats & {7, 11}:
                            route = Route(socket, output, pipeline(), formats)
                next_check = now + 0.75
            if not select.select([fd], [], [], 0.1)[0]:
                continue
            try:
                record = os.read(fd, 8192)
            except OSError as err:
                if err.errno == errno.EAGAIN:
                    continue
                raise
            header, message = record.split(b';', 1)
            _, number, stamp, _ = header.split(b',', 3)
            number, stamp = int(number), int(stamp) / 1000000.0
            if sequence is not None and number != sequence + 1:
                raise RuntimeError('lost HDMI event observations')
            sequence = number
            if route and not route.event(message, stamp, uptime()):
                release(output)
                route = None
    finally:
        try:
            release(output)
        finally:
            if fd is not None:
                os.close(fd)
            output.close()


def terminate(signum, frame):
    raise SystemExit(0)


def signals():
    signal.signal(signal.SIGINT, terminate)
    signal.signal(signal.SIGTERM, terminate)
