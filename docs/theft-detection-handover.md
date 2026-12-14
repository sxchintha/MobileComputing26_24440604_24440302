# Theft Detection: Handover to the Unlock Feature

What the theft detection work (RQ2, branch `ovini`, commits `421f444`–`910aa4f`) changed in shared code, what it gives you, and what is left for you to pick up. Everything was added alongside your code; nothing in your unlock or park flow was removed.

## 1. Do these first

| # | What | Why | Where |
| --- | --- | --- | --- |
| 1 | **Set the park radius to 15 m** (`BACKEND_PARK_RADIUS_M=15`) | Measured GPS drift: p95 **7.4 m**, p99 14 m over 203 h of stationary phone logs. 15 m (≈ 2 × p95) keeps false rejections low; count them in your park tests | `.env.example`, `experiments/results/exp2/drift.csv` |
| 2 | **Review the merged shared files** (section 3) before you merge `ovini` into `main` | They touch your MQTT inbox, outbox, reconcile and bike simulator | section 3 |
| 3 | **Run the tests on your machine**: `make test` | 247 pass on mine. If your Postgres isn't on 5432, set `TEST_POSTGRES_PORT` | `backend/tests/conftest.py` |
| 4 | **Experiment 1 is unaffected**: theft detection is off unless a bike is started with `BIKE_THEFT=true` or `BIKE_SCENARIO=…` | Your unlock runs send exactly the same traffic as before | `bike_simulator/__main__.py` |

## 2. What you get

- **Frozen bikes are refused by your unlock check, unchanged.** A theft sets `bikes.status = 'frozen'`, so `request_unlock` returns 409 `bike_unavailable`. The rider app already shows "This bike is unavailable". The bike itself also refuses `UNLOCK` with ack `rejected_frozen`.
- **The stolen bike's spot is released** when the theft alert is stored (`release_spots`).
- **User roles.** `users.role` is `rider` or `operator`; the token carries a `role` claim; `CurrentOperator` is a dependency. Seed: `operator@example.com` / `operator-pass`.
- **Service area:** `GET /geofences/active` (public) returns the polygon, version and 15 m margin. The seeded spots are inside it.
- **Operator page** at `/ops`. It is not part of the rider app.

## 3. Shared files changed (additions only)

| File | Change | What to check |
| --- | --- | --- |
| `app/models.py` + migrations `b1f8115138e4`, `c7d2e4a91b05` | `bikes`: status `frozen`, `detection_mode`, `detection_rule`, `siren_health`, `battery_pct`, `last_heartbeat_at`. `users.role`. `rides.end_reason` (`rider`, `system_theft`), `rides.flagged_for_review`. `commands.alert_id`. New tables `geofences`, `alerts`, `alert_positions`, `audit_log` | Run `make migrate` after pulling |
| `app/commands.py` | `add_command(..., alert_id=None)` returns the command; `ride_id` may be `None`; `COMMAND_TYPES`; the body is `{"ride_id"}` for UNLOCK/LOCK (unchanged) and `{"alert_id", "ride_id"}` for theft commands | Your calls still work unchanged |
| `app/mqtt.py` | `TOPIC_TYPES` gains `alert` and `telemetry`; `Inbox.handle(topic, payload, reply=None)` (the reply sends ALERT_ACK); `dispatch_pending` sends all `COMMAND_TYPES` | QoS for theft commands is 1 |
| `app/routers/bikes.py` | `take_pending` sends all `COMMAND_TYPES`; new `POST /bikes/{id}/alerts` and `/telemetry` | Polling bikes receive SIREN_OFF/RELEASE too |
| `app/reconcile.py` | `apply_ack`: an acked RELEASE turns a `frozen` bike `available`. `apply_state`: a bike in a ride that reports its lock closed with an open ride alert ends the ride as `system_theft`. `sweep` also raises `contact_lost` | Normal parks are untouched (the branch only runs when a ride alert is open) |
| `app/main.py` | routers `alerts`, `geofences`, `ops` | |
| `app/seed.py` | service area, operator, `seed_theft_detection()` (idempotent) | |
| `app/auth.py` | `create_token(user_id, role)`, `require_operator` | |
| `bike_simulator/bike.py` | Saved state gains `frozen`, alert queue, `open_alert_id`, `ride_id`. Handles `SIREN_ON/OFF`, `RELEASE`, `LOCK_WHEN_STOPPED`, `ALERT_ACK`. A frozen bike refuses UNLOCK. Callbacks for the theft unit | Lock commands behave as before |
| `bike_simulator/connection.py`, `polling.py` | Theft messages (alerts, tracking, telemetry, heartbeats) are sent only when theft detection is on | |
| `docker/mosquitto/acl` | bikes write `bikes/%u/alert` and `/telemetry`; the backend reads them | |
| `docker-compose.yml`, `backend/Dockerfile`, `Makefile` | bike env `BIKE_THEFT`, `BIKE_SCENARIO`, `BIKE_SCENARIO_SPEED`, `BIKE_SCENARIO_SKIP`, `BIKE_DETECTION_RULE`, `BIKE_DETECTION_MODE`; image includes `theft_detection`; targets `exp2-data`, `exp2-offline`, `exp2-smoke`, `exp2`, `theft-reset`; `make sim`/`bike` accept `scenario= rule= detect= speed=` | |
| `tests/conftest.py` | `TEST_POSTGRES_PORT` (default 5432) | |
| `tests/test_bike.py` | `test_commands_not_built_yet_are_rejected` now uses `LOCK_WHEN_STOPPED` on a parked bike, since SIREN_ON is built | |

## 4. For you to pick up

| # | Item | Notes |
| --- | --- | --- |
| P1 | **Rider app: ride ended by the system** | The ride row gets `status = ended`, `end_reason = system_theft`, `flagged_for_review = true`. Add those two fields to `RideOut` and show the "Ride ended by the system" wireframe screen instead of the normal summary |
| P2 | **Rider app: service-area warnings** (optional) | Not built; wireframes "Near the boundary" and "Outside the service area". The app can fetch `GET /geofences/active` and warn locally |
| P3 | **Unlock eligibility (decision D5)** | We proposed refusing bikes with `siren_health` faulty/tampered or a low battery. Not built: one extra condition in `request_unlock` if you agree |
| P4 | **Park validation tests with the 15 m radius** | Count false rejections, as the scope asks |
| P5 | **Video** | Use the walkthrough in [theft-detection-use-cases.md](theft-detection-use-cases.md) for the theft part (about 8 min) |
| P6 | **Report** | RQ2 results and limitations are in the use cases doc; the full live run (`make exp2`, about 2.5 h) still has to be run before the numbers are final |

## 5. Contract summary

- **Topics:** `bikes/{id}/cmd` (down: UNLOCK, LOCK, SIREN_ON, SIREN_OFF, RELEASE, LOCK_WHEN_STOPPED, ALERT_ACK); `bikes/{id}/ack`; `bikes/{id}/status` (STATE/HEARTBEAT with `siren_health`, `battery_pct`, `frozen` when theft detection is on); `bikes/{id}/alert` (ALERT, ALERT_UPDATE, QoS 1); `bikes/{id}/telemetry` (MOTION_TELEMETRY, QoS 0).
- **Operator API:** `GET /alerts`, `GET /alerts/{id}`, `POST /alerts/{id}/silence|resolve|false-alarm|release` (release needs `{"reason"}`), `GET /ops/state`.
- **Bike statuses:** `available`, `in_ride`, `maintenance`, `frozen`. Only `available` can be rented.
