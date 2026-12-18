# Theft Detection: Use Cases

> This document walks through the main use cases of the theft detection feature (RQ2 and the service-area geofence): how to run each one, what to look for, and the results Experiment 2 produced. The design is in [theft-detection-plan.md](theft-detection-plan.md), how it was built in [theft-detection-implementation.md](theft-detection-implementation.md), and every check in [theft-detection-test-cases.md](theft-detection-test-cases.md).

## The feature in brief

Every bike watches its own GPS receiver and accelerometer while it is parked.

GPS on its own is unreliable: even a still bike's position wanders by several metres and sometimes jumps 30 m or more. A rule that only looks at distance (**GPS-only**) therefore either raises false alarms or waits until the bike is far away. Our rule, **fusion**, also uses the accelerometer: it acts only once the bike has *felt* sustained motion, like being wheeled or carried. Because the motion proves the bike is really moving, fusion can act on a much smaller distance, so it is both quieter and faster.

The same detector code runs either **on the bike (edge mode)** or **on the backend (cloud mode)**. Edge mode keeps working when the network is down and sends about 25 times less data while the bike is parked; cloud mode needs the network before it can sound the siren.

A **service-area geofence** catches a bike that is towed out of the area. During a ride, leaving the area is handled gently: the bike warns, then chirps, then sounds the siren, and closes the lock only once it has stopped.

Every command to a bike (siren off, release, lock when stopped) is **signed with that bike's own key, allowed only for operators, and recorded in an audit log**.

## Setup

Run these once from the repository root:

```bash
make up migrate seed    # database, broker and network router; tables and seed data
make sim                # backend and the simulated bike B001, in Docker
```

- **Rider app:** sign in as `rider1@example.com` / `rider-pass`.
- **Operator page:** [localhost:8000/ops](http://localhost:8000/ops), signed in as `operator@example.com` / `operator-pass`.
- **The bike's log:** `docker compose --profile app logs -f bike`. Every siren change, decision and alert appears here.
- **Between use cases:** run `make theft-reset`. It closes B001's alerts, ends any test ride and clears the bike's saved state. It is for development only.

## Use case walkthrough

The eight use cases below take about 8 minutes in total. Run them in order.

### 1. The operator page

Sign in at `/ops`. The map shows the service area as a dashed outline and every bike coloured by status. There are no open alerts yet.

### 2. A parked bike is stolen (edge mode)

Run `make sim scenario=theft speed=4`. This replays a recorded theft four times faster than real time.

- **In the bike's log:** a chirp, then `SIREN ON`, then `THEFT decided … 10.0 s after the theft started`, then the alert acknowledged by the backend.
- **On the operator page:** B001 turns red, the alert appears, and the bike's trail grows as it moves.

### 3. A stolen bike cannot be rented

Scan `BIKE-B001` in the rider app. The app shows "This bike is unavailable", because the bike is frozen.

### 4. The operator acts

On the alert card, press **Silence**, then **Resolve**.

- **In the bike's log:** `SIREN OFF (operator)`, then `RELEASED by operator`.
- **On the operator page:** the timeline shows who did what, and B001 turns green again.

### 5. Edge mode during a network outage

Run `make theft-reset`, then `make sim scenario=theft speed=4`, and straight away `make netem p=outage`. After 45 s, run `make netem p=clear`.

The siren sounds even though the bike has no network. The alert reaches the backend once the network is back.

### 6. Cloud mode during a network outage

Repeat use case 5 with `detect=cloud` added to the `make sim` command.

This time there is no siren until the network returns, because the backend cannot hear the bike or send it the siren command. This is the weakness of cloud detection.

### 7. A rider leaves the service area

Run `make theft-reset`, then `make sim scenario=ride_out speed=4`, and unlock `BIKE-B001` in the rider app.

- **In the bike's log:** left the area, then a chirp, then the siren, then `LOCK_WHEN_STOPPED`, then `LOCKED at stop`.
- **In the rider app:** "Your ride was ended", with the fare and an "Under review" note.
- **In the database:** the ride ends with the reason `system_theft` and is flagged for the operator to review.

### 8. Only operators can act

Run `curl -X POST localhost:8000/alerts/1/silence`. With no login it returns 401; with a rider's token it returns 403.

Every command sent to a bike is signed, and the bike refuses a forged release or one that names a different alert (test case TD-67).

To finish, run `make theft-reset` and `make sim`.

## Results to show

| Result | File | What it shows |
| --- | --- | --- |
| **GPS drift**, which sets the margin and parking radius | `experiments/results/exp2/drift.csv` | Six phones over 203 hours. Half of all fixes are within 1.3 m, 95 % within **7.4 m** and 99 % within 14 m. The geofence margin and the parking radius are both set to 15 m, about twice the 95 % figure. |
| **GPS-only vs fusion** | `experiments/results/exp2/tradeoff.png`, `detection.csv` | 40 thefts and 160 harmless scenarios (28 parked hours). GPS-only (25 m, 3 fixes) caught every theft but raised a false alarm on **16.9 %** of the harmless scenarios, and decided in a median of 24.5 s. Fusion caught every theft with **no false alarms**, in a median of **10 s**. |
| **Detection delay** | `experiments/results/exp2/delay.png` | 95 % of fusion decisions came within 14 s, against 32 s for GPS-only. |
| **Geofence margin** | `experiments/results/exp2/geofence_margin.png`, `geofence.csv` | With no margin, 10 % of bikes parked near the boundary raised a false alarm; from **15 m, none did**. All 20 towed bikes were caught. All 20 rides that left the area were warned and locked, and **none was locked while moving**. |
| **Edge vs cloud, live** | `experiments/results/exp2/live_summary.csv`, `live_time_to_siren.png` | 80 runs: carried and towed thefts × edge and cloud × four network profiles, five runs each. **Every theft was detected and every alert stored.** On good 4G, weak 3G and lossy networks, both modes sounded the siren a median of 10–12 s after the theft started. **During an outage, edge mode still sounded it in 10–12 s, in 10 of 10 runs; cloud mode took 47 s and sounded it only after the network returned (0 of 10 during the outage).** In edge mode, the alert reached the database a median of 37–40 s after the decision. |
| **Cost of watching a parked bike** | `experiments/results/exp2/live_idle_bytes.csv` | Edge mode sends **752 bytes a minute** (heartbeats only); cloud mode **18,694 bytes a minute** (heartbeats and the motion stream), about 25 times more. |
| **Failures** | Implementation doc, "Fallback checklist" | With the database or the broker down during a theft, the siren still sounded, and the alert was stored once, 21 s after the decision. |

The live numbers come from the full `make exp2` run on 2026-12-15: 80 theft runs and two 2-minute parked runs. The first full run had exposed a bug. After an outage, the bike could wait forever for a broker confirmation that had been lost, so some alerts never arrived. The bike now waits at most 10 s, then reconnects and resends. The whole live run was repeated after the fix (see test case TD-120).

## Running it again

```bash
make exp2-data        # downloads the GNSS and WISDM data, measures drift, builds 300 scenarios (about 120 MB the first time)
make exp2-offline     # threshold sweep, CSV files and charts (about 1 minute)
make sim
make exp2-smoke       # a short live edge vs cloud run (about 8 minutes)
make exp2             # the full live run (about 2.5 hours)
cd backend && uv run python -m theft_detection.traces   # the detector on built-in traces, with no Docker
```

## Common questions

**Why fusion?** GPS drifts (95 % of fixes within 7.4 m) and sometimes jumps 30 m or more. The accelerometer proves that the bike is really moving, so fusion can act on a smaller distance (10 m) without false alarms, which also makes it faster.

**Why is edge mode the default?** The siren has to sound while the thief is there, and thieves can be in places with a weak signal. Edge mode works with no network and costs less data and battery. Cloud mode is easier to update and audit centrally, but it is measurably slower to sound the siren on a poor network.

**Could someone misuse the siren or the release command?** Every command is signed with the bike's own key and carries an ID and an expiry, so it cannot be forged or replayed. The broker's topic rules stop one bike from publishing as another. Operator actions need the operator role and are recorded in the audit log. And the bike enforces its own siren limits (60 s on, a 30 s cooldown, at most 6 times an hour), which no command can override.

**Why not lock the bike as soon as a rider leaves the area?** Locking a moving wheel could throw the rider off. The bike warns, waits through a grace period, and locks only after it has been standing still for 10 s.

**What happens if the network, database or broker fails?** The bike decides by itself, saves the signed alert to disk and keeps resending it until the backend confirms it. The backend stores each alert once, using the bike's sequence number. All of this was tested live (fallback checks F1 to F6).

## Limitations

- **Simulated bikes.** The bikes run in Docker, the network profiles only approximate real networks, and each live run used one bike.
- **Data sources.** The GPS drift comes from phones, not a receiver mounted on a bike. The motion comes from WISDM, a phone in a pocket, not a bike frame. Knocks, wind, GPS jumps and riding vibration are synthetic. No sensor data was collected by hand.
- **Number of runs.** The live results have five runs for each combination of theft type, mode and network profile. That is enough for the large edge vs cloud differences, but not for fine comparisons between network profiles. Scenario time has 1 s resolution, and cloud mode sends data in one-second batches.
- **Byte counts** leave out MQTT, TCP and TLS overhead.
- **Broker security.** Experiment 2 ran with the broker in its open mode, without per-bike logins or TLS.
- **Cloud detector state** is kept in memory on the backend and lost if the backend restarts.
- **Not built:** rider app warnings before a ride is ended, a ride position stream, the operator page's history and service-area editor, and real hardware. The full list is in the plan, "Designed but not built".
