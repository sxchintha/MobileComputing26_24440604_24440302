# Smart Bike-Share for Sri Lanka — Project Scope

> **Status: final scope.** Any later change to the scope is recorded in the "Revised summary" below: date, what changed, and why.

## Revised summary

- **2026-11-29: Service-area geofence added to theft detection.** A bike that leaves the service-area polygon while locked is treated as theft (siren and alert), whatever the motion rule says. During a ride, leaving the area warns the rider and alerts the operator, and is escalated to theft only after a grace period or beyond an outer limit; the lock never engages during a ride. Drift near the boundary is handled with a margin set from the measured GPS drift (the same number as the park radius) plus hysteresis. Experiment 2 gains boundary scenarios and geofence false alarms vs margin. *Why:* motion and distance rules alone do not cover a bike being taken out of the operating area, and the geofence adds a location-based-services element. Design: [theft-detection-plan.md](theft-detection-plan.md).
- **2026-12-01: Response to theft defined (siren, tracking mode, freeze, lock at next stop).**
  - **Tracking mode:** after a theft decision, the bike reports its position every 5 s.
  - **Freeze:** the bike refuses any normal unlock until an operator resolves the alert or sends a signed `RELEASE`.
  - **Lock at next stop:** if a rider leaves the service area and stays out, the lock closes only once the bike has stood still for 10 s. The system then ends the ride and flags it for review. The lock never closes while the bike is moving.
  - *Why:* a siren alone does nothing against a rider who keeps the bike, and locking a moving wheel is unsafe. Design: "Response to theft" in [theft-detection-plan.md](theft-detection-plan.md).
- **2026-12-16: Architecture diagram as built added.** A second diagram, "Architecture as built", follows the original in "Architecture and tech stack". It shows the router container that shapes each bike's network, the operator page refreshing over REST every 3 s instead of a WebSocket, the bike (not only the lock) as the device with its siren, and edge vs cloud detection. The original diagram is unchanged. *Why:* the planned diagram no longer matched the code in these points, and the report and slides need an accurate one.

## Overview

A dockless-style bike-share system for Sri Lanka where each bike has a QR code and an IoT smart lock. A rider scans the bike to unlock it (if their package or wallet allows), rides, then scans a parking-spot QR code to end the ride; the ride closes only if the spot is free and the bike is actually there. A bike that moves while locked raises a theft alert to the operator and sounds an alarm on the bike itself. The project focuses on two core features: the unlock process and the theft alert.

The technical problem is not the app itself but two questions it raises: **how to deliver unlock commands reliably over Sri Lanka's patchy mobile networks**, and **how to detect unauthorized movement without constant false alarms from GPS drift**. Both are answered with experiments.

Scope areas covered: mobile IoT, mobile client-server, mobile edge computing, location-based services, mobile security, context awareness.

## Research questions and objectives

1. **RQ1 — Unlock delivery:** Is MQTT push faster and more reliable than HTTP polling for delivering unlock commands to the bike lock under good, weak, lossy and intermittently disconnected mobile networks, and what does each cost the lock in data and radio activity? Late commands must not unlock a bike after the rider has left.
2. **RQ2 — Theft detection:** Does combining GPS with the lock's accelerometer cut false alarms compared with a GPS-only distance rule, without missing real thefts or slowing detection? Because a detected theft also sounds the bike's siren, every false alarm means a siren going off for nothing. And does running detection on the lock itself (edge) instead of on the backend (cloud) make the siren faster and keep it working when the network is slow or cut?
3. **Security:**
   - *Park validation:* ending a ride requires the bike's GPS to be within a set radius of the scanned spot, and the spot to be empty, so a photographed spot QR cannot end a ride from elsewhere. The radius is chosen from the GPS drift measured in RQ2.
   - *Command channel:* only the backend can send unlock and alarm commands. Each lock has its own broker credentials, topic access rules limit it to its own topics, and traffic uses TLS. Each command is also signed (HMAC with a per-lock key) so the lock rejects anything not from the backend, even if the broker is compromised. The cost of TLS and signing on unlock latency and data is measured (security overhead).

### Objectives

- Build a working scan-to-unlock, ride, scan-to-park flow with a backend and simulated IoT locks.
- Run RQ1 and RQ2 as controlled experiments with repeated runs, and explain the results.
- Show the operator a live map of bikes, rides and alerts.

## Core user flows

### A. Unlock
1. Rider scans the bike's QR code in the app.
2. Backend checks the rider has an active package or enough wallet balance, and the bike is available. The bike is claimed atomically (row lock), so two riders cannot unlock it at once.
3. Backend sends an unlock command to the bike's lock (MQTT or HTTP polling, depending on the experiment mode). Each command carries a unique ID and an expiry time.
4. Lock ignores commands that are expired, already seen, or have an invalid signature; otherwise it opens and acknowledges, and the backend starts the ride and the timer. If no acknowledgement arrives before expiry, the app tells the rider the unlock failed. If the lock opened but its acknowledgement was lost, the lock reports its state when it reconnects and the backend reconciles it (relocks the bike or starts the ride); how often this "ghost unlock" happens is measured.

### B. Ride
1. Lock reports GPS position every few seconds while unlocked.
2. App shows ride time, distance and running cost.

### C. Park and end ride
1. Rider scans the parking-spot QR code.
2. Backend checks the spot is empty in the database and the bike's last GPS fix is within the allowed radius of that spot.
3. If both pass: lock closes, spot is marked occupied, ride ends, fare is charged from the package or wallet.
4. If the spot is occupied or the bike is too far away: ride stays open and the app asks the rider to use another spot.

### D. Theft alert
1. While locked, the lock stays quiet: it sends only a periodic heartbeat, and starts reporting GPS and accelerometer readings when it senses motion (motion-triggered reporting).
2. The detection rule (GPS-only or GPS + accelerometer) decides whether the bike is being moved; separately, a bike that leaves the service-area geofence while locked is always treated as theft. It runs either on the lock (edge mode, default) or on the backend (cloud mode, for comparison).
3. Edge mode: the lock sounds its siren immediately, then sends the alert to the backend (queued and retried if offline). Cloud mode: the backend detects the theft and sends an alarm command to the lock, which then sounds the siren.
4. The alert appears on the operator's map with the bike's live position.
5. The operator can silence the alarm from the dashboard, or it stops automatically after a set time. Until the operator resolves the alert or sends a signed release, the bike stays frozen (no unlock) and reports its position every few seconds. If the rider stays outside the service area during a ride, the lock closes once the bike has stopped, never while it is moving.

## In scope (built for real)

| Area | What gets built |
| --- | --- |
| Rider app (React Native) | Login, QR scan for bike and parking spot, active ride screen (ride state saved locally so it survives an app restart or lost connection, and re-syncs with the backend when back online), ride history, package/wallet balance view |
| Backend (FastAPI) | Auth, bikes, spots, rides, packages and wallet APIs; unlock/lock command service; ride start/end logic |
| Database (PostgreSQL) | Users, bikes, parking spots (empty/occupied), rides, packages, wallet transactions, alerts |
| Lock communication | MQTT via Mosquitto **and** HTTP polling (plus long-polling as a baseline), switchable per bike, so they can be compared. Commands carry an ID and expiry; locks reject stale or duplicate commands |
| Broker security | Per-lock credentials, topic access rules (a lock can only use its own topics), TLS and HMAC-signed commands, each switchable to measure overhead |
| Park validation | Spot-empty check plus GPS geofence check (radius set from measured drift; the position is the lock's last fix, not the rider's phone); row locking so two riders cannot claim the same spot at once |
| Theft detection | Two rules (GPS-only distance threshold, GPS + accelerometer fusion) in a shared Python module that runs either on the lock (edge) or on the backend (cloud). Edge mode sounds the siren locally; cloud mode sends an alarm command. The operator can silence it |
| Lock power modes | Continuous telemetry vs motion-triggered reporting while parked, so data use and radio-on time can be compared |
| Operator dashboard (web, Leaflet) | Live map of bikes, spot status, active rides and theft alerts |
| Experiment tooling | Logging of timestamps and bytes, network-condition scripts, CSV output and plotting scripts |

## Out of scope

- Real payment gateways (PayHere, card payments, bank integration) and refunds
- Real smart-lock hardware or motor control (an ESP32 demo lock is a stretch goal only)
- iOS build and app-store publishing
- Rider identity verification (NIC checks), KYC and deposits
- Bike maintenance, rebalancing between stations, and fleet logistics
- Dynamic pricing, promotions and referral schemes
- Production-grade scaling, load balancing and multi-region deployment
- Offline unlock over Bluetooth (mention as future work)
- Polished UI design beyond a clean, usable interface

## Dummy and simulated flows

These parts are mocked so effort goes into the parts that are assessed. Each one should be named as a limitation in the report.

| Flow | How to fake it | Why it's fine |
| --- | --- | --- |
| Payment | "Buy package" button tops up a wallet or activates a package in the database, no real money | Payment is not assessed; ride charging logic still runs for real |
| Packages | 3 seeded plans, e.g. pay-per-ride, day pass, monthly pass, each with simple rules | Enough to show the unlock eligibility check |
| Smart lock | One Python process per bike: subscribes to MQTT or polls HTTP, prints/logs "unlocked"/"locked", sends acknowledgements, and plays a siren sound on the laptop speaker when an alarm command arrives (an ESP32 with a buzzer if available) | The command path being measured is real; only the motor is missing |
| Bike GPS | Lock simulator replays GPS data taken from public datasets (stationary smartphone GNSS data such as the Mimir static scenario and the stationary canopy datasets) for real drift, with gradual wander and jumps, not uniform random noise. Drift level is also swept synthetically | Real public drift makes RQ2 credible; replay keeps it repeatable; no manual collection needed |
| Accelerometer | Public smartphone accelerometer datasets (e.g. WISDM walking and carrying; Bike&Safe for riding) supply real motion. Quiet-parked, knocked-over and wind/vibration events are synthetic, built from documented noise and impulse models | Real signals for the main theft case; synthetic only where no public data exists |
| Theft scenarios | Labeled by construction: theft = real walking/carrying accelerometer data combined with a GPS track moving away; drift only = real stationary GPS drift with a quiet accelerometer; knock and wind = synthetic events. Ground truth labels are known because the scenarios are composed | Labeled cases let you count false alarms and misses |
| Network conditions | tc/netem inside each lock's Docker container (`cap_add: NET_ADMIN`, since netem is Linux-only and the dev machine is macOS), shaping both directions (egress plus an `ifb` ingress device, or a router container) because the unlock command travels broker → lock. First check that Docker Desktop's kernel supports netem. Profiles: good 4G, weak 3G, lossy rural (delay, bandwidth limit, packet loss), plus an outage profile that drops the link for 10–30 s | Repeatable conditions; outages are where MQTT and polling differ most |
| Parking spots and QR codes | Seeded spots with coordinates around a real area (e.g. a campus); QR codes printed or shown on a second screen | The geofence uses the lock simulator's GPS; the emulator's mock GPS only drives the ride screen |
| Many riders and bikes | Seed 20–50 bikes and a script that fires concurrent unlocks | Shows behavior under load without real users |
| Notifications to operator | Alert shown on dashboard (optionally a push notification) | The detection logic is what's being evaluated |

## Architecture and tech stack

```mermaid
flowchart TB
    App["<b>Rider app</b><br/>React Native<br/>QR scan, ride screen, wallet"]
    Dash["<b>Operator dashboard</b><br/>Leaflet map of bikes,<br/>spots and theft alerts"]
    API["<b>Backend</b><br/>FastAPI<br/>rides, unlock service,<br/>park check, theft rules"]
    DB[("<b>PostgreSQL</b><br/>users, bikes, spots,<br/>rides, wallet, alerts")]
    Broker["<b>Mosquitto broker</b><br/>MQTT"]
    Lock["<b>Simulated smart locks</b><br/>one Python process per bike<br/>replays GPS and motion"]

    App -->|"REST / HTTPS"| API
    Dash -->|"WebSocket"| API
    API -->|"SQL"| DB
    API <-->|"MQTT: commands out,<br/>telemetry in"| Broker
    Broker <-->|"Mode 1: MQTT push<br/>(unlock, alarm, telemetry)"| Lock
    API <-.->|"Mode 2: HTTP polling"| Lock
```

The backend is the hub. A lock talks to it either through the MQTT broker (mode 1, solid lines) or by polling it directly over HTTP (mode 2, dashed line), which is exactly what Experiment 1 compares. The lock links are shaped with tc/netem (good 4G, weak 3G, lossy rural, outage).

| Layer | Choice | Why |
| --- | --- | --- |
| Mobile app | React Native | One codebase, fast QR scanning, works on the Android Emulator |
| Backend | Python FastAPI | Quick to build, async support for many lock connections, same language as the simulators and analysis |
| Database | PostgreSQL (Docker) from the start | Row locking (`SELECT … FOR UPDATE`) stops two riders claiming the same spot; SQLite has no row locks |
| IoT messaging | Mosquitto MQTT with per-lock auth, topic access rules and TLS | Lightweight publish/subscribe designed for constrained devices |
| Lock simulation | Python scripts in Docker containers (ESP32 optional) | Repeatable GPS and theft scenarios; per-container network shaping |
| Dashboard | Web page + Leaflet | Simple live map with no extra license |
| Analysis | tc/netem, Wireshark, pandas, matplotlib | Controlled networks, byte counts, plots |

### Architecture as built (added 2026-12-16)

The diagram above is the plan. This one shows the system as it was built; the plan is kept unchanged for comparison.

```mermaid
flowchart TB
    App["<b>Rider app</b><br/>React Native (Expo)<br/>sign in, scan, ride, park,<br/>service-area map"]
    Ops["<b>Operator page</b> at /ops<br/>Leaflet map, theft alerts,<br/>Silence, Resolve, Release"]
    API["<b>Backend</b><br/>FastAPI<br/>rides, unlock, park check,<br/>alert intake, cloud detector,<br/>signed command outbox"]
    DB[("<b>PostgreSQL</b><br/>users, bikes, spots, rides,<br/>wallet, commands, alerts,<br/>tracking, service area")]
    Broker["<b>Mosquitto broker</b><br/>MQTT, a login per bike,<br/>topic access rules, TLS on 8883"]
    Router["<b>Router container</b><br/>tc/netem: good 4G, weak 3G,<br/>lossy rural, outage"]
    Bike["<b>Simulated bike</b><br/>one Python process per bike<br/>replays GPS and accelerometer,<br/>edge detector, lock, siren"]

    App -->|"REST + JWT"| API
    Ops -->|"REST + JWT, every 3 s"| API
    API -->|"SQL, row locks"| DB
    API <-->|"MQTT"| Broker
    Broker <-->|"Mode 1: MQTT push"| Router
    API <-.->|"Mode 2: HTTP polling<br/>or long-polling"| Router
    Router <--> Bike
```

All of a bike's traffic passes through the router container, where tc/netem applies the network profile. Over MQTT, the backend sends signed commands on `bikes/{id}/cmd`. The bike sends replies on `ack`, theft alerts on `alert` (QoS 1), sensor readings and tracking positions on `telemetry` (QoS 0), and its state on `status`. A polling bike uses the same messages over HTTP, directly with the backend.

What differs from the planned diagram:

- **The operator page asks the backend for updates every 3 s** instead of using a WebSocket. With only a few bikes this is simpler and fast enough.
- **The device is the bike, not only the lock.** The bike carries the lock, the GPS and accelerometer, and the siren. The command that sounds it is `SIREN_ON` (the plan called it the alarm).
- **Network shaping happens in one router container** that all bikes route through, one of the two options in the "Network conditions" row above.
- **Theft detection runs on the bike (edge) or on the backend (cloud).** In cloud mode the bike sends its sensor readings as telemetry, and the backend's detector decides.

## Experiments

Each Experiment 1 latency condition is run at least 100 times (unlock runs are cheap); other conditions 20–30 times. Report median, 95th percentile with bootstrap confidence intervals, and Wilson intervals for success rates, and explain why the results differ.

| | Experiment 1: unlock delivery | Experiment 2: theft detection |
| --- | --- | --- |
| Compared | MQTT push (QoS 0 and 1, persistent session) vs HTTP polling (2 s, 5 s, 30 s and 60 s intervals) and HTTP long-polling; also at equal data use, not only fixed intervals. TLS and HTTP connection reuse are the same for both modes | GPS-only distance rule vs GPS + accelerometer fusion, each across a sweep of thresholds; detection on the lock (edge) vs on the backend (cloud) |
| Varied | Network profile: good 4G, weak 3G, lossy rural, outage; MQTT keepalive | Composed scenarios (theft, drift, knock, vibration, boundary crossing, parked near the boundary), drift level, geofence margin, and network profile (for edge vs cloud) |
| Measured | Unlock latency (scan to lock acknowledgement), success rate, expired/rejected commands, bytes used by the lock, radio-active time as a battery proxy | Detection rate vs false alarm rate curve, time to detect, time from the bike moving to the siren sounding, siren success rate during outages, and telemetry bytes while parked |
| Hypothesis | MQTT gives lower latency and less idle data; polling degrades less predictably on lossy links; MQTT needs reconnect handling to survive outages | Fusion cuts false alarms sharply with similar detection rate and delay; edge detection sounds the siren faster and still works during outages, while cloud detection fails |
| Tools | tc/netem in Docker, backend and lock timestamps, Wireshark for bytes | Composed labeled scenarios from public datasets, replay simulator, Python analysis |

**Battery proxy model:** convert each lock's traffic timeline into radio-on time using the 3G/4G radio state model (RRC), where the radio stays powered for several seconds after every transfer. This explains *why* frequent polling is costly: with a 2 s interval the radio likely never returns to idle, while MQTT only wakes it for keepalives and commands. The 30 s and 60 s intervals show the tradeoff: longer intervals save radio time but add up to one interval of unlock delay, and MQTT is expected to break that tradeoff.

The same model is applied to parked locks to compare continuous telemetry with motion-triggered reporting.

**App-side measurement (the mobile part of Experiment 1):** record the time from the rider scanning the QR code to the app showing "unlocked", under each network profile, using the emulator's network shaping. Also record how the app behaves when the connection drops mid-unlock (timeout, retry, clear failure message, no double unlock on retry). This puts the phone in the results, not only the lock. The Android Emulator's network shaping has no packet loss, so loss is applied on the server side of the app's connection.

**Experiment priority.** Core (must finish): Experiment 1 delivery modes × network profiles including the app-side time; Experiment 2 GPS-only vs fusion with the threshold sweep; edge vs cloud detection under outages; park-validation correctness. Optional (only if the core is done): TLS and signing overhead, motion-triggered reporting comparison.

**Third measure — security overhead (optional):** unlock latency and bytes per unlock with TLS and command signing on vs off, under each network profile.

**Fourth measure — park-validation correctness:** try ending rides from too far away and at occupied spots, including two riders claiming the same spot at once; every invalid attempt should be rejected. Also replay stationary GPS drift data at valid spots and count *false rejections* (valid parks refused because of drift). Report both rates against the chosen radius, measured drift and the distance between neighboring spots.

## Comparison with production platforms

Production bike-share systems handle several problems differently. Each is addressed here, measured, or stated as a limitation and future work.

| Production approach | This project | Treatment |
| --- | --- | --- |
| BLE peer-to-peer unlock as an offline fallback | Unlock needs a cellular round-trip (app → backend → lock) | Limitation and future work. The outage experiment quantifies how often cellular-only unlock fails, which justifies BLE |
| Theft detection and siren on the lock's firmware, triggered by hardware motion interrupts | Detection runs on the lock simulator (edge) by default, with backend (cloud) detection kept as a comparison | Addressed and measured (RQ2 edge vs cloud) |
| Radios kept in deep sleep (LTE-M/NB-IoT with eDRX and PSM), woken by accelerometer interrupts | Motion-triggered reporting while parked; radio-on time estimated with the RRC model | Partly addressed and measured; LTE-M/NB-IoT power modes are not emulated and are stated as a limitation |
| RTK GNSS, station BLE beacons, or ML checks of end-of-ride photos to handle GPS drift | Radius chosen from measured drift; false rejections measured | Addressed by measurement; RTK, beacons and photo checks are future work |
| Secure elements, rolling tokens and signed packets on the lock | TLS, per-lock credentials, topic access rules, command IDs and expiry (replay protection), HMAC-signed commands | Mostly addressed in software; hardware secure elements and key storage are a limitation |

## Known limitations to state in the report

- Locks are simulated. GPS and accelerometer data come from public datasets recorded elsewhere on other devices, not from a lock on a bike in Sri Lanka. Theft scenarios are composed from them, and knock and wind events are synthetic, so detection results may not match real bikes.
- Network conditions are emulated with tc/netem, not real Sri Lankan mobile coverage. Carrier NAT idle timeouts, which can silently drop idle MQTT connections, are not reproduced.
- Battery use is estimated from radio-active time, not measured on hardware; LTE-M/NB-IoT sleep modes (eDRX, PSM) are not emulated.
- Unlock depends on cellular connectivity; there is no BLE offline fallback.
- Per-lock signing keys are stored in software, not in a hardware secure element.
- Payments and packages are mocked.
