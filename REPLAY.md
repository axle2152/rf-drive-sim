# Receiver bench replay

Start with a pre-rendered drive. The simulator reads 4.8 MB/s from disk and
leaves the multipath calculations out of the real-time path. Existing 0.1
files work unchanged. Keep the .cs8 and .cs8.json together.

For the shortest setup, open a Radioconda or MSYS2 GNU Radio shell, or a
Linux terminal with GNU Radio on the Python path. Run from the repo root.
Use the same Python for each command. No editable install is needed.

| Command | Additional dependencies beyond NumPy and SciPy |
| --- | --- |
| levels | None |
| benchmark | GNU Radio 3.10 core, blocks and filter |
| zmq | pyzmq on sender, GNU Radio ZeroMQ component for PULL Source |
| hackrf | Same as benchmark plus GNU Radio Soapy and SoapyHackRF, or gr-osmosdr with HackRF support |

Run `python -c "from gnuradio import gr, blocks, filter; print(gr.version())"`
to check the active Python. For ZeroMQ, install pyzmq in the active environment
if needed. The optional pip extra is `python -m pip install ".[zmq]"`.
Use your GNU Radio distribution's packages for SDR drivers.

## First run without hardware

Skip the first command if you already have the recording.

```sh
python -m rf_drive_sim scenarios/drive.json runs/ge --output iq
python -m rf_drive_sim.replay benchmark runs/ge.cs8
python -m rf_drive_sim.replay levels runs/ge.cs8 runs/ge.csv
```

The benchmark reads the whole file at maximum speed. It unpacks signed IQ,
interpolates by four with an anti-imaging FIR, shifts frequency and packs
signed bytes into a null sink. GNU Radio does this work in native blocks.
The reported count must be four times the input sample count. A 20 s drive
produces 192 million complex samples. The target is 9.6 MS/s or 1× real
time. Allow extra margin for USB, scheduling and other applications.
Repeat with the intended receiver running. The benchmark excludes the USB
driver and cannot certify uninterrupted hardware playback.

## ZeroMQ to GNU Radio

Use one **ZMQ PULL Source** with these settings, then start the sender.

| Setting | Value |
| --- | --- |
| Address | tcp://127.0.0.1:5555 |
| Bind | No (connect) |
| Type and vector length | Complex, 1 |
| Pass tags | No |
| Sample rate | 2,400,000 samples/s |
| Center | rf_center_hz from the JSON, 2 kHz above the station |

```sh
python -m rf_drive_sim.replay zmq runs/ge.cs8
```

The sender binds only on localhost, waits up to 10 seconds for a reader and
paces raw little-endian complex64 in 10 ms messages. Use `--port 5556` if
needed and change the PULL address too. One PUSH distributes data between
readers, so connect only one. A stalled reader can slow playback or trigger
a timeout. There is no end marker. The PULL Source waits after the last
sample. Stop the receiver or start another pass. For a standalone spectrum
display, connect PULL to a QT GUI Frequency Sink with no extra throttle.
For All-Mode Receiver, use its existing Play command on the original file.

## Conducted HackRF setup

**This command produces RF.** Use a shielded bench setup with no antenna.
Disconnect other HackRFs. Both backends select the first available HackRF.
The simulator requests bias off and RF amp off. Disable receiver bias power
too. Use a DC block and rated fixed attenuation between transmitter and
receiver. Verify the worst-case level with a meter or analyzer into a matched
load before attaching the receiver. Never cable the two ports directly
together. Include margin for peaks, gain errors and any change of frequency.

Example only: with +10 dBm maximum source power and a desired ceiling of
−50 dBm, at least 60 dB total loss is needed before adding safety margin.
Use your actual measured output and the receiver's limits. VGA gain in dB
is not absolute power in dBm. Start at 0 dB VGA.

After verifying the setup, tune the receiver to 90.5 MHz. Run **one** of
the following commands for one pass. The first uses the same Soapy driver
family as the Crosby transmitter. The second selects gr-osmosdr.

```sh
python -m rf_drive_sim.replay hackrf runs/ge.cs8 --tx-mhz 90.5 --coax
python -m rf_drive_sim.replay hackrf runs/ge.cs8 --tx-mhz 90.5 --coax --driver osmosdr
```

The requested frequency is the station frequency. The hardware LO is
600 kHz higher (91.1 MHz here). A −598 kHz shift moves the original −2 kHz
station to −600 kHz in the interpolated stream. This keeps LO leakage
outside the desired channel. Output runs at 9.6 MS/s with a 2.5 MHz
analog bandwidth request, 0.5 digital scale and no normalization of fades.
The original simulated Doppler stays fixed if you retune playback. Render
again with the new MHz to change propagation. Optional `--vga` accepts
0–47 dB. Recheck attenuation and calibration before increasing gain.

Use Ctrl+C to stop early. Watch driver diagnostics for underflows, often
printed as U. Try a dedicated USB controller and local storage. A completed
conversion only verifies the software sample count. Check the physical
signal at the bench. Hardware buffering can affect starts and stops.

## Calibrating the level trace

1. Render a clean reference from scenarios/fixed.json at the desired
   frequency. Use the same stereo format, cable, pads, gain and driver.
2. Measure the reference in a 200 kHz channel at the **receiver input**
   with appropriate test equipment. Alternatively subtract known cable and
   pad losses from a calibrated source measurement. For example, if this
   yields −65 dBm, use the command below.
3. Compare the trace with the receiver's signal log. Align by the dropout
   to remove differences in buffering delay.

```sh
python -m rf_drive_sim.replay levels runs/ge.cs8 runs/ge-cal.csv --reference-dbm -65
```

The CSV reports sample time, estimated channel power in dBFS and level
relative to a clean 0.30-amplitude carrier. It adds estimated input dBm only
when given a measured reference. The 10 ms windows include in-band noise
and reflections. A 200 kHz FIR introduces about 0.1 ms delay. A deep fade
can bottom out at the noise floor. This calculation assumes linear playback
and cannot capture leakage, analog compression, ADC overload or receiver AGC.
The first window includes startup. Pick a fresh CSV name for another run.
