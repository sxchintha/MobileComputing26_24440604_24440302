# Theft Detection: What Is Left To Do

> This document is for the team member who owns the unlock feature. Theft detection (RQ2) is finished and waiting in pull request #8 (`ovini` into `main`). This page lists only what is still to be done, in order. Items 1–5 finish development; items 6–10 are the final deliverables. How theft detection works is described in [theft-detection-plan.md](theft-detection-plan.md), and the message contract is in section 5, "Messages", of that plan.

## Finish development

### 1. Review and merge pull request #8

The pull request can be merged without conflicts and has no review yet. Before merging:

1. Pull the branch, then run `make migrate` for the new tables and `pnpm install` in `mobile_app/` for `react-native-webview`.
2. Run `make test`. All 249 tests should pass. If PostgreSQL is not on port 5432 on your machine, set `TEST_POSTGRES_PORT`.
3. Check the lines of yours that were rewritten, listed in the table below. Pay most attention to `tests/test_bike.py`.

Experiment 1 is not affected: theft detection is off unless a bike is started with `BIKE_THEFT=true` or a `BIKE_SCENARIO`, so unlock runs send exactly the same traffic as before.

Merging this pull request is the feature freeze.

### Lines of yours that were rewritten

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

### 2. Set the parking radius to 15 m

Set `BACKEND_PARK_RADIUS_M=15` in `.env.example`; it is still commented out, so the "too far" check never runs. The value comes from the measured GPS drift: over 203 hours of fixes from still phones, 95 % fall within 7.4 m and 99 % within 14 m (`experiments/results/exp2/drift.csv`). A 15 m radius is about twice the 95 % figure.

### 3. Decide D5: can a bike with a faulty siren or low battery be rented?

The proposal is no. The simplest way is to set such a bike to `maintenance`, which the unlock check already refuses, so no unlock code has to change. This needs your agreement.

### 4. Measure park-validation false rejections at 15 m

The project scope asks for this under Security, and there are no results yet. Count how often a correctly parked bike is rejected as "too far".

### 5. TLS and signing overhead (optional)

The scope marks this as optional and it has not been measured. If it is dropped, say so in the report.

## Final deliverables

### 6. Report

Join the RQ1 and security sections with the RQ2 sections. The RQ2 results and limitations are in [theft-detection-use-cases.md](theft-detection-use-cases.md), and the final numbers are in `experiments/results/exp2/`.

### 7. Slides

### 8. Video

Upload it to YouTube as unlisted. For the theft part, follow the walkthrough in [theft-detection-use-cases.md](theft-detection-use-cases.md).

### 9. `project_info.txt`

Add it to the repository root.

### 10. Tag `v1.0-final`

After the merge, tag the final commit on `main` as `v1.0-final` and push the tag.
