# RF Drive Sim

Generate a repeatable FM signal for testing a receiver at a desk. Listen to the
stereo WAV, or open the IQ recording in
[All-Mode Receiver](https://github.com/axle2152/all-mode-receiver) to hear what
its stereo blend, static cut and other DSP do on the same stretch of road.

**0.2 adds [bench replay](REPLAY.md)** for existing 0.1 recordings.
The renderer still runs offline. It creates a synthetic distance profile
with two moving reflections, a weak signal and a short dropout. It does not
use terrain or maps yet. Only the explicit HackRF command opens a radio.

| Goal | Command after rendering runs/ge below |
| --- | --- |
| Test CPU throughput without hardware | `python -m rf_drive_sim.replay benchmark runs/ge.cs8` |
| Plot estimated channel power every 10 ms | `python -m rf_drive_sim.replay levels runs/ge.cs8 runs/ge.csv` |
| Feed GNU Radio on this PC | `python -m rf_drive_sim.replay zmq runs/ge.cs8` |
| Feed a receiver over coax | [Conducted HackRF setup](REPLAY.md#conducted-hackrf-setup) |

## First drive

From the repository root, use Python 3.10+ with NumPy and SciPy. A Radioconda
prompt with both packages installed works without a package install. On Linux
use python3 where appropriate. For a fresh virtual environment, run
`python -m pip install .` first.

```sh
python -m rf_drive_sim scenarios/drive.json runs/ge
python -m rf_drive_sim scenarios/drive.json runs/crosby --stereo crosby
```

The default test tones are 1 kHz left and 1.6 kHz right. **Start at low
volume** since the deep fade can be much louder than the tones. Each run
writes about 100 MB. Pick a new prefix for each run to avoid overwriting files.

| Output | How to use it |
| --- | --- |
| runs/ge.cs8 | Choose Play in All-Mode Receiver, then select this file. |
| runs/ge.cs8.json | Keep beside the IQ file. Includes tuning, scenario, gain and clip counts. |
| runs/ge.wav | Listen independently of the receiver. Stereo PCM16, 48 kHz. |

Use the [Crosby add-on](https://github.com/axle2152/all-mode-receiver/tree/main/addons/crosby)
for stereo playback of Crosby IQ. The built-in WAV monitor decodes either
format directly. It forces stereo without a blend, squelch or static cut.
That makes it a useful reference when trying different receiver settings.

### What to listen for

At 70 mph the receiver moves 31.29 metres each second. Run a pass with
processing disabled, then restart the same recording with one control changed.
Use the same initial receiver settings and allow for buffering. Playback loops
can introduce a discontinuity at the join.

| Approximate time | Channel |
| --- | --- |
| 0–3 s | Clear stereo |
| 4–6.7 s | 60% echo, 4 µs excess delay, +9.45 Hz relative Doppler |
| 7.7–9.3 s | 90% echo plus a second 12% echo arriving 1.25 µs late |
| 10–15 s | Echoes clear, then a 25 dB fade and recovery |
| 16 s | 48 dB drop lasting about a tenth of a second, with short ramps |
| 16.2–20 s | Clear again |

## Try your own audio or a fixed receiver

```sh
python -m rf_drive_sim scenarios/fixed.json runs/bench --input music.wav --gain-db -12 --seconds 30
python -m rf_drive_sim scenarios/drive.json runs/slow --mph 35 --seconds 40 --output iq
python -m rf_drive_sim scenarios/drive.json runs/listen --mhz 98.1 --cn-db 30 --output audio
python -m rf_drive_sim --help
```

Use ordinary 48 kHz stereo 16-bit PCM WAV without pre-emphasis. Short files
loop. The exciter applies a digital 75 µs pre-emphasis approximation and
limits each filtered channel to ±1. Reduce input gain if exciter_clips is
nonzero. For IQ clipping, lower echo levels or signal levels, or reduce noise.
Monitor clips count saturated PCM samples when the WAV is enabled. Leave
headroom when testing real programme audio. Nominal deviation is ±75 kHz,
and filtering may introduce overshoot.

The renderer prints elapsed time and throughput including file I/O. IQ uses
4.8 MB/s. A one-hour test needs about 17.3 GB for IQ alone. Choose a
filesystem that supports large files. Runs are limited to two hours.
An interrupted render can leave partial output files.

## Editing the channel

Copy either example JSON. Distances are metres along a one-dimensional track.
The first point must be at 0 m, with increasing distances thereafter.

| Field | Meaning |
| --- | --- |
| mhz | Station frequency in MHz, used for tuning and Doppler. The waveform is always broadcast FM. |
| mph | Constant receiver speed. Zero holds the first point and stops echo rotation. |
| seconds | Length of recording, rounded to a whole 48 kHz audio frame. |
| seed | Nonnegative integer for repeatable white noise. |
| cn_db | Reference carrier-to-noise ratio at 0 dB direct level in 200 kHz before quantization. |
| echoes | List of paths with delay_us, projection and phase_deg. Use an empty list for direct only. |
| points | Each row is [metres, level_dB, echo_1_amplitude, echo_2_amplitude, ...]. |

Level interpolates in dB and scales all paths together. Echo amplitudes
interpolate linearly relative to the direct path. A value of 0.6 means 60%
voltage. The final point holds until the run ends. The receiver noise floor
stays fixed. For example, a level of −25 dB with cn_db of 36 and no echoes
gives nominal 11 dB C/N before quantization. Absolute dBm requires calibration.

Each echo has a fixed excess delay and an initial phase in degrees. Its
frequency shift relative to the direct ray is
`projection × speed_m_s × frequency_Hz / 299792458`. Projection ranges from
−2 to +2, representing a difference of direction cosines. This narrowband
model holds delay fixed while rotating phase. It approximates short stretches
of motion. It does not predict physical scatterer locations.

## Signal path

* Stereo sum and difference at 240 kHz after 15 kHz low-pass filtering.
* GE/Zenith uses a 10% sine pilot at 19 kHz and a coherent 38 kHz DSB-SC
  difference channel. Crosby uses 50% main and 50% FM subcarrier at 50 kHz,
  ±25 kHz subcarrier deviation, limited to ±31 kHz around its centre.
* The main FM modulator runs at 2.4 MS/s. Each path delays the complex RF
  envelope using linear fractional interpolation. The simulator sums the
  paths, applies the level curve and adds complex Gaussian noise.
* IQ is signed interleaved I,Q with RF centre 2 kHz above the station.
  The WAV monitor uses those same quantized samples, a 200 kHz channel
  filter, FM discrimination, stereo decoding and matching de-emphasis.
  Finite filters introduce latency. The monitor does not model a tuner AGC.
* The simulator processes 50 ms blocks and keeps filter history and phase
  between blocks. Reuse the exact IQ file for sample-identical comparisons
  across machines. The program does not model analog hardware or USB loss.

The stereo settings follow the [Crosby and multipath experiments](https://github.com/axle2152/gr-flowgraphs).
A future geographic route generator can feed the same channel model.

## Checks

```sh
python -m unittest discover -s tests -v
```

The tests cover filter continuity, fractional delay, Doppler, seeded motion,
stereo routing, IQ metadata, WAV input, power measurement and replay. GNU
Radio and ZeroMQ tests skip when their dependencies are unavailable. The
tests use memory sinks and simulated driver settings. No radio is opened.

Licensed under GPLv3. See [LICENSE](LICENSE).
