# Theft Detection: Implementation Stages

Implementation of the theft detection feature: RQ2 and the service-area geofence.
- **Design:** [theft-detection-plan.md](theft-detection-plan.md).
- **Scope:** every subject area in the design works end to end. Sub-features are implemented at the minimum level stated in each stage.
- **Checks:** each stage ends with a check that must pass before the next stage starts.
- **Commits:** one commit per stage.

## Scope

| Area | Implemented as |
| --- | --- |
| Detection rules (GPS-only, fusion, geofence, stopped check) | Full, in one shared module |
| Edge and cloud detection | Full |
| Siren, tracking mode, freeze, signed alerts | Full, on the simulated bike |
| Operator actions (silence, resolve, false alarm, release) | REST endpoints with the operator role, delivered as signed commands |
| Leaving the service area during a ride | Bike side and backend: escalation, lock at the next stop, ride ended by the system. No app warnings |
| Operator dashboard | One Leaflet map page: service area, bikes by status, open alerts |
| Fallbacks | Built into stages 4 to 6; checked manually in stage 9 |
| Experiment 2 | Offline threshold sweep and live edge vs cloud runs under network profiles |

## Existing components reused

- **Signed envelope:** [backend/protocol/envelope.py](../backend/protocol/envelope.py) already defines:
  - down types `SIREN_ON`, `SIREN_OFF`, `LOCK_WHEN_STOPPED`, `RELEASE`, `ALERT_ACK`, `CONFIG_UPDATE`;
  - up types `ALERT`, `ALERT_UPDATE`, `MOTION_TELEMETRY`, `RIDE_TELEMETRY`;
  - `sign`, `verify` and `derive_bike_key`.
- **Message bodies:** [backend/protocol/bodies.py](../backend/protocol/bodies.py) has `AckStatus.REJECTED_FROZEN`, and `StateBody` ignores theft-only fields.
- **Bike simulator:** `Bike.handle_command` in [backend/bike_simulator/bike.py](../backend/bike_simulator/bike.py) checks the signature, duplicates and expiry, saves state to disk, and keeps a `seq` counter. Siren and release commands are handled here.
- **Backend MQTT bridge:** [backend/app/mqtt.py](../backend/app/mqtt.py):
  - `read_message` checks the topic, type and signature using `TOPIC_TYPES`;
  - `Inbox._apply` applies what a bike sends;
  - `dispatch_pending` sends queued commands; its type filter is widened.
- **HTTP polling:** `take_pending` in [backend/app/routers/bikes.py](../backend/app/routers/bikes.py) serves polling bikes; its type filter is widened.
- **Command outbox:** the `commands` table and `add_command` / `build_envelope` in [backend/app/commands.py](../backend/app/commands.py). The table already allows the siren, release and lock-when-stopped command types.
- **Freeze:** `request_unlock` in [backend/app/unlock.py](../backend/app/unlock.py) refuses any bike whose `status != 'available'`, so `status = 'frozen'` blocks renting. The rider app already shows "This bike is unavailable".
- **Broker access rules:** [docker/mosquitto/acl](../docker/mosquitto/acl).
- **Tooling:**
  - make targets `up`, `migrate`, `seed`, `sim`, `bike`, `test` and `netem`;
  - the Experiment 1 runner, [experiments/scripts/exp1_unlock.py](../experiments/scripts/exp1_unlock.py), is the pattern for the Experiment 2 runner.

## Stage 1: Detector module

**Build:**
- **New package** `backend/theft_detection/`:
  - `geo.py`: haversine distance, point in polygon, distance to the boundary.
  - `rules.py`:
    - GPS-only rule: distance from the parked position over *d* for *k* fixes.
    - Fusion rule: 2 s accelerometer windows (std of |a| − g), sustained motion over *T_sustain*, plus distance over *d_fused*.
    - Geofence rule: margin plus *k* consecutive fixes.
    - Stopped check: quiet accelerometer and speed below 1 km/h for 10 s.
  - `detector.py`: `step(state, sample, cfg) -> (state, actions)` with the states PARKED_IDLE, PARKED_MOTION, SIREN, IN_RIDE, RIDE_ESCALATION and LOCK_PENDING.
- **Trace command:** `theft_detection/traces.py` replays a built-in theft trace and a drift-only trace.

**Check:**
- `make test` passes `backend/tests/test_theft_detection.py`.
- `uv run python -m theft_detection.traces` reports theft for the theft trace and nothing for the drift trace.

## Stage 2: Sensor data and offline evaluation

**Build:**
- **Data** (`make exp2-data`, `experiments/scripts/exp2_data.py`):
  - downloads the stationary GNSS dataset (Zenodo record 1312834, CC BY 4.0): 1 Hz `$GPGGA` from six Samsung Galaxy phones at a surveyed point, two sessions, about 200 hours in total;
  - downloads WISDM Activity Recognition v1.1 (20 Hz phone accelerometer); its walking runs stand in for a bike being wheeled or carried;
  - caches both in `experiments/data/exp2/raw/` (git-ignored). A file that downloads too slowly is skipped and reported; running again fetches it.
- **Drift statistics:** distance of every fix from its session's median position (the parked position) and from the surveyed point, as p50, p95, p99 and maximum per phone and session, written to `experiments/results/exp2/drift.csv`. The pooled p95 sets the park radius (`BACKEND_PARK_RADIUS_M`) and is the lower bound for the geofence margin.
- **Drift tracks:** east/north offsets per second for each session in `experiments/data/exp2/drift/` (git-ignored, regenerated by `make exp2-data`). Scenarios add these offsets to a true path, so every scenario carries real GPS noise.
- **Labelled scenarios** in `experiments/data/exp2/scenarios/`: 300 files plus `index.csv` (kind, label, source of each signal, theft start) and `area.json` (a 400 m square test service area).

  | Kind | Count | Label | Motion source |
  | --- | --- | --- | --- |
  | `theft_carry` | 40 | Theft | WISDM walking, wheeled away at 0.8–1.5 m/s |
  | `drift_only` | 40 | Benign | Quiet |
  | `jostle` (moved 2–5 m in the rack) | 30 | Benign | WISDM walking for 5–15 s |
  | `knock` | 30 | Benign | Synthetic: 1–3 bumps of 1–4 s |
  | `wind` | 30 | Benign | Synthetic: steady shaking with gusts |
  | `multipath` (GPS jumps 20–50 m for 5–15 s) | 30 | Benign | Quiet; jump is synthetic |
  | `boundary_parked` (0–30 m inside the boundary) | 40 | Benign | Quiet |
  | `tow_out` (lifted, driven out of the area) | 20 | Theft | WISDM walking for the lift; synthetic vehicle vibration |
  | `ride_exit` (rides out and keeps going, then stops) | 20 | Escalation | Synthetic ride vibration |
  | `ride_inside` (rides along the boundary, 0–25 m inside) | 20 | No warning | Synthetic ride vibration |

- **Offline runner** (`make exp2-offline`, `experiments/scripts/exp2_offline.py`):
  - replays every scenario through the detector; the parked position is the median of the first 10 fixes;
  - sweeps 21 GPS-only settings (distance × consecutive fixes) and 60 fusion settings (motion threshold × sustain time × distance) over the parked scenarios;
  - sweeps the geofence margin (0–30 m) over the boundary, tow-out and ride scenarios;
  - a theft decided before the theft starts counts as a false alarm; siren-seconds per bike per day prices false alarms at 60 s each.
- **Outputs** in `experiments/results/exp2/`: `detection.csv`, `detection_by_kind.csv`, `geofence.csv`, `tradeoff.png` (false alarms vs time to detect), `geofence_margin.png`, `delay.png`.

**Check:**
- `make exp2-data` prints the drift statistics and writes 300 scenarios.
- `make exp2-offline` writes the CSV files and plots.
- At the default thresholds, fusion has fewer false alarms than GPS-only with equal detection, and detects sooner.
- Geofence false alarms on parked bikes reach 0 at a margin of at most twice the p95 drift.
- No `ride_exit` scenario locks while the bike is moving.

## Stage 3: Database and geofence API

**Build:**
- **Models** ([backend/app/models.py](../backend/app/models.py)) and the migration `b1f8115138e4_theft_detection`:
  - `bikes`: status `frozen`; `detection_mode` (`edge` | `cloud`, default `edge`), `detection_rule` (`gps_only` | `fusion`, default `fusion`), `siren_health` (`ok` | `faulty` | `tampered` | `unknown`), `battery_pct`, `last_heartbeat_at`;
  - `users.role` (`rider` | `operator`, default `rider`);
  - `rides.end_reason` (`rider` | `system_theft`) and `rides.flagged_for_review`;
  - new tables:
    - `geofences`: versioned polygon as JSONB `[[lat, lon], ...]`, `margin_m`; a partial unique index allows one active version.
    - `alerts`: type, status (`open`, `silenced`, `resolved`, `false_alarm`), where it was decided (`edge`, `cloud`, `backend`), position. `UNIQUE(bike_id, seq)` makes a resent alert a no-op.
    - `alert_positions`: tracking-mode fixes per alert.
    - `audit_log`: operator actions with reason.
  - Check constraints on existing tables are written by hand in the migration, because autogenerate does not detect them. The downgrade fails without changes if a bike is frozen.
- **Seed** ([backend/app/seed.py](../backend/app/seed.py)): `seed_theft_detection()` adds, if missing, the operator `operator@example.com` / `operator-pass` and service area version 1. The area is the spot grid plus about 150 m on every side, with the north-east corner cut off; the margin is 15 m. `make seed` adds both to a database that was seeded before.
- **API:**
  - `GET /geofences/active` (no login): `{version, name, polygon, margin_m}`; 404 `no_active_geofence` if none is active.
  - `POST /auth/login`: the token carries a `role` claim; `GET /me` returns `role`. The claim is for clients choosing screens; access checks read the role from the database.
  - `require_operator` / `CurrentOperator` in [backend/app/auth.py](../backend/app/auth.py): 403 `operator_only` for any other role.
- **Tests:** [backend/tests/test_geofence.py](../backend/tests/test_geofence.py). The test database port can be set with `TEST_POSTGRES_PORT` (default 5432) for machines where another PostgreSQL uses 5432.

**Check:**
- `make migrate seed` succeeds; `alembic check` reports no differences.
- `curl localhost:8000/geofences/active` returns the polygon.
- `make test` passes (with `TEST_POSTGRES_PORT=5433` if the project database is on 5433).

## Stage 4: Edge detection, siren, alert and freeze

**Build:**
- **Off by default.** A bike runs theft detection only with `BIKE_THEFT=true` or a `BIKE_SCENARIO`. Bikes started without them (Experiment 1) send exactly the same traffic as before.
- **Bike simulator:**
  - **Sensor replay** ([bike_simulator/sensors.py](../backend/bike_simulator/sensors.py)): replays an Experiment 2 scenario file in real time or faster (`BIKE_SCENARIO_SPEED`). The trace is moved so its parked position lands on the bike's own spot (`BIKE_HOME_LAT`/`BIKE_HOME_LON`, default Spot 1). Short names: `theft`, `tow`, `knock`, `wind`, `jump`, `drift`, `ride_out`; any scenario id also works.
  - **Edge detection** ([bike_simulator/theft.py](../backend/bike_simulator/theft.py)): the shared detector runs on every sample, independently of the network connection. The service area comes from `GET /geofences/active` at start-up (retried for 20 s, then the cached copy).
  - **Siren** ([bike_simulator/siren.py](../backend/bike_simulator/siren.py)): chirp and full siren, logged as `SIREN ...`. The bike enforces its own limits: 60 s maximum on-time, 30 s cooldown, 6 starts per hour. A tampered siren never sounds. The siren drains the battery; below 10 % tracking slows to every 30 s.
  - **On theft:** siren on, bike frozen, tracking positions (`ALERT_UPDATE`) every 5 s. A frozen bike acks `UNLOCK` with `rejected_frozen`; `LOCK` still works.
  - **Alerts:** a signed `ALERT` is saved in the bike's state file before it is sent and resent every 5 s until a signed `ALERT_ACK` arrives. A forged or malformed `ALERT_ACK` is ignored. `frozen` and unacknowledged alerts survive a reboot.
  - **Heartbeat:** every 30 s, carrying `siren_health`, `battery_pct` and `frozen`.
- **Transport:**
  - MQTT: `bikes/{id}/alert` (QoS 1) and `bikes/{id}/telemetry` (QoS 0), added to the broker access rules. The backend replies with `ALERT_ACK` on `bikes/{id}/cmd`.
  - HTTP (polling bikes): `POST /bikes/{id}/alerts`; the `ALERT_ACK` comes back in the response.
- **Backend** ([backend/app/alerts.py](../backend/app/alerts.py)):
  - `ALERT`: inserted with `ON CONFLICT (bike_id, seq) DO NOTHING`, so a resend is stored once. For `motion_theft` and `geofence_exit_parked` the bike becomes `frozen` and its spot is released. `ALERT_ACK` is sent only after the commit.
  - `ALERT_UPDATE`: stored in `alert_positions`; updates the bike's last position and the alert's siren state.
  - `STATE`/`HEARTBEAT` with theft fields: updates `siren_health`, `battery_pct`, `last_heartbeat_at`, and closes an open `contact_lost` alert.
  - Sweeper: a parked bike with theft detection and no heartbeat for 120 s raises one `contact_lost` alert.
- **Docker and make:** the image includes `theft_detection`; the bike container mounts the scenarios read-only. `make sim scenario=theft speed=4 rule=fusion` and `make bike id=B001 scenario=theft` start a bike with detection. `make theft-reset` closes B001's alerts, unfreezes it and clears the Docker bike's saved state (development only).

**Check:**
- `make sim scenario=theft speed=4`, then `docker compose --profile app logs -f bike`: `SIREN chirp`, `SIREN ON`, `THEFT decided`, `ALERT ... acknowledged`. An `alerts` row exists and B001 is `frozen`.
- Scanning B001 in the app shows "This bike is unavailable".
- `make theft-reset`, `make sim scenario=theft speed=4`, then at once `make netem p=outage`: the siren sounds and no alert reaches the database. After `make netem p=clear` the alert arrives.

## Stage 5: Operator actions

**Build:**
- **API** ([backend/app/routers/alerts.py](../backend/app/routers/alerts.py)), operator role only (401 without a token, 403 for a rider):

  | Endpoint | Alert becomes | Sent to the bike | Bike status |
  | --- | --- | --- | --- |
  | `GET /alerts?state=open\|all` | – | – | – |
  | `POST /alerts/{id}/silence` | `silenced` | `SIREN_OFF` | stays `frozen`; tracking continues |
  | `POST /alerts/{id}/resolve` | `resolved` | `RELEASE` | `available` once the bike acks the RELEASE |
  | `POST /alerts/{id}/false-alarm` | `false_alarm` | `RELEASE` | as resolve; counted as a false alarm |
  | `POST /alerts/{id}/release` (`{"reason": ...}` required) | `resolved` | `RELEASE`, then `UNLOCK` | `maintenance` (recovery team takes it) |

  A closed alert returns 409 `alert_not_open`; an unknown one 404. Every action writes `audit_log` (operator, action, alert, bike, reason).
- **Commands:** queued through the existing `commands` outbox with a new `commands.alert_id` column (migration `c7d2e4a91b05`). The signed body is `{"alert_id", "ride_id"}`. `dispatch_pending` (MQTT) and `take_pending` (polling) now send every outbox type (`COMMAND_TYPES`). Unacknowledged commands expire after the normal command TTL (30 s); the operator repeats the action if the bike was offline.
- **Bike:** handles `SIREN_OFF`, `SIREN_ON` (still bound by the siren's own limits) and `RELEASE`. RELEASE is accepted only when it is signed and names the alert the bike has open (learned from `ALERT_ACK`); it stops the siren, unfreezes the bike and re-arms detection from the bike's current position.
- **Backend on RELEASE ack:** a `frozen` bike becomes `available`, unless another theft alert on it is still open.
- **Development:** `make theft-reset` also ends any open test ride on B001 (no fare).

**Check:**
- `make sim scenario=theft speed=4`; sign in as `operator@example.com` / `operator-pass`; `GET /alerts` lists the alert.
- Silence: bike log `SIREN OFF (operator)`; the command row is acked `ok`.
- The same call with a rider token returns 403.
- Resolve: bike log `RELEASED by operator`; B001 is `available`; the rider can unlock it again.

## Stage 6: Cloud detection

**Build:**
- **Bike** ([bike_simulator/theft.py](../backend/bike_simulator/theft.py)): with `BIKE_DETECTION_MODE=cloud` (`make sim ... detect=cloud`) the bike does not decide. Once a second it sends the samples gathered since the last batch as a signed `MOTION_TELEMETRY` (`{"rule", "samples": [[t, lat, lon, speed_mps, accel_std], ...]}`): MQTT topic `bikes/{id}/telemetry` at QoS 0, or `POST /bikes/{id}/telemetry` for polling bikes. Batches wait in the bike's outbox while it is disconnected.
- **Backend** ([backend/app/cloud_detection.py](../backend/app/cloud_detection.py)): the `Inbox` feeds each batch to `CloudDetector`, which keeps one detector state per bike (anchored at the bike's parked position) and runs the same `step()` with the same config and service area as the bike. On theft it stores the alert (`decided_on = cloud`, no `seq`), freezes the bike, releases its spot and queues a signed `SIREN_ON` naming the alert. While the alert is open the stream is the tracking trail (a position every 5 s into `alert_positions`). `bikes.detection_mode` becomes `cloud`.
- **Bike on `SIREN_ON`:** sounds the siren (within its own limits), freezes and remembers the alert id, so the operator actions of Stage 5 work unchanged in both modes. In-ride telemetry is ignored by the parked detector.
- **Timing:** both modes log the scenario time of the siren and the delay from the start of the theft: edge `THEFT decided at … s after the theft started`, cloud `THEFT decided by the backend (alert N): siren at … s after the theft started`.
- **Limitation:** the backend's detector state is in memory. After a backend restart a bike's watch starts again from its parked position.

**Check:**
- `make sim scenario=theft speed=4 detect=cloud`: the backend logs `alert N: motion_theft on bike B001 (cloud, fusion)`; the bike logs `SIREN ON (backend)`; the alert row has `decided_on = cloud`.
- The same with `make netem p=outage` straight after: no siren and no alert during the outage. Edge mode (TD-52) sounds the siren during the outage.

## Stage 7: Experiment 2 live runner

**Build:**
- **Runner** ([experiments/scripts/exp2_live.py](../experiments/scripts/exp2_live.py)), on top of the `make sim` stack. For each run it resets B001 (`app.theft_reset`, saved bike state cleared), starts the bike container with one scenario, detection mode (edge or cloud, rule fusion) and network profile, and records one CSV row.
  - The bike feeds the scenario at once up to 15 s before the theft (`BIKE_SCENARIO_SKIP`), then replays it in real time, so network delays are real and runs are short.
  - The profile is applied once the bike is replaying (after it has fetched the service area). `outage` lasts 60 s and the network is then restored; the runner then waits up to 60 s for the alert.
- **Measures per run:** detected; time from theft start to siren (from the bike's `THEFT decided … s after the theft started` line); siren during the outage (outage only); alert stored; alert delay from the bike's decision to the database (edge); payload bytes sent for theft detection by message type (the bike's `TRAFFIC` line, every 5 s).
- **Idle runs:** a parked drift trace for 120 s per mode, recording only bytes: the cost of watching a parked bike.
- **Output:** rows appended to `experiments/data/exp2/live.csv`; `experiments/results/exp2/live_summary.csv`, `live_idle_bytes.csv` and `live_time_to_siren.png` rewritten from all rows.
- **Make targets:** `make exp2-smoke` (1 theft × edge/cloud × good4g/outage, 30 s idle; about 8 min; output under `smoke/`) and `make exp2` (5 carried + 5 towed thefts × edge/cloud × 4 profiles, 120 s idle; about 2.5 h). Both need `make sim` first.
- **Limitations:** one bike container; payload bytes exclude MQTT/TCP/TLS overhead; scenario time resolution is 1 s; the cloud detector batches once a second.

**Check:** `make exp2-smoke` finished and wrote the summary (2026-12-15):

| Mode | Profile | Time to siren | Siren during outage | Alert delay |
| --- | --- | --- | --- | --- |
| edge | good4g | 10.0 s | – | 0.1 s |
| cloud | good4g | 10.0 s | – | – |
| edge | outage | 10.0 s | yes | 39.7 s (queued, sent on reconnect) |
| cloud | outage | 78.0 s | no | – |

Parked cost: edge 752 B/min (heartbeats), cloud 17,800 B/min (heartbeats + motion telemetry).

**Full run** (`make exp2`, 2026-12-15, after the fixes in TD-120): 80 theft runs, all detected, all alerts stored.

| Kind | Mode | Good 4G / weak 3G / lossy | Outage | Siren during outage | Alert delay (outage) |
| --- | --- | --- | --- | --- | --- |
| carried | edge | 10 s | 10 s | 5/5 | 39.7 s |
| carried | cloud | 10 s | 47 s | 0/5 | – |
| towed | edge | 12 s | 12 s | 5/5 | 36.6 s |
| towed | cloud | 12 s | 47 s | 0/5 | – |

Median time to siren; towed runs range 8–21 s. Parked cost: edge 752 B/min, cloud 18,694 B/min.

## Stage 8: Leaving the service area during a ride

**Build:**
- **Always on the bike**, in both detection modes, so a rider is never left to the network. When the lock opens (`UNLOCK`) the detector switches to ride mode and remembers the ride id; when the rider parks it returns to parked watching.
- **Escalation** (shared detector): outside the service area by the margin for 3 fixes → `RIDE left the service area`: a `geofence_exit_ride` alert (does not freeze; the rider app warning is out of scope) → after the 120 s grace (or at once 500 m out) a chirp → 30 s later the siren → lock pending. Returning inside before the siren stops the escalation.
- **Lock at the next stop:** the lock closes only after 10 s with no motion and speed under 1 km/h, never while moving. The bike then freezes and reports its lock closed.
- **Backend** ([backend/app/alerts.py](../backend/app/alerts.py)): when the ride alert's siren update arrives it queues a signed `LOCK_WHEN_STOPPED` (the bike acks it; in cloud deployments this is how the backend would order it). When a bike in a ride reports its lock closed with a ride alert open, the ride is ended with `end_reason = system_theft`, `flagged_for_review = true`, the fare so far is charged and the bike is `frozen` for the operator.
- **Scenarios:** `ride_out` (`ride_exit_001`) and `ride_in` (`ride_inside_001`). Ride traces keep their path relative to the test area they were built in, centred on the service area. The bike waits for a real unlock before replaying them.
- **Not built (scope cut):** ride position telemetry (`RIDE_TELEMETRY`) and rider app warnings.

**Check:** `make theft-reset`, `make sim scenario=ride_out speed=4`, then unlock BIKE-B001 as rider1. The bike log shows, in order: `ride started`, `RIDE left the service area`, `RIDE still outside … chirp`, `RIDE siren`, `LOCK_WHEN_STOPPED … ok`, `RIDE stopped … closing the lock`, `LOCKED at stop`. The ride row is `ended`, `system_theft`, flagged; B001 is `frozen`.

## Stage 9: Operator dashboard and fallback checks

**Build:**
- **Page** ([backend/app/static/ops.html](../backend/app/static/ops.html)) at `localhost:8000/ops`: one static page served by the backend, plain JavaScript and Leaflet (OpenStreetMap tiles). Built from wireframes D0 (sign in), D1 (live map), D2 (alert detail) and D4 (bike health table).
  - Sign in with an operator account (a rider account is refused). The token is kept for the browser tab only.
  - Map: the service area (dashed), bikes coloured by status (green available, blue in ride, red frozen, grey maintenance).
  - Open alerts: bike, type, time, where it was decided, siren, status; Silence, Resolve, False alarm and Release (asks for a reason) call the Stage 5 endpoints.
  - Selecting an alert draws its tracking trail and a timeline (detected, received, each operator action with who and why).
  - Bikes tab: status, siren health, battery, detection mode, last heartbeat.
  - Refreshes every 3 s. If the backend can't be reached it keeps the last data and shows a banner with its time.
- **API:** `GET /ops/state` (operator): service area, bikes, open alerts. `GET /alerts/{id}` (operator): alert, trail, audit timeline.
- **Not built (scope cut):** wireframes D3, D5, D6 (alert history filters, ride alert detail, service area editor) and the scenario buttons; scenarios are started with `make sim scenario=...`.

**Check:**
- Sign in at `localhost:8000/ops`, run `make sim scenario=theft speed=4`: within a few seconds B001 turns red and the alert appears; the trail grows; Silence and Resolve change the card and the bike.
- Fallback checklist below, each item run once.

### Fallback checklist

| # | Failure | How to cause it | Expected | Result |
| --- | --- | --- | --- | --- |
| F1 | Network cut during a theft (edge) | `make sim scenario=theft speed=4`; `make netem p=outage`; later `make netem p=clear` | Siren during the outage; alert saved on the bike, delivered on reconnect | Pass 2026-12-15 (TD-52, TD-81) |
| F2 | Network cut during a theft (cloud) | As F1 with `detect=cloud` | No siren until the network returns: the measured weakness of cloud mode | Pass 2026-12-15 (TD-71, TD-82) |
| F3 | Database down during a theft | `make sim scenario=theft speed=4`; at once `docker compose stop postgres`; after 30 s `docker compose start postgres` | Siren sounds; the alert is not acknowledged, so the bike resends it every 5 s; it is stored once the database is back | see test cases TD-100 |
| F4 | Broker down during a theft | As F3 with `docker compose stop mosquitto` | Siren sounds; the alert stays queued on the bike and is delivered when the broker is back | Pass 2026-12-15 (siren on; delivered 21 s after the decision) |
| F5 | Backend unreachable from the dashboard | `docker compose stop backend` with `/ops` open | Banner "Backend unreachable … showing data from …"; recovers when started again | To check in a browser (TD-103) |
| F6 | Bike reboots after a theft | `docker compose --profile app restart bike` while frozen | Still frozen; an unacknowledged alert is resent; no second alert | Pass 2026-12-15 (TD-57) |

## Interface with the unlock feature

- **Files changed** (additions only): `mqtt.py`, `routers/bikes.py`, `models.py`, the broker access rules and `bike.py`.
- **Park radius:** the drift p95 from stage 2 sets `BACKEND_PARK_RADIUS_M`.
- **Rentals:** a frozen bike is refused by the existing unlock check.
