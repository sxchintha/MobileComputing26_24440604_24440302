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

## 3. Shared files changed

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
| `bike_simulator/connection.py`, `polling.py` | Theft messages (alerts, tracking, telemetry, heartbeats) are sent only when theft detection is on. A theft message the broker has not confirmed within 10 s closes the connection so the bike reconnects and resends (`send_confirmed`) | Only the theft sender uses it; your command and reply path is unchanged |
| `docker/mosquitto/acl` | bikes write `bikes/%u/alert` and `/telemetry`; the backend reads them | |
| `docker-compose.yml`, `backend/Dockerfile`, `Makefile` | bike env `BIKE_THEFT`, `BIKE_SCENARIO`, `BIKE_SCENARIO_SPEED`, `BIKE_SCENARIO_SKIP`, `BIKE_DETECTION_RULE`, `BIKE_DETECTION_MODE`; image includes `theft_detection`; targets `exp2-data`, `exp2-offline`, `exp2-smoke`, `exp2`, `theft-reset`; `make sim`/`bike` accept `scenario= rule= detect= speed=` | |
| `tests/conftest.py` | `TEST_POSTGRES_PORT` (default 5432) | |
| `tests/test_bike.py` | `test_commands_not_built_yet_are_rejected` now uses `LOCK_WHEN_STOPPED` on a parked bike, since SIREN_ON is built | |
| `app/routers/rides.py`, `app/schemas.py` | New `GET /rides/{id}` (own rides only); `RideOut` gains `end_reason` and `flagged_for_review` (both have defaults) | Existing ride responses only gain two fields |
| `docker-compose.yml` | bike env gains `BIKE_HOME_LAT`, `BIKE_HOME_LON` (defaults are B001's usual spot) | Only Experiment 2 sets them |

### Changes to your existing lines

Most of the work above is new code added next to yours. These are the places where lines you wrote were rewritten, and why. Each one was needed for theft detection to work; none changes how unlock, lock or parking behaves, and all of your tests pass.

| File | Your line(s) | Now | Why |
| --- | --- | --- | --- |
| `app/commands.py` | `add_command(session, bike, ride_id, type, now) -> None` | `add_command(..., alert_id=None) -> Command`; `ride_id` may be `None` | Operator and theft commands belong to an alert, not a ride, and the caller needs the command's id. Your calls work unchanged |
| `app/commands.py` | Envelope body always `{"ride_id"}` | `{"ride_id"}` for UNLOCK/LOCK (same as before), `{"alert_id", "ride_id"}` for theft commands | Theft commands must name the alert they act on |
| `app/mqtt.py`, `app/routers/bikes.py` | Pending commands filtered to `(UNLOCK, LOCK)` | Filtered to `COMMAND_TYPES` (UNLOCK, LOCK, SIREN_ON, SIREN_OFF, RELEASE, LOCK_WHEN_STOPPED) | Theft commands use the same outbox and delivery path; UNLOCK/LOCK delivery is unchanged |
| `app/mqtt.py` | `Inbox.handle(topic, payload)` | `Inbox.handle(topic, payload, reply=None)` | The backend replies to an alert with a signed ALERT_ACK on the same connection |
| `app/models.py` | `bikes.status` one of `available`, `in_ride`, `maintenance` | Adds `frozen` | A stolen bike must be refused by your unlock check (`status != 'available'`) |
| `app/models.py` | `users` table constraints | Adds `role` (`rider` or `operator`, default `rider`) | Operator-only alert actions |
| `app/auth.py`, `app/routers/auth.py` | `create_token(user_id)` | `create_token(user_id, role)` | The token carries the role for `require_operator`; riders get `rider` |
| `app/routers/auth.py` | `MeOut(...)` on one line | Same fields over several lines, plus `role` | `/me` reports the role |
| `bike_simulator/bike.py` | `THEFT_COMMANDS`, `raise_alert`, `_message`, the down-command check | Extended for SIREN_ON/OFF, RELEASE, LOCK_WHEN_STOPPED, ALERT_ACK and the frozen state | A frozen bike refuses UNLOCK; lock commands behave as before |
| `bike_simulator/connection.py`, `polling.py` | Main loops (heartbeat, receive, reply) | Same loops, plus sending queued alerts, tracking and telemetry when theft detection is on | With theft detection off (the default), nothing extra is sent |
| `bike_simulator/__main__.py` | Bike start-up | Reads the theft settings and starts the theft unit when enabled | Off by default, so Experiment 1 is unaffected |
| `app/seed.py` | Two "seeded / already seeded" messages | Mention the service area and operator | Seed also adds them |
| `Makefile` | `.PHONY`, `sim`, `bike` | New targets added to `.PHONY`; `sim`/`bike` pass optional `scenario= rule= detect= speed=` | Run theft scenarios on the simulated bike. Without the options they behave as before |
| `tests/conftest.py` | Test database URL with port `5432` | Port from `TEST_POSTGRES_PORT`, default `5432` | Lets the tests run where another PostgreSQL uses 5432; unchanged for you |
| `tests/test_bike.py` | `SIREN_ON` is rejected as "not built yet" | `LOCK_WHEN_STOPPED` on a parked bike is rejected | SIREN_ON is now built, so the old assertion was wrong. **Please check this one**: it changes what your test asserts |
| Rider app: `QrInput.tsx`, `app/index.tsx`, `login.tsx`, `ride.tsx`, `unlock.tsx`, `ending.tsx`, `_layout.tsx`, `scan.tsx`, `park.tsx`, `api.ts` | Screen layout and styles | Restyled to the wireframes (approved); `ride.tsx` also checks whether the backend ended the ride; `index.tsx` shows the service-area map; `api.ts` gains `getRide` and `getGeofence` | The unlock timing that Experiment 1 measures (`unlock.tsx`) is unchanged |
| `docs/project-scope.md`, `CLAUDE.md`, `README.md` | Scope flow D, RQ2 line, docs line | Dated revision entry and theft flow D step 5; RQ2 mentions the geofence; links to wireframes and logo options | Scope rule: changes get a dated entry |

Not touched: your Experiment 1 scripts, data and results, `unlock.py`, `park.py`, `protocol/envelope.py`, the broker setup and your other tests.

## 4. For you to pick up

| # | Item | Notes |
| --- | --- | --- |
| P1 | **Rider app: ride ended by the system** | The ride row gets `status = ended`, `end_reason = system_theft`, `flagged_for_review = true`. Add those two fields to `RideOut` and show the "Ride ended by the system" wireframe screen instead of the normal summary |
| P2 | **Rider app: service-area warnings** (optional) | Not built; wireframes "Near the boundary" and "Outside the service area". The app can fetch `GET /geofences/active` and warn locally |
| P3 | **Unlock eligibility (decision D5)** | We proposed refusing bikes with `siren_health` faulty/tampered or a low battery. Not built: one extra condition in `request_unlock` if you agree |
| P4 | **Park validation tests with the 15 m radius** | Count false rejections, as the scope asks |
| P5 | **Video** | Use the walkthrough in [theft-detection-use-cases.md](theft-detection-use-cases.md) for the theft part (about 8 min) |
| P6 | **Report** | RQ2 results and limitations are in the use cases doc; the full live run finished on 2026-12-15 and its numbers are final (`experiments/results/exp2/live_summary.csv`) |

## 5. Contract summary

- **Topics:** `bikes/{id}/cmd` (down: UNLOCK, LOCK, SIREN_ON, SIREN_OFF, RELEASE, LOCK_WHEN_STOPPED, ALERT_ACK); `bikes/{id}/ack`; `bikes/{id}/status` (STATE/HEARTBEAT with `siren_health`, `battery_pct`, `frozen` when theft detection is on); `bikes/{id}/alert` (ALERT, ALERT_UPDATE, QoS 1); `bikes/{id}/telemetry` (MOTION_TELEMETRY, QoS 0).
- **Operator API:** `GET /alerts`, `GET /alerts/{id}`, `POST /alerts/{id}/silence|resolve|false-alarm|release` (release needs `{"reason"}`), `GET /ops/state`.
- **Bike statuses:** `available`, `in_ride`, `maintenance`, `frozen`. Only `available` can be rented.
