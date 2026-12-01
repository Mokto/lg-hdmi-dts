import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import watcher as w

loader = importlib.util.spec_from_file_location('dts', ROOT / 'lg-hdmi-dts.py')
dts = importlib.util.module_from_spec(loader)
loader.loader.exec_module(dts)


def edge(port, event, value):
    return b'HDMI21_HAL_Rx_Get_AudioInfo 1565: HDMI[%d] Audio %s change(0 -> %d)' % (port, event, value)


close = b'audio INF kcontrol_decoder_close 1960: kcontrol_decoder_close'
mat = b' decoder_config 1034: decoder_codec 21 (LX_AUD_CODEC_MAT) link 3 freq 192000 '
rewrite = b'V4L2_CID_EXT_HDMI_EDID : Size[1] Port[4] isGet[0]'
fallback = b'sndout_earc_output_type 1: Earc Output Type: st(2), ct(1)'


for socket, port in w.PORTS.items():
    e = lambda event, value: edge(port, event, value)
    with patch.object(w, 'own_force') as force, patch.object(w, 'own_core') as core, \
            patch.object(w, 'report_truehd') as report, patch.object(w, 'linked', return_value=True), \
            patch.object(w, 'uptime', return_value=10.4), patch.object(w.time, 'sleep'):
        output = type('Output', (), {'read': lambda _: w.PCM})()
        route = w.Route(socket, output, 'test', {7, 11})
        assert route.event(edge(2, b'type', 4), 10, 10)
        assert route.event(e(b'Fs', 48000), 10.01, 10.01)
        force.assert_not_called()
        assert route.event(e(b'type', 4), 11, 11.1)
        force.assert_not_called()
        assert route.event(e(b'type', 4), 20, 20)
        assert route.event(e(b'Fs', 48000), 20.001, 20.002)
        force.assert_called_once_with(2)
        core.assert_called_once_with(output)
        assert not route.event(e(b'Fs', 192000), 3720, 3720)
        assert not route.event(rewrite, 3720, 3720)
        assert not route.event(b'decoder_hdmi_audiomode_get 2436: hdmi audio type changed, hdmi port 2', 3720, 3720)
        force.reset_mock()
        core.reset_mock()

        route = w.Route(socket, output, 'test', {7, 11})
        assert route.event(e(b'type', 3), 10, 10)
        assert route.event(e(b'Fs', 48000), 10, 10)
        assert route.event(close, 10.25, 10.25)
        assert route.event(e(b'type', 4), 10.39, 10.39)
        force.assert_called_once_with(2)
        assert route.late
        assert route.tick(12)
        core.assert_called_once_with(output)
        force.reset_mock()

        route = w.Route(socket, output, 'test', {7, 11})
        assert route.event(e(b'Fs', 192000), 10, 10)
        assert route.event(close, 10.34, 10.34)
        force.assert_called_once_with(0x3f8)
        assert route.event(mat, 10.38, 10.38)
        assert route.event(e(b'type', 16), 10.5, 10.5)
        report.assert_not_called()
        assert not route.tick(12)
        assert route.event(e(b'type', 202), 10.7, 10.7)
        report.assert_called_once_with(socket, 'test')
        assert route.event(fallback, 10.74, 10.74)
        assert report.call_count == 2
        assert route.tick(3600)
        assert not route.event(e(b'type', 2), 3600, 3600)

        force.reset_mock()
        route = w.Route(socket, output, 'test', {7})
        assert route.event(e(b'Fs', 192000), 10, 10)
        assert not route.event(close, 10.34, 10.34)
        force.assert_not_called()


def spec_for(path):
    a, b = b'abc', b'aXc'
    return {'path': str(path), 'stock': dts.sha(a), 'patched': dts.sha(b), 'hunks': [[1, '62', '58']]}


with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / 'stock'
    state = Path(tmp) / 'run'
    path.write_bytes(b'abc')
    spec = spec_for(path)
    assert dts.patch(spec, b'abc') == b'aXc'
    for wrong, content in ((spec, b'bad'), (dict(spec, hunks=[[1, '63', '58']]), b'abc'),
                           (dict(spec, patched='bad'), b'abc')):
        try:
            dts.patch(wrong, content)
        except RuntimeError:
            pass
        else:
            raise AssertionError('accepted an invalid patch')

    saved = path.with_suffix('.save')

    def mount(args):
        if args[0] == 'mount':
            path.rename(saved)
            os.link(args[2], args[3])
        elif args[0] == 'umount':
            path.unlink()
            saved.rename(path)
        else:
            raise AssertionError(args)

    with patch.object(w, 'RUN', str(state)), patch.object(dts, 'RESTART', str(state / 'restart-needed')), \
            patch.object(dts, 'SPECS', [spec]), patch.object(dts, 'mounts', side_effect=lambda: {str(path)} if saved.exists() else set()), \
            patch.object(dts.subprocess, 'check_call', side_effect=mount), patch.object(dts.subprocess, 'Popen') as popen, \
            patch.object(dts, 'run_systemctl') as ctl:
        popen.return_value.communicate.return_value = (b'running', None)
        ctl.side_effect = RuntimeError('failed to restart while applying')
        try:
            dts.bind()
        except RuntimeError:
            pass
        else:
            raise AssertionError('bind should have failed')
        assert path.read_bytes() == b'aXc'
        ctl.side_effect = None
        dts.restore()
        assert path.read_bytes() == b'abc' and not state.exists()
        assert ctl.call_count == 2

        state.mkdir()
        path.rename(saved)
        path.write_bytes(b'abc')
        try:
            dts.restore()
        except RuntimeError:
            pass
        else:
            raise AssertionError('accepted foreign bind')
        assert path.exists() and saved.exists() and state.exists()

with tempfile.TemporaryDirectory() as tmp:
    base, hook, unit = (Path(tmp) / s for s in ('installed', 'hook', 'runtime.service'))
    disabled = base / 'disabled'
    with patch.object(dts, 'BASE', str(base)), patch.object(dts, 'HOOK', str(hook)), \
            patch.object(dts, 'UNIT_PATH', str(unit)), patch.object(dts, 'DISABLED', str(disabled)), \
            patch.object(w, 'RUN', str(Path(tmp) / 'run')), patch.object(dts, 'check'), \
            patch.object(dts, 'run_systemctl') as ctl, patch.object(dts, 'wait_stock_edids'):
        dts.install()
        assert disabled.exists() and os.stat(hook).st_mode & 0o111
        dts.start()
        ctl.assert_not_called()
        dts.start(enable=True)
        assert unit.exists() and not disabled.exists()
        ctl.assert_called_with('start', '--no-block', dts.UNIT)
        dts.stop()
        assert disabled.exists()
        ctl.assert_called_with('stop', dts.UNIT)
        dts.remove()
        assert not base.exists() and not hook.exists() and not unit.exists()

with tempfile.TemporaryDirectory() as tmp, patch.object(w, 'RUN', tmp):
    output = type('Output', (), {'read': lambda self: self.value,
                                 'write': lambda self, value: setattr(self, 'value', value)})()
    output.value = (2, 1, 0, 0, 1)
    with patch.object(w, 'force_value', side_effect=(0, 2)), patch.object(w, 'set_force') as set_force:
        w.own_force(2)
        w.own_core(output)
        assert output.value == w.CORE
        w.release(output)
        set_force.assert_called_with(0)
        assert output.value == (2, 1, 0, 0, 1) and not list(Path(tmp).iterdir())

print('DTS transition, port guard, patch validation, installer and rollback checks passed')
