import argparse
import json
import time
import wave
from pathlib import Path

from .render import render


def main():
    parser = argparse.ArgumentParser(description="Render a repeatable FM receiver test.")
    parser.add_argument('scenario', type=Path, help='scenario JSON file')
    parser.add_argument('prefix', help='new output path without extension')
    parser.add_argument('--stereo', choices=['ge', 'crosby'], default='ge')
    parser.add_argument('--output', choices=['both', 'iq', 'audio'], default='both')
    parser.add_argument('--input', type=Path, help='stereo 48 kHz PCM16 WAV, loops')
    parser.add_argument('--gain-db', type=float, default=0, help='gain before pre-emphasis')
    for key in ('seconds', 'mph', 'mhz', 'cn_db'):
        parser.add_argument('--' + key.replace('_', '-'), type=float, help='override scenario')
    args = parser.parse_args()
    start = time.perf_counter()
    try:
        cfg = json.loads(args.scenario.read_text(encoding='utf-8-sig'))
        if not isinstance(cfg, dict):
            raise ValueError("expected a JSON object")
        for key in ('seconds', 'mph', 'mhz', 'cn_db'):
            if getattr(args, key) is not None:
                cfg[key] = getattr(args, key)
        stats = render(cfg, args.prefix, args.stereo, args.input, args.gain_db, args.output)
    except (OSError, ValueError, wave.Error, EOFError) as e:
        parser.error(str(e) or 'invalid input')
    elapsed = time.perf_counter() - start
    print(f"{args.prefix} | {cfg['seconds']:g} s rendered in {elapsed:.2f} s "
          f"({cfg['seconds']/elapsed:.2f}x real time)")
    print(json.dumps(stats, indent=2))
    if stats['exciter_clips']:
        print("Reduce --gain-db to avoid exciter clipping.")


if __name__ == '__main__':
    main()
