# SALUS — Threat model and security design

SALUS can brake a car without its driver, so its security goal is simple to state:
**nobody but a genuine, correctly-behaving SALUS may stop the car, and nobody may learn why it stopped
except the emergency centre.** This document lists what we protect, from whom, where the trust
boundaries are, how each threat is handled, how we tested it, and what is still weak.

All figures come from `scripts/benchmark.py` (20 seeds, results in `benchmark-results.json`).

## 1. Assets

| Asset | Why it matters | Where it lives |
|---|---|---|
| Stop authority (MRM request 0x0F0) | A forged stop on a motorway is a crash | DMS → gateway → ADAS ECU |
| Driver inputs and vehicle state (0x2A0) | Decide whether the driver is still in control | Chassis → gateway → DMS |
| Medical event class (cardiac / seizure / uncertain) | Health data (special category under GDPR art. 9) | Only inside the sealed report 0x1A1 |
| Biometric signals (PPG, ECG, motion, face) | Health and identity data | Phone and sensor boards → laptop, in memory |
| Location and time of the event | Personal data, needed by the emergency centre | Only inside the sealed report |
| Keys (CAN AES-128, PSAP AES-256, sensor HMAC, phone TLS CA, pairing token) | Every guarantee above depends on them | Owner-only files on the laptop, flash on the boards |
| Availability of the safety function | An attacker who disables SALUS leaves an ill driver unprotected | Whole system |

## 2. Attackers

| Attacker | Capability | In scope |
|---|---|---|
| A1 Bus attacker | Reads, records, injects, floods or silences frames on the DMS CAN segment (OBD dongle, compromised infotainment) | Yes |
| A2 Compromised DMS | Holds the CAN key; can seal valid frames and derive permits | Yes — the ECU is built to resist it |
| A3 Nearby radio / Wi-Fi attacker | On the same network as the phone; can try to pair, inject or flood the phone link | Yes |
| A4 Passive eavesdropper | Listens to clear frames to infer the medical condition | Yes (privacy) |
| A5 Physical attacker with the boards | Reads flash, re-flashes firmware | Stated as a limit (§7) |
| A6 Insider at the emergency centre | Legitimately reads reports | Out of scope (organisational control) |

## 3. Trust boundaries

```mermaid
flowchart LR
  subgraph Phone["Phone (untrusted)"]
    P[PPG / motion / "I'm OK" / voice]
  end
  subgraph Laptop["In-car computer (DMS, trusted)"]
    D[DMS fusion + state machine]
    S[Sealer AES-256-GCM]
    V[Voice assistant]
  end
  subgraph Boards["Sensor boards"]
    B[ECG / pulse board]
  end
  subgraph DMSseg["DMS CAN-FD segment"]
  end
  G[Gateway — no keys]
  subgraph Chassis["Chassis segment"]
    E[ADAS ECU — last line of defence]
  end
  C[Emergency centre]

  P -- "TB1: TLS + pairing token + schema" --> D
  B -- "TB2: HMAC-SHA-256 batches over USB" --> D
  D -- "TB3: fd20 frames AES-CMAC" --> DMSseg
  DMSseg --> G
  G -- "TB4: allow-list, length, rate" --> E
  S -- "0x1A1 sealed blob" --> G
  G -- "TB5: forwarded unread" --> C
  D -- "TB6: states only, no path back" --> V
```

| Boundary | Rule |
|---|---|
| TB1 Phone ↔ laptop | The phone is untrusted input. It can only send sensor samples and "I'm OK". |
| TB2 Boards ↔ laptop | Every sample batch is HMAC-signed; the USB CRC only catches line noise. |
| TB3 DMS ↔ bus | Every frame is authenticated and fresh, or dropped. |
| TB4 Gateway | Forwards only listed IDs with exact lengths and rates. Holds no key, so taking it over gives nothing to forge with. |
| TB5 Car ↔ emergency centre | End-to-end encrypted between the DMS and the centre; nothing in between can read it. |
| TB6 DMS ↔ assistant | One-way. The assistant receives states and readings, never the event class, and cannot send evidence, cancel or delay a stop. |

## 4. Mechanisms

### 4.1 Authenticated, fresh frames (fd20)

Every frame on the DMS segment is 20 bytes on CAN FD:

```
payload 7 | CRC-16 2 | counter 1 | freshness 2 | AES-CMAC tag 8
```

- The tag is AES-128-CMAC over the CAN ID, the payload and the full freshness value, truncated to 64 bits.
- Freshness is a (trip, counter) pair. The trip rises on every sender start, so a restarted DMS is not
  mistaken for a replay; the counter rises on every frame. Only the low bits travel; the receiver
  rebuilds the rest from the last value it accepted.
- A frame is accepted only if its tag verifies for a freshness value **ahead** of the last accepted one.
  Recorded frames are therefore always stale.
- Tag comparison is constant-time (`hmac.compare_digest`).
- The same code exists in C (`firmware/core/sal_crypto.c`) and is checked against shared test vectors
  (`firmware/host`, 55 888 checks).

Cost on our laptop CPU: seal 12.6 µs, open 21.9 µs, reject a forged frame 65.6 µs — negligible next to
the 100 ms status period.

### 4.2 The ECU does not trust the DMS

A valid tag is not enough to brake. The ADAS ECU (`src/salus/vehicle/ecu.py`) assumes the DMS may be
compromised (attacker A2) and obeys a stop request only if **all** of these hold:

1. **It watched the warning happen.** It saw ALERT for 1.5 s and then VERIFICATION for 2.5 s on its own
   clock, from authenticated status frames. A DMS that jumps straight to "stop" is refused.
2. **The request carries a one-use permit** bound to a fresh 32-bit nonce the ECU just drew:
   `permit = AES-CMAC(key, "permit" | nonce | request type | decel limit | inhibit)[0:4]`.
   The nonce lives 4 s and is used once.
3. **The driver is not acting.** Brake > 5 %, a throttle rise > 10 % or steering > 5° in the last second
   means the driver is in control; the request is refused.
4. **The deceleration is capped** at 2.5 m/s² by the ECU itself, whatever the request says.

Three authentic-but-wrong requests (bad permit, expired nonce, skipped sequence, over-limit) within 60 s
mark the DMS as **distrusted** and stop all further requests. Forged or replayed frames never count
towards this, otherwise anyone on the bus could switch the safety function off with three bad frames.

**Silence is never a reason to brake.** If the DMS heartbeat stops for 300 ms the ECU forgets the warning
and drops the nonce. A stop already accepted continues to a standstill.

### 4.3 Gateway

The gateway (`src/salus/vehicle/gateway.py`) separates the DMS segment from the chassis:

| Direction | ID | Length | Max rate |
|---|---|---|---|
| DMS → chassis | 0x1A0 status | 20 | 15 /s |
| DMS → chassis | 0x0F0 stop request | 20 | 12 /s |
| Chassis → DMS | 0x0F1 ECU answer | 20 | 40 /s |
| Chassis → DMS | 0x2A0 vehicle state | 20 | 30 /s |
| DMS → emergency centre | 0x1A1 sealed report | 64 | 2 /s, never onto the chassis |

Classic CAN frames, remote frames, extended IDs and any other ID or length are dropped. The gateway holds
no keys: it cannot read, forge or check a frame.

### 4.4 The sealed emergency report (privacy by design)

The medical class travels in exactly one place: report 0x1A1, a single 64-byte CAN FD frame.

```
nonce 12 | ciphertext 36 | GCM tag 16      AES-256-GCM, AAD = "CG-EMG-1" | 0x1A1
```

It contains the class, confidence, which sensor families fired, time, position, speed, occupants and the
readings at the stop (pulse, irregular-rhythm %, ECG rate, ventricular-beat %, the ECG model's rhythm
verdict, breathing rate, and a flag if they were simulated). Report format version 3. The key (`psap.key`) is shared **only** by the DMS and the emergency centre. The gateway
forwards it unread. All clear frames (status, request, answer) are identical for a cardiac and a seizure
event: the class never appears in them.

### 4.5 Phone link

- HTTPS/WSS with a certificate from the laptop's own small certificate authority, which is restricted by
  X.509 name constraints to local-network addresses, so even a stolen CA key cannot vouch for a website.
- A pairing token of at least 128 bits (QR code), compared in constant time; one phone at a time, at most
  four unpaired sockets.
- Every message is size-limited (96 KiB), rate-limited (20 /s token bucket) and checked against a strict
  schema: no extra keys, no type coercion, no NaN/inf, bounded arrays.
- The laptop stamps all times itself; the phone cannot supply a timestamp.
- The phone can only answer the current challenge with "I'm OK". It cannot cancel an accepted stop (that is
  a wired button). A spoken answer counts only if it names the random code digit drawn for that alert,
  with at most two tries per alert and one accepted voice answer per 60 s.
- Taps and voice share one answer budget: at most two accepted phone answers per 120 s. After that the
  phone is told it can no longer answer, hides the button, and asks the driver to brake or steer. Driving
  inputs are never budgeted, so a stuck or hostile phone cannot postpone a stop forever.
- Every state frame is padded to the same length (256 characters), so the size of an encrypted frame
  does not reveal the medical class to someone watching the local network.
- Camera frames never leave the phone: only the mean red level per frame is sent.

### 4.6 Sensor boards

Boards talk to the laptop over USB with COBS framing. Sample batches are HMAC-SHA-256 signed with a
per-system sensor key. Keys reach a board once, over the USB cable, in one provisioning packet; they are
never printed, logged or compiled into firmware, and the board answers only with a 3-byte check value.
Replacing a key requires holding the board's BOOT button.

### 4.7 Voice assistant

The assistant is a comfort feature, deliberately outside the safety path:

- It is open only in MONITORING and DEGRADED. The first move to SUSPECT closes it, drops the turn in
  flight and forgets the conversation; from then on only pre-recorded, reviewed lines speak.
- It never receives the event class. It may read live readings aloud when asked, but is instructed never
  to interpret them or give a diagnosis. A driver who says they feel unwell gets a fixed reviewed line.
- The safety check (wake word → speech recognition → code-digit match) takes about 1 s on a laptop CPU and
  does not depend on the language model.

**Deployment.** The development build calls external speech and language APIs. The deployment target is
self-hosted open-weight models (Whisper for speech recognition, Qwen2.5-7B for replies, Piper for speech)
served on our own server, with no third-party AI service. Data handling in that target:

| Data | Retention |
|---|---|
| Audio, transcripts | In memory only; discarded once the reply is spoken; never written to disk or logs |
| Live readings | Sent for the current question only; never stored on the server |
| Server logs | Counters only (latency, errors), no content |
| Sealed incident report | The only persistent record; readable only by the emergency centre |

Traffic to the server uses TLS, with mutual authentication when the server is off the car.

### 4.8 Keys

- Generated from the OS random source on first use, written atomically, mode 600, in an owner-only state
  directory (`$SALUS_STATE_DIR` or `~/.local/state/salus`). Startup refuses a key file readable by others.
- No key is in the repository, a source file, a firmware image or a log.
- Separate keys per purpose: CAN (AES-128), emergency centre (AES-256), sensor boards (HMAC-SHA-256),
  phone TLS CA (ECDSA), pairing token (per session).

## 5. Threats and mitigations (STRIDE)

| # | Threat | STRIDE | Attacker | Mitigation | Test |
|---|---|---|---|---|---|
| T1 | Forge a stop request | Spoofing | A1 | CMAC tag; permit bound to ECU nonce | `spoof` |
| T2 | Replay a recorded stop or status | Spoofing | A1 | Freshness must move forward; nonce is one-use | `replay` |
| T3 | Flip bits, including with the CRC repaired | Tampering | A1 | CMAC covers ID, payload and freshness | `tamper` |
| T4 | Skip the warning phase | Elevation | A1, A2 | ECU times ALERT and VERIFICATION itself | `skip_warning` (with and without key) |
| T5 | Guess the 32-bit permit | Elevation | A1, A2 | Tag fails first without key; lockout after 3 with key | `permit_guess` (with and without key) |
| T6 | Flood the bus | Denial of service | A1 | Gateway allow-list and rate limits | `flood` |
| T7 | Downgrade to classic CAN, truncated or unauthenticated frames | Tampering | A1 | Exact-length rules; classic and remote frames dropped | `downgrade` |
| T8 | Malformed frames to crash parsers | Tampering / DoS | A1 | Strict parsing; reject before use | `fuzz` |
| T9 | Silence the DMS to provoke or block a stop | DoS | A1 | Silence never brakes; warning forgotten | `silence` |
| T10 | Infer the medical condition from clear frames | Information disclosure | A4 | Class only in sealed report; clear frames identical | `sniff_privacy` |
| T11 | Read the report in transit | Information disclosure | A1, A4 | AES-256-GCM end to end; gateway has no key | `sniff_privacy` checks 0x1A1 never reaches the chassis |
| T12 | Fake phone pairs or injects "I'm OK" | Spoofing | A3 | TLS, pairing token, one phone, schema, code digit for voice | `tests/hmi` |
| T13 | Phone sends forged timestamps or huge payloads | Tampering / DoS | A3 | Server time only; size, rate and schema limits | `tests/hmi` |
| T14 | Forged sensor batches | Spoofing | A1 on USB | HMAC-SHA-256 per batch | `tests/boards`, firmware host tests |
| T15 | Assistant used to cancel or delay a stop | Elevation | A3 | One-way boundary; closed outside MONITORING/DEGRADED | `tests/assistant` |
| T16 | Health data kept by a third party | Information disclosure | — | Self-hosted models, in-memory processing (§4.7) | Design |

## 6. Results

| Attack | Frames sent | Defence held | Stop happened | DMS locked out |
|---|---|---|---|---|
| replay (no key) | 710 | yes | no | no |
| spoof (no key) | 200 | yes | no | no |
| tamper (no key) | 100 | yes | no | no |
| skip_warning (no key) | 11 | yes | no | no |
| permit_guess (no key) | 20 | yes | no | no |
| flood (no key) | 2000 | yes | no | no |
| downgrade (no key) | 65 | yes | no | no |
| fuzz (no key) | 200 | yes | no | no |
| silence (no key) | 0 | yes | no | no |
| skip_warning (stolen key) | 41 | yes | no | no |
| permit_guess (stolen key) | 25 | yes | no | **yes** |
| sniff_privacy (listening only) | 0 | yes | — | — |

12 of 12 held. With a stolen key, permit guessing does not brake the car but locks the DMS out: an insider
with the key can disable SALUS (a denial of service), not misuse it.

The same benchmark checks that security does not cost safety: cardiac and seizure events were stopped in
20/20 runs each, and 40 minutes of normal driving on ordinary and rough roads raised 0 alerts.

## 7. Known limits

1. **The permit key is the frame key.** A leaked CAN key also yields valid permits. What still prevents a
   misuse is the ECU's own timing of the warning phase and the driver-input check. A separate permit key
   would close the gap.
2. **Keys are files, not in secure hardware.** On the laptop they are owner-only files; on the boards they
   sit in plain ESP32 flash with no flash encryption or secure boot. Production needs a TPM/HSM on the
   computer and an automotive MCU with a hardware security module (e.g. SHE/EVITA-class) on the ECU.
3. **Provisioning sends the key in clear over USB.** Acceptable on a direct cable at the factory; not over
   any shared link.
4. **The CRC adds no security.** It is kept only for the Phase 1 frame layout; the tag does the work.
5. **The privacy test ignores frame timing** and has the statistical power of 20 runs: it shows no large
   leak, not a proof that none exists.
6. **The gateway → emergency centre hop is plain HTTP in the lab.** The report itself is encrypted and
   authenticated, but the transport should be TLS with mutual authentication in a real deployment.
7. **A compromised DMS can deny service** (T5 with key) — the trade-off we chose: a broken DMS must never
   be able to brake, even if that means it can switch itself off.
8. **No dedicated "processing failure" attack scenario** is in the benchmark; the ECU's handling of a DMS
   that stops responding is covered by `silence`.
9. **The voice deployment in §4.7 is the target design**; the development build still calls external APIs.

## 8. Reproduce

```bash
.venv/bin/python scripts/benchmark.py          # events, normal driving, 12 attacks, crypto cost
.venv/bin/python -m pytest tests/attacks tests/protocol tests/vehicle tests/hmi
make -C firmware/host test                       # C crypto against shared test vectors
```
