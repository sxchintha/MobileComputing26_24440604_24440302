# Theft Detection: Handover to the Unlock Feature

> This document is for the team member who owns the unlock feature. It explains what the theft detection work (RQ2, branch `ovini`, pull request #8) changed in shared code, what it gives the unlock feature, and what is left to pick up. Almost everything was added alongside the existing code. The few places where existing lines had to be rewritten are listed one by one in section 3, so they can be reviewed before merging.

## 1. Do these first

1. **Set the parking radius to 15 m** (`BACKEND_PARK_RADIUS_M=15`). Theft detection measured GPS drift over 203 hours of fixes from still phones: 95 % fall within 7.4 m and 99 % within 14 m. A 15 m radius, about twice the 95 % figure, keeps false rejections low; the park validation tests should count them. The numbers are in `experiments/results/exp2/drift.csv`, and the setting goes in `.env.example`.
2. **Review the shared files** in section 3 before merging `ovini` into `main`. They touch the MQTT inbox and outbox, the reconciliation code and the bike simulator.
3. **Run the database migrations and install the new app dependency** after pulling: `make migrate`, then `pnpm install` in `mobile_app/` (for `react-native-webview`).
4. **Run the tests:** `make test`. All 249 pass. If PostgreSQL is not on port 5432 on your machine, set `TEST_POSTGRES_PORT`.
5. **Experiment 1 is not affected.** Theft detection is off unless a bike is started with `BIKE_THEFT=true` or a `BIKE_SCENARIO`, so unlock runs send exactly the same traffic as before.

## 2. What the unlock feature gets

- **Stolen bikes cannot be rented, with no change to the unlock code.** A theft sets the bike's status to `frozen`, so `request_unlock` returns 409 `bike_unavailable` as it does for any unavailable bike, and the rider app shows "This bike is unavailable". The bike itself also refuses an `UNLOCK` with the reply `rejected_frozen`.
- **A stolen bike's parking spot is freed** when its theft alert is stored.
- **User roles.** `users.role` is `rider` or `operator`, the login token carries the role, and `CurrentOperator` is available as a dependency. The seed adds `operator@example.com` / `operator-pass`.
- **The service area.** `GET /geofences/active` (no login needed) returns the polygon, its version and the 15 m margin. All seeded spots are well inside it.
- **Rides ended by the system.** `GET /rides/{id}` returns a rider's own ride with `end_reason` and `flagged_for_review`. The rider app shows "Your ride was ended" when the system ends a ride for theft.
- **The operator page** at `/ops`. It is separate from the rider app.
- **The Rōda name and logo** in the rider app and on the operator page.

## 3. Shared files changed

| File | What changed | What to check |
| --- | --- | --- |
| `app/models.py` and migrations `b1f8115138e4`, `c7d2e4a91b05` | `bikes`: status `frozen`, plus `detection_mode`, `detection_rule`, `siren_health`, `battery_pct` and `last_heartbeat_at`. `users.role`. `rides.end_reason` (`rider` or `system_theft`) and `rides.flagged_for_review`. `commands.alert_id`. New tables `geofences`, `alerts`, `alert_positions` and `audit_log`. | Run `make migrate` after pulling. |
| `app/commands.py` | `add_command(…, alert_id=None)` now returns the command, and `ride_id` may be `None`. The signed body stays `{"ride_id"}` for `UNLOCK` and `LOCK`, and is `{"alert_id", "ride_id"}` for theft commands. | Existing calls work unchanged. |
| `app/mqtt.py` | Two new topics, `alert` and `telemetry`. `Inbox.handle` takes an optional `reply`, used to send `ALERT_ACK`. `dispatch_pending` sends every command type. | Theft commands use QoS 1. |
| `app/routers/bikes.py` | `take_pending` hands out every command type. New `POST /bikes/{id}/alerts` and `POST /bikes/{id}/telemetry`. | Polling bikes now receive `SIREN_OFF` and `RELEASE` too. |
| `app/reconcile.py` | When a bike confirms a `RELEASE`, a `frozen` bike becomes `available`. When a bike in a ride reports its lock closed while a ride alert is open, the ride ends as `system_theft`. The sweeper also raises `contact_lost`. | Normal parking is untouched: the new branch runs only when a ride alert is open. |
| `app/main.py` | New routers: `alerts`, `geofences` and `ops`. | |
| `app/seed.py` | Adds the service area and the operator account (`seed_theft_detection()`, safe to run twice). | |
| `app/auth.py` | `create_token(user_id, role)` and `require_operator`. | |
| `app/routers/rides.py`, `app/schemas.py` | New `GET /rides/{id}` (own rides only). `RideOut` gains `end_reason` and `flagged_for_review`, both with defaults. | Existing ride responses only gain two fields. |
| `bike_simulator/bike.py` | The saved state gains the frozen flag, the alert queue, the open alert and the ride. Handles `SIREN_ON`, `SIREN_OFF`, `RELEASE`, `LOCK_WHEN_STOPPED` and `ALERT_ACK`. A frozen bike refuses `UNLOCK`. | `LOCK` and `UNLOCK` behave as before on a bike that is not frozen. |
| `bike_simulator/connection.py`, `polling.py` | Alerts, tracking positions, telemetry and heartbeats are sent only when theft detection is on. A theft message the broker has not confirmed within 10 s makes the bike reconnect and resend (`send_confirmed`). | Only the theft sender uses this; the command and reply path is unchanged. |
| `docker/mosquitto/acl` | Bikes may write `bikes/%u/alert` and `bikes/%u/telemetry`; the backend reads them. | |
| `docker-compose.yml`, `backend/Dockerfile`, `Makefile` | New bike settings: `BIKE_THEFT`, `BIKE_SCENARIO`, `BIKE_SCENARIO_SPEED`, `BIKE_SCENARIO_SKIP`, `BIKE_DETECTION_RULE`, `BIKE_DETECTION_MODE`, `BIKE_HOME_LAT` and `BIKE_HOME_LON`. The image includes `theft_detection`. New targets: `exp2-data`, `exp2-offline`, `exp2-smoke`, `exp2` and `theft-reset`. `make sim` and `make bike` accept `scenario=`, `rule=`, `detect=` and `speed=`. | Without the new options, everything behaves as before. |
| `tests/conftest.py` | The test database port comes from `TEST_POSTGRES_PORT` (default 5432). | |
| `tests/test_bike.py` | One assertion changed (see below). | **Please check this one.** |
| `mobile_app/app.json` | The app's display name is now Rōda. `slug` and `scheme` are unchanged. | Approved as part of the logo change. |

### Changes to existing lines

Most of the work above is new code next to the existing code. These are the places where existing lines were rewritten, and why. Each was needed for theft detection to work. None of them changes how unlock, lock or parking behaves, and all of the unlock feature's tests pass.

| File | Before | Now | Why |
| --- | --- | --- | --- |
| `app/commands.py` | `add_command(session, bike, ride_id, type, now) -> None` | `add_command(…, alert_id=None) -> Command`; `ride_id` may be `None` | Operator and theft commands belong to an alert rather than a ride, and the caller needs the command's ID. Existing calls work unchanged. |
| `app/commands.py` | The signed body was always `{"ride_id"}` | `{"ride_id"}` for `UNLOCK` and `LOCK`, as before; `{"alert_id", "ride_id"}` for theft commands | A theft command must name the alert it acts on. |
| `app/mqtt.py`, `app/routers/bikes.py` | Pending commands filtered to `UNLOCK` and `LOCK` | Filtered to every command type in the outbox | Theft commands use the same outbox and delivery path. Delivery of `UNLOCK` and `LOCK` is unchanged. |
| `app/mqtt.py` | `Inbox.handle(topic, payload)` | `Inbox.handle(topic, payload, reply=None)` | The backend answers an alert with a signed `ALERT_ACK` on the same connection. |
| `app/models.py` | `bikes.status` was `available`, `in_ride` or `maintenance` | Adds `frozen` | A stolen bike must be refused by the unlock check. |
| `app/models.py` | `users` table constraints | Adds `role` (`rider` or `operator`, default `rider`) | Alert actions are for operators only. |
| `app/auth.py`, `app/routers/auth.py` | `create_token(user_id)` | `create_token(user_id, role)` | The token carries the role; riders get `rider`. |
| `app/routers/auth.py` | `MeOut(…)` on one line | The same fields over several lines, plus `role` | `/me` reports the role. |
| `bike_simulator/bike.py` | `THEFT_COMMANDS`, `raise_alert`, `_message` and the command check | Extended for the theft commands and the frozen state | A frozen bike refuses `UNLOCK`. Lock commands behave as before. |
| `bike_simulator/connection.py`, `polling.py` | The main loops (heartbeat, receive, reply) | The same loops, which also send queued alerts, tracking and telemetry when theft detection is on | With theft detection off (the default), nothing extra is sent. |
| `bike_simulator/__main__.py` | Bike start-up | Also reads the theft settings and starts theft detection when it is switched on | Off by default, so Experiment 1 is not affected. |
| `app/seed.py` | Two "seeded" / "already seeded" messages | They also mention the service area and the operator | The seed now adds both. |
| `Makefile` | `.PHONY`, `sim` and `bike` | New targets added to `.PHONY`; `sim` and `bike` pass the optional theft settings | Without the options they behave as before. |
| `tests/conftest.py` | The test database URL used port 5432 | The port comes from `TEST_POSTGRES_PORT`, default 5432 | Lets the tests run where another PostgreSQL already uses port 5432. Unchanged by default. |
| `tests/test_bike.py` | Asserted that `SIREN_ON` is rejected as "not built yet" | Asserts that `LOCK_WHEN_STOPPED` is rejected on a parked bike | `SIREN_ON` is now built, so the old assertion was no longer true. **Please check this one: it changes what your test asserts.** |
| `mobile_app/app.json` | `"name": "Bike Share"` | `"name": "Rōda"` | The new product name (approved). |
| Rider app: `QrInput.tsx`, `app/index.tsx`, `login.tsx`, `ride.tsx`, `unlock.tsx`, `ending.tsx`, `_layout.tsx`, `scan.tsx`, `park.tsx`, `api.ts` | Screen layouts and styles | Restyled to the wireframes (approved). `login.tsx` shows the Rōda logo. `ride.tsx` also checks whether the system has ended the ride. `index.tsx` shows the service-area map. `api.ts` gains `getRide` and `getGeofence`. | The unlock timing that Experiment 1 measures (`unlock.tsx`) is unchanged. |
| `docs/project-scope.md`, `CLAUDE.md`, `README.md` | Scope flow D, the RQ2 line, the docs line | A dated revision entry and step 5 of theft flow D; RQ2 mentions the geofence; links to the wireframes and logo options | The scope's rule: every change gets a dated entry. |

**Not touched:** the Experiment 1 scripts, data and results, `unlock.py`, `park.py`, `protocol/envelope.py`, the broker set-up and the other tests.

## 4. Left for the unlock feature to pick up

| # | Item | Notes |
| --- | --- | --- |
| P1 | **Decision D5: unlock eligibility** | Theft detection proposes refusing to rent a bike whose siren is faulty or tampered, or whose battery is low. The simplest way is to set such a bike to `maintenance`, which the unlock check already refuses. Not built; needs your agreement. |
| P2 | **Park validation tests with the 15 m radius** | Count false rejections, as the scope asks. |
| P3 | **Rider app warnings near and outside the boundary** (optional) | Not built. The wireframes "Near the boundary" and "Outside the service area" exist, and the app can already fetch `GET /geofences/active`. |
| P4 | **Video** | For the theft part, follow the walkthrough in [theft-detection-use-cases.md](theft-detection-use-cases.md) (about 8 minutes). |
| P5 | **Report** | The RQ2 results and limitations are in the use-cases document. The full live run finished on 2026-12-15, and its numbers are final (`experiments/results/exp2/live_summary.csv`). |

## 5. Contract summary

- **Topics:**
  - `bikes/{id}/cmd` (to the bike): `UNLOCK`, `LOCK`, `SIREN_ON`, `SIREN_OFF`, `RELEASE`, `LOCK_WHEN_STOPPED` and `ALERT_ACK`.
  - `bikes/{id}/ack` (from the bike): replies to commands.
  - `bikes/{id}/status` (from the bike): `STATE` and `HEARTBEAT`, which carry `siren_health`, `battery_pct` and `frozen` when theft detection is on.
  - `bikes/{id}/alert` (from the bike, QoS 1): `ALERT` and `ALERT_UPDATE`.
  - `bikes/{id}/telemetry` (from the bike, QoS 0): `MOTION_TELEMETRY`.
- **Operator API:** `GET /alerts`, `GET /alerts/{id}`, `POST /alerts/{id}/silence`, `/resolve`, `/false-alarm` and `/release` (which needs `{"reason"}`), and `GET /ops/state`.
- **Bike statuses:** `available`, `in_ride`, `maintenance` and `frozen`. Only `available` can be rented.
