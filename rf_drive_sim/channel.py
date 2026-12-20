"""A distance-indexed channel with a fixed receiver noise floor."""
import math
import numpy as np

from .dsp import RF

LIGHT = 299_792_458
REFERENCE = .30  # full scale fraction at 0 dB, before echoes


def number(value, minimum, maximum, name):
    if type(value) not in (float, int) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return float(value)


def validate(cfg):
    if not isinstance(cfg, dict):
        raise ValueError("expected a JSON object")
    expected = {'mhz', 'mph', 'seconds', 'seed', 'cn_db', 'echoes', 'points'}
    if set(cfg) != expected:
        raise ValueError(f"missing or unexpected fields: {sorted(set(cfg) ^ expected)}")
    number(cfg['mhz'], 30, 3000, 'mhz')
    number(cfg['mph'], 0, 300, 'mph')
    number(cfg['seconds'], .01, 7200, 'seconds')
    if type(cfg['seed']) is not int or cfg['seed'] < 0:
        raise ValueError("seed must be a nonnegative integer")
    number(cfg['cn_db'], 15, 100, 'cn_db')
    if not isinstance(cfg['echoes'], list) or len(cfg['echoes']) > 64:
        raise ValueError("expected up to 64 echoes")
    for e in cfg['echoes']:
        if not isinstance(e, dict) or set(e) != {'delay_us', 'projection', 'phase_deg'}:
            raise ValueError("each echo needs delay_us, projection and phase_deg")
        number(e['delay_us'], 0, 1000, 'delay_us')
        number(e['projection'], -2, 2, 'projection')
        number(e['phase_deg'], -360, 360, 'phase_deg')
    if not isinstance(cfg['points'], list) or not cfg['points']:
        raise ValueError("need at least one distance point")
    last = -1
    for row in cfg['points']:
        if not isinstance(row, list) or len(row) != 2 + len(cfg['echoes']):
            raise ValueError("each point needs metres, level dB and one amplitude per echo")
        dist = number(row[0], 0, 1e7, 'metres')
        if dist <= last or (last < 0 and dist != 0):
            raise ValueError("distances must increase starting at zero")
        last = dist
        number(row[1], -160, 0, 'level dB')
        for a in row[2:]:
            number(a, 0, 2, 'echo amplitude')


class Echo:
    def __init__(self, e, doppler):
        self.hz = doppler * e['projection']
        self.phase = math.radians(e['phase_deg'])
        # Linear fractional delay at 2.4 MHz, far above the FM bandwidth.
        samples = e['delay_us'] * RF / 1e6
        self.tail = np.zeros(int(samples) + 1, np.complex64)
        self.frac = np.float32(samples % 1)

    def __call__(self, x, t):
        buf = np.concatenate((self.tail, x))
        self.tail = buf[-len(self.tail):].copy()
        delayed = self.frac * buf[:len(x)] + (1 - self.frac) * buf[1:len(x)+1]
        angle = self.phase + 2 * np.pi * self.hz * t
        return delayed * np.exp(1j * angle).astype(np.complex64)


class Channel:
    def __init__(self, cfg):
        validate(cfg)
        self.speed = cfg['mph'] * .44704
        self.doppler = self.speed * cfg['mhz'] * 1e6 / LIGHT
        self.echoes = [Echo(e, self.doppler) for e in cfg['echoes']]
        self.curves = np.asarray(cfg['points'], dtype=float).T
        self.rng = np.random.default_rng(cfg['seed'])
        # Complex AWGN. Reference carrier to noise in a nominal 200 kHz bandwidth.
        self.sigma = REFERENCE * math.sqrt(RF / 200_000 / 2) * 10**(-cfg['cn_db']/20)
        self.n = 0

    def __call__(self, x):
        t = (self.n + np.arange(len(x))) / RF
        self.n += len(x)
        distance = t * self.speed

        def curve(i):
            return np.interp(distance, self.curves[0], self.curves[i]).astype(np.float32)

        y = x.copy()
        for i, echo in enumerate(self.echoes):
            y += curve(i + 2) * echo(x, t)
        y *= REFERENCE * 10**(curve(1) / 20)
        noise = self.rng.standard_normal(2 * len(x), dtype=np.float32).view(np.complex64)
        return y + np.float32(self.sigma) * noise
