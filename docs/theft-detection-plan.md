# Theft Detection and Service-Area Geofence: Feature Design (RQ2)

> **Status: built.** This document describes the design of the theft detection feature as it was built: how a bike decides it is being stolen, how it responds, how the backend and operator take part, and how the design is secured and tested against failures. Where the original design included a part that was not built, the "Designed but not built" section at the end says so. How each part was built and checked is in [theft-detection-implementation.md](theft-detection-implementation.md).

## Summary

Every bike carries a GPS receiver and an accelerometer on its frame. While the bike is parked, a small computer on the bike (the bike controller) watches these two sensors and asks one question: *is this bike being stolen?*

GPS alone is a poor witness. Even when a bike stands perfectly still, its reported position wanders by several metres and sometimes jumps 30 m or more. A rule that only looks at distance either raises false alarms or has to wait until the bike is far away. This feature therefore compares two rules:

- **GPS-only (the baseline):** the bike is a theft once its position is more than 25 m from where it was parked, three fixes in a row.
- **GPS + accelerometer fusion (our rule):** the bike is a theft once it has *felt* sustained motion, like being wheeled or carried, **and** has moved at least 10 m. Because the accelerometer proves that the bike is really moving, the distance can be much smaller, so fusion is both quieter and faster. A knock is too short and wind is too weak to count.

A third rule, the **service-area geofence**, runs alongside either of them. A parked bike that ends up outside the service area (for example, lifted onto a truck) is always treated as theft.

When the bike decides it is being stolen, it **sounds its siren**, **freezes** (the lock stays closed and refuses any normal unlock), starts **tracking mode** (it reports its position every 5 s) and sends a signed **alert** to the backend. The operator sees the alert on a live map and can silence the siren, resolve the alert, mark it a false alarm or release the bike.

During a ride, leaving the service area is handled gently, because a rider is on the bike. The bike first warns, then chirps, then sounds the siren, and it closes the lock only once the bike has been standing still for 10 seconds. It never locks a moving wheel. The system then ends the ride and flags it for the operator to review.

The same detector code can run in two places: **on the bike (edge mode, the default)** or **on the backend (cloud mode)**. Experiment 2 compares them. Edge mode keeps working when the network is down and sends far less data while parked; cloud mode has to wait for the network before it can sound the siren.

**Results in one line:** fusion detected every theft with no false alarms, against 16.9 % false alarms for GPS-only, and decided in a median of 10 s against 24.5 s. During a network outage the edge siren sounded in 10 of 10 runs and the cloud siren in 0 of 10. The full results are in [theft-detection-use-cases.md](theft-detection-use-cases.md).

### What is in this document

| § | Section | What it covers |
| --- | --- | --- |
| 0 | [Terms](#0-terms) | The words used in this document and what each one means |
| 1 | [What the feature does](#1-what-the-feature-does) | The three rules, the geofence and the response to theft |
| 2 | [How detection works](#2-how-detection-works) | The shared detector, rule details, detector states and the siren |
| 3 | [Architecture](#3-architecture) | The parts of the system and how they connect |
| 4 | [Data model](#4-data-model) | The PostgreSQL tables this feature adds or extends |
| 5 | [Messages](#5-messages) | The signed message format, topics and message types |
| 6 | [Security](#6-security) | Threats and how each one is handled |
| 7 | [Failures and fallbacks](#7-failures-and-fallbacks) | What happens when the network, broker, database or bike fails |
| 8 | [Screens](#8-screens) | The rider app and the operator page |
| 9 | [Interface with the unlock feature](#9-interface-with-the-unlock-feature) | What the two features take from and give to each other |
| 10 | [Experiment 2](#10-experiment-2) | Scenarios, measures and hypotheses |
| 11 | [Subject areas covered](#11-subject-areas-covered) | How the feature maps to the module's topics |
| 12 | [Decisions](#12-decisions) | The design decisions D1 to D7 and their outcome |
| 13 | [Designed but not built](#13-designed-but-not-built) | Parts of the original design left out, and why |

## 0. Terms

Each of these words has one meaning throughout the theft detection documents.

| Term | Meaning |
| --- | --- |
| **Bike** | The bicycle and all the electronics mounted on it. |
| **Bike controller** | The small computer on the bike, with a mobile data connection. It reads the sensors, runs the detector in edge mode, drives the lock and the siren, and talks to the backend. In this project it is simulated by the **bike simulator**, one Python program per bike running in Docker. |
| **Sensors** | The GPS receiver and the accelerometer, mounted on the bike frame. Theft detection watches these. |
| **Fix** | One GPS position reading. |
| **Lock** | Only the motor that holds the wheel. It does no sensing. |
| **Siren** | The physical sound device on the bike. It can give a short **chirp** (a warning) or sound in full. |
| **Alert** | The message the bike or backend raises about a possible theft, stored in the database and shown to the operator. An alert is a message, never a sound. |
| **False alarm** | A theft decision on a bike that is not being stolen, which sounds the full siren for nothing. A chirp is not a false alarm. This is the main RQ2 measure. |
| **Parked** | Locked and not in a ride. |
| **Parked position** | Where the bike stands when it is parked: the median of its first 10 fixes after parking. A median is used because it ignores occasional wild fixes. |
| **Service area** | The area where bikes may be used. |
| **Geofence** | The polygon that marks the edge of the service area. |
| **Boundary** | The line of the geofence. (The word "edge" is kept for edge computing only.) |
| **Margin** | How far outside the boundary a fix must be before it counts as outside: 15 m, set from the measured GPS drift. |
| **Rule** | One of the detection rules: GPS-only, fusion or geofence. |
| **Detector** | The shared Python module that runs the rules. |
| **Edge mode / cloud mode** | Where the detector runs: on the bike controller, or on the backend. |
| **Tracking mode** | After a theft decision, the bike reports its position every 5 s (every 30 s on low battery) until the alert is closed. |
| **Freeze** | While a theft alert is open, the lock stays closed and the bike refuses every normal unlock. |
| **Lock at next stop** | During a ride, the lock closes only after the bike has stood still for 10 s. It never closes while the bike moves. |
| **Silence** | An operator stops the siren. The alert stays open and the bike stays frozen. |
| **Resolve** | An operator closes the alert. The bike is unfrozen and can be rented again. |
| **Release** | A signed operator command that unfreezes a bike. The "release for recovery" action also opens the lock so a recovery team can take the bike. |
| **Operator page** | The web page operators use, served by the backend at `/ops`. |
| **Rider app** | The React Native app riders use. |
| **Unlock feature** | The other team member's feature: unlock, ride and park, and RQ1. |

## 1. What the feature does

### 1.1 The three rules

| Rule | Decides theft when | Role |
| --- | --- | --- |
| **GPS-only** | The bike is more than 25 m from its parked position for 3 fixes in a row. | Baseline for RQ2. |
| **Fusion** | The bike has felt sustained motion (6 s or more) and is then at least 10 m from its parked position for 2 fixes in a row; **or** the motion has lasted 30 s, even with no GPS fix at all. | The rule this project proposes. |
| **Geofence** | The bike is outside the service area by more than the 15 m margin for 3 fixes in a row. | Runs alongside either rule. |

The thresholds above are the defaults. Experiment 2 sweeps them to show how each rule behaves when they change.

Each rule runs in **edge mode** (the default) or **cloud mode**, using exactly the same code.

### 1.2 The geofence

The geofence behaves differently depending on whether the bike is parked or in a ride.

| Bike | Situation | Response |
| --- | --- | --- |
| Parked | Leaves the service area. | **Theft**: siren, freeze, tracking mode and a `geofence_exit_parked` alert. |
| In a ride | Leaves the service area. | A `geofence_exit_ride` alert tells the operator. The bike does not freeze and no siren sounds yet. |
| In a ride | Still outside after a 120 s grace period, or more than 500 m outside. | **Escalation**: the bike chirps for 30 s, then sounds the full siren, then closes the lock at the next stop. |
| In a ride | Returns inside before the siren. | The escalation stops and the ride continues normally. |

**Why a ride is handled gently.** A sudden loud siren could startle a rider in traffic, and locking a moving wheel could throw them off. The bike therefore warns before it sounds the siren, and never closes the lock while it is moving.

**Why the boundary needs a margin.** GPS drift can make a bike parked close to the boundary appear to cross it. Two measures stop this:

- A fix counts as outside only when it is more than the **margin** (15 m) beyond the boundary.
- The bike must be outside for **several fixes in a row** (3).

The margin comes from the measured GPS drift: 95 % of fixes from a still phone lie within 7.4 m of its true position, and 15 m is about twice that. The same number sets the unlock feature's parking radius. Parking spots are placed well inside the service area, more than 100 m from the boundary.

### 1.3 The response to theft (decision D7: siren, tracking mode, freeze, lock at next stop)

A parked bike is already locked, because the lock closed when the last ride ended. A thief must therefore carry the bike or load it onto a vehicle. Locking only matters when a rider will not bring the bike back.

Every response below is decided and carried out **on the bike**, so it works with no network. The operator confirms or clears it afterwards.

| Situation | What the bike does | What the backend does |
| --- | --- | --- |
| **A parked bike is stolen** (motion theft or leaving the service area) | 1. Chirps, then sounds the full siren. 2. Starts tracking mode. 3. Freezes. 4. Sends a signed alert and keeps resending it until the backend confirms it. | Stores the alert, sets the bike's status to `frozen` so nobody can rent it, frees its parking spot and shows the alert and live trail on the operator page. |
| **A rider leaves the service area and stays out** | 1. Raises a ride alert. 2. After the grace period, chirps for 30 s, then sounds the full siren. 3. Closes the lock once the bike has stood still for 10 s. 4. Freezes. | Sends a signed `LOCK_WHEN_STOPPED` command, ends the ride with the reason `system_theft`, charges the fare so far and flags the ride for the operator to review. |

**What the operator can do afterwards:**

| Action | Effect |
| --- | --- |
| **Silence** | The siren stops. The bike stays frozen and keeps tracking. |
| **Resolve** | The alert is closed and the bike receives a signed release. Once it confirms, it is unfrozen, tracking stops and it can be rented again. |
| **Mark as false alarm** | The same as resolve, but the alert is recorded as a false alarm. |
| **Release for recovery** | The bike is released and its lock opened, so a recovery team can take it away. The bike goes to `maintenance`. A reason is required. |

**Options that were considered and rejected:**

- *Siren only:* does nothing against a rider who keeps the bike.
- *Lock immediately:* unsafe with a rider on the bike, and pointless on a parked bike that is already locked.
- *Let the operator decide:* slow, needs the network, and nothing happens if nobody is watching.

## 2. How detection works

### 2.1 One shared detector

The detector lives in `backend/theft_detection/` and is written so that it can run anywhere:

- **It is plain Python with no input or output of its own:** no network, no database and no files. The bike simulator and the backend both import it unchanged.
- **It is a single step function.** Each call takes the detector's current state, one sensor sample and the settings, and returns a new state and a list of actions (such as "chirp", "theft" or "lock now"). The same input always gives the same output, which makes the detector easy to test and lets recorded data be replayed through it.
- **It does its own geometry.** Distances use the haversine formula, and the inside/outside check is a standard point-in-polygon test with the distance to the nearest boundary segment. Because no database extension (such as PostGIS) is involved, edge and cloud mode share one implementation.

The edge vs cloud comparison is fair because only *where* the detector runs changes, never *what* it does.

### 2.2 Rule details

- **Parked position.** The median of the first 10 fixes after the bike is parked.
- **Accelerometer features.** The raw readings are grouped into 2-second windows. For each window the detector computes how much the strength of the acceleration varies once gravity is removed (the standard deviation of |a| − g). A still bike gives about 0; a bike being wheeled gives about 1 to 3 m/s².
- **Sustained motion.** A window above 0.8 m/s² counts as motion. Motion that lasts 6 s gives a warning chirp. A quiet gap of 4 s ends an episode of motion, and 20 s of quiet after a chirp returns the bike to normal watching.
  - A **knock** is too short to reach 6 s.
  - **Wind** is too weak to reach 0.8 m/s².
- **GPS-only.** Theft once the distance from the parked position is more than 25 m for 3 fixes in a row.
- **Fusion.** Once motion has been sustained, theft when the bike is 10 m or more from its parked position for 2 fixes in a row, or when the motion has lasted 30 s. The second path means fusion still works when there is no GPS fix (indoors, or with the receiver jammed), a case GPS-only cannot detect at all.
- **Geofence.** Checked on every fix, whether the bike is parked or in a ride (§1.2).
- **Stopped check** (for lock at next stop). The accelerometer is quiet **and** the GPS speed is below 1 km/h, both for 10 s in a row.

### 2.3 Detector states

The detector is always in one of six states:

| State | Meaning |
| --- | --- |
| `PARKED_IDLE` | Parked and still. The bike only sends a heartbeat. |
| `PARKED_MOTION` | Parked, and the bike is feeling motion. After 6 s of it the siren chirps. |
| `SIREN` | A theft has been decided. The siren is sounding (or has been silenced), the bike is frozen and tracking mode is on. |
| `IN_RIDE` | A rider has unlocked the bike. The motion rules are switched off and only the geofence is checked. |
| `RIDE_ESCALATION` | A rider stayed outside the service area. The bike is chirping and will then sound the siren. |
| `LOCK_PENDING` | The siren is sounding and the bike is waiting for the stopped check before it closes the lock. If the bike never stops, it stays here and keeps tracking. |

How the bike moves between them:

1. A parked bike starts in `PARKED_IDLE`. Motion moves it to `PARKED_MOTION`; quiet moves it back.
2. A theft decision (from GPS-only, fusion or the geofence) moves it to `SIREN`.
3. A valid, signed unlock moves it to `IN_RIDE`; a lock at the end of the ride moves it back to `PARKED_IDLE`, watching from the new spot.
4. Staying outside the service area during a ride moves it to `RIDE_ESCALATION`; coming back inside before the siren returns it to `IN_RIDE`.
5. When the siren sounds during the escalation, the bike moves to `LOCK_PENDING`. Once the stopped check passes, the lock closes and the bike moves to `SIREN`, frozen.
6. A valid release from the operator moves a frozen bike back to `PARKED_IDLE`, watching again from wherever the bike now stands.

The bike arms and disarms detection on the state of its own lock, which changes only on a validly signed unlock or lock command. The backend does not decide this from its own ride records, so a ride that the backend has lost track of cannot be mistaken for a theft.

### 2.4 The siren

The siren is real hardware on the bike, driven by the bike controller and powered by the bike's battery. It makes noise where the bike is, which puts off a thief and alerts people nearby, and it needs no network. The operator page has no siren of its own; it only shows the alert.

Because the siren is physical, the bike protects itself against misuse:

- **Limits the bike enforces by itself.** The siren stops after 60 s on its own, cannot start again for 30 s, and can start at most 6 times an hour. A validly signed command cannot override these limits, so nobody can use the siren to drain the battery or annoy the neighbourhood.
- **Battery.** The siren draws far more power than the radio, so every false alarm costs battery as well as noise. Below 10 % battery the bike keeps a reserve for the siren and slows tracking to every 30 s.
- **Tamper.** A siren that has been cut never sounds, and the bike reports its siren health in every heartbeat, so the operator page can list bikes whose siren is faulty or tampered.
- **Heartbeat.** Every 30 s, carrying the siren's health, the battery level and whether the bike is frozen.

In the simulator the siren writes `SIREN …` lines to the bike's log, with timestamps. Those timestamps are what Experiment 2 measures.

## 3. Architecture

```mermaid
flowchart LR
    subgraph Bike["Bike (bike simulator in Docker)"]
      R[Sensor replay<br/>GPS + accelerometer scenarios] --> D1[Detector<br/>edge mode]
      D1 --> S[Siren]
      D1 --> L[Lock]
      D1 --> Q[(Saved state<br/>and alert queue)]
    end
    Bike <--> N[Router container<br/>tc/netem network profiles]
    N <-->|"MQTT: alert QoS 1, telemetry QoS 0,<br/>status, acks; commands back"| B[Mosquitto broker]
    N <-.->|"HTTP polling bikes:<br/>/alerts, /telemetry, /commands"| API
    B <--> API[FastAPI backend<br/>alert intake, detector in cloud mode,<br/>operator actions]
    API -->|"signed SIREN_ON/OFF, RELEASE,<br/>LOCK_WHEN_STOPPED, ALERT_ACK"| B
    API --> PG[(PostgreSQL)]
    API -->|REST, refreshed every 3 s| Ops[Operator page<br/>Leaflet map]
    API -->|REST| App[Rider app<br/>React Native]
```

**What each part does:**

- **Bike simulator.** Replays recorded sensor data, runs the detector in edge mode, drives the siren and lock, and saves its state to disk. In cloud mode it sends its sensor readings as telemetry instead, and the backend decides. It talks to the backend over MQTT (through the broker) or by HTTP polling (directly to the backend).
- **Router container.** Every bike's traffic passes through it, and tc/netem there applies the network profile (good 4G, weak 3G, lossy rural, outage).
- **Mosquitto broker.** Carries messages between bikes and the backend over MQTT.
- **FastAPI backend.** Stores alerts, runs the detector in cloud mode, sends signed commands to bikes and serves the operator page and the API.
- **PostgreSQL.** Stores bikes, rides, alerts, tracking positions, the service area and the audit log.
- **Operator page.** A single web page with a Leaflet map, served by the backend at `/ops`.
- **Rider app.** Shows the service area on the home screen and tells the rider when the system has ended their ride.

**Why FastAPI (Python).** The detector has to run on both the bike simulator and the backend. Writing it once in Python means the edge vs cloud comparison measures where detection runs, not two different implementations. FastAPI is also asynchronous, which suits many bike connections, and the analysis scripts are in Python too.

## 4. Data model

This feature builds on the tables already in [backend/app/models.py](../backend/app/models.py) and follows their conventions: integer identity keys, `timestamptz` times, allowed values enforced with check constraints, and every change shipped as an Alembic migration.

### 4.1 Existing tables this feature extends

| Table | This feature adds | Why |
| --- | --- | --- |
| `bikes` | Status value `frozen`. Columns `detection_mode` (`edge` or `cloud`), `detection_rule` (`gps_only` or `fusion`), `siren_health` (`ok`, `faulty`, `tampered` or `unknown`), `battery_pct` and `last_heartbeat_at`. | To freeze a stolen bike and to show each bike's health on the operator page. |
| `users` | Column `role` (`rider` or `operator`, default `rider`). | Only operators may act on alerts. |
| `rides` | Columns `end_reason` (`system_theft` when the system ended the ride; empty when the rider parked) and `flagged_for_review`. | To record a ride that the system ended after the rider left the service area. |
| `commands` | Column `alert_id`. The command types `SIREN_ON`, `SIREN_OFF`, `RELEASE` and `LOCK_WHEN_STOPPED` were already allowed. | Theft commands use the same outbox as unlock commands and must name their alert. |

**What is reused rather than rebuilt:**

- **The freeze uses the unlock feature's own check.** Its unlock code already refuses any bike whose status is not `available`. Setting a stolen bike to `frozen` therefore blocks rentals without changing that code.
- **Theft commands are rows in `commands`.** They get the same ID, expiry, delivery and acknowledgement tracking as unlock commands.
- **The bike's last position** is the existing `bikes.last_lat`, `last_lon` and `last_fix_at`.

### 4.2 New tables

| Table | What it holds |
| --- | --- |
| `geofences` | The service area as a polygon of `[lat, lon]` points, with its name, version and margin. Only one version can be active at a time. |
| `alerts` | One row per alert: the bike, the type (`motion_theft`, `geofence_exit_parked`, `geofence_exit_ride` or `contact_lost`), the status (`open`, `silenced`, `resolved` or `false_alarm`), where it was decided (`edge`, `cloud` or `backend`), the rule, the position, the siren state and the bike's message sequence number. A unique constraint on (bike, sequence number) means a resent alert is stored only once. |
| `alert_positions` | The tracking-mode positions for each alert. They draw the bike's trail on the operator page. |
| `audit_log` | Every operator action: who, what, on which alert and bike, when and why. |

## 5. Messages

### 5.1 The signed envelope

Every message between a bike and the backend uses the unlock feature's signed envelope ([backend/protocol/envelope.py](../backend/protocol/envelope.py)). Each message carries:

- a type and a direction (down to the bike, or up from it);
- a unique ID and, for commands, an expiry time;
- for messages from the bike, a sequence number that increases with every message;
- a body;
- an HMAC-SHA256 signature made with a key that belongs to that bike alone.

The bike rejects any command that is unsigned, wrongly signed, expired or already seen. The backend rejects any message from a bike that is wrongly signed. Because the direction is part of the signed content, a message captured on its way up cannot be replayed down to the bike as a command.

### 5.2 Topics

| Topic | Direction | QoS | Theft detection uses it for |
| --- | --- | --- | --- |
| `bikes/{id}/cmd` | backend → bike | 1 | `SIREN_ON`, `SIREN_OFF`, `RELEASE`, `LOCK_WHEN_STOPPED` and `ALERT_ACK` (alongside the unlock feature's `UNLOCK` and `LOCK`) |
| `bikes/{id}/ack` | bike → backend | 1 | The bike's reply to each command, including `rejected_frozen` when a frozen bike refuses an unlock |
| `bikes/{id}/status` | bike → backend | 1 | Heartbeats and lock state, with siren health, battery level and the frozen flag |
| `bikes/{id}/alert` | bike → backend | 1 | `ALERT` (a new alert) and `ALERT_UPDATE` (tracking positions and siren changes) |
| `bikes/{id}/telemetry` | bike → backend | 0 | `MOTION_TELEMETRY`: the sensor stream a bike sends in cloud mode |

Bikes that use HTTP polling instead of MQTT send the same signed messages to `POST /bikes/{id}/alerts` and `POST /bikes/{id}/telemetry`, and collect commands from the unlock feature's polling endpoint. The `ALERT_ACK` comes back in the HTTP response.

### 5.3 Message bodies

- **`SIREN_ON`, `SIREN_OFF`, `RELEASE`, `LOCK_WHEN_STOPPED`:** `{"alert_id", "ride_id"}`. A `RELEASE` is accepted only when its `alert_id` matches the alert the bike has open.
- **`ALERT`:** the alert type, the rule, the position, and the reason the detector gave.
- **`ALERT_UPDATE`:** a tracking position, or a change in the siren or lock (for example, the lock closed at the stop).
- **`MOTION_TELEMETRY`:** the rule and a batch of samples, each `[time, lat, lon, speed, accelerometer spread]`, sent once a second.

## 6. Security

| Threat | How it is handled |
| --- | --- |
| A forged `SIREN_OFF` to silence a bike being stolen, or a forged `SIREN_ON` to set off sirens across the fleet | Every command is signed with the bike's own key and carries an ID and an expiry. The bike remembers the IDs it has seen, even across a reboot. |
| A forged `RELEASE` to free a stolen bike, or a normal unlock sent to a stolen bike | A release must be signed and must name the alert the bike has open. While frozen, the bike refuses every normal unlock. Releasing needs the operator role and is written to the audit log. |
| A forged `LOCK_WHEN_STOPPED` to strand a rider | It is signed like every command. A parked bike rejects it, and no bike ever locks while moving. |
| Forged alerts, to send operators chasing nothing | Alerts are signed and carry an increasing sequence number. A wrongly signed alert is rejected. |
| A rider trying to silence a siren, resolve an alert or release a bike | Every alert action needs a login token, and the backend checks the user's role in the database. Riders get 403. Every action is written to the audit log. |
| Commands that keep the siren sounding to drain the battery | The bike's own siren limits (§2.4) apply whatever a command says. |
| A bike publishing as another bike | In the secured broker mode (`make … security=auth` or `security=tls`), each bike has its own broker login and the topic rules let it use only its own `bikes/{id}/…` topics. |
| Someone listening to bike positions | In `security=tls` mode, MQTT runs over TLS. |
| A bike destroyed or its radio blocked | A bike with theft detection that stops sending heartbeats for 120 s raises a `contact_lost` alert with its last known position. |
| Privacy | Bike positions are visible to operators only. Tracking positions are stored only while an alert is open. |

The broker's secured modes (per-bike logins, topic rules and TLS) are part of the unlock feature. The theft detection topics were added to its topic rules. Experiment 2 ran with the broker in its default open mode, which the report should state.

## 7. Failures and fallbacks

The design rule is simple: **the bike never needs the network to protect itself.** It decides, sounds the siren and freezes on its own, and then delivers the alert whenever it can.

| Failure | What happens | Checked by |
| --- | --- | --- |
| **The bike loses its network (edge mode)** | The siren still sounds and the bike still freezes. The signed alert is saved to disk on the bike and resent every 5 s until the backend confirms it. | Experiment 2: the siren sounded during the outage in 10 of 10 runs, and every alert reached the database after the network returned. |
| **The bike loses its network (cloud mode)** | The bike keeps its sensor batches in a queue, but the backend cannot decide or send `SIREN_ON` until the network returns. This is the weakness of cloud mode that the experiment measures. | Experiment 2: 0 of 10 sirens during the outage; the siren sounded a median of 47 s after the theft started, once the network was back. |
| **The broker accepts a message but the confirmation is lost** | The bike waits at most 10 s for the broker's confirmation. If none arrives, it drops the connection, reconnects and resends everything still queued. The backend stores each alert only once. | Test case TD-120. The first full experiment run found this bug; it was fixed and the whole run repeated. |
| **The broker is down** | The siren sounds. The alert stays queued on the bike and is delivered when the broker comes back. | Fallback check F4: delivered 21 s after the decision. |
| **The database is down** | The backend cannot store the alert, so it does not confirm it. The bike keeps resending until the database is back, and the alert is then stored once. | Fallback check F3: stored 21 s after the decision. |
| **The backend confirms an alert before storing it** | Cannot happen: the backend sends `ALERT_ACK` only after the database write has committed. | Automated tests. |
| **A message arrives twice** | Commands are recognised by their ID; alerts by (bike, sequence number). Duplicates are acknowledged again but stored once. | Test case TD-53. |
| **The bike reboots** | Its state is saved to disk: lock state, frozen flag, parked position, queued alerts, seen command IDs and the sequence number. After a reboot it is still frozen and still resending, and it does not raise the same alert again. | Fallback check F6. |
| **An operator command is lost** | Commands expire after 30 s. The operator repeats the action if the bike was offline. The siren also stops by itself after 60 s, even if `SIREN_OFF` never arrives. | Stage 5 checks. |
| **The bike never stops after leaving the area** | The lock never closes while moving. The siren runs within its limits and tracking continues, so the operator can follow the bike. | Test case TD-91. |
| **The bike goes silent** | After 120 s without a heartbeat, the backend raises a `contact_lost` alert. The next heartbeat closes it. | Test case TD-54. |
| **No GPS fix** | Fusion falls back to "motion for 30 s is theft". GPS-only cannot detect this case. | Test case TD-14. |
| **The service area cannot be fetched** | The bike retries for 20 s at start-up, then uses its saved copy. With no copy at all, the GPS-only and fusion rules still run. | Stage 4. |
| **The operator page loses the backend** | It keeps showing the last data with a "Backend unreachable" banner, and recovers by itself. | Test case TD-103. |
| **The service-area map fails to load in the rider app** | The map is hidden; the rest of the home screen still works. | Test case TD-113. |

## 8. Screens

### 8.1 Rider app

- **Service area on the home screen.** A map showing the service area's outline, fetched from `GET /geofences/active`.
- **"This bike is unavailable".** Scanning a frozen bike shows this screen. It uses the unlock feature's existing error.
- **"Your ride was ended".** While a ride is open, the app checks the ride every 5 s. If the system ended it for theft, the app shows the ride number, end time, fare and an "Under review" note.

### 8.2 Operator page (`localhost:8000/ops`)

- **Sign in** with an operator account. Rider accounts are refused.
- **Map:** the service area (dashed) and every bike, coloured by status: green available, blue in a ride, red frozen, grey in maintenance.
- **Open alerts:** each with its bike, type, time, where it was decided, siren state and status, and the buttons Silence, Resolve, False alarm and Release (which asks for a reason).
- **Alert detail:** selecting an alert draws the bike's tracking trail and a timeline of what happened and which operator did what.
- **Bikes tab:** status, siren health, battery, detection mode and last heartbeat for every bike.
- **Refresh:** every 3 s. If the backend cannot be reached, a banner says so and the page recovers by itself.

The page is one static HTML file served by the backend, so it needs no separate build or hosting. The screens were designed first as wireframes ([wireframes.md](wireframes.md)).

## 9. Interface with the unlock feature

### 9.1 What theft detection takes from the unlock feature

| # | Item | How it is used |
| --- | --- | --- |
| N1 | The signed envelope and its `sign()` and `verify()` helpers | Every theft message and command uses it. |
| N2 | The topic rules, per-bike broker logins and TLS | The theft topics were added to the topic rules. |
| N3 | The bike simulator | Theft detection plugs into it: sensor replay, detector, siren and alert queue. |
| N4 | Lock events (unlock and lock acknowledgements) | Switch detection between parked and ride mode. |
| N5 | Ride status | Tells a ride alert apart from a parked theft. |
| N6 | The `bikes` table and Alembic migrations | Theft detection adds its own columns and tables in its own migrations. |
| N7 | Command delivery over MQTT and HTTP polling | Theft commands travel the same way as unlock commands. |
| N8 | Login tokens | Theft detection added the role. |
| N9 | The network profiles (good 4G, weak 3G, lossy, outage) | Experiment 2 uses the same profiles as Experiment 1. |
| N11 | The unlock check refusing any bike that is not `available` | A frozen bike cannot be rented. |
| N12 | Closing the lock on the bike | Lock at next stop calls it from the theft code. |
| N13 | The bike's unlock handler | A frozen bike replies `rejected_frozen`. |
| N14 | Ending a ride | The backend can end a ride with the reason `system_theft`. |

### 9.2 What theft detection gives the unlock feature

| # | Item | Why the unlock feature needs it |
| --- | --- | --- |
| G1 | **The measured GPS drift** (95 % of fixes within 7.4 m) | It sets the parking radius: 15 m. |
| G2 | **The service area** and its margin | Parking spots must sit inside it, well away from the boundary. |
| G3 | **The scenario replay** in the bike simulator | It can also feed realistic GPS fixes for park validation tests. |
| G4 | **The theft command types** in the outbox, and the `rejected_frozen` reply | The command dispatcher and polling endpoint deliver them. |
| G5 | **Heartbeats** with siren health and battery level | A bike with a faulty siren or a low battery can be kept out of rental (D5). |
| G6 | **The `frozen` bike status** | The unlock check refuses it with no code change. |
| G7 | **`GET /geofences/active`** | The rider app shows the service area. |

Every line of the unlock feature's code that was rewritten, and what is left to do, is in [theft-detection-handover.md](theft-detection-handover.md).

## 10. Experiment 2

### 10.1 Data

No sensor data was collected by hand. The scenarios are built from public datasets:

- **GPS drift:** a stationary GNSS dataset from Zenodo (record 1312834, CC BY 4.0): six Samsung Galaxy phones logging once a second at a surveyed point, about 203 hours in total.
- **Motion:** WISDM Activity Recognition v1.1, a phone accelerometer at 20 Hz. Its walking recordings stand in for a bike being wheeled or carried.
- **Synthetic:** knocks, wind, GPS jumps, vehicle vibration and riding vibration.

Every scenario adds real GPS drift to a known path, and records when the theft (if any) really started. That makes each scenario labelled by construction.

### 10.2 Scenarios

| Scenario | Count | What it is | Correct answer |
| --- | --- | --- | --- |
| Carried away | 40 | Wheeled away at walking pace | Theft |
| Drift only | 40 | Parked and still | No theft |
| Jostled in the rack | 30 | Moved 2–5 m for a few seconds | No theft |
| Knocked | 30 | One to three short bumps | No theft |
| Wind | 30 | Steady shaking with gusts | No theft |
| GPS jump | 30 | Parked and still, but GPS jumps 20–50 m for a few seconds | No theft |
| Parked near the boundary | 40 | Parked 0–30 m inside the boundary | No theft |
| Towed out | 20 | Lifted and driven out of the service area | Theft |
| Ride leaves the area | 20 | Rides out, keeps going, then stops | Escalation; the lock closes only after the stop |
| Ride along the boundary | 20 | Rides 0–25 m inside the boundary | No warning |

### 10.3 Two parts

1. **Offline sweep.** Every scenario is replayed through the detector directly, with no network. This measures detection rate, false-alarm rate and time to detect for many threshold settings: 21 GPS-only settings, 60 fusion settings and geofence margins from 0 to 30 m. It runs in about a minute.
2. **Live runs.** A real bike container replays a theft under each network profile, in edge mode and in cloud mode: 2 theft types × 5 scenarios × 2 modes × 4 profiles = 80 runs, plus two 2-minute parked runs. This measures what depends on the network.

### 10.4 Measures

- Detection rate and false-alarm rate, for each rule and threshold.
- Time from the start of the theft to the decision.
- Time from the start of the theft to the siren, per mode and network profile.
- Whether the siren sounded during an outage.
- Whether the alert reached the database, and how long after the decision.
- Data sent while parked, per mode.
- Geofence false alarms against the margin.
- For rides that leave the area: whether the lock closed, and whether it ever closed while moving (target: never).

### 10.5 Hypotheses and outcomes

| Hypothesis | Outcome |
| --- | --- |
| Fusion cuts false alarms sharply at a similar detection rate. | **Confirmed.** Both rules caught all 40 thefts. GPS-only false-alarmed on 16.9 % of benign scenarios (all of them GPS jumps); fusion on none. |
| Fusion detects sooner. | **Confirmed.** Median 10 s against 24.5 s. |
| Edge mode keeps the siren working during outages; cloud mode does not. | **Confirmed.** Edge 10 of 10, cloud 0 of 10. |
| Geofence false alarms near the boundary disappear once the margin is about twice the p95 drift. | **Confirmed.** 10 % at 0 m, 0 % from 15 m. |
| A bike leaving the area during a ride is never locked while moving. | **Confirmed.** 20 of 20 locked, none while moving. |

## 11. Subject areas covered

| Module area | Where it appears |
| --- | --- |
| **Mobile IoT** | Simulated bike electronics (sensors, lock and siren with its own limits), MQTT with QoS, heartbeats. |
| **Mobile edge computing** | The detector and siren on the bike; the edge vs cloud comparison. |
| **Mobile cloud computing** | The detector on the backend in cloud mode; the central alert store; the operator page. |
| **Mobile sensing** | GPS and accelerometer fusion, accelerometer features, GPS drift. |
| **Location-based services** | The service-area geofence, the parked position, the live trail on the map, the service area in the rider app. |
| **Context awareness** | The response depends on whether the bike is parked or in a ride, on motion, and on distance to the boundary: a chirp for a brief bump, a gradual escalation under a rider, the full siren for a parked theft, and a lock that closes only once the bike has stopped. |
| **Mobile security and privacy** | Signed commands and alerts, replay protection, per-bike keys, operator-only actions, the audit log, the frozen state. |
| **Offline-first and intermittent connectivity** | The alert queue saved on the bike, resent until confirmed; behaviour measured under outage, weak and lossy network profiles. |
| **Mobile client-server** | The REST API between the rider app, the operator page and the backend. |

A learned motion classifier on the bike (TinyML) in place of the fusion rule is listed as future work.

## 12. Decisions

| # | Decision | Outcome |
| --- | --- | --- |
| D1 | Is leaving the service area during a ride a theft? | **Only after a grace period (120 s) or beyond an outer limit (500 m)**, and then with a gradual escalation. |
| D2 | Who owns the operator page? | **Theft detection.** It is built as one page served by the backend. |
| D3 | Who owns the signed envelope? | **The unlock feature**, which built the command channel first. |
| D4 | One service area or several? | **One**, versioned so it can be changed later. |
| D5 | Should a bike with a faulty siren or a low battery be refused for rental? | **Proposed: yes**, by setting it to `maintenance`, which the unlock check already refuses. Waiting for the unlock feature to agree. |
| D6 | Naming | **Follow the existing code:** `bikes/{id}/…` topics, per-bike keys, and uppercase command types such as `SIREN_ON`. In prose these documents say bike, bike controller and siren. |
| D7 | What happens when a theft is decided? | **Siren, tracking mode, freeze, and lock at next stop during a ride** (§1.3). |

## 13. Designed but not built

The original design included these parts. They were left out to finish within the time available, and each is stated as a limitation or future work.

| Part | Why it was left out, and what covers the need |
| --- | --- |
| Rider app warnings near and outside the boundary | The bike's own escalation (chirp, siren, lock at next stop) already covers the safety need. The wireframes exist. |
| Ride position stream (`RIDE_TELEMETRY`) | The bike checks the geofence by itself during a ride, so the backend does not need the stream. |
| A spool file for alerts while the database is down | The bike resends until the database is back, and the fallback check shows no alert is lost. |
| HTTPS fallback when the broker is down | The alert waits on the bike and is delivered when the broker returns. Polling bikes already use HTTP. |
| Live updates over WebSocket | The operator page refreshes every 3 s instead. |
| Pushing the service area to bikes (`CONFIG_UPDATE`) | Bikes fetch it at start-up and keep a saved copy. |
| Siren current feedback, a separate `siren_tamper` alert and an operator notification sound | The simulator models a tampered siren (it never sounds and the heartbeat reports it), but does not raise a separate alert. |
| Alert history filters, ride alert detail and a service-area editor on the operator page | Not needed to show or measure the feature. Wireframes D3, D5 and D6 exist. |
| Real hardware (ESP32 with a buzzer) | A stretch goal in the scope. |
