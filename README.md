<p align="center">
  <img src="docs/brand/logo/png/salus-logo.png" alt="SALUS" width="420">
</p>

<p align="center">
  <b>When the driver suddenly can't drive, the car stops safely and calls for help.</b><br>
  IEEE TSYP14 · CabinGuard-ADI challenge · Phase 2 prototype · Team 3al House (SUP'COM)
</p>

---

SALUS watches for a medical emergency at the wheel, such as a cardiac arrest or a seizure. When it finds one, it asks the driver first. If there is no answer, it brings the car to a gentle, secured stop and sends a sealed report to the emergency centre.

It is built so that it **cannot be turned against the driver**:
- One sensor alone can never stop the car.
- The brake unit checks every stop request itself.
- Only the emergency centre can read why the car stopped.

<p align="center">
  <img src="docs/assets/architecture.jpg" alt="Sensors in the cabin feed the SALUS computer, which talks to the brake ECU over a secured CAN link" width="720">
</p>

## How it works

| | Step | What happens |
|---|---|---|
| 1 | **Sense** | Five sensors: a pulse board in the steering-wheel grip (ESP32 + MAX30102), a motion sensor (IMU) on the wheel, the car's own steering and pedal data on CAN, a driver webcam, and a simulated ECG strap on the seat belt. |
| 2 | **Decide** | Each sensor has its own model, and each model reports a score and how far to trust it. Fusion fires only when **two of three independent families** (heart, motion, vehicle) agree. The camera can only confirm or cancel. Fusion also names the cause: cardiac, seizure or uncertain. |
| 3 | **Ask** | The phone on the dashboard buzzes and asks "Are you OK?". One tap on **I'm OK**, or the driver taking the controls, cancels everything. |
| 4 | **Stop** | If there is no answer, the brake ECU brakes at ≤ 2.5 m/s², turns the hazards on and unlocks the doors. |
| 5 | **Call** | A 64-byte sealed report with the class, position and vital signs goes to the emergency centre, which sees it live on its dashboard. |

<p align="center">
  <img src="docs/assets/two-families.jpg" alt="One sensor family alone cannot stop the car" width="32%">
  <img src="docs/assets/are-you-ok.jpg" alt="The phone asks the driver: are you OK?" width="32%">
  <img src="docs/assets/safe-stop.jpg" alt="Controlled slow-down with hazard lights on" width="32%">
</p>

### From first sign to standstill

In a typical cardiac run, the alert comes **6 s** after the first sign and the car is stopped **18 s** after it, with the driver always asked first. A seizure is detected faster, in 4.5 s. The figure shows one run of each, on synthetic signals.

<p align="center">
  <img src="docs/assets/timeline.png" alt="Scores, states and speed over time for one cardiac and one seizure run" width="460">
</p>

## Security

Nobody in the chain is trusted blindly:

- **The phone** can only say "I'm OK". It is paired by QR code and talks over TLS with a certificate issued by the laptop.
- **The sensor boards** sign every sample with HMAC-SHA-256 and a per-session nonce, so a replayed recording is refused.
- **Every CAN frame** carries an AES-128-CMAC tag and a freshness counter.
- **The gateway** holds no keys and passes on only what is allowed.
- **The brake ECU** trusts nobody. Before it brakes, it checks all of the following:
  - it saw the warning phase on its own clock;
  - it holds a one-use permit tied to a random number it just drew;
  - there was no driver input in the last second.
- **The medical report** is sealed with AES-256-GCM for the emergency centre only.

<p align="center">
  <img src="docs/assets/sealed-report.jpg" alt="The sealed report travels to the emergency centre" width="560">
</p>

The threat model, trust boundaries and known weaknesses are in [docs/SECURITY.md](docs/SECURITY.md).

## Results

Results are from `scripts/benchmark.py`: 20 seeded runs per event, on a simulated clock. The raw numbers are in [benchmark-results.json](benchmark-results.json).

| | Result |
|---|---|
| Cardiac and seizure events ending in a safe stop | **40 / 40** |
| False alerts in 80 min of normal and rough-road driving | **0** |
| Attacks held (replay, forge, bit-flip, flood, fuzz, downgrade, silence, stolen-key…) | **12 / 12** |
| Cause named correctly | 18/20 cardiac (the other 2 say "uncertain" and still stop), 20/20 seizure |
| Real ESP32 brake board, stop from 80 km/h | 11.6 s, then hazards on and doors unlocked |
| Tests | 1,242 Python, 362 phone app |

**Limits.** The sensor signals in the benchmark are synthetic, so these figures say nothing about accuracy on real people. The thresholds are not yet calibrated on people. The keys are stored in files, not in a secure chip.

## Models

| Model | Data | Result | Plots |
|---|---|---|---|
| Pulse quality | BUT PPG, held-out people | AUC 0.82 | [roc](models/ppg/roc.png) |
| Pulse rhythm (AF) | MIMIC PERform AF | AUC 0.99 per patient (ICU patients: shown on the dashboard, never used as a score) | [roc](models/ppg/roc.png) |
| Eye open / closed (CNN) | MRL Eye, 7 unseen people | AUC 0.996 | [curves](models/eye/curves.png) |
| ECG beats (CNN) | MIT-BIH, inter-patient split | macro F1 0.48 (N/S/V/F); feeds the report only | [confusion](models/ecg_rhythm/confusion_matrix_ds2.png) |

Every model has a `model_card.json` next to it. The training notebooks are in [notebooks/](notebooks/).

## Run it

Requirements: Python 3.11 or newer, Linux (for socketcan), and Node 20+ for the phone app.

```bash
python -m venv .venv
.venv/bin/pip install -e '.[dev,web,sensors]'
```

**Demo, no hardware.** Virtual sensors run through the real pipelines and models:

```bash
.venv/bin/python -m salus --demo cardiac
```

The demo console opens at <http://127.0.0.1:8446/> on this computer only. It shows the states and readings, and a button starts the event. The story options are `normal`, `cardiac` and `seizure`.

**Full chain on virtual CAN.** Run each command in its own terminal:

```bash
sudo scripts/setup_vcan.sh
```

```bash
.venv/bin/python -m salus.vehicle
```

```bash
.venv/bin/python -m salus.vehicle.psap
```

```bash
.venv/bin/python -m salus
```

These start, in order:
1. the virtual CAN buses (once per boot);
2. the gateway, brake ECU and vehicle model;
3. the emergency-centre dashboard;
4. the SALUS computer, with the phone page and webcam.

**Phone app.** The phone app is built with Expo and runs in Expo Go:

```bash
cd mobile && npm install && npx expo start
```

**Spoken assistant (optional).** It answers in Tunisian during normal driving only. It needs `TAPRA_API_KEY` and `GEMINI_API_KEY`, either in your shell or in the owner-only file `~/.local/state/salus/assistant.env`. It never sees the medical class and closes the moment an alert starts.

**Tests, benchmark and attacks:**

```bash
.venv/bin/python -m pytest -q
```

```bash
cd mobile && npx jest
```

```bash
.venv/bin/python scripts/benchmark.py --seeds 20
```

```bash
.venv/bin/python -m salus.attacks --help
```

## Repository layout

```
src/salus/
  sensors/     pulse, motion, ECG, camera and seat-belt adapters, calibration, demo signals
  dms/         fusion and the state machine (detect → ask → stop)
  protocol/    secured CAN frames, one-use permits, the sealed report
  vehicle/     gateway, brake ECU, vehicle model, emergency-centre dashboard
  hmi/         phone page server (HTTPS, QR pairing, voice answer)
  console/     demo console
  assistant/   spoken assistant for normal driving
  boards/      ESP32 board link, provisioning, virtual board
  attacks/     the 12 attacks used in the benchmark
firmware/      ESP32 firmware for the sensor and ECU boards (C, PlatformIO) + host tests
mobile/        phone app (Expo / React Native)
models/        trained models with model cards and plots
notebooks/     training notebooks
scripts/       benchmark, calibration, CAN setup, voice clips
docs/          security design, hardware bring-up report, brand and logos
```

## Hardware

The prototype runs on two ESP32 boards:
- a **sensor board** with a MAX30102 pulse sensor, sending signed serial batches at 25 Hz;
- an **ECU board** that verifies and executes the stop.

The bring-up report from the first run on real boards is in [docs/HARDWARE_BRINGUP.md](docs/HARDWARE_BRINGUP.md).

<p align="center">
  <img src="docs/assets/grip-sensor.jpg" alt="Grip pulse board under the driver's hands" width="480">
</p>

---

<sub>Images are frames from the SALUS 90-second demo video. The logo and brand guide are in [docs/brand/](docs/brand/).</sub>
