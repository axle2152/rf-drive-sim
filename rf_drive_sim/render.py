"""Render in small blocks so a long drive need not fit in memory."""
import json
import wave
from contextlib import ExitStack
from pathlib import Path

import numpy as np

from .channel import Channel
from .dsp import AUDIO, RF, OFFSET, Exciter, Monitor, oscillator

BLOCK = 2400


def program(wav, n, count):
    if wav is None:
        t = (n + np.arange(count)) / AUDIO
        return (.35 * np.sin(2 * np.pi * t[:, None] * [1000, 1600])).astype(np.float32)
    frames = bytearray()
    while len(frames) < 4 * count:
        chunk = wav.readframes(count - len(frames) // 4)
        if not chunk:
            if wav.tell() != wav.getnframes():
                raise ValueError("truncated audio input")
            wav.rewind()
        frames.extend(chunk)
    return np.frombuffer(frames, '<i2').astype(np.float32).reshape(-1, 2) / 32768


def metadata(cfg, stereo):
    freq = round(cfg['mhz'] * 1e6)
    return dict(format='cs8', rate=RF, freq=freq, rf_center_hz=freq + OFFSET,
                band='FM', mode='FM', made_by='rf-drive-sim', stereo=stereo)


def render(cfg, prefix, stereo='ge', source=None, gain_db=0, output='both'):
    channel = Channel(cfg)
    if stereo not in ('ge', 'crosby') or output not in ('both', 'iq', 'audio'):
        raise ValueError("invalid stereo or output selection")
    if not -100 <= gain_db <= 30:
        raise ValueError("gain must be between -100 and 30 dB")
    tx, rx = Exciter(stereo), Monitor(stereo)
    frames = round(cfg['seconds'] * AUDIO)
    stats = dict(audio_frames=frames, iq_samples=frames * (RF // AUDIO),
                 iq_clips=0, monitor_clips=0)
    iq_path = Path(str(prefix) + '.cs8')
    meta_path = Path(str(iq_path) + '.json')
    audio_path = Path(str(prefix) + '.wav')
    outputs = ([] if output == 'audio' else [iq_path, meta_path])
    if output != 'iq':
        outputs.append(audio_path)
    for path in outputs:
        if path.exists():
            raise FileExistsError(f"{path} exists, choose another output prefix")
    with ExitStack() as stack:
        wav = stack.enter_context(wave.open(str(source), 'rb')) if source else None
        if wav and (wav.getparams()[:3] != (2, 2, AUDIO) or not wav.getnframes()):
            raise ValueError("input must be a nonempty 48 kHz stereo 16-bit PCM WAV")
        iq = audio = None
        iq_path.parent.mkdir(parents=True, exist_ok=True)
        if output != 'audio':
            iq = stack.enter_context(iq_path.open('xb'))
        if output != 'iq':
            raw = stack.enter_context(audio_path.open('xb'))
            audio = stack.enter_context(wave.open(raw, 'wb'))
            audio.setparams((2, 2, AUDIO, 0, 'NONE', ''))
        for n in range(0, frames, BLOCK):
            data = program(wav, n, min(BLOCK, frames - n))
            rf = channel(tx(data * np.float32(10**(gain_db/20))))
            # Match All-Mode Receiver's LO nudge. Monitor the same quantized IQ.
            lo = oscillator(len(rf), n * (RF // AUDIO), -OFFSET, RF)
            codes = np.rint((rf * lo).view(np.float32) * 128)
            stats['iq_clips'] += int(np.count_nonzero((codes < -128) | (codes > 127)))
            packed = np.clip(codes, -128, 127).astype(np.int8)
            if iq:
                iq.write(packed.tobytes())
            if audio:
                z = packed.astype(np.float32).view(np.complex64) / 128
                y = np.rint(rx(z * lo.conj()) * 32768)
                stats['monitor_clips'] += int(np.count_nonzero((y < -32768) | (y > 32767)))
                audio.writeframesraw(np.clip(y, -32768, 32767).astype('<i2').tobytes())
    stats['exciter_clips'] = int(tx.over)
    if output != 'audio':
        meta = metadata(cfg, stereo)
        meta.update(scenario=cfg, input_wav=Path(source).name if source else None,
                    gain_db=gain_db, stats=stats)
        with meta_path.open('x', encoding='utf-8') as f:
            json.dump(meta, f, indent=2)
            f.write('\n')
    return stats
