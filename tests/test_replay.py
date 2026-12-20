"""No SDR devices are used, even when GNU Radio is installed."""
import contextlib
import csv
import io
import json
from pathlib import Path
import socket
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from rf_drive_sim import replay
from rf_drive_sim.dsp import RF, oscillator
from rf_drive_sim.render import metadata

try:
    from gnuradio import blocks, gr
except ImportError:
    gr = None

try:
    import zmq
except ImportError:
    zmq = None


def port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class ReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'test.cs8'
        self.sidecar = Path(str(self.path) + '.json')
        # Pure carrier at station frequency with a partial last block.
        self.n = 3 * replay.CHUNK + 12000
        x = 38 * oscillator(self.n, 0, -2000, RF)
        packed = np.rint(x.view(np.float32)).astype('int8')
        packed.tofile(self.path)
        self.expected = packed.astype('float32').view('complex64') / 128
        self.meta = metadata({'mhz': 90.5}, 'ge')
        self.meta['stats'] = {'iq_samples': self.n}
        self.sidecar.write_text(json.dumps(self.meta))
        self.rec = replay.Recording.load(self.path)

    def test_bad_sidecar(self):
        for key, value in [('rate', 96000), ('format', 'cu8'), ('stats', None),
                           ('rf_center_hz', 90500000), ('freq', '90.5')]:
            self.sidecar.write_text(json.dumps({**self.meta, key: value}))
            with self.assertRaises(ValueError):
                replay.Recording.load(self.path)

    def test_truncated(self):
        self.path.write_bytes(b'\x01')
        with self.assertRaises(ValueError):
            replay.Recording.load(self.path)

    def test_explicit_hardware_request(self):
        with patch.object(replay, 'hackrf') as tx, contextlib.redirect_stderr(io.StringIO()):
            for extra in [[], ['--coax'], ['--tx-mhz', '90.5'], ['--tx-mhz', '90.5', '--co']]:
                with self.assertRaises(SystemExit):
                    replay.main(['hackrf', str(self.path), *extra])
            tx.assert_not_called()
            replay.main(['hackrf', str(self.path), '--coax', '--tx-mhz', '95.1'])
            tx.assert_called_once_with(self.rec, 95.1, 0, 'soapy')

    def test_radio_settings(self):
        sink = Mock()
        for k in ('set_gain', 'set_if_gain', 'set_center_freq', 'set_sample_rate'):
            getattr(sink, k).side_effect = lambda arg: arg
        replay.configure(sink, self.rec.freq, 3, 'osmosdr')
        sink.set_gain.assert_called_once_with(0)
        sink.set_if_gain.assert_called_once_with(3)
        sink.set_center_freq.assert_called_once_with(91_100_000)
        sink.set_sample_rate.assert_called_once_with(9_600_000)
        sink.set_sample_rate.side_effect = lambda arg: 2e6
        with self.assertRaises(RuntimeError):
            replay.configure(sink, self.rec.freq, 0, 'osmosdr')

    def test_soapy_settings(self):
        sink = Mock()
        sink.read_setting.return_value = False
        sink.get_gain.side_effect = [0, 4]
        sink.get_sample_rate.return_value = replay.TX_RATE
        sink.get_frequency.return_value = 91_100_000
        replay.configure(sink, self.rec.freq, 4, 'soapy')
        sink.write_setting.assert_called_once_with('bias_tx', False)
        sink.set_gain.assert_any_call(0, 'AMP', 0)
        sink.set_gain.assert_any_call(0, 'VGA', 4)
        sink.read_setting.return_value = True
        with self.assertRaises(RuntimeError):
            replay.configure(sink, self.rec.freq, 4, 'soapy')

    @unittest.skipUnless(gr, 'optional GNU Radio')
    def test_finite_replay_without_radio(self):
        capture = blocks.vector_sink_c()
        with contextlib.redirect_stdout(io.StringIO()), \
                patch.object(replay, 'radio_sink', return_value=capture), \
                patch.object(replay, 'configure'):
            replay.hackrf(self.rec, 90.5, 0, 'soapy')
        self.assertEqual(len(capture.data()), self.n * replay.INTERP)

    def test_levels(self):
        path = self.path.with_suffix('.csv')
        replay.levels(self.rec, path, -65)
        with path.open() as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 4)
        self.assertAlmostEqual(float(rows[3]['start_s']), .03)
        self.assertAlmostEqual(float(rows[2]['relative_db']), 0, delta=.2)
        self.assertAlmostEqual(float(rows[2]['estimated_input_dbm']), -65, delta=.2)
        with self.assertRaises(FileExistsError):
            replay.levels(self.rec, path)

    @unittest.skipUnless(gr, 'optional GNU Radio')
    def test_tx_signal_and_count(self):
        tb = gr.top_block()
        capture = blocks.vector_sink_c()
        tb.connect(replay.convert(tb, self.rec), capture)
        tb.run()
        z = np.asarray(capture.data())
        self.assertEqual(len(z), self.n * 4)
        z = z[512:]
        self.assertAlmostEqual(abs(z).mean(), 38 / 256, delta=.002)
        hz = np.angle(np.vdot(z[:-1], z[1:])) * replay.TX_RATE / (2 * np.pi)
        self.assertAlmostEqual(hz, -600_000, delta=1.)
        self.assertEqual(replay.benchmark(self.rec), len(z) + 512)

    @unittest.skipUnless(zmq, 'optional pyzmq')
    def test_push(self):
        number = port()
        with zmq.Context() as ctx, ctx.socket(zmq.PULL) as pull:
            pull.setsockopt(zmq.RCVTIMEO, 1500)
            pull.connect(f'tcp://127.0.0.1:{number}')
            replay.stream(self.rec, number, timeout=2)
            received = np.frombuffer(b''.join(pull.recv() for _ in range(4)), '<c8')
            np.testing.assert_array_equal(received, self.expected)

    @unittest.skipUnless(zmq and gr, 'optional pyzmq and GNU Radio')
    def test_gnuradio_pull(self):
        try:
            from gnuradio import zeromq
        except ImportError:
            self.skipTest('GNU Radio zeromq component unavailable')
        number = port()
        tb = gr.top_block()
        src = zeromq.pull_source(gr.sizeof_gr_complex, 1, f'tcp://127.0.0.1:{number}',
                                 50, False, 10, False)
        sink = blocks.vector_sink_c()
        tb.connect(src, sink)
        tb.start()
        try:
            replay.stream(self.rec, number, timeout=2)
            end = time.monotonic() + 2
            while sink.nitems_read(0) < self.n and time.monotonic() < end:
                time.sleep(.01)
        finally:
            tb.stop()
            tb.wait()
        np.testing.assert_array_equal(sink.data(), self.expected)
