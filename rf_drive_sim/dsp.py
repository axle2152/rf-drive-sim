"""Streaming stereo exciter and monitor. Rates in Hz, time in seconds."""
from functools import lru_cache

import numpy as np
from scipy import signal

AUDIO = 48_000
MPX = 240_000
RF = 2_400_000
OFFSET = 2_000
DEVIATION = 75_000
POLE = np.exp(-1 / (AUDIO * 75e-6))


class FIR:
    """Causal polyphase filter with history. Blocks must span whole output ticks."""

    def __init__(self, taps, up=1, down=1):
        self.h = np.asarray(taps, np.float32) * up
        self.up, self.down = up, down
        # Round history to a whole number of decimation cycles.
        self.size = down * int(np.ceil(len(taps) / (up * down)))
        self.history = None

    def __call__(self, x):
        if len(x) * self.up % self.down:
            raise ValueError("incomplete polyphase cycle")
        if self.history is None:
            self.history = np.zeros((self.size, *x.shape[1:]), x.dtype)
        buf = np.concatenate((self.history, x))
        self.history = buf[-self.size:].copy()
        y = signal.upfirdn(self.h, buf, self.up, self.down, axis=0)
        start = self.size * self.up // self.down
        return y[start:start + len(x) * self.up // self.down]


def oscillator(n, start, frequency, rate):
    return _cycle(n, start % (rate // np.gcd(rate, frequency)), frequency, rate)


@lru_cache(maxsize=8)
def _cycle(n, start, frequency, rate):
    phase = ((np.arange(n) + start) * frequency % rate) * (2 * np.pi / rate)
    return np.exp(1j * phase).astype(np.complex64)


class FM:
    def __init__(self, rate, deviation):
        self.scale = 2 * np.pi * deviation / rate
        self.phase = 0.

    def __call__(self, x):
        phase = self.phase + np.cumsum(x, dtype=np.float64) * self.scale
        self.phase = phase[-1] % (2 * np.pi)
        return np.exp(1j * phase).astype(np.complex64)


class Discriminator:
    def __init__(self, rate, deviation):
        self.scale = np.float32(rate / (2 * np.pi * deviation))
        self.last = 0j

    def __call__(self, z):
        previous = np.empty_like(z)
        previous[0], previous[1:] = self.last, z[:-1]
        self.last = z[-1]
        return np.angle(z * previous.conj()) * self.scale


def sub_filter():
    return FIR(signal.firwin(201, 31_000, fs=MPX))


class Exciter:
    def __init__(self, stereo):
        self.stereo = stereo
        self.previous = np.zeros((1, 2), np.float32)
        self.audio = FIR(signal.firwin(401, 15_000, fs=MPX), up=5)
        self.composite = FIR(signal.firwin(321, 98_000, fs=RF), up=10)
        self.main = FM(RF, DEVIATION)
        self.sub = FM(MPX, 25_000)
        self.limit = sub_filter()
        self.delay = FIR([0.] * 100 + [1.])
        self.align = FIR([.5, .5])
        self.n = 0
        self.over = 0

    def __call__(self, audio):
        # Inverse of the monitor's 75 us one-pole filter.
        prev = np.concatenate((self.previous, audio[:-1]))
        self.previous = audio[-1:].copy()
        emphasized = (audio - POLE * prev) / (1 - POLE)
        lr = self.audio(emphasized.astype(np.float32))
        self.over += np.count_nonzero(abs(lr) > 1)
        l, r = np.clip(lr, -1, 1).T
        m, d = .5 * (l + r), .5 * (l - r)
        if self.stereo == 'ge':
            p = oscillator(len(m), self.n, 19_000, MPX)
            composite = .9 * (m + d * (p * p).imag) + .1 * p.imag
        else:
            carrier = oscillator(len(m), self.n, 50_000, MPX)
            sub = self.limit(self.sub(self.align(d)))
            composite = .5 * (self.delay(m) + (sub * carrier).real)
        self.n += len(m)
        return self.main(self.composite(composite))


class Monitor:
    """Forced stereo reference monitor, without automatic blending or static cut."""

    def __init__(self, stereo):
        self.stereo = stereo
        self.channel = FIR(signal.firwin(481, 100_000, fs=RF), down=10)
        self.main = Discriminator(MPX, DEVIATION)
        self.sub = Discriminator(MPX, 25_000)
        self.limit = sub_filter()
        self.delay = FIR([0.] * 100 + [.5, .5])
        self.pilot = signal.butter(4, 500, fs=MPX, output='sos')
        self.zp = np.zeros((len(self.pilot), 2), complex)
        self.audio = FIR(signal.firwin(401, 15_000, fs=MPX), down=5)
        self.zi = np.zeros((1, 2))
        self.n = 0

    def __call__(self, iq):
        x = self.main(self.channel(iq))
        if self.stereo == 'ge':
            lo = oscillator(len(x), self.n, 19_000, MPX)
            p, self.zp = signal.sosfilt(self.pilot, x * lo.conj(), zi=self.zp)
            # Square the recovered sine pilot, compensating discriminator droop.
            ref = -((p * lo)**2).imag / np.maximum(abs(p)**2, 1e-5)
            m = x / .9
            d = 2 * m * ref / np.sinc(38_000 / MPX)
        else:
            z = x * oscillator(len(x), self.n, -50_000, MPX)
            d = self.sub(self.limit(z))
            m = 2 * self.delay(x)
        self.n += len(x)
        stereo = np.column_stack((m + d, m - d)).astype(np.float32)
        y, self.zi = signal.lfilter([1 - POLE], [1, -POLE], self.audio(stereo),
                                    axis=0, zi=self.zi)
        return y * .35
