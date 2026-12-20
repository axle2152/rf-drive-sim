import json
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np
from scipy import signal
from scipy.io import wavfile

from rf_drive_sim.channel import Channel, Echo
from rf_drive_sim.dsp import AUDIO, RF, FIR
from rf_drive_sim.render import render

ROOT = Path(__file__).resolve().parents[1]


def scenario(name='fixed'):
    return json.loads((ROOT / 'scenarios' / (name + '.json')).read_text())


class DSPTests(unittest.TestCase):
    def test_polyphase_boundaries(self):
        x = np.random.default_rng(13).normal(size=2000).astype(np.float32)
        for up, down in [(5, 1), (1, 10), (1, 1)]:
            fir = FIR(signal.firwin(201, .08), up, down)
            result = np.concatenate([fir(part) for part in np.split(x, 20)])
            expected = signal.upfirdn(fir.h, x, up, down)
            np.testing.assert_allclose(result, expected[:len(result)], atol=1e-6)

    def test_fractional_delay_across_boundary(self):
        echo = Echo(dict(delay_us=1.25 / 2, phase_deg=0, projection=0), 0)
        x = np.array([0, 0, 1, 0, 0, 0], np.complex64)
        got = np.concatenate([echo(v, np.arange(3) / RF) for v in np.split(x, 2)])
        np.testing.assert_allclose(got, [0, 0, 0, .5, .5, 0])

    def test_motion_and_reproducibility(self):
        cfg = scenario('drive')
        cfg['points'] = [[0, 0, .6, .2], [.2, -15, .5, .25]]
        a, b = Channel(cfg), Channel(cfg)
        self.assertAlmostEqual(a.echoes[0].hz, 9.45, places=2)
        x = np.ones(48000, dtype=np.complex64)
        full = a(x)
        parts = np.concatenate([b(v) for v in np.split(x, 8)])
        np.testing.assert_allclose(full, parts, atol=1e-6)
        self.assertGreater(abs(full[:1000]).mean(), abs(full[-1000:]).mean() * 4)
        cfg['mph'] = 0
        self.assertEqual(Channel(cfg).echoes[0].hz, 0)

    def test_bad_points(self):
        cfg = scenario()
        for points in [[], [[0, 0, .5]], [[1, 0]], [[0, 0], [0, -3]], [[0, float('nan')]]]:
            cfg['points'] = points
            with self.assertRaises(ValueError):
                Channel(cfg)


class FileTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_stereo_and_replay_format(self):
        cfg = dict(scenario(), seconds=.213)
        for stereo in ('ge', 'crosby'):
            prefix = self.root / stereo
            stats = render(cfg, prefix, stereo)
            self.assertEqual(stats['iq_clips'], 0)
            self.assertEqual(prefix.with_suffix('.cs8').stat().st_size, 2 * round(.213 * RF))
            meta = json.loads(prefix.with_suffix('.cs8.json').read_text())
            self.assertEqual((meta['format'], meta['rate'], meta['rf_center_hz'],
                              meta['freq'], meta['band'], meta['mode']),
                             ('cs8', 2400000, 90502000, 90500000, 'FM', 'FM'))
            rate, audio = wavfile.read(prefix.with_suffix('.wav'))
            self.assertEqual(rate, AUDIO)
            self.assertEqual(audio.shape, (round(.213 * AUDIO), 2))
            # Last 100 ms contain exactly 100 and 160 cycles.
            spec = abs(np.fft.rfft(audio[-4800:], axis=0))
            for channel, wanted, other in [(0, 100, 160), (1, 160, 100)]:
                self.assertGreater(spec[wanted, channel], 1e6)
                self.assertGreater(spec[wanted, channel], 100 * spec[other, channel])

    def test_loop_and_outputs(self):
        cfg = dict(scenario(), seconds=.08)
        src = self.root / 'tiny.wav'
        samples = np.round(3000 * np.sin(np.arange(48) * np.pi / 24)).astype('int16')
        wavfile.write(src, AUDIO, np.column_stack((samples, samples)))
        render(cfg, self.root / 'both', source=src)
        for mode, ext, absent in [('iq', '.cs8', '.wav'), ('audio', '.wav', '.cs8')]:
            render(cfg, self.root / mode, output=mode, source=src)
            self.assertFalse((self.root / (mode + absent)).exists())
            self.assertEqual((self.root / (mode + ext)).read_bytes(),
                             (self.root / ('both' + ext)).read_bytes())
        with wave.open(str(self.root / 'audio.wav')) as f:
            self.assertEqual(f.getnframes(), 3840)
        with self.assertRaises(FileExistsError):
            render(cfg, self.root / 'both')

    def test_bad_wav(self):
        src = self.root / 'mono.wav'
        wavfile.write(src, AUDIO, np.ones(48, dtype='int16'))
        with self.assertRaises(ValueError):
            render(scenario(), self.root / 'bad', source=src)
        self.assertFalse((self.root / 'bad.cs8').exists())
