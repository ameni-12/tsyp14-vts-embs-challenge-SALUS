# SALUS: hardware bring-up report

**Date:** 12 December 2026
**Scope:** first run of the SALUS prototype on real ESP32 boards (ECU board + pulse sensor board), driven from a Windows laptop through WSL2.

## Summary

| Item | Status |
|---|---|
| ECU board (button + 2 LEDs) flashed and provisioned | ✅ Done |
| End-to-end emergency stop with the real ECU board (scripted cardiac scenario) | ✅ Passed |
| Stop from 80 km/h: gradual braking, hazards on, doors unlocked | ✅ Passed |
| Pulse sensor board (MAX30102) flashed and provisioned, sensor detected | ✅ Done |
| Cancel button tested during a stop (`OVERRIDE`) | ⏳ To do |
| Live run with the real pulse sensor (`--sensor-serial`) | ⏳ To do |
| Both boards connected at the same time | ⏳ Blocked: only one USB cable |
| ECG ONNX model wired into the system | ✅ Report-only rhythm hint (see below) |

## 1. Hardware used

| Part | Use |
|---|---|
| ESP32 DevKit #1 (CP210x USB chip) | ECU board |
| ESP32 DevKit #2 | Faulty (flash chip), set aside |
| ESP32 DevKit #3 (CH9102 USB chip) | Pulse sensor board |
| MAX30102 module | Pulse (PPG) sensor |
| 1 push button | Cancel button on the ECU board |
| 2 LEDs + 2 × 220–330 Ω resistors | Status LED, brake LED |
| Breadboards, jumper wires, 1 USB data cable | |

Everything else (CAN bus, vehicle, phone page, webcam, emergency centre) runs as simulation on the laptop.

## 2. Wiring (as tested)

### ECU board

| From | To |
|---|---|
| GPIO 27 | Cancel button → GND (internal pull-up, no resistor) |
| GPIO 25 | 220–330 Ω → status LED anode, cathode → GND |
| GPIO 26 | 220–330 Ω → brake LED anode, cathode → GND |
| GPIO 0 | On-board BOOT button (held to replace a key) |
| USB | Laptop, 115200 baud |

### Sensor board

| MAX30102 | ESP32 |
|---|---|
| VIN | 3V3 (not 5 V) |
| GND | GND |
| SDA | GPIO 21 |
| SCL | GPIO 22 |
| INT | Not connected |

GPIO 2 is the on-board LED (on while signed batches flow). GPIO 6–11 and GPIO 12 must stay free.

## 3. Development setup (Windows laptop)

The Python side opens serial ports with `termios` (Linux/macOS only), so it runs inside **WSL2 (Ubuntu)**. USB ports are passed to WSL with **usbipd-win**.

```powershell
# PowerShell (admin), once
wsl --install -d Ubuntu
winget install usbipd
wsl --set-default Ubuntu
```

```bash
# Ubuntu, once
sudo apt update && sudo apt install -y python3-venv python3-pip git
sudo usermod -aG dialout $USER
cd ~
git clone https://github.com/ameni-12/tsyp14-vts-embs-challenge-SALUS.git salus
cd salus
python3 -m venv .venv
.venv/bin/pip install -e ".[dev,web,sensors]"
```

Attaching a board to Ubuntu (Ubuntu must be open):

```powershell
usbipd list
usbipd bind --busid <BUSID>
usbipd attach --wsl --busid <BUSID>
```

| Board | USB chip | Port in Ubuntu |
|---|---|---|
| ECU | CP210x | `/dev/ttyUSB0` |
| Sensor | CH9102 | `/dev/ttyACM0` |

## 4. Flashing with the Arduino IDE

The firmware was flashed from the Arduino IDE instead of PlatformIO. Each board becomes one sketch folder:

- `salus_ecu/`: `firmware/ecu/src/main.cpp` (renamed `salus_ecu_main.cpp`) + `sal_crypto`, `sal_proto`, `sal_link`, `sal_ecu`, `sal_ecu_app` (`.c`/`.h`) + an empty `salus_ecu.ino`
- `salus_sensor/`: `firmware/sensor/src/main.cpp` (renamed `salus_sensor_main.cpp`) + `sal_crypto`, `sal_proto`, `sal_link`, `sal_sensor_app` (`.c`/`.h`) + an empty `salus_sensor.ino`

The sketch folders are built from the repo, never edited by hand, so they cannot drift from `firmware/core`:

```bash
mkdir -p ~/Arduino/salus_ecu ~/Arduino/salus_sensor
cp firmware/ecu/src/main.cpp ~/Arduino/salus_ecu/salus_ecu_main.cpp
cp firmware/core/sal_{crypto,proto,link,ecu,ecu_app}.[ch] ~/Arduino/salus_ecu/
cp firmware/sensor/src/main.cpp ~/Arduino/salus_sensor/salus_sensor_main.cpp
cp firmware/core/sal_{crypto,proto,link,sensor_app}.[ch] ~/Arduino/salus_sensor/
echo "// code in salus_ecu_main.cpp and sal_*.c" > ~/Arduino/salus_ecu/salus_ecu.ino
echo "// code in salus_sensor_main.cpp and sal_*.c" > ~/Arduino/salus_sensor/salus_sensor.ino
```

Wiring-test sketches (not the real firmware, flash them first on a new board):
`firmware/arduino/salus_ecu_test/` (LEDs and button) and `firmware/arduino/salus_sensor_test/`
(I2C scan, MAX30102 part ID, live red/IR values for the Serial Plotter).

IDE settings: **ESP32 Dev Module**, **Core Debug Level: None** (only protocol packets may go out on the serial line), Upload Speed 115200, Flash Mode DIO, Flash Frequency 40 MHz.

The sensor firmware compiles to 288,565 bytes (22 % of flash).

**Power-up lamp check (in the repo since 13 December):** a 2-second LED check at power-up is in `firmware/ecu/src/main.cpp` (status LED 1 s, then brake LED 1 s), so a badly wired LED is seen immediately:

```cpp
set_leds(NULL, true, false);
delay(1000);
set_leds(NULL, false, true);
delay(1000);
set_leds(NULL, true, false);
```

## 5. Key provisioning

```bash
.venv/bin/python -m salus.boards provision ecu    --port /dev/ttyUSB0
.venv/bin/python -m salus.boards provision sensor --port /dev/ttyACM0
.venv/bin/python -m salus.boards info --port <PORT>
```

Results:

```
ECU board: key check 2770bd, not running, fault NONE, trips ack 0 / status 0 / request 0
SENSOR board: key check 2a6f2e, not running, fault NONE, trips ack 0 / status 0 / request 0
```

Keys are kept in `~/.local/state/salus` inside the Ubuntu install, so the system must be run from that same Ubuntu.

## 6. End-to-end test with the real ECU board

Three Ubuntu terminals:

```bash
.venv/bin/python -m salus.vehicle.psap
.venv/bin/python -m salus.vehicle --ecu-serial /dev/ttyUSB0
.venv/bin/python -m salus --scenario cardiac --no-phone --no-webcam
```

Vehicle side: `vehicle side up on the udp bus, ECU on the board at /dev/ttyUSB0` and `ECU board running on ack trip 2`.

### Run with the car moving at 80 km/h

Car set through the control API (port 8442):

```bash
curl -X POST http://127.0.0.1:8442/pedals -H "Content-Type: application/json" -d '{"accel_pct": 20, "brake_pct": 0}'
curl -X POST http://127.0.0.1:8442/speed  -H "Content-Type: application/json" -d '{"kmh": 80}'
```

DMS output:

```
 2.5s  SUSPECT
 3.5s  ALERT  prompt #1: are you OK?
 5.2s  VERIFICATION  prompt #1: are you OK?
 7.9s  MRM_REQUESTED
 8.0s  DECELERATING
19.6s  STOPPED  first-aid card: C1_CARDIAC
```

Vehicle state after the stop (`GET /state`):

```json
{"speed_kmh":0.0,"accel_pct":20,"brake_pct":0,"steering_deg":0.0,
 "cancel_pressed":false,"hazards_on":true,"doors_unlocked":true}
```

What this shows:

- The ECU board accepted the authenticated stop request within 0.1 s.
- It braked from 80 km/h to 0 in 11.6 s with the accelerator still pressed (pedals are ignored during a stop).
- The brake LED lit during braking.
- Hazards came on and the doors unlocked once the car was stopped.
- The event was classified correctly (C1, cardiac).

## 7. Problems found and fixes

| Problem | Cause | Fix |
|---|---|---|
| `.venv/bin/pio` not found | Windows uses `.venv\Scripts\`, and COM ports instead of `/dev/tty*` | Used the Arduino IDE for flashing |
| `Permission denied` on `/dev/ttyUSB0` | `dialout` group not active in the open shell | `sudo chmod 666 <port>` (repeat after each attach), or restart WSL |
| `No module named 'cabinguard'` | Package renamed to `salus` in the 22:04 commit | Use `python -m salus...`. State dir is now `~/.local/state/salus` |
| `wsl` opened another distro (root, `/mnt/host`) | Default WSL distro was not Ubuntu | `wsl -d Ubuntu`, then `wsl --set-default Ubuntu` |
| DMS looped `MRM_REQUESTED → MONITORING` every 1 s | Vehicle process (`--ecu-serial`) not running, so no answer within the 1 s request timeout | Start terminal 2 before the scenario |
| Stop went to `STOPPED` instantly | Car speed was 0, and an earlier stop was still held | Restart `salus.vehicle`, then set speed and pedals before the scenario |
| `Device or resource busy` on the port | `salus.vehicle` reopens the port every second | `pkill -f salus.vehicle` before `provision`/`info` |
| `usbipd attach`: no WSL 2 distribution running | Ubuntu window closed | Keep an Ubuntu window open while attaching |
| ESP32 #2: `MD5 of file does not match`, `Failed to communicate with the flash chip`, boot loop `flash read err, 988` | Faulty on-board flash chip | Board set aside, sensor moved to ESP32 #3 |
| `fault SENSOR_MISSING` | MAX30102 not wired yet | Wired VIN/GND/SDA/SCL; firmware retries every second, fault cleared without reflashing |

## 8. ECG ONNX model: status

`models/ecg_rhythm/salus_ecg_cnn.onnx` (1D CNN, 69k parameters, MIT-BIH, AAMI classes N/S/V/F/Q) is loaded with OpenCV's dnn module by `src/salus/sensors/ecg.py`. It labels each beat of the seat-belt ECG, and the result is a **reading only**: it never feeds the fusion, so it can neither cause nor prevent a stop.

- The cardiac cause is still decided by a rule in `src/salus/dms/fusion.py`: `PULSE_LOSS` → C1, `RHYTHMIC_MOTION` → C2, both or neither → C3.
- The model takes **ECG** (lead MLII, 360 Hz). The MAX30102 gives **PPG**, so the model cannot use the pulse board's data. There is no ECG hardware yet: in the demo the seat-belt ECG is synthetic.
- Test macro F1 (N/S/V/F) is 0.475. Sensitivity is 96 % for V beats, 22 % for S and 5 % for F, so only N and V are used.
- The emergency report (version 3) carries one rhythm verdict: `NORMAL_BEATS`, `FREQUENT_VENTRICULAR` (≥ 10 % V beats), `NO_BEATS` (none for 5 s) or `NOT_MEASURED`, plus the seat-belt breathing rate. Both thresholds are UNVALIDATED.

## 8b. Virtual hardware for the demo

`python -m salus --demo cardiac|seizure|normal` runs on virtual hardware, through the same code as the real parts:

| Part | Virtual version | Read by |
|---|---|---|
| Grip pulse board (ESP32 + MAX30102) | `boards/virtual.py`: speaks the firmware's serial protocol (COBS, CRC, HMAC-signed batches, session nonce) | the real `PulseBoard` adapter |
| Steering-wheel motion sensor | synthetic IMU batches | `WheelImu` (`sensors/adapters.py`) |
| Seat belt | synthetic ECG + belt strain | beat model (rhythm), `BreathingMonitor` (`sensors/belt.py`) |
| Driver camera | synthetic eye and head observations | `FaceTracker` |

The phone sits on the dashboard as screen and voice; its own samples are not used. Every reading is labelled "simulated".

**Demo console.** With `--demo` the DMS also serves a console page on this laptop only: open **http://127.0.0.1:8446/** (change with `--console-port`, `0` turns it off). Start the car and the emergency centre first, then e.g. `python -m salus --demo normal`. The page shows the webcam with the face analysis drawn on it (a placeholder with `--no-webcam`), the DMS state timeline, the simulated readings, the fusion scores, whether the phone is paired (with a "Show pairing QR" button) and a link to the emergency centre. Its buttons drive the car (90 or 72 km/h with the throttle that holds the speed, cancel) and start an event the moment they are pressed: "Cardiac arrest now", "Seizure now", "Back to normal". Set the speed before the event (a pedal change counts as the driver responding); after `STOPPED`, restart `salus.vehicle` to drive again. `--demo cardiac --demo-event-at 90` still runs the scripted story.

## 8c. Checking thresholds on real hardware

`python -m salus --record DIR ...` writes every accepted raw sample batch to `DIR/<source>_<kind>.jsonl` (owner-only files; biometric data, record only with consent, delete when done). `python scripts/calibrate.py DIR --label normal` replays them through the real processors, counts false alarms and gives each UNVALIDATED threshold a verdict ("ok" or "too close", with a suggested value). Use `--label event` for an acted-out event to count detections.

## 9. Next steps

1. Test the cancel button during `DECELERATING` (expect `OVERRIDE`).
2. Run the live pulse sensor: `salus.vehicle` (software ECU) + `salus --sensor-serial /dev/ttyACM0 --no-phone --no-webcam`.
3. Get a second USB data cable and run both boards together.
4. Tune `FULL_SCALE` / LED current for the real MAX30102 (marked UNVALIDATED in `pulse_board.py`).
5. Done 13 December: the power-up LED check is committed, and the wiring-test sketches are in `firmware/arduino/`.
6. Done 13 December: the ECG model is a report-only rhythm hint; record normal driving with `--record` and run `scripts/calibrate.py`.
