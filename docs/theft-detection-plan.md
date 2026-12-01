# Theft Detection and Geofence — Feature Plan (RQ2)

> Design notes for the theft-detection feature: RQ2, the security parts that apply to it, and the service-area geofence. Section 9 is the interface with the unlock feature and must be agreed by both members before coding starts.

## Summary

### The approach in brief

**1. The bike senses.**
- Each bike has a GPS receiver and an accelerometer on its frame.
- While the bike is parked and still, the bike controller only sends a heartbeat every 60 s.
- When the accelerometer feels motion, the bike controller starts reading both sensors closely.

**2. The bike decides: "Am I being stolen?"**

GPS drifts by several metres even when nothing moves, so distance alone causes false alarms. There are three rules:
- **GPS-only (baseline):** the bike has moved more than *d* metres from where it was parked → theft.
- **Fusion (our rule):** the bike *feels* sustained carrying motion **and** has moved, or has been carried for a long time → theft.
  - A bump is too short to count, and wind is too weak, so neither causes a false alarm.
  - It still works with no GPS fix.
- **Geofence:** a parked bike outside the service area → always theft. A margin taken from the measured drift stops false boundary crossings.

**3. The bike responds (Option B, decided).**

Everything here happens on the bike, with no network needed.

- **Siren:**
  - A chirp first, then the full siren.
  - Hardware limits cap how long it sounds.
  - Current feedback confirms it actually sounded.
  - A tamper loop catches a cut siren.
- **Tracking mode:** the bike reports its position every 5 s, so the operator can follow it.
- **Freeze:** the lock stays closed, and the bike refuses any normal unlock until an operator resolves the alert or sends a signed release.
- **During a ride** (the rider leaves the service area and stays out):
  1. Warning in the rider app.
  2. Chirps, then the full siren.
  3. **Lock at next stop:** the lock closes only after the bike has stood still for 10 s. It never locks a moving wheel.
  4. The system ends the ride and flags it for the operator to review.

**4. The bike tells the backend.**
- The bike sends a signed **alert**.
- The backend (FastAPI) stores it in PostgreSQL and shows it on the dashboard map with a live trail.
- The operator can silence the siren, resolve the alert, mark it a false alarm, or release the bike.
- If something fails on the way:
  - **No signal:** the alert waits in a queue on the bike and is sent later.
  - **Broker down:** the bike sends the alert over HTTPS instead.
  - **Database down:** the backend writes to a spool file and copies it in later.
- Nothing counts as delivered until the backend acks it.

**5. Nobody can trick the bike.**
- Every command, alert and config is signed with a per-bike HMAC key and carries an ID and an expiry, so it can't be faked or replayed.
- Each bike has its own broker credentials and can only use its own topics. Traffic uses TLS.
- Only operators can silence a siren or release a bike, and every action is logged.

**6. What we measure (Experiment 2).**
- **How:** recorded public data (drift, carrying, bumps, wind, boundary crossings) is replayed to simulated bikes.
- **GPS-only vs fusion:** how many thefts each catches vs how many false alarms each raises.
- **Edge vs cloud:** cut the network on purpose and see which one still sounds the siren, and how fast.

**7. How it is built.**

```
Bike simulator (Python, Docker)         Backend (FastAPI)              Screens
 sensors → detector → siren, lock  ──►   alerts → PostgreSQL       ──►  Dashboard (Leaflet): map, alerts, actions
            ↑ same Python detector ↑      detector (cloud mode)     ──►  Rider app (React Native): geofence, warnings
```

The **same detector code** runs on the bike simulator (edge mode) and on the backend (cloud mode). Only *where* it runs changes, so the comparison is fair.

**Start here:** the detector module (three rules, pure Python with tests) and the GPS drift measurement. Everything else depends on the detector, and the unlock feature needs the drift number for its park radius.

### What is on this page

| § | Section | What it covers |
| --- | --- | --- |
| 0 | [Terms](#0-terms) | The fixed wording used in this document |
| 1 | [What the feature does](#1-what-the-feature-does) | Rules, geofence behaviour, drift handling at the boundary, response to theft (Option B) |
| 2 | [Detection design](#2-detection-design) | Shared module, rule details, bike state machine, the siren hardware |
| 3 | [Architecture](#3-architecture) | Component diagram, why FastAPI |
| 4 | [Data model](#4-data-model-postgresql) | PostgreSQL tables |
| 5 | [Message contract](#5-message-contract) | Signed envelope, MQTT topics, access rules |
| 6 | [Security](#6-security) | Threats and controls |
| 7 | [Fallbacks](#7-fallbacks-and-failure-handling) | What happens when each part fails |
| 8 | [Client parts](#8-client-parts) | Rider app and dashboard |
| 9 | [Interface with the unlock feature](#9-interface-with-the-unlock-feature) | What this feature needs and gives |
| 10 | [Experiment 2](#10-experiment-2) | Scenarios, variables, measures, hypotheses |
| 11 | [Subject areas](#11-subject-areas-covered) | Mapping to the module's topics |
| 12 | [Build order](#12-build-order-feature-freeze-dec-7) | Day-by-day plan to the freeze |
| 13 | [Open decisions](#13-open-decisions) | D1–D6 open, D7 decided |

## 0. Terms

These words mean one thing each throughout this document.

| Term | Meaning |
| --- | --- |
| **Bike** | The bicycle and all the electronics mounted on it |
| **Sensors** | The GPS receiver and accelerometer, mounted on the bike frame. Theft detection watches these |
| **Fix** | One GPS position reading |
| **Bike controller** | The onboard computer with a cellular modem. It reads the sensors, runs the detector in edge mode, drives the lock and the siren, and talks to the backend |
| **Lock** | Only the motor that holds the wheel. It is one actuator and does no sensing |
| **Siren** | The physical sound device on the bike, and the sound it makes. Its patterns are `chirp`, `intermittent` and `full` |
| **Chirp** | A short warning sound from the siren. It is not a full siren and does not count as a false alarm |
| **Alert** | The record and notification sent to the backend and the dashboard. An alert is a message, never a sound on the bike |
| **False alarm** | A theft decision on a bike that is not being stolen. It sounds the full siren for nothing. This is the RQ2 metric |
| **Silence** | An operator stops the siren. The alert stays open and the bike stays frozen |
| **Resolve** | An operator closes the alert. The bike is unfrozen |
| **Tracking mode** | After a theft decision, the bike reports its position every 5 s (slower on low battery) until the alert is resolved |
| **Freeze** | While an alert is open, the lock stays closed and the bike refuses any normal `UNLOCK` |
| **Lock at next stop** | During a ride, the lock closes only after the bike has stood still for 10 s. It never closes while moving |
| **Release** | A signed operator command that unlocks a frozen bike, for example for a recovery team |
| **Parked** | Locked and not in a ride |
| **Service area** | The area where bikes may operate |
| **Geofence** | The polygon that marks the boundary of the service area |
| **Boundary** | The geofence line. ("Edge" is used only for edge computing) |
| **Rule** | One of the three detection rules: GPS-only, fusion, geofence |
| **Detector** | The shared Python module that runs the rules |
| **Edge mode / cloud mode** | The detector runs on the bike controller / on the backend |
| **Telemetry** | Sensor data the bike sends to the backend |
| **Bike simulator** | The program that simulates one bike's controller, sensors and actuators. The scope calls it the "lock simulator" (see D6) |
| **Dashboard** | The operator dashboard (web, Leaflet) |
| **Rider app** | The React Native app riders use |
| **Unlock feature** | The other member's feature: unlock, ride and park, plus RQ1 |

## 1. What the feature does

When a bike is parked, the bike controller watches the bike's sensors. If the bike is moved without permission, or leaves the service area:

- the **siren** on the bike sounds,
- the bike enters **tracking mode** and **freezes**,
- the backend records an **alert**,
- the operator sees the alert on the dashboard with the bike's live position.

The operator can silence the siren; otherwise it stops by itself after a set time. The bike stays frozen until the operator resolves the alert or releases the bike. The full response is in "Response to theft" below.

The siren is **physical hardware on the bike**, driven by the bike controller and powered by the bike's battery. It makes noise where the bike is, which puts off the thief and alerts people nearby, and it needs no network. The dashboard's notification sound only tells the operator about an alert; it is not the siren. §2.4 covers the siren hardware.

### Rules

| Rule | Fires when | Role |
| --- | --- | --- |
| **GPS-only** | The bike is more than *d* metres from its parked position for *k* consecutive fixes | Baseline for RQ2 |
| **GPS + accelerometer fusion** | Sustained carrying motion **and** (a small displacement **or** motion lasting longer than *T_long*) | Proposed rule for RQ2 |
| **Geofence** | The bike is outside the boundary by more than a margin for *k* consecutive fixes | Hard rule that runs alongside either of the above |

Each rule runs in **edge mode (default)** or **cloud mode (for comparison)**, using the same detector.

### Geofence behaviour (proposed defaults — see D1)

| Bike state | Situation | Response |
| --- | --- | --- |
| Parked | Crosses the boundary (after the margin and *k* fixes) | **Theft**: full siren plus a `geofence_exit_parked` alert |
| In a ride | Comes within an inner buffer (e.g. 100 m) of the boundary | Warning banner in the rider app only |
| In a ride | Crosses the boundary | `geofence_exit_ride` alert to the operator, rider warned in the app, no siren |
| In a ride | Still outside after a grace period (e.g. 5 min) **or** more than an outer limit (e.g. 1 km) beyond the boundary | Escalated to **theft**: the siren ramps up (intermittent chirps for 30 s, then the full siren), plus an alert, tracking mode and lock at next stop |

Rules during a ride:
- The lock is **never** engaged, because locking a moving wheel is a safety hazard.
- The siren never goes straight to `full` under a rider, because a sudden loud siren could startle someone riding in traffic. The rider is warned in the rider app first, then by chirps.

Parking spots are seeded inside the service area, at least the margin away from the boundary.

**Handling drift at the boundary.** GPS drift can make a bike parked near the boundary appear to cross it. Two measures stop that:
- **Hysteresis:** the bike counts as "outside" only when it is more than `margin_m` beyond the boundary, and as "back inside" only when it is more than `margin_m` inside.
- **Consecutive fixes:** the bike must be outside for *k* fixes in a row.

`margin_m` is set from the measured drift (p95), the same number that sets the park radius.

### Response to theft (decided: Option B — siren, tracking mode, freeze, lock at next stop)

A parked bike is already locked, because the lock closed when the last ride ended. A thief stealing a parked bike carries it or loads it into a vehicle. Locking therefore matters only when a rider won't return the bike, or when a bike is wrongly unlocked. Locking a moving wheel is never allowed.

All of these actions are decided and carried out **on the bike**, so they work with no network. The operator confirms or clears them afterwards.

| Situation | What the bike does | What the backend does |
| --- | --- | --- |
| **Parked bike stolen** (motion theft or geofence exit) | 1. Chirp, then the full siren. 2. Tracking mode. 3. Freeze: the lock stays closed and a normal `UNLOCK` is refused | Opens the alert, sets `theft_state = alert_open` (no rentals), shows the live trail |
| **Rider leaves the service area and stays out** (escalation) | 1. Rider app warning, then chirps, then the full siren. 2. Tracking mode. 3. **Lock at next stop:** the lock closes once the bike has stood still for 10 s. 4. Freeze | Ends the ride with `end_reason = system_theft` and flags it for the operator to review. Fare and penalty are the operator's decision |
| **Bike controller already open when theft is decided** (ghost unlock) | Lock at next stop, then freeze | Same as above, without a ride to end |

**Operator actions afterwards:**

| Action | Effect |
| --- | --- |
| **Silence** | Siren stops. The bike stays frozen and in tracking mode |
| **Resolve** | Alert closed. The bike unfreezes, tracking mode stops, and the bike can be rented again |
| **Mark false alarm** | Same as resolve, and counted in the experiment's false-alarm numbers |
| **Release** | Signed `RELEASE` command: the frozen bike unlocks (for recovery) and detection is disarmed until the next `LOCK` |

**Rejected options:**
- *Siren only:* does nothing to stop a rider who keeps the bike.
- *Lock immediately:* unsafe with a rider on the bike, and pointless on a parked bike that is already locked.
- *Operator decides:* slow, needs the network, and nothing happens if nobody is watching.

## 2. Detection design

### 2.1 Shared module `backend/theft_detection/`

- **Pure Python** with no I/O, no network and no database. It runs unchanged on the bike simulator and on the backend.
- **Pure step function**, so it is deterministic, unit-testable and replayable:

  ```python
  decision, new_state = step(state: DetectorState, sample: Sample, cfg: DetectorConfig)
  # Sample:   t, lat, lon, accuracy_m (None if no fix), accelerometer window features
  # Decision: theft: bool, kind, rule, confidence, reason, features
  ```

- **Geometry:** a local flat projection (equirectangular, accurate at city scale), ray-casting point-in-polygon, and distance to the nearest boundary segment. PostGIS is not used, so edge mode and cloud mode share one implementation.
- **Shared test vectors** (`backend/theft_detection/tests/vectors/*.json`): point-in-polygon and distance cases. The rider app's TypeScript geofence check runs against the same file, so the two implementations cannot disagree.

### 2.2 Rule details

- **Parked position (anchor):** the median of the first *N* fixes after the lock closes. A median resists drift better than a single fix.
- **GPS filter (all rules):** drop a fix if its reported accuracy is worse than a threshold, or if it implies an impossible jump (more than 50 km/h for a parked bike).
- **GPS-only:** distance from the anchor > *d* for *k* consecutive fixes. *d* is swept from 10 to 100 m.
- **Fusion:**
  - **Features:** accelerometer data in 2 s windows gives the standard deviation of |a| − g and the share of energy in the 1–3 Hz band, which is the carrying/walking signature.
  - **Sustained motion:** motion above `a_thresh` for at least `T_sustain` (e.g. 5 s). A knock is a short impulse, so the duration requirement rejects it. Wind or vibration is low in amplitude, so the threshold rejects it.
  - **Theft decision:** sustained motion **and** (displacement > *d_fused*, a smaller distance than the GPS-only *d*, **or** motion lasting longer than `T_long`).
  - **No-GPS path:** with no fix (indoors or jammed) but sustained motion lasting longer than `T_long`, the rule decides theft with low confidence. GPS-only cannot detect this case at all.
- **Geofence:** described in §1. It is checked on every accepted fix, whether the bike is parked or in a ride.
- **Stopped check (for lock at next stop):** accelerometer standard deviation below a quiet threshold **and** GPS speed below 1 km/h, both for 10 s. It reuses the same features as fusion.

### 2.3 Bike state machine (bike simulator)

```mermaid
stateDiagram-v2
    [*] --> PARKED_IDLE
    PARKED_IDLE --> PARKED_MOTION: motion wake
    PARKED_MOTION --> PARKED_IDLE: quiet for 60 s
    PARKED_MOTION --> WARNING: sustained motion starts
    WARNING --> PARKED_MOTION: motion stops
    WARNING --> SIREN: theft decision
    PARKED_MOTION --> SIREN: theft decision
    PARKED_IDLE --> SIREN: geofence exit
    SIREN --> SIREN_SILENCED: SIREN_OFF command or timeout
    SIREN_SILENCED --> SIREN: theft again after cooldown
    SIREN_SILENCED --> PARKED_IDLE: operator resolves the alert
    SIREN_SILENCED --> RELEASED: RELEASE command
    RELEASED --> PARKED_IDLE: valid LOCK
    PARKED_IDLE --> IN_RIDE: valid UNLOCK
    IN_RIDE --> PARKED_IDLE: valid LOCK (ride end)
    IN_RIDE --> RIDE_ESCALATION: geofence escalation
    RIDE_ESCALATION --> IN_RIDE: back inside the service area
    RIDE_ESCALATION --> PARKED_IDLE: valid LOCK (ride end)
    RIDE_ESCALATION --> LOCK_PENDING: full siren reached
    LOCK_PENDING --> SIREN: stopped for 10 s, lock closes
```

- **PARKED_IDLE:** a heartbeat every 60 s and nothing else.
- **PARKED_MOTION:** a simple accelerometer wake threshold has fired, standing in for a hardware motion interrupt.
  - Edge mode: the bike controller runs the rules on the bike's sensor data and sends nothing unless it decides theft.
  - Cloud mode: the bike sends telemetry (1 Hz fixes and raw accelerometer batches) to the backend.
  - The difference between them is the "parked telemetry bytes" measure.
- **WARNING:** the first stage of the siren. When sustained motion starts, the siren gives two chirps ("this bike is protected") before the rule has decided. Someone who bumps the bike briefly hears a chirp, not the full siren. Chirps are not false alarms.
- **SIREN:** the full siren is sounding and an alert is open.
- **SIREN_SILENCED:** the siren has stopped (operator silence or timeout) but the alert is still open.
- **Alert-open states** (SIREN, SIREN_SILENCED, LOCK_PENDING): **tracking mode** is on, and the bike is **frozen**. A normal `UNLOCK` is rejected with ack status `rejected_frozen`; only `RELEASE` opens the lock.
- **IN_RIDE:** the motion and GPS-only/fusion rules are disarmed. Only the geofence rule runs.
- **RIDE_ESCALATION:** intermittent chirps for 30 s, then the full siren (§1). The lock stays open.
- **LOCK_PENDING:** the full siren and tracking mode are on, and the bike waits for the stopped check (§2.2). The lock closes only then, and the bike moves to SIREN, frozen. If the bike never stops, it stays here and keeps tracking.
- **RELEASED:** an operator has unlocked a frozen bike for recovery. Detection is disarmed until the next `LOCK`.
- **Source of truth for arming:** the bike controller arms and disarms on the lock's state, which changes only on a validly signed `UNLOCK` or `LOCK`. The backend arms on the bike's last reported lock state, not on its own ride record. This stops a "ghost unlock" (lock open, backend thinks it is closed) from looking like theft in cloud mode.

### 2.4 The siren hardware

**Parts on the bike**, all wired to the bike controller:

| Part | Owned by | Notes |
| --- | --- | --- |
| Bike controller + cellular modem | Shared | Runs the bike firmware (here, the bike simulator). Reads the sensors and drives the actuators |
| Lock | Unlock feature | The motor that opens and closes the wheel lock |
| **Siren** (piezo, about 100 dB) | **This feature** | Patterns `chirp`, `intermittent`, `full` |
| Sensors: GPS receiver + accelerometer (on the frame) | This feature (replay) | The bike's position and motion. The accelerometer's motion wake stands in for a hardware interrupt |
| **Tamper loop** | **This feature** | A circuit through the siren wiring and the casing. Cutting the siren or opening the casing breaks it |
| Battery | Shared | Charged from a dynamo or solar panel; the bike reports its level |

**What follows from the siren being physical:**

1. **It sounds with no network.** The bike controller drives the siren directly. Edge mode needs nothing from outside. Cloud mode depends on a `SIREN_ON` command reaching the bike, which is why RQ2 compares the two.
2. **`siren_confirmed` means it really sounded.** The bike controller reads the siren's current draw, so "confirmed" means current flowed, not just that a command arrived. In the bike simulator the siren driver can be set to fail, to test this path.
3. **Hardware limits on sounding**, which protect the battery and people nearby:
   - At most `siren_timeout_s` continuously (default 120 s).
   - 60 s cooldown before it can sound again.
   - At most 5 min in total per hour. After that, the siren only chirps and alerts continue.
4. **Battery cost.** The siren draws far more power than the radio, so every false alarm costs battery and noise. This feature reports siren-seconds per bike per day caused by false alarms (§10). On low battery the bike cuts telemetry first and keeps a reserve so the siren can still sound.
5. **A thief may try to silence it physically.** If the tamper loop breaks, or the siren draws no current while it should be sounding, the bike sends a `siren_tamper` alert and keeps reporting fixes. The operator knows the bike is being stolen even though it is quiet.
6. **Self-test.** Every heartbeat includes the siren's health (a low-power, inaudible current check) and the battery level. The dashboard lists bikes with a faulty siren.

**Simulation and demo:**
- **`SirenActuator` class** in the bike simulator. It models the siren's state, pattern, current draw, timeout, cooldown, hourly cap, tamper loop, a fault switch and battery drain. Every change is logged with a timestamp, and those timestamps are what the experiment measures.
- **Demo audio:** Docker containers cannot play sound on the Mac. Run one bike simulator directly on macOS so its siren plays through the speaker (`afplay`), with a different sound for each pattern. If time allows, use an ESP32 with a buzzer for one bike (stretch goal).
- **Dashboard sound:** the dashboard's notification sound is separate from the siren and is labelled as an operator notification.

## 3. Architecture

```mermaid
flowchart LR
    subgraph Bike["Bike: controller, sensors, siren (bike simulator in Docker, netem)"]
      R[Sensor replay<br/>GPS + accelerometer scenarios] --> D1[Detector<br/>edge mode]
      D1 --> S[Siren<br/>+ tamper loop]
      S -->|current feedback,<br/>tamper events| D1
      BAT[Battery] -.-> S
      D1 --> Q[(Alert queue<br/>+ saved state)]
    end
    Q -->|"MQTT QoS 1<br/>(HTTPS fallback)"| B[Mosquitto]
    B --> API[FastAPI<br/>alert intake, detector in cloud mode,<br/>siren commands]
    API -->|signed SIREN_ON/OFF,<br/>ALERT_ACK, CONFIG_UPDATE| B
    API --> PG[(PostgreSQL)]
    API -.->|database down| SP[(Spool file)]
    API -->|WebSocket| Dash[Dashboard<br/>Leaflet]
    API -->|REST| App[Rider app<br/>React Native]
```

**Backend choice: FastAPI (Python).**
- The detector must run on both the bike simulator and the backend. A single Python implementation means the edge vs cloud comparison measures *where* detection runs, not two different implementations.
- FastAPI is async, which suits many bike connections, WebSockets and `aiomqtt`.
- The analysis is in Python too.

## 4. Data model (PostgreSQL)

| Table | Key columns |
| --- | --- |
| `geofences` | `id`, `name`, `polygon` (GeoJSON, JSONB), `margin_m`, `inner_warn_m`, `outer_limit_m`, `grace_s`, `version`, `active` |
| `alerts` | `id` (UUID generated by the detector), `bike_id`, `kind` (`motion_theft` / `geofence_exit_parked` / `geofence_exit_ride` / `contact_lost` / `siren_tamper`), `rule`, `mode` (edge/cloud), `status` (`open` / `silenced` / `resolved` / `false_alarm` / `released`), `confidence`, `detected_at` (detector clock), `received_at`, `siren_on_at`, `siren_off_at`, `siren_confirmed` (current flowed, not just command acked), `siren_seconds`, `tracking_started_at`, `locked_at_stop_at`, `released_by`, `released_at`, `lat`, `lon`, `seq`, `features` (JSONB). `UNIQUE (bike_id, seq)` |
| `alert_positions` | `alert_id`, `ts`, `lat`, `lon`, `accuracy_m` (the live trail on the dashboard map) |
| `theft_commands` | `command_id`, `bike_id`, `type` (`SIREN_ON` / `SIREN_OFF` / `LOCK_WHEN_STOPPED` / `RELEASE` / `CONFIG_UPDATE`), `issued_by`, `issued_at`, `expires_at`, `acked_at`, `status` (`pending` / `acked` / `expired` / `rejected`) |
| `audit_log` | `actor_id`, `action`, `target`, `ts`, `details` (silence, resolve, release, geofence edits) |
| `rides` (addition, owned by the unlock feature) | `end_reason` (`rider` / `system_theft`), `flagged_for_review` |
| `bikes` (additions) | `theft_state` (`normal` / `alert_open` / `flagged`), `detection_mode`, `detection_rule`, `rule_params` (JSONB), `last_heartbeat_at`, `last_fix`, `geofence_version_acked`, `lock_reported_state`, `siren_health` (`ok` / `fault` / `tampered`), `battery_pct` |

All alert writes are idempotent: `INSERT … ON CONFLICT (id) DO NOTHING`.

## 5. Message contract

### 5.1 Envelope (shared with the unlock feature — agree once)

```json
{
  "v": 1,
  "msg_id": "uuid",
  "bike_id": "B017",
  "dir": "down",
  "type": "SIREN_ON",
  "issued_at": 1764400000.123,
  "expires_at": 1764400030.123,
  "seq": 42,
  "body": {},
  "sig": "hex HMAC-SHA256(per-bike key, canonical JSON of every field except sig)"
}
```

- **Canonical JSON:** sorted keys and no whitespace.
- **`dir`:** `down` = backend → bike, `up` = bike → backend. It is one of the signed fields, so a captured bike message cannot be replayed back to the bike as if it were a command.
- **Replay protection:** upstream messages carry a `seq` that increases per bike, which also gives ordering. Downstream messages are protected by `msg_id` plus `expires_at`.

### 5.2 Topics and access rules

| Topic | Direction | QoS | This feature's message types |
| --- | --- | --- | --- |
| `bikes/{id}/cmd` | backend → bike | 1 | `SIREN_ON`, `SIREN_OFF`, `LOCK_WHEN_STOPPED` (cloud mode), `RELEASE`, `ALERT_ACK` (plus the unlock feature's `UNLOCK` / `LOCK`) |
| `bikes/{id}/config` | backend → bike, **retained** | 1 | `CONFIG_UPDATE` (geofence, rule, thresholds, version) |
| `bikes/{id}/alert` | bike → backend | 1 | `ALERT`, `ALERT_UPDATE` (position trail, siren events) |
| `bikes/{id}/telemetry` | bike → backend | 0 | `MOTION_TELEMETRY` (cloud mode) (plus the unlock feature's ride fixes) |
| `bikes/{id}/status` | bike → backend, **retained + Last Will** | 1 | `HEARTBEAT`, `STATE` (both carry `siren_state`, `siren_health`, `battery_pct`), Last Will `OFFLINE` |
| `bikes/{id}/ack` | bike → backend | 1 | Acks for `SIREN_ON` / `SIREN_OFF` / `LOCK_WHEN_STOPPED` / `RELEASE` / `CONFIG_UPDATE`, and `rejected_frozen` for an `UNLOCK` refused while frozen |

- **`SIREN_ON` body:** `{ "alert_id", "pattern": "chirp" | "intermittent" | "full", "duration_s" }`. The bike controller limits `duration_s` to the siren's hardware limits (§2.4), whatever the command asks for.
- **`RELEASE` body:** `{ "alert_id", "reason" }`. The bike accepts it only if `alert_id` matches its open alert.
- **`LOCK_WHEN_STOPPED` body:** `{ "alert_id" }`. In cloud mode the backend sends it on an in-ride escalation. In edge mode the bike does this by itself.
- **Response events in `ALERT_UPDATE`:** `{ "tracking": "on" | "off" }`, `{ "lock": "pending" | "closed_at_stop" | "fault" }`.
- **Siren events in `ALERT_UPDATE`:** `{ "siren": "on" | "off" | "fault" | "tampered", "confirmed": bool, "reason": "timeout" | "command" | "cap" }`.
- **Access rules (ACL):** a bike can publish only to its own `alert`, `telemetry`, `status` and `ack` topics, and subscribe only to its own `cmd` and `config`. Only the backend can publish to `cmd` and `config`.
- **HTTP-mode equivalents** carry the same envelope: `POST /bikes/{id}/alerts`, `GET /bikes/{id}/commands` (polled), `GET /bikes/{id}/config`.

## 6. Security

| Threat | Control |
| --- | --- |
| Fake `SIREN_OFF` to silence a bike being stolen | Signed commands with a per-bike HMAC key, ID and expiry. The bike keeps a "seen IDs" cache, saved so it survives a reboot. Only the backend can publish to `cmd` |
| Fake `SIREN_ON` to sound sirens across the fleet | Same controls |
| Fake `RELEASE` to unlock a frozen bike, or a normal `UNLOCK` sent to a stolen bike | `RELEASE` is signed, needs the operator role, must match the open `alert_id`, and is written to `audit_log`. While frozen, the bike rejects every normal `UNLOCK` |
| Fake `LOCK_WHEN_STOPPED` to strand riders | Signed like every command. The bike accepts it only in RIDE_ESCALATION, and it never locks while moving |
| Fake alerts to cause false dispatches, or a forged "all clear" | Alerts are HMAC-signed with an increasing `seq`. The backend rejects a bad signature or an old `seq` and counts it as `rejected` |
| Pushing a huge geofence to switch off geofence theft detection | `CONFIG_UPDATE` is signed and versioned. The bike rejects an unsigned config or an older version. Editing the geofence needs the admin role and is written to `audit_log` |
| A rider silencing the siren, resolving alerts or releasing a bike | JWT with a `role` claim. Silence, resolve and release need the `operator` role, and every action is written to `audit_log` |
| Eavesdropping on bike positions | TLS on MQTT and HTTPS |
| Privacy | A rider's position is stored only during their own ride. Parked-bike positions are visible to operators only. Alert trails are kept for a fixed time and then deleted (stated in the report) |
| Thief cuts or covers the siren | The tamper loop and current check send a `siren_tamper` alert, and the bike keeps reporting fixes (§2.4) |
| Commands that keep the siren sounding to drain the battery or cause a nuisance | The bike controller enforces the siren's hardware limits whatever a command says. A valid signature cannot override them |
| Bike controller destroyed or its radio blocked | The Last Will plus a heartbeat timeout raise a `contact_lost` alert with the last fix (§7) |

**Security overhead (optional measure):** time to siren and alert bytes with signing and TLS on vs off, using the unlock feature's switches.

## 7. Fallbacks and failure handling

| Failure | How it is detected | Behaviour | Measured |
| --- | --- | --- | --- |
| **Bike loses network (edge mode)** | Publish fails or no `ALERT_ACK` | The siren sounds with no network needed. The alert and its position trail go into the alert queue on the bike, which is saved to disk. Retries use exponential backoff with jitter. After reconnecting, the queue is sent in `seq` order and the backend drops duplicates | Siren success during outages, alert delivery delay after reconnecting |
| **Bike loses network (cloud mode)** | The `SIREN_ON` command is not acked before it expires | The command expires, the alert is marked `siren_confirmed = false` and the operator is told. This is the weakness the experiment measures. *(A hybrid mode, where the bike switches to edge mode after X s offline, is possible in production but **disabled during experiments** to keep the comparison clean)* | Siren success in cloud mode during outages |
| **Broker down, internet up** | MQTT connect fails | The bike sends alerts with `POST /bikes/{id}/alerts` over HTTPS, using the same signed envelope | Count of HTTPS fallback deliveries |
| **Response failed** (broker accepted the alert, backend never processed it) | No `ALERT_ACK` within a timeout (a QoS 1 PUBACK only proves the *broker* has the message) | The bike keeps retrying until `ALERT_ACK` arrives. The backend sends `ALERT_ACK` **only after a durable write** (database or spool). Duplicates are harmless because writes are idempotent on `alert.id` | Duplicates received vs alerts stored (stored should equal unique) |
| **Backend loses the database** | `pool_pre_ping` fails or the circuit breaker opens | Alerts go to an append-only **spool file** (SQLite in a backend volume) and are acked from there. They are still pushed to the dashboard over WebSocket, so the operator sees them. A drainer copies the spool into PostgreSQL (`ON CONFLICT DO NOTHING`) after the database recovers. `/health` reports `db: down` and the dashboard shows a "degraded" banner | Alerts lost during a database outage (target: 0) |
| **Backend down entirely** | Bike retries fail on both MQTT and HTTPS | Edge mode: the siren still sounds and the alert waits in the alert queue on the bike. The broker's persistent session holds QoS 1 messages until the backend reconnects | — |
| **Siren command lost or late** | No ack before `expires_at` | The backend reissues with a **new** `msg_id` while the alert is open. A late original is rejected because it has expired. The siren stops at `siren_timeout_s` even if `SIREN_OFF` never arrives | Expired and rejected command counts |
| **Duplicate or replayed messages** | Seen `msg_id` (downstream), old `seq` (upstream) | Dropped and counted | Rejected count |
| **Siren fault** (no current while it should be sounding) | Current feedback | `siren_confirmed = false` and a `siren_tamper` alert (or `siren_health = fault` from the self-test). The bike keeps sending alerts and fixes. The dashboard flags the bike for maintenance | Siren-confirmed rate |
| **Siren cut or casing opened** | Tamper loop breaks | `siren_tamper` alert immediately, even when parked with no motion, and the bike starts reporting fixes | Time to `siren_tamper` alert |
| **Battery low** | `battery_pct` below a threshold | Telemetry is cut first, and tracking mode slows from 5 s to 30 s. A reserve is kept so the siren can still sound. The low battery is reported in heartbeats | — |
| **Bike never stops after an in-ride escalation** | Stays in LOCK_PENDING | The lock never closes while the bike is moving. The siren runs within its limits, tracking mode continues, and the operator follows the trail | Time in LOCK_PENDING |
| **Lock fails to close at the stop** (motor fault) | No lock confirmation | `ALERT_UPDATE` with `lock: fault`. Tracking mode and the siren continue, and the dashboard flags the bike | — |
| **`RELEASE` or `LOCK_WHEN_STOPPED` lost** | No ack before `expires_at` | Reissued with a new `msg_id` while the alert is open. In edge mode, lock at next stop doesn't need a command anyway | Expired and rejected command counts |
| **Siren still sounding after the alert is handled** | — | The bike controller's timeout and hourly cap stop it, with no network needed | — |
| **Bike controller crash or reboot** | — | State (lock state, armed flag, anchor, alert queue, seen IDs, `seq`, geofence version) is saved to a file and reloaded on start | — |
| **Bike goes silent** (tamper, battery, destroyed) | Last Will `OFFLINE`, or no heartbeat for 3 intervals | `contact_lost` alert with the last fix. If the bike was in PARKED_MOTION just before, the alert is escalated to probable theft | Time to `contact_lost` alert |
| **No fix, or fixes that jump** | Accuracy filter, speed gate | Bad fixes are dropped. Fusion falls back to its no-GPS path (low confidence). GPS-only cannot detect theft here, which is reported as a finding | Detection rate with GPS missing, per rule |
| **Bike has no geofence yet, or an old one** | Version check | The bike uses its last saved geofence. If it has none, the GPS-only and fusion rules still run. The dashboard shows bikes whose `geofence_version_acked` is behind. The retained `config` topic delivers the latest version on every reconnect | — |
| **Dashboard WebSocket drops** | `onclose` | Reconnect with backoff, then fetch missed alerts with `GET /alerts?since_id=` | — |
| **Operator's silence request fails** | HTTP error or timeout | The dashboard generates the `command_id` (idempotency key) and retries safely. It shows "silence pending" until the bike acks | — |
| **Rider app offline during a ride near the boundary** | NetInfo | The geofence is cached in AsyncStorage with its version. The rider app checks the phone's location against it, so the warning still appears offline. Events are queued and sent when the connection returns | — |
| **Clock skew between bike and backend** | — | Expiry checks allow ±2 s. The simulated bikes share the host clock, which is stated as a limitation | — |

## 8. Client parts

### 8.1 Rider app (React Native)

- **Geofence overlay** on the ride map (`react-native-maps` `Polygon`). It is fetched from `GET /geofences/active` and cached by version.
- **Geofence warnings:**
  - A banner inside the inner buffer.
  - A modal once the bike is outside the service area.
  - A note that the operator has been alerted.
  - The check runs on the phone's GPS, so it works offline. The bike's fixes decide; the phone's location is only for warnings.
- **Bike unavailable:** if a bike has an open alert (frozen), the unlock screen shows "This bike is unavailable". This only needs an error code from the unlock API.
- **Ride ended by the system:** after lock at next stop, the ride screen shows "Your ride was ended because the bike left the service area", and the ride is marked for review.

### 8.2 Dashboard (web, Leaflet)

- **Map:** the geofence, bikes coloured by `theft_state`, and alert markers with a live trail.
- **Alert panel:** kind, rule, mode, confidence, siren status (`sounding` / `confirmed` / `unconfirmed` / `silenced` / `tampered`), and "contact lost" badges.
- **Bike health:** siren health and battery level for each bike, plus a list of bikes whose siren is faulty or tampered.
- **Notification sound** for new alerts, labelled as an operator notification. It is separate from the siren.
- **Response status:** tracking mode on/off, frozen, lock pending / closed at stop / fault.
- **Operator actions:** silence, resolve, mark-false-alarm and release buttons (operator role), each shown as pending until the bike acks. Release asks for a reason.
- **Degraded state:** a banner when the database or broker is down. WebSocket reconnect with backfill.

## 9. Interface with the unlock feature

### 9.1 What this feature needs from the unlock feature

| # | Item | Why it is needed | Needed by |
| --- | --- | --- | --- |
| N1 | **Message envelope + `sign()` / `verify()` helper** (§5.1), canonical JSON rules, per-bike key provisioning | Alerts, siren commands and config use the same signed envelope | Day 1 (agree), Day 3 (code) |
| N2 | **Topic names, Mosquitto ACL file, per-bike credentials, TLS certificates** | This feature's topics (`alert`, `config`, `status`) must be in the ACL | Day 3 |
| N3 | **Bike simulator skeleton** (process, MQTT/HTTP client, mode switch, command dispatch) with a **hardware layer**: an `Actuator` interface (their lock, this feature's siren) and a shared `Battery` model | This feature plugs in sensor replay, the detector, `SirenActuator`, the tamper loop and the alert queue. Both features drain the same battery (radio for RQ1, siren for RQ2) | Day 3 |
| N4 | **Lock events:** `UNLOCK` and `LOCK` accepted by the bike (`bike_id`, `ride_id`, timestamp, last fix when the lock closed) | Arm/disarm detection and set the anchor | Day 3 |
| N5 | **Ride status API or event** (`ride_id`, `bike_id`, `active`, `started_at`) | Tell `geofence_exit_ride` apart from `geofence_exit_parked` on the backend | Day 4 |
| N6 | **`bikes` table** (IDs, `mode` mqtt/http) and Alembic migrations that this feature can add columns to | The §4 additions | Day 2 |
| N7 | **HTTP polling also delivers `SIREN_ON` / `SIREN_OFF`** for bikes in HTTP mode | In cloud mode, siren commands must travel over whichever channel the bike uses. The polling interval adds siren delay, which is worth reporting | Day 4 |
| N8 | **Auth: JWT with a `role` claim** (`rider` / `operator` / `admin`) and a FastAPI dependency to check it | Silence, resolve and geofence edits | Day 4 |
| N9 | **netem profile scripts** (good 4G, weak 3G, lossy rural, outage) | Edge vs cloud under the same network profiles as Experiment 1 | Day 6 |
| N10 | **Rider app ride-screen map component + local storage pattern** | A place to mount the geofence overlay and warnings | Day 6 |
| N11 | **Unlock API refuses a bike when `bikes.theft_state != 'normal'`**, with error code `BIKE_UNAVAILABLE` | A bike with an open alert must not be rentable | Day 5 |
| N12 | **Lock actuator supports a local "close when stopped" call** from the theft feature, and confirms the close (or reports a fault) | Lock at next stop is triggered on the bike, not only by a backend command | Day 4 |
| N13 | **Bike-side freeze:** the `UNLOCK` handler checks the theft feature's frozen flag and acks `rejected_frozen` | Freeze must hold on the bike even if a valid `UNLOCK` arrives | Day 4 |
| N14 | **System ride end:** end the ride with `end_reason = system_theft` and `flagged_for_review`, with no normal fare logic | A ride ended by lock at next stop | Day 5 |

### 9.2 What this feature gives the unlock feature

| # | Item | Why they need it | Ready by |
| --- | --- | --- | --- |
| G1 | **Measured GPS drift** (p50/p95/p99 radius from the stationary datasets) | Sets the **park-validation radius** (scope §Security) and `margin_m` | Day 1–2 |
| G2 | **Geofence** (GeoJSON) + `margin_m` | Parking spots must be seeded inside the service area, at least `margin_m` from the boundary. Park validation can also reject positions outside the service area | Day 2 |
| G3 | **GPS replay library** (stationary drift + moving tracks) | The bike simulator also needs it for ride fixes and for the false-rejection tests in park validation | Day 3 |
| G4 | **New command types** `SIREN_ON`, `SIREN_OFF`, `LOCK_WHEN_STOPPED`, `RELEASE`, `ALERT_ACK`, `CONFIG_UPDATE` and their `body` schemas, plus the `rejected_frozen` ack status | The bike's command dispatcher and the HTTP polling queue must carry them | Day 2 |
| G5 | **Status messages** `HEARTBEAT`, `STATE` (with `siren_state`, `siren_health`, `battery_pct`), Last Will `OFFLINE` | Ghost-unlock reconciliation can use the bike's reported `STATE`. A bike with a faulty or tampered siren, or a low battery, can be refused for rental (D5) | Day 4 |
| G6 | **`bikes.theft_state`** + `alert_opened` / `alert_resolved` events | Unlock eligibility (N11) and the dashboard bike layer | Day 5 |
| G7 | **`GET /geofences/active`** (versioned, `ETag`) and the **`geofence_exit_ride` event** for the rider's ride | Ride-screen overlay and warnings | Day 5 |
| G8 | **WebSocket event types** `alert.*`, `bike.theft_state`, `system.degraded` | If the dashboard is shared, both features publish to one WebSocket hub, so the event schema must be agreed | Day 5 |
| G9 | **`/health`** reporting database and broker status | Both features can show a degraded state | Day 5 |

## 10. Experiment 2

**Scenarios** are labelled by construction. Each one records the ground-truth `t_motion_start`.

| Scenario | Built from | Label |
| --- | --- | --- |
| Carried away | WISDM walking/carrying accelerometer data + GPS track moving away | Theft |
| Loaded onto a vehicle | Low-frequency vibration + fast GPS track | Theft |
| Carried across the boundary | Carrying accelerometer data + track crossing the boundary | Theft (geofence) |
| Drift only (low / medium / high) | Stationary GNSS replay, quiet accelerometer | Not theft |
| Parked near the boundary with drift | Stationary replay placed 0–30 m inside the boundary | Not theft |
| Knock / knocked over | Synthetic impulse | Not theft |
| Wind / vibration | Synthetic low-amplitude noise | Not theft |
| GPS lost while carried | Carrying accelerometer data, no fixes | Theft |
| Ride leaves the service area | Ride track crossing the boundary while in a ride | `geofence_exit_ride`, not parked theft |
| Ride leaves the service area and stays out, then stops | Ride track beyond the outer limit, ending with a stationary segment | Escalated theft; lock should close only during the stationary segment |
| Siren cut during theft | Carried-away scenario + tamper loop broken partway through | Theft + `siren_tamper` |
| Brief bump | Short motion burst under `T_sustain` | Chirp only, not a false alarm |

**Variables:**
- Rule (GPS-only, fusion), each with a threshold sweep.
- Drift level.
- Geofence `margin_m`, and distance from the boundary.
- Mode (edge, cloud) × network profile (good 4G, weak 3G, lossy rural, outage).
- Delivery channel (MQTT, HTTP polling).

**Measures:**
- Detection rate vs false-alarm rate (one curve per rule).
- Time to detect.
- **Time from motion to siren.**
- **Siren success rate during outages** (counted only when `siren_confirmed`).
- **Siren-seconds per bike per day from false alarms**, and the battery that costs. This turns the false-alarm rate into a physical cost.
- Time to `siren_tamper` alert.
- Lock at next stop: time from the bike stopping to the lock closing, and how many times the lock closed while moving (target: 0).
- Tracking-mode bytes per stolen bike.
- Parked telemetry bytes (edge vs cloud).
- Alert delivery delay to the dashboard.
- Geofence false alarms vs `margin_m`.
- Alerts lost during an injected database or broker outage (reliability; target 0).

**Runs and reporting:** 20–30 runs per condition. Report medians, and p95 with bootstrap confidence intervals. Rates get Wilson intervals.

**Hypotheses:**
- Fusion cuts false alarms sharply at a similar detection rate.
- Fusion still detects theft with GPS missing; GPS-only does not.
- Edge mode sounds the siren faster and keeps working during outages; cloud mode does not.
- Geofence false alarms near the boundary drop to about 0 once `margin_m` ≥ p95 drift.

## 11. Subject areas covered

| Module area | Where it appears in this feature |
| --- | --- |
| **Mobile IoT** | Simulated bike electronics (sensors, lock, and a siren with current feedback, a tamper loop and battery limits); MQTT QoS, retained config, Last Will, heartbeats; motion-triggered reporting |
| **Mobile edge computing** | Detector and siren on the bike in edge mode; edge vs cloud comparison |
| **Mobile cloud computing** | Detector on the backend in cloud mode; central alert store; dashboard |
| **Mobile sensing** | GPS + accelerometer fusion, feature extraction, drift and outlier filtering |
| **Location-based services** | Geofence, anchor, live trail on the map, in-ride geofence warnings |
| **Context awareness** | Responses depend on whether the bike is parked or in a ride, on motion, and on distance to the boundary. The siren pattern depends on context too: a chirp for a brief bump, a ramp-up under a rider, the full siren for a parked theft. The lock closes only when the bike is stopped |
| **Mobile security and privacy** | HMAC-signed commands, alerts and config; replay protection; per-bike ACL; TLS; role-based silencing; audit log; limited retention of position data |
| **Mobile data sync / offline-first** | Alert queue on the bike with backlog flush; spool file when the database is down; cached geofence in the rider app; dashboard backfill |
| **Mobile client-server** | REST + WebSocket between the rider app, the dashboard and the backend |
| **Intermittent connectivity** (measure) | Outage profiles, siren success, alert delivery after reconnecting |

TinyML (a learned motion classifier on the bike controller in place of the fusion rule) is listed as future work.

## 12. Build order (feature freeze Dec 7)

| Day | Date | Work |
| --- | --- | --- |
| 1 | Nov 30 | Agree §5 and §9 with the unlock feature. Download datasets, run the drift analysis → **G1, G2** |
| 2 | Dec 1 | Detector: GPS-only, fusion and geofence rules, unit tests, shared test vectors |
| 3 | Dec 2 | Scenario composer (datasets → labelled scenario files) + replay into the bike simulator |
| 4 | Dec 3 | Bike side: state machine, `SirenActuator` (patterns, limits, current feedback, tamper loop, battery drain), tracking mode, freeze, stopped check + lock at next stop, signed alerts, saved alert queue and state; edge mode end-to-end |
| 5 | Dec 4 | Backend: idempotent alert intake, spool file, `ALERT_ACK`, detector in cloud mode, siren commands, Last Will / `contact_lost` |
| 6 | Dec 5 | Dashboard alert layer, silence/resolve/release, WebSocket backfill; netem runs |
| 7 | Dec 6 | Rider app geofence overlay, warnings and offline cache; fault-injection tests (stop the database, broker, backend; network outage) |
| 8 | Dec 7 | Freeze. Dry run of the experiment runner |
| — | Dec 8–14 | Run Experiment 2 |
| — | Dec 15–20 | Analysis, report sections, demo clips |

## 13. Open decisions

- **D1 — Leaving the service area during a ride:** theft only after the grace period or outer limit (proposed), never theft, or theft immediately?
- **D2 — Dashboard owner:** this feature owns the whole dashboard (proposed, since alerts are its main content), and the unlock feature publishes bike, spot and ride events into the WebSocket hub.
- **D3 — Owner of the shared envelope and `sign()` / `verify()` code:** proposed to be the unlock feature, since RQ1 builds the command channel first.
- **D4 — One geofence or several:** start with one service area.
- **D5 — Refuse rental of a bike with a faulty siren or low battery?** Proposed: yes, since an unprotected bike is a theft risk. This changes the unlock eligibility check.
- **D7 — Response to theft: decided (2026-12-01).** Option B: siren, tracking mode, freeze, and lock at next stop during a ride. See "Response to theft" in §1. The unlock feature still needs to agree to N12–N14.
- **D6 — Naming:** rename the scope's "lock simulator" to "bike simulator", `lock_id` to `bike_id`, and `locks/{id}/…` topics to `bikes/{id}/…`, so that "lock" means only the wheel-lock motor. This must be agreed with the unlock feature.
