# Theft Detection: Implementation

> **Status: all nine stages built and checked (2026-12-15).** This document records how the theft detection feature was built, one stage at a time, and the check that each stage had to pass before the next one started. The design behind it is in [theft-detection-plan.md](theft-detection-plan.md); every check is listed as a test case in [theft-detection-test-cases.md](theft-detection-test-cases.md).

## Overview

The feature was built in nine stages, one commit each, so that every stage could be tested on its own:

| Stage | What it adds | What it proves |
| --- | --- | --- |
| 1 | The shared detector module | The three rules give the right answer on known traces. |
| 2 | Public sensor data and the offline experiment | Fusion beats GPS-only on real drift data; the margin and parking radius are set from measured drift. |
| 3 | Database tables, the service area and operator roles | The data model and the service-area API work. |
| 4 | Edge detection on the simulated bike, with the siren, alert and freeze | A bike protects itself, even with no network. |
| 5 | Operator actions | Only operators can silence, resolve or release, and the bike obeys only signed commands. |
| 6 | Cloud detection | The same detector works on the backend, and its weakness during outages shows. |
| 7 | The live experiment runner | Edge vs cloud is measured under every network profile. |
| 8 | Leaving the service area during a ride | The bike escalates gently and never locks while moving. |
| 9 | The operator page and fallback checks | The operator sees alerts live, and each failure is handled as designed. |

**How much of each area was built.** The goal was that every subject area in the design works end to end, with each sub-feature built to the minimum level needed to show and measure it.

| Area | Built as |
| --- | --- |
| Detection rules (GPS-only, fusion, geofence, stopped check) | In full, in one shared module. |
| Edge and cloud detection | In full. |
| Siren, tracking mode, freeze and signed alerts | In full, on the simulated bike. |
| Operator actions | REST endpoints for operators only, delivered to the bike as signed commands. |
| Leaving the service area during a ride | On the bike and the backend: escalation, lock at next stop and the ride ended by the system. The rider app shows the ended ride but gives no warnings before it. |
| Operator page | One Leaflet map page with the service area, bikes, open alerts, actions and bike health. |
| Failures and fallbacks | Built into Stages 4 to 6 and checked by hand in Stage 9. |
| Experiment 2 | An offline threshold sweep, and live edge vs cloud runs under four network profiles. |

**What already existed and was reused.** The unlock feature had already built much of what theft detection needed, so this feature extends it rather than duplicating it:

- **The signed envelope** ([backend/protocol/envelope.py](../backend/protocol/envelope.py)) already defined the theft message types (`SIREN_ON`, `SIREN_OFF`, `LOCK_WHEN_STOPPED`, `RELEASE`, `ALERT_ACK`, `ALERT`, `ALERT_UPDATE`, `MOTION_TELEMETRY`) and the signing functions, and its message bodies already included the `rejected_frozen` reply.
- **The bike simulator** ([backend/bike_simulator/bike.py](../backend/bike_simulator/bike.py)) already checked each command's signature, expiry and ID, saved its state to disk and numbered its messages. The theft commands were added to it.
- **The backend's MQTT bridge** ([backend/app/mqtt.py](../backend/app/mqtt.py)) and **HTTP polling endpoint** ([backend/app/routers/bikes.py](../backend/app/routers/bikes.py)) already received bike messages and delivered queued commands. They were widened to carry theft messages and commands.
- **The command outbox** ([backend/app/commands.py](../backend/app/commands.py)) already allowed the theft command types.
- **The unlock check** ([backend/app/unlock.py](../backend/app/unlock.py)) already refused any bike that is not `available`, so a `frozen` bike cannot be rented, and the rider app already showed "This bike is unavailable".
- **The broker's topic rules** ([docker/mosquitto/acl](../docker/mosquitto/acl)) gained the two theft topics.
- **The tooling:** the `make` targets for the Docker stack, the network profiles, and the Experiment 1 runner, which served as the pattern for the Experiment 2 runner.

## Stage 1: The detector module

### What was built

A new Python package, `backend/theft_detection/`, with no network, database or file access of its own:

- **`geo.py`** measures distances (haversine), checks whether a point is inside a polygon and measures the distance to the boundary.
- **`rules.py`** turns raw accelerometer readings into 2-second windows and holds the individual rules:
  - GPS-only: more than *d* metres from the parked position for *k* fixes in a row;
  - fusion: sustained motion, then more than a smaller distance for *k* fixes, or motion that lasts long enough on its own;
  - geofence: outside the boundary by the margin for *k* fixes in a row;
  - stopped check: a quiet accelerometer and a speed below 1 km/h for 10 s.
- **`detector.py`** holds the step function, `step(state, sample, config) → (new state, actions)`, and the six states: `PARKED_IDLE`, `PARKED_MOTION`, `SIREN`, `IN_RIDE`, `RIDE_ESCALATION` and `LOCK_PENDING`.
- **`traces.py`** replays five built-in traces (a theft, drift only, a GPS jump, a knock and wind) through both rules and prints a table of the results.

### How it was checked

- 27 automated tests in `backend/tests/test_theft_detection.py` pass.
- `uv run python -m theft_detection.traces` (from `backend/`) reports the theft under both rules and nothing for drift, knock or wind. Only GPS-only raises a false alarm on the GPS jump, and fusion detects the theft 17 s earlier.

## Stage 2: Sensor data and the offline experiment

### What was built

**Downloading the data** (`make exp2-data`, script `experiments/scripts/exp2_data.py`):

- The stationary GNSS dataset from Zenodo (record 1312834, CC BY 4.0): positions once a second from six Samsung Galaxy phones at a surveyed point, in two sessions, about 203 hours in total.
- WISDM Activity Recognition v1.1: a phone accelerometer at 20 Hz. Its walking recordings stand in for a bike being wheeled or carried.
- Both are cached in `experiments/data/exp2/raw/`, which git ignores. A file that downloads too slowly is skipped and reported; running the command again fetches it.

**Measuring GPS drift.** For every fix, the script measures the distance from that session's median position (where the bike "is parked") and from the surveyed point. It writes the 50th, 95th and 99th percentiles and the maximum, per phone and session and for everything together, to `experiments/results/exp2/drift.csv`.

- Result: half of all fixes are within **1.3 m**, 95 % within **7.4 m** and 99 % within **14 m**.
- The 95th percentile sets the unlock feature's parking radius and is the starting point for the geofence margin. Both were set to **15 m**, about twice that value.

**Drift tracks.** The east and north offsets of every fix, per session, are saved in `experiments/data/exp2/drift/` (git-ignored; `make exp2-data` rebuilds them). Every scenario adds these offsets to its true path, so every scenario carries real GPS noise.

**Labelled scenarios.** 300 scenario files in `experiments/data/exp2/scenarios/`, plus `index.csv` (the type, label, data sources and theft start time of each) and `area.json` (a 400 m square test service area).

| Type | Count | Label | Motion comes from |
| --- | --- | --- | --- |
| `theft_carry` | 40 | Theft | WISDM walking; the bike is wheeled away at 0.8–1.5 m/s |
| `drift_only` | 40 | Benign | Nothing; the bike is still |
| `jostle` (moved 2–5 m in the rack) | 30 | Benign | WISDM walking for 5–15 s |
| `knock` | 30 | Benign | Synthetic: one to three bumps of 1–4 s |
| `wind` | 30 | Benign | Synthetic: steady shaking with gusts |
| `multipath` (GPS jumps 20–50 m for 5–15 s) | 30 | Benign | Nothing; the jump is synthetic |
| `boundary_parked` (parked 0–30 m inside the boundary) | 40 | Benign | Nothing |
| `tow_out` (lifted and driven out of the area) | 20 | Theft | WISDM walking for the lift, then synthetic vehicle vibration |
| `ride_exit` (rides out, keeps going, then stops) | 20 | Escalation | Synthetic riding vibration |
| `ride_inside` (rides 0–25 m inside the boundary) | 20 | No warning | Synthetic riding vibration |

**The offline runner** (`make exp2-offline`, script `experiments/scripts/exp2_offline.py`) replays every scenario through the detector:

- The parked position is the median of the first 10 fixes.
- It tries 21 GPS-only settings (distance × fixes in a row) and 60 fusion settings (motion threshold × sustain time × distance) on the parked scenarios.
- It tries geofence margins from 0 to 30 m on the boundary, tow-out and ride scenarios.
- A theft decided before the theft really started counts as a false alarm. To turn false alarms into a physical cost, it also reports siren-seconds per bike per day, counting 60 s of siren for each false alarm.

It writes `detection.csv`, `detection_by_kind.csv`, `geofence.csv` and three charts to `experiments/results/exp2/`: `tradeoff.png` (false alarms against time to detect), `geofence_margin.png` and `delay.png`.

### How it was checked

- `make exp2-data` printed the drift statistics and wrote 300 scenarios.
- `make exp2-offline` wrote the CSV files and charts.
- At the default thresholds, both rules detected all 40 thefts. Fusion raised no false alarms against GPS-only's 27 of 160, and decided sooner (median 10 s against 24.5 s).
- Geofence false alarms on parked bikes fell to 0 at a 15 m margin, about twice the 95th-percentile drift.
- No ride that left the area locked while moving.

The original plan expected fusion to have fewer false alarms than GPS-only on knocks and wind. In fact neither rule raised any there: GPS-only ignores shaking altogether. Fusion's advantage comes from ignoring GPS jumps, so the check was changed to test that.

## Stage 3: Database, service area and roles

### What was built

**Tables** ([backend/app/models.py](../backend/app/models.py), migration `b1f8115138e4_theft_detection`):

- `bikes` gains the status `frozen`, and the columns `detection_mode` (`edge` or `cloud`, default `edge`), `detection_rule` (`gps_only` or `fusion`, default `fusion`), `siren_health` (`ok`, `faulty`, `tampered` or `unknown`), `battery_pct` and `last_heartbeat_at`.
- `users` gains `role` (`rider` or `operator`, default `rider`).
- `rides` gains `end_reason` (`system_theft` when the system ended the ride; empty when the rider parked) and `flagged_for_review`.
- New tables:
  - `geofences`: the service area as a list of `[lat, lon]` points, with a version and a margin. Only one version can be active at a time.
  - `alerts`: the type, status (`open`, `silenced`, `resolved` or `false_alarm`), where it was decided (`edge`, `cloud` or `backend`) and the position. A unique constraint on (bike, sequence number) makes a resent alert harmless.
  - `alert_positions`: tracking positions for each alert.
  - `audit_log`: operator actions with their reason.
- The check constraints on existing tables had to be written by hand in the migration, because Alembic does not detect them. The downgrade refuses to run while any bike is frozen, rather than losing data.

**Seed data** ([backend/app/seed.py](../backend/app/seed.py)). `seed_theft_detection()` adds, if they are missing, the operator account `operator@example.com` / `operator-pass` and version 1 of the service area. The area covers the grid of parking spots plus about 150 m on every side, with the north-east corner cut off so it is not a plain rectangle; the margin is 15 m. Running `make seed` on a database that was seeded earlier adds both.

**API:**

- `GET /geofences/active` needs no login and returns `{version, name, polygon, margin_m}`, or 404 `no_active_geofence`.
- `POST /auth/login` now puts a `role` in the token, and `GET /me` returns it. The token's role only helps clients choose what to show; the backend always checks the role in the database.
- `require_operator` ([backend/app/auth.py](../backend/app/auth.py)) returns 403 `operator_only` for anyone who is not an operator.

**Tests:** [backend/tests/test_geofence.py](../backend/tests/test_geofence.py). The test database port can be set with `TEST_POSTGRES_PORT` (default 5432), for machines where another PostgreSQL already uses 5432.

### How it was checked

- `make migrate seed` succeeded, and `alembic check` found no differences between the models and the database.
- `curl localhost:8000/geofences/active` returned the service area.
- The full test suite passed (189 tests at the time).

## Stage 4: Edge detection, siren, alert and freeze

### What was built

**Off by default.** A bike runs theft detection only when it is started with `BIKE_THEFT=true` or a `BIKE_SCENARIO`. Bikes started without them, as in Experiment 1, send exactly the same traffic as before.

**On the bike:**

- **Sensor replay** ([bike_simulator/sensors.py](../backend/bike_simulator/sensors.py)) plays an Experiment 2 scenario in real time, or faster with `BIKE_SCENARIO_SPEED`. The trace is shifted so that its parked position lands on the bike's own spot (`BIKE_HOME_LAT` and `BIKE_HOME_LON`, default Spot 1). Short names are available: `theft`, `tow`, `knock`, `wind`, `jump`, `drift` and `ride_out`; any scenario ID also works.
- **Edge detection** ([bike_simulator/theft.py](../backend/bike_simulator/theft.py)) runs the shared detector on every sample, whether or not the bike is connected. The bike fetches the service area from `GET /geofences/active` at start-up, retries for 20 s, and otherwise uses its saved copy.
- **The siren** ([bike_simulator/siren.py](../backend/bike_simulator/siren.py)) can chirp or sound in full, and logs each change as `SIREN …`. It enforces its own limits: 60 s at most, a 30 s cooldown and at most 6 starts an hour. A tampered siren never sounds. Sounding drains the battery, and below 10 % tracking slows to every 30 s.
- **When a theft is decided,** the siren sounds, the bike freezes and it sends a tracking position (`ALERT_UPDATE`) every 5 s. A frozen bike answers `UNLOCK` with `rejected_frozen`; `LOCK` still works.
- **The alert.** The signed `ALERT` is written to the bike's state file before it is sent, and is resent every 5 s until a signed `ALERT_ACK` comes back. A forged or malformed `ALERT_ACK` is ignored. The frozen flag and any unconfirmed alerts survive a reboot.
- **The heartbeat** goes out every 30 s with the siren's health, the battery level and the frozen flag.

**Between the bike and the backend:**

- Over MQTT, alerts use `bikes/{id}/alert` (QoS 1) and telemetry uses `bikes/{id}/telemetry` (QoS 0); both were added to the broker's topic rules. The backend replies with `ALERT_ACK` on `bikes/{id}/cmd`.
- Polling bikes send alerts to `POST /bikes/{id}/alerts`, and the `ALERT_ACK` comes back in the response.

**On the backend** ([backend/app/alerts.py](../backend/app/alerts.py)):

- An `ALERT` is inserted with `ON CONFLICT (bike_id, seq) DO NOTHING`, so a resent alert is stored only once. For a parked theft (`motion_theft` or `geofence_exit_parked`), the bike becomes `frozen` and its parking spot is freed. The `ALERT_ACK` is sent only after the database write has committed.
- An `ALERT_UPDATE` adds a position to `alert_positions`, and updates the bike's last position and the alert's siren state.
- A heartbeat updates the bike's siren health, battery and last heartbeat time, and closes any open `contact_lost` alert.
- A background sweeper raises one `contact_lost` alert for any parked bike with theft detection that has sent no heartbeat for 120 s.

**Docker and `make`.** The backend image includes the `theft_detection` package, and the bike container mounts the scenarios read-only.

- `make sim scenario=theft speed=4 rule=fusion` and `make bike id=B001 scenario=theft` start a bike with detection on.
- `make theft-reset` closes B001's alerts, unfreezes it and clears the Docker bike's saved state. It is for development only.

### How it was checked

- After `make sim scenario=theft speed=4`, the bike log (`docker compose --profile app logs -f bike`) showed, in order: `SIREN chirp`, `SIREN ON`, `THEFT decided`, and the alert acknowledged. An `alerts` row existed and B001 was `frozen`.
- Scanning B001 in the rider app showed "This bike is unavailable".
- With `make netem p=outage` started straight after the theft, the siren still sounded and no alert reached the database. After `make netem p=clear`, the alert arrived.

## Stage 5: Operator actions

### What was built

**API** ([backend/app/routers/alerts.py](../backend/app/routers/alerts.py)). Every endpoint needs an operator: without a token it returns 401, and with a rider's token 403.

| Endpoint | The alert becomes | Sent to the bike | The bike becomes |
| --- | --- | --- | --- |
| `GET /alerts?state=open` or `all` | – | – | – |
| `POST /alerts/{id}/silence` | `silenced` | `SIREN_OFF` | Still `frozen`; tracking continues. |
| `POST /alerts/{id}/resolve` | `resolved` | `RELEASE` | `available`, once the bike confirms the release. |
| `POST /alerts/{id}/false-alarm` | `false_alarm` | `RELEASE` | As for resolve, but counted as a false alarm. |
| `POST /alerts/{id}/release` with `{"reason": …}` | `resolved` | `RELEASE`, then `UNLOCK` | `maintenance`, so a recovery team can take it. |

Acting on an alert that is already closed returns 409 `alert_not_open`; an unknown alert returns 404. Every action writes a row to `audit_log` with the operator, the action, the alert, the bike and the reason.

**Commands.** Operator commands go through the unlock feature's `commands` outbox, with a new `alert_id` column (migration `c7d2e4a91b05`). The signed body is `{"alert_id", "ride_id"}`. The MQTT dispatcher and the polling endpoint now deliver every command type in the outbox. A command that is not confirmed expires after the normal 30 s; if the bike was offline, the operator repeats the action.

**On the bike.** It handles `SIREN_OFF`, `SIREN_ON` (still within the siren's limits) and `RELEASE`. A `RELEASE` is accepted only when it is signed and names the alert the bike has open, which the bike learned from the `ALERT_ACK`. It stops the siren, unfreezes the bike and starts watching again from wherever the bike now stands.

**On the backend.** When the bike confirms a `RELEASE`, a `frozen` bike becomes `available`, unless another theft alert on it is still open.

`make theft-reset` also ends any open test ride on B001, with no fare.

### How it was checked

- After `make sim scenario=theft speed=4`, signing in as the operator and calling `GET /alerts` listed the alert.
- Silence: the bike log showed `SIREN OFF (operator)`, and the command was confirmed `ok`.
- The same call with a rider's token returned 403.
- Resolve: the bike log showed `RELEASED by operator`, B001 became `available` and the rider could unlock it again.

## Stage 6: Cloud detection

### What was built

**On the bike** ([bike_simulator/theft.py](../backend/bike_simulator/theft.py)). With `BIKE_DETECTION_MODE=cloud` (or `make sim … detect=cloud`), the bike does not decide for itself. Once a second it sends the samples gathered since the last batch as a signed `MOTION_TELEMETRY` message, with the body `{"rule", "samples": [[t, lat, lon, speed, accelerometer spread], …]}`. MQTT bikes use `bikes/{id}/telemetry` at QoS 0; polling bikes use `POST /bikes/{id}/telemetry`. While the bike is disconnected, the batches wait in its outbox.

**On the backend** ([backend/app/cloud_detection.py](../backend/app/cloud_detection.py)). Each batch goes to `CloudDetector`, which keeps one detector state per bike, starting from the bike's parked position, and runs the same `step()` with the same settings and service area as the bike would. When it decides theft, it stores the alert (decided `cloud`, with no sequence number), freezes the bike, frees its spot and queues a signed `SIREN_ON` naming the alert. While the alert is open, the stream also provides the tracking trail, one position every 5 s.

**The bike's response to `SIREN_ON`.** It sounds the siren (within its limits), freezes and remembers the alert, so the operator actions of Stage 5 work the same way in both modes. Telemetry from a bike in a ride is ignored by the parked detector.

**Timing.** Both modes log when the siren sounded and how long after the theft started:

- edge: `THEFT decided at … s after the theft started`;
- cloud: `THEFT decided by the backend (alert N): siren at … s after the theft started`.

**Limitation.** The backend keeps its detector state in memory. After a backend restart, each bike's watch starts again from its parked position.

### How it was checked

- `make sim scenario=theft speed=4 detect=cloud`: the backend logged `alert N: motion_theft on bike B001 (cloud, fusion)`, the bike logged `SIREN ON (backend)` and the alert was recorded as decided `cloud`.
- With `make netem p=outage` started straight after, there was no siren and no alert during the outage. In edge mode, the siren had sounded during the outage (Stage 4).

## Stage 7: The live experiment runner

### What was built

**The runner** ([experiments/scripts/exp2_live.py](../experiments/scripts/exp2_live.py)) works on top of the `make sim` stack. For each run it resets B001 and clears its saved state, starts the bike container with one scenario, one detection mode (edge or cloud, always with the fusion rule) and one network profile, and writes one row of results.

- To keep runs short, the bike feeds the scenario instantly up to 15 s before the theft starts (`BIKE_SCENARIO_SKIP`), then plays the rest in real time, so network delays are real.
- The network profile is applied once the bike is replaying, after it has fetched the service area. The `outage` profile lasts 60 s, after which the network is restored and the runner waits up to 180 s for the alert.
- Scenarios that cross the boundary (the towed thefts) are placed so that the bike starts at the same distance inside the boundary as in the scenario's design.

**What each run measures:**

- whether the theft was detected;
- the time from the start of the theft to the siren;
- whether the siren sounded during the outage (outage runs only);
- whether the alert reached the database;
- in edge mode, the delay from the bike's decision to the database;
- the bytes the bike sent for theft detection, by message type.

**Parked runs.** Each mode also watches a parked, still bike for 120 s, recording only the bytes sent. This is the cost of watching a parked bike.

**Output.** Each run adds a row to `experiments/data/exp2/live.csv`. The summaries `live_summary.csv` and `live_idle_bytes.csv` and the chart `live_time_to_siren.png` in `experiments/results/exp2/` are rebuilt from all rows.

**`make` targets** (both need `make sim` first):

- `make exp2-smoke`: one theft × edge and cloud × good 4G and outage, plus 30 s parked runs. About 8 minutes; its output goes under `smoke/`.
- `make exp2`: five carried and five towed thefts × edge and cloud × four network profiles, plus 120 s parked runs. About 2.5 hours.

**Limitations.** One bike container at a time; the byte counts leave out MQTT, TCP and TLS overhead; scenario time has 1 s resolution; and the cloud detector receives data in one-second batches.

### How it was checked

`make exp2-smoke` finished and wrote its summary. Then the full `make exp2` was run (2026-12-15), after the delivery fix described in test case TD-120. All 80 thefts were detected and every alert reached the database.

| Theft | Mode | Good 4G, weak 3G, lossy | Outage | Siren during the outage | Alert delay in the outage |
| --- | --- | --- | --- | --- | --- |
| Carried | Edge | 10 s | 10 s | 5 of 5 | 39.7 s |
| Carried | Cloud | 10 s | 47 s | 0 of 5 | – |
| Towed | Edge | 12 s | 12 s | 5 of 5 | 36.6 s |
| Towed | Cloud | 12 s | 47 s | 0 of 5 | – |

Times are medians from the start of the theft to the siren; towed runs ranged from 8 to 21 s. While parked, edge mode sent **752 bytes a minute** (heartbeats only) and cloud mode **18,694 bytes a minute** (heartbeats and the motion stream), about 25 times more.

## Stage 8: Leaving the service area during a ride

### What was built

**Always on the bike.** The ride check runs on the bike in both detection modes, so a rider's safety never depends on the network. When the lock opens for a ride, the detector switches to ride mode and remembers the ride; when the rider parks, it goes back to watching a parked bike.

**The escalation**, in the shared detector:

1. The bike is outside the service area, beyond the margin, for 3 fixes in a row. It logs `RIDE left the service area` and raises a `geofence_exit_ride` alert. The bike does not freeze.
2. After the 120 s grace period (or at once if it is 500 m outside), it chirps.
3. 30 s later it sounds the full siren and waits to lock.
4. If the rider comes back inside before the siren, the escalation stops.

**Lock at next stop.** The lock closes only after 10 s with no motion and a speed under 1 km/h, never while the bike is moving. The bike then freezes and reports its lock closed.

**On the backend** ([backend/app/alerts.py](../backend/app/alerts.py)). When the ride alert's siren update arrives, the backend queues a signed `LOCK_WHEN_STOPPED`; the bike confirms it. (In a deployment where the backend leads, this is how it would order the lock.) When a bike in a ride reports its lock closed while a ride alert is open, the backend ends the ride with `end_reason = system_theft` and `flagged_for_review = true`, charges the fare so far and leaves the bike `frozen` for the operator.

**Rider app.** `GET /rides/{id}` returns a rider's own ride with `end_reason` and `flagged_for_review`. While a ride is open, the ride screen checks every 5 s; if the system has ended the ride, it opens the "Your ride was ended" screen with the ride number, end time, fare and an "Under review" note. The home screen also shows the service area on a map.

**Scenarios.** `ride_out` (`ride_exit_001`) and `ride_in` (`ride_inside_001`). Ride traces keep their path relative to the test area they were built in, centred on the service area. The bike waits for a real unlock before replaying them.

**Not built.** The ride position stream (`RIDE_TELEMETRY`) and rider app warnings before the ride is ended.

### How it was checked

After `make theft-reset` and `make sim scenario=ride_out speed=4`, rider1 unlocked BIKE-B001. The bike log showed, in order: `ride started`, `RIDE left the service area`, `RIDE still outside … chirp`, `RIDE siren`, `LOCK_WHEN_STOPPED … ok`, `RIDE stopped … closing the lock` and `LOCKED at stop`. The ride ended with `system_theft` and was flagged, B001 was `frozen`, and the rider app showed "Your ride was ended".

## Stage 9: The operator page and fallback checks

### What was built

**The page** ([backend/app/static/ops.html](../backend/app/static/ops.html)) at `localhost:8000/ops`. It is one static page served by the backend, written in plain JavaScript with Leaflet and OpenStreetMap tiles, and built from wireframes D0 (sign in), D1 (live map), D2 (alert detail) and D4 (bike health).

- **Sign in** with an operator account; a rider account is refused. The login is kept for the browser tab only.
- **Map:** the service area (dashed) and the bikes, coloured by status: green available, blue in a ride, red frozen, grey in maintenance.
- **Open alerts:** bike, type, time, where it was decided, siren and status, with the buttons Silence, Resolve, False alarm and Release (which asks for a reason). Each calls the Stage 5 endpoints.
- **Alert detail:** selecting an alert draws its tracking trail and a timeline: detected, received, and each operator action with who and why.
- **Bikes tab:** status, siren health, battery, detection mode and last heartbeat.
- **Refresh:** every 3 s. If the backend cannot be reached, the page keeps the last data and shows a banner with its time.

**API.** `GET /ops/state` returns the service area, bikes and open alerts; `GET /alerts/{id}` returns one alert with its trail and audit timeline. Both are for operators only.

**Not built:** wireframes D3, D5 and D6 (alert history filters, ride alert detail and a service-area editor), and buttons to start scenarios. Scenarios are started with `make sim scenario=…`.

### How it was checked

- With the page open, `make sim scenario=theft speed=4` turned B001 red and showed the alert within a few seconds; the trail grew; Silence and Resolve changed the card and the bike. (Run in a headless Chromium browser.)
- This browser check found a real bug: the page asked `/auth/me` for the user's role, which does not exist, so every account, the operator included, was refused. It was fixed to `/me` and a test was added.
- Each fallback in the checklist below was run once.

### Fallback checklist

| # | Failure | How to cause it | What should happen | Result |
| --- | --- | --- | --- | --- |
| F1 | The network is cut during a theft (edge) | `make sim scenario=theft speed=4`, then `make netem p=outage`, later `make netem p=clear` | The siren sounds during the outage; the alert is saved on the bike and delivered when the network returns. | Pass 2026-12-15 (TD-52, TD-81) |
| F2 | The network is cut during a theft (cloud) | As F1, with `detect=cloud` | No siren until the network returns. This is the measured weakness of cloud mode. | Pass 2026-12-15 (TD-71, TD-82) |
| F3 | The database is down during a theft | `make sim scenario=theft speed=4`, then at once `docker compose stop postgres`, and after 30–40 s `docker compose start postgres` | The siren sounds. The alert is not confirmed, so the bike resends it every 5 s, and it is stored once the database is back. | Pass 2026-12-15 (TD-104: stored 21 s after the decision) |
| F4 | The broker is down during a theft | As F3, with `docker compose stop mosquitto` | The siren sounds. The alert waits on the bike and is delivered when the broker is back. | Pass 2026-12-15 (TD-105: 21 s) |
| F5 | The operator page loses the backend | `docker compose stop backend` with `/ops` open, then `start` | A "Backend unreachable … showing data from …" banner, which clears when the backend is back. | Pass 2026-12-15 (TD-103) |
| F6 | The bike reboots after a theft | `docker compose --profile app restart bike` while the bike is frozen | Still frozen; an unconfirmed alert is resent; no second alert. | Pass 2026-12-15 (TD-57) |

## Interface with the unlock feature

- **Shared files.** Theft detection added code to several of the unlock feature's files and rewrote a few of its lines where that was needed. Every change is listed in [theft-detection-handover.md](theft-detection-handover.md).
- **Parking radius.** The measured drift from Stage 2 sets `BACKEND_PARK_RADIUS_M` to 15 m.
- **Rentals.** A frozen bike is refused by the existing unlock check, with no change to it.
