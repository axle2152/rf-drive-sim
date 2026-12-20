"""Replay RF Drive Sim IQ. Only the explicit hackrf command opens a radio."""
import argparse
import csv
from dataclasses import dataclass
import json
import math
from pathlib import Path
import time

import numpy as np
from scipy import signal

from .channel import REFERENCE
from .dsp import AUDIO, RF, OFFSET, FIR, oscillator

INTERP = 4
TX_RATE = RF * INTERP
TX_OFFSET = 600_000
TX_SCALE = 0.5
CHUNK = RF // 100  # 10 ms


@dataclass(frozen=True)
class Recording:
    path: Path
    freq: int
    samples: int

    @property
    def seconds(self):
        return self.samples / RF

    @classmethod
    def load(cls, path):
        path = Path(path)
        meta = json.loads(Path(str(path) + '.json').read_text(encoding='utf-8-sig'))
        if (not isinstance(meta, dict) or meta.get('format') != 'cs8'
                or meta.get('rate') != RF or meta.get('made_by') != 'rf-drive-sim'):
            raise ValueError('expected RF Drive Sim 2.4 MS/s CS8 metadata')
        freq = meta.get('freq')
        if (type(freq) is not int or not 30e6 <= freq <= 3000e6
                or meta.get('rf_center_hz') != freq + OFFSET):
            raise ValueError('invalid station frequency or IQ center offset')
        stats = meta.get('stats')
        count = stats.get('iq_samples') if isinstance(stats, dict) else None
        if type(count) is not int or count <= 0 or count % (RF // AUDIO):
            raise ValueError('invalid IQ sample count')
        if path.stat().st_size != count * 2:
            raise ValueError('IQ size does not match the sidecar sample count')
        return cls(path, freq, count)

    def chunks(self):
        with self.path.open('rb') as f:
            for start in range(0, self.samples, CHUNK):
                n = min(CHUNK, self.samples - start)
                data = f.read(n * 2)
                if len(data) != n * 2:
                    raise ValueError('recording shortened during replay')
                yield start, np.frombuffer(data, np.int8).astype(np.float32).view(np.complex64) / 128


def levels(rec, output, reference_dbm=None):
    """10 ms channel power including noise. Reference is measured after all pads."""
    filt = FIR(signal.firwin(481, 100_000, fs=RF), down=10)
    with Path(output).open('x', encoding='utf-8', newline='') as f:
        writer = csv.writer(f)
        header = ['start_s', 'channel_dbfs', 'relative_db']
        if reference_dbm is not None:
            header.append('estimated_input_dbm')
        writer.writerow(header)
        for start, iq in rec.chunks():
            x = filt(iq * oscillator(len(iq), start, OFFSET, RF))
            power = float(np.mean(abs(x)**2))
            db = 10 * math.log10(power) if power else -math.inf
            relative = db - 20 * math.log10(REFERENCE)
            row = [start / RF, db, relative]
            if reference_dbm is not None:
                row.append(reference_dbm + relative)
            writer.writerow([f'{v:.6f}' for v in row])


def stream(rec, port, timeout=10):
    """Paced complex64 PUSH stream for one local GNU Radio PULL Source."""
    import zmq

    endpoint = f'tcp://127.0.0.1:{port}'
    with zmq.Context() as ctx, ctx.socket(zmq.PUSH) as sock:
        sock.setsockopt(zmq.SNDHWM, 10)
        sock.setsockopt(zmq.LINGER, 1000)
        sock.setsockopt(zmq.SNDTIMEO, timeout * 1000)
        try:
            sock.bind(endpoint)
        except zmq.ZMQError as exc:
            raise RuntimeError(f'cannot bind {endpoint}: {exc}') from exc
        print(f'Waiting up to {timeout} s for PULL at {endpoint}', flush=True)
        clock = None
        for start, iq in rec.chunks():
            if clock is not None:
                delay = clock + start / RF - time.perf_counter()
                if delay > 0:
                    time.sleep(delay)
            try:
                sock.send(iq.astype('<c8', copy=False))
            except zmq.Again as exc:
                raise RuntimeError('PULL receiver missing or stalled') from exc
            if clock is None:
                clock = time.perf_counter()
        # No header, tags or end marker in this stream.
        time.sleep(max(0, clock + rec.seconds - time.perf_counter()))


def convert(tb, rec):
    """Native GNU Radio conversion shared by the benchmark and conducted test."""
    from gnuradio import blocks, gr, filter

    src = blocks.file_source(gr.sizeof_char, str(rec.path), False)
    unpack = blocks.interleaved_char_to_complex(False, 128.)
    taps = signal.firwin(129, 800_000, fs=TX_RATE) * INTERP * TX_SCALE
    up = filter.interp_fir_filter_ccf(INTERP, taps.tolist())
    # Input is at -2 kHz. LO + (-600 kHz) lands at the user's station.
    mix = blocks.rotator_cc(2 * math.pi * (OFFSET - TX_OFFSET) / TX_RATE)
    tb.connect(src, unpack, up, mix)
    return mix


def benchmark(rec):
    from gnuradio import gr, blocks

    tb = gr.top_block()
    pack = blocks.complex_to_interleaved_char(False, 127.)
    sink = blocks.null_sink(gr.sizeof_char)
    tb.connect(convert(tb, rec), pack, sink)
    start = time.perf_counter()
    tb.run()
    elapsed = time.perf_counter() - start
    samples = sink.nitems_read(0) // 2
    if samples != rec.samples * INTERP:
        raise RuntimeError(f'expected {rec.samples * INTERP} output samples, got {samples}')
    print(f'{samples:,} samples in {elapsed:.3f} s | {samples/elapsed/1e6:.2f} MS/s '
          f'| {rec.seconds/elapsed:.2f}x real time (no USB or RF)')
    return samples


def configure(sink, freq, gain, driver):
    """Check driver settings while stopped. No over-the-air calibration implied."""
    lo = freq + TX_OFFSET
    if driver == 'soapy':
        sink.write_setting('bias_tx', False)
        if str(sink.read_setting('bias_tx')).lower() not in ('false', '0'):
            raise RuntimeError('HackRF bias supply is not confirmed off')
        sink.set_sample_rate(0, TX_RATE)
        sink.set_bandwidth(0, 2_500_000)
        sink.set_frequency(0, lo)
        sink.set_gain(0, 'AMP', 0)
        sink.set_gain(0, 'VGA', gain)
        actual = (sink.get_gain(0, 'AMP'), sink.get_gain(0, 'VGA'),
                  sink.get_sample_rate(0), sink.get_frequency(0))
    else:
        actual = (sink.set_gain(0), sink.set_if_gain(gain),
                  sink.set_sample_rate(TX_RATE), sink.set_center_freq(lo))
        sink.set_bandwidth(2_500_000)
    labels = ('RF amp', 'TX VGA', 'sample rate', 'LO')
    for label, wanted, value in zip(labels, (0, gain, TX_RATE, lo), actual):
        if not math.isclose(value, wanted, rel_tol=1e-7):
            raise RuntimeError(f'HackRF {label} requested {wanted}, got {value}')


def radio_sink(driver):
    if driver == 'soapy':
        from gnuradio import soapy
        return soapy.sink('driver=hackrf', 'fc32', 1, '', '', [''], [''])
    import osmosdr
    return osmosdr.sink(args='numchan=1 hackrf=0,bias_tx=0')


def hackrf(rec, mhz, gain, driver):
    """One finite, deliberately requested conducted transmission."""
    if not 30 <= mhz <= 3000 or not 0 <= gain <= 47:
        raise ValueError('check station MHz (30..3000) and TX VGA (0..47)')
    from gnuradio import gr

    freq = round(mhz * 1e6)
    tb = gr.top_block()
    src = convert(tb, rec)
    sink = radio_sink(driver)
    configure(sink, freq, gain, driver)
    tb.connect(src, sink)
    print(f'Conducted TX {freq} Hz | LO {freq+TX_OFFSET} Hz | VGA {gain} dB | '
          f'amp off | one pass {rec.seconds:.3f} s', flush=True)
    try:
        tb.start()
        tb.wait()
    except BaseException:
        tb.stop()
        tb.wait()
        raise
    if src.nitems_written(0) != rec.samples * INTERP:
        raise RuntimeError('conversion ended before the full recording was processed')


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = p.add_subparsers(dest='action', required=True)

    def command(name, help_text):
        sub = commands.add_parser(name, help=help_text, allow_abbrev=False)
        sub.add_argument('file', type=Path, help='RF Drive Sim .cs8 with .cs8.json alongside')
        return sub

    command('benchmark', 'time HackRF conversion into a null sink')
    table = command('levels', 'write 10 ms channel power measurements')
    table.add_argument('csv', type=Path)
    table.add_argument('--reference-dbm', type=float, help='measured clean input at receiver')
    z = command('zmq', 'pace a localhost PUSH stream of complex float samples')
    z.add_argument('--port', default=5555, type=int)
    tx = command('hackrf', 'transmit one pass into an attenuated coax test setup')
    tx.add_argument('--driver', choices=['soapy', 'osmosdr'], default='soapy')
    tx.add_argument('--tx-mhz', type=float, required=True, help='wanted receiver frequency')
    tx.add_argument('--vga', type=int, default=0, help='TX VGA gain in dB (0..47)')
    tx.add_argument('--coax', action='store_true', required=True,
                    help='confirm shielded, attenuated connection with no antenna')
    args = p.parse_args(argv)
    try:
        rec = Recording.load(args.file)
        print(f'{rec.seconds:.3f} s | {rec.freq / 1e6:g} MHz recorded | {RF:,} S/s')
        if args.action == 'benchmark':
            benchmark(rec)
        elif args.action == 'levels':
            if args.reference_dbm is not None and not math.isfinite(args.reference_dbm):
                raise ValueError('reference must be finite')
            levels(rec, args.csv, args.reference_dbm)
        elif args.action == 'zmq':
            if not 1 <= args.port <= 65535:
                raise ValueError('port must be in 1..65535')
            stream(rec, args.port)
        elif args.action == 'hackrf':
            hackrf(rec, args.tx_mhz, args.vga, args.driver)
    except ImportError as exc:
        p.error(f'{exc}. Check the optional replay dependencies in the README.')
    except (ValueError, OSError, RuntimeError, OverflowError) as exc:
        p.error(str(exc))
    except KeyboardInterrupt:
        p.exit(130, 'Stopped.\n')


if __name__ == '__main__':
    main()
