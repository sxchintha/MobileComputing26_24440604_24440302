# Theft Detection: Test Cases

> This document lists every test case for the theft detection feature (RQ2 and the service-area geofence), grouped by the implementation stage that introduced it. Each case names the automated test that covers it, if there is one, and has a column for recording a manual run, so the whole feature can be checked again by hand. The stages are described in [theft-detection-implementation.md](theft-detection-implementation.md).

## How to use this document

**Recording a result.** Write `Pass` or `Fail` (with a short note) in the Result column, with the date and the tester's initials, for example `Pass 2026-12-15 OM`. A blank result means the case has not been run by hand yet.

**Running the automated tests.** Run these from `backend/`:

| What | Command |
| --- | --- |
| The Stage 1 detector tests | `uv run pytest --noconftest tests/test_theft_detection.py -v` |
| One test | `uv run pytest --noconftest tests/test_theft_detection.py -v -k <test name>` |
| The trace table | `uv run python -m theft_detection.traces` |
| The whole suite (needs the Docker stack) | `TEST_POSTGRES_PORT=5433 uv run pytest` (leave out the port if the project database is on 5432) |

`--noconftest` skips the shared database set-up, which the Stage 1 tests do not need.

**Running the live cases.** Live cases run from the repository root with the Docker stack up (`make up migrate seed`, then `make sim`). Watch the bike with `docker compose --profile app logs -f bike`, and reset B001 between cases with `make theft-reset`.

**Accounts.** Rider: `rider1@example.com` / `rider-pass`. Operator: `operator@example.com` / `operator-pass`.

## Shared test data

The Stage 1 tests use a small, made-up world:

- **The parking spot (HOME):** 6.9271, 79.8612, in Colombo.
- **The test service area:** a 400 m × 400 m square centred on HOME, so the boundary is 200 m from HOME on every side.
- **Synthetic traces** (in `theft_detection/traces.py`): one GPS fix per second with random drift (standard deviation 3 m), and one accelerometer window every 2 s.

| Trace | What happens | Is it a theft? |
| --- | --- | --- |
| Theft | Parked for 30 s, then wheeled away east at 1.3 m/s with strong shaking (2.5 m/s²). | Yes |
| Drift only | Parked and still for 10 minutes. | No |
| GPS jump | Parked and still, but GPS reports a position 35 m away for 8 s. | No |
| Knock | Parked; 4 s of strong shaking (3.0 m/s²) without moving. | No |
| Wind | Parked; steady light shaking (0.4 m/s²) for 5 minutes. | No |

## Default thresholds

| Setting | Value |
| --- | --- |
| GPS-only: distance, and fixes in a row | 25 m, 3 |
| Fusion: motion threshold (spread of \|a\| − g) | 0.8 m/s² |
| Fusion: sustained motion before a chirp | 6 s |
| Fusion: distance after the chirp, and fixes in a row | 10 m, 2 |
| Fusion: motion that counts as theft on its own | 30 s |
| Fusion: quiet time after a chirp before the bike returns to normal | 20 s |
| Geofence: margin, and fixes in a row | 15 m, 3 |
| Ride: grace period, outer limit, and how long the chirping lasts | 120 s, 500 m, 30 s |
| Stopped check: speed, and how long | below 1 km/h (0.28 m/s), 10 s |

## Stage 1: The detector module

### Geometry and sensor processing

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-01 | The length of one degree of latitude | Measure the distance from (0, 0) to (1, 0). | About 111.2 km. | `test_haversine_one_degree_latitude` | |
| TD-02 | Offsets in metres convert correctly | Move HOME 30 m east and 40 m north, then measure the distance back to HOME. | 50 m, within 0.1 m. | `test_offset_round_trip` | |
| TD-03 | Inside or outside the service area | Check HOME and a point 250 m east of it. | HOME is inside, 200 m from the boundary. The other point is outside by 50 m. | `test_point_in_polygon_and_signed_distance` | |
| TD-04 | A still bike shows no shaking | Feed 4 s of constant gravity readings. | Two windows, both with a spread of 0. | `test_accel_windows_still_bike_has_no_spread` | |
| TD-05 | A shaking bike shows shaking | Feed readings that alternate ±3 m/s² around gravity. | A spread of about 3 m/s². | `test_accel_windows_shaking_has_spread` | |

### A parked bike: GPS-only against fusion

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-06 | Theft, GPS-only rule | Replay the theft trace with GPS-only. | One theft, reason `motion_theft` (at 59 s in the trace table). | `test_theft_is_detected_by_both_rules[gps_only]` | |
| TD-07 | Theft, fusion rule | Replay the theft trace with fusion. | One theft, reason `motion_theft` (at 42 s in the trace table). | `test_theft_is_detected_by_both_rules[fusion]` | |
| TD-08 | Fusion warns first and decides sooner | Replay the theft trace with both rules. | Fusion chirps, then decides theft, earlier than GPS-only. | `test_fusion_chirps_first_and_detects_sooner` | |
| TD-09 | Drift gives no false alarm | Replay the drift trace with both rules. | No theft. | `test_no_false_alarm_on_benign_traces[*-drift_only]` | |
| TD-10 | A knock gives no false alarm | Replay the knock trace with both rules. | No theft. | `test_no_false_alarm_on_benign_traces[*-knock]` | |
| TD-11 | Wind gives no false alarm | Replay the wind trace with both rules. | No theft. | `test_no_false_alarm_on_benign_traces[*-wind]` | |
| TD-12 | A GPS jump | Replay the GPS jump trace with both rules. | GPS-only decides theft (a false alarm). Fusion does nothing. | `test_gps_jump_fools_gps_only_but_not_fusion` | |
| TD-13 | A knock does not even chirp | Replay the knock trace with fusion. | No actions at all. | `test_knock_does_not_even_chirp` | |
| TD-14 | Motion with no GPS | Strong shaking for 60 s with no GPS fixes at all. | A chirp, then theft at 30 s or later. | `test_long_motion_without_gps_is_theft` | |
| TD-15 | Calm after a chirp | 10 s of shaking, then 30 s of quiet. | A chirp, no theft, and the detector returns to `PARKED_IDLE`. | `test_chirp_then_calm_returns_to_idle` | |
| TD-16 | The detector does not change its input | Call `step` with a shaking sample. | The original state is unchanged; the new state records the motion. | `test_step_does_not_change_the_input_state` | |

### A parked bike and the geofence

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-17 | Towed out of the area without shaking | Park 10 m inside the boundary, then feed fixes 30 m outside. | Theft, reason `geofence_exit_parked`. | `test_parked_bike_taken_out_of_area_is_theft` | |
| TD-18 | Drift close to the boundary | Park 5 m inside; GPS wanders up to 5 m outside for 60 s. | No actions, because 5 m is within the 15 m margin. | `test_parked_near_boundary_drift_within_margin_is_ignored` | |

### In a ride: leaving the service area

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-19 | The rider rides out and stops | Ride east at 5 m/s for 250 s, out of the area, then stop for 30 s. | In order: a rider warning; a chirp at least 120 s later; the siren at least 30 s after that; lock pending; lock now. The lock never closes while moving, and closes only after 10 s stopped. | `test_ride_out_of_area_escalates_then_locks_only_when_stopped` | |
| TD-20 | Far outside skips the grace period | The same ride with the outer limit set to 300 m. | The chirp comes before the 120 s grace period ends. | `test_far_outside_skips_the_grace_period` | |
| TD-21 | The rider comes back | Ride 300 m east, then back to HOME. | A rider warning, then `returned`. The detector ends in `IN_RIDE`. | `test_rider_who_comes_back_is_not_escalated` | |
| TD-22 | No service area is set | The TD-19 ride with no service area. | No actions. | `test_ride_without_service_area_never_escalates` | |
| TD-23 | "Lock when stopped" from the backend | The command arrives during a ride; ride on for 20 s, then stop for 20 s. | No lock while moving; `lock_now` after the stop. | `test_cloud_lock_when_stopped_waits_for_stop` | |
| TD-24 | Ending a ride parks the bike | End a ride at a given spot. | `PARKED_IDLE`, watching from that spot. | `test_end_ride_parks_at_the_given_spot` | |

### The trace table

| ID | Scenario | Steps | Expected | Result |
| --- | --- | --- | --- | --- |
| TD-25 | The trace table | Run `uv run python -m theft_detection.traces`. | 10 rows. Every row says `correct`, except the GPS jump under GPS-only, which says `FALSE ALARM`. Fusion detects the theft earlier than GPS-only. | |

## Stage 2: Sensor data and the offline experiment

Run these from the repository root. `make exp2-data` downloads about 120 MB the first time.

| ID | Scenario | Steps | Expected | Result |
| --- | --- | --- | --- | --- |
| TD-30 | GPS drift statistics | Run `make exp2-data`. | It prints the drift from the parked position and from the surveyed point. `experiments/results/exp2/drift.csv` has one row per phone and session, plus an `all` row. Recorded: half within 1.27 m, 95 % within 7.37 m and 99 % within 14.03 m (12 sessions, 202.7 hours). | Pass 2026-12-14 |
| TD-31 | Scenarios built | In the same run, open `experiments/data/exp2/scenarios/index.csv`. | 300 scenarios, with the counts per type given in the implementation document. | Pass 2026-12-14 |
| TD-32 | Offline sweep outputs | Run `make exp2-offline`. | `detection.csv`, `detection_by_kind.csv`, `geofence.csv`, `tradeoff.png`, `geofence_margin.png` and `delay.png` are written. | Pass 2026-12-14 |
| TD-33 | Fusion beats GPS-only at the default thresholds | Read the "Default thresholds" table printed by TD-32. | Both rules detect 40 of 40 thefts. GPS-only raises an alarm on 27 of 160 harmless scenarios, all of them GPS jumps; fusion on none. Median time to siren: GPS-only 24.5 s, fusion 10 s. | Pass 2026-12-14 |
| TD-34 | Tuning GPS-only cannot match fusion | Read the GPS-only rows in `detection.csv`. | GPS-only reaches zero false alarms only at 50 m, where its median time to siren is 44.5 s or more. | Pass 2026-12-14 |
| TD-35 | A motion threshold that is too low | Read the fusion rows in `detection.csv` with `motion_std` 0.3 and 0.5. | False alarms appear, all from wind: 25 of 30 wind scenarios at 0.3 and 11 of 30 at 0.5. Steady wind above the threshold looks like 30 s of continuous motion, which the rule treats as theft. From 0.8 upwards there are none. | Pass 2026-12-14 |
| TD-36 | The geofence margin | Read the "Geofence margin" table printed by TD-32. | Parked bikes near the boundary raise 4 of 40 false alarms with no margin, and none from 15 m (about twice the 95 % drift). All 20 towed bikes are caught at every margin. | Pass 2026-12-14 |
| TD-37 | The lock never closes while moving | Read the `ride_exit` columns of the same table. | All 20 rides that leave the area end locked, and none was locked while moving. Riding along the boundary gives no false warning from a margin of 2 m. | Pass 2026-12-14 |

## Stage 3: Database, service area and roles

Run these from the repository root with the stack up. The automated tests are in `backend/tests/test_geofence.py`.

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-40 | Migration and seed | Run `make migrate seed`. | Succeeds. On a database seeded earlier it prints "added the operator and service area". | – | Pass 2026-12-14 |
| TD-41 | The migration works both ways | `cd backend && uv run alembic downgrade -1 && uv run alembic upgrade head && uv run alembic check` | Both directions run, and the check reports "No new upgrade operations detected". | – | Pass 2026-12-14 |
| TD-42 | The service-area API | `curl localhost:8000/geofences/active` | Version 1, "Colombo central", 5 corners, margin 15. | `test_active_geofence`, `test_geofence_needs_no_login` | Pass 2026-12-14 |
| TD-43 | Parking spots are well inside the area | Automated. | Every seeded spot is more than 100 m inside the boundary. | `test_every_spot_is_well_inside_the_service_area` | Pass 2026-12-14 |
| TD-44 | No active service area | Automated. | 404 `no_active_geofence`. | `test_no_active_geofence_is_404` | Pass 2026-12-14 |
| TD-45 | Only one active service area | Automated. | The database refuses a second active version. | `test_only_one_geofence_can_be_active` | Pass 2026-12-14 |
| TD-46 | The role in the login token | Sign in as the rider and as the operator, and decode the middle part of each token. | The role is `rider` and `operator` respectively, and `GET /me` shows the same role. | `test_token_carries_role` | Pass 2026-12-14 |
| TD-47 | The operator check | Automated. | The operator passes; a rider gets 403 `operator_only`. | `test_require_operator` | Pass 2026-12-14 |
| TD-48 | A frozen bike cannot be rented | Set B001's status to `frozen`, then unlock it as rider1. | 409 `bike_unavailable`. | `test_frozen_bike_cannot_be_rented` | Pass 2026-12-14 |
| TD-49 | Existing tests still pass | `TEST_POSTGRES_PORT=5433 make test` | All tests pass (189 at the time). | – | Pass 2026-12-14 |

## Stage 4: Edge detection, siren, alert and freeze

The automated tests are in `backend/tests/test_theft_edge.py`.

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-50 | A parked bike is stolen | `make sim scenario=theft speed=4` | The bike log shows `SIREN chirp`, `SIREN ON`, `THEFT decided at 89 s … 10 s after the theft started`, and the alert acknowledged. There is one open `motion_theft` alert (edge, fusion, siren on). B001 is `frozen` and its spot is freed. | `test_alert_is_stored_freezes_the_bike_and_is_acknowledged` | Pass 2026-12-15 |
| TD-50b | Experiment 1 traffic is unchanged | `make sim` with no `scenario` or `theft` option | The bike log does not say `theft detection on`, and the bike sends no heartbeats. | `test_heartbeat_carries_health_only_with_theft_detection` | Pass 2026-12-15 |
| TD-51 | A frozen bike cannot be rented | Scan `BIKE-B001` in the rider app, or unlock it through the API. | "This bike is unavailable", or 409 `bike_unavailable`. | `test_frozen_bike_is_refused_by_the_unlock_api` | Pass 2026-12-15 (API) |
| TD-52 | A theft during a network outage | `make theft-reset`; `make sim scenario=theft speed=4`; straight away `make netem p=outage`; wait 45 s; `make netem p=clear` | The siren sounds during the outage, and no alert reaches the database. The alert arrives about 1 s after the network returns (27.6 s after it was raised). | – | Pass 2026-12-15 |
| TD-53 | The same alert sent twice | Automated: send the same `ALERT` twice. | One `alerts` row, and both copies get the same `ALERT_ACK`. | `test_resent_alert_is_stored_once_and_acknowledged_again` | Pass 2026-12-15 |
| TD-54 | Contact lost | Automated: a heartbeat older than 120 s, then a new heartbeat. | One `contact_lost` alert (decided on the backend), closed by the next heartbeat. Bikes that never sent a heartbeat raise nothing. | `test_contact_lost_is_raised_once_and_closed_by_the_next_heartbeat`, `test_bikes_without_theft_detection_never_lose_contact` | Pass 2026-12-15 |
| TD-55 | A polling bike | `make theft-reset`; `make sim mode=poll scenario=theft speed=4` | As TD-50, and the `ALERT_ACK` comes back in the HTTP response (in 12 ms). | `test_polling_bike_gets_its_alert_ack_in_the_response` | Pass 2026-12-15 |
| TD-56 | The siren's own limits | Automated. | The siren stops by itself after 60 s, waits 30 s before it can start again, and starts at most 6 times an hour. A tampered siren never sounds. Sounding drains the battery faster. | `test_siren_*`, `test_tampered_siren_never_sounds` | Pass 2026-12-15 |
| TD-57 | The frozen state survives a reboot | Automated: raise an alert, then restart the bike. | Still frozen, the alert is still queued, and the same scenario does not raise a second alert. | `test_alert_freezes_the_bike_and_survives_a_reboot`, `test_frozen_bike_does_not_decide_again_after_a_reboot` | Pass 2026-12-15 |
| TD-58 | A forged ALERT_ACK | Automated. | Ignored; the alert stays queued. | `test_alert_ack_stops_the_resends` | Pass 2026-12-15 |
| TD-59 | Harmless scenarios on the bike | Automated: replay `drift`, `knock` and `jump` on the bike. | No alert, and the bike is not frozen. | `test_edge_detection_on_replayed_scenarios` | Pass 2026-12-15 |

## Stage 5: Operator actions

Get an operator token with `POST /auth/login`, or use the API docs at `localhost:8000/docs` and its Authorize button. The automated tests are in `backend/tests/test_theft_operator.py`.

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-60 | The operator lists open alerts | After TD-50, call `GET /alerts` as the operator. | The B001 `motion_theft` alert, `open`, with the siren on. | `test_operator_lists_open_alerts` | Pass 2026-12-15 |
| TD-61 | Only operators can act | `POST /alerts/{id}/silence` with no token, then with a rider's token. | 401, then 403. | `test_alerts_need_the_operator_role` | Pass 2026-12-15 |
| TD-62 | Silence | `POST /alerts/{id}/silence` | The alert becomes `silenced`. The bike log shows `SIREN OFF (operator)`, and the `SIREN_OFF` command is confirmed `ok`. B001 stays `frozen`. An audit row records `silence`. | `test_silence_queues_siren_off_and_is_audited`, `test_siren_off_ack_is_recorded`, `test_theft_commands_go_out_over_mqtt` | Pass 2026-12-15 (live) |
| TD-63 | Resolve | `POST /alerts/{id}/resolve`, then scan `BIKE-B001` as rider1. | The bike log shows `RELEASED by operator`, B001 becomes `available`, and the unlock returns 201. | `test_resolve_unfreezes_the_bike_once_it_acknowledges_the_release` | Pass 2026-12-15 (live) |
| TD-64 | False alarm | `POST /alerts/{id}/false-alarm` | The alert becomes `false_alarm` and B001 `available`. | `test_false_alarm_is_recorded_as_such` | Pass 2026-12-15 |
| TD-65 | Release for recovery | `POST /alerts/{id}/release` without a reason, then with `{"reason": "recovery team"}`. | 422 the first time. The second time, `RELEASE` and then `UNLOCK` are sent: the lock opens, B001 becomes `maintenance`, and the audit row records the reason. | `test_release_needs_a_reason_and_opens_the_lock` | Pass 2026-12-15 |
| TD-66 | A closed or unknown alert | Act on a resolved alert, and on alert 9999. | 409 `alert_not_open`, and 404. | `test_closed_or_missing_alerts_are_refused` | Pass 2026-12-15 |
| TD-67 | A wrong or forged RELEASE | Automated: a `RELEASE` naming a different alert, and an unsigned `RELEASE`. | `rejected` and `bad_sig` respectively; the bike stays frozen. | `test_release_for_another_alert_is_refused`, `test_unsigned_release_is_refused` | Pass 2026-12-15 |
| TD-68 | A second open theft alert | Automated: two alerts on one bike; resolve one. | The bike stays `frozen`. | `test_another_open_theft_alert_keeps_the_bike_frozen` | Pass 2026-12-15 |
| TD-69 | A polling bike | Automated: B001 in polling mode; resolve its alert. | The `RELEASE` is handed out by `GET /bikes/B001/commands`. | `test_theft_commands_go_to_polling_bikes` | Pass 2026-12-15 |
| TD-69b | Release starts watching again | Automated. | The detector is back in `PARKED_IDLE` at the bike's current position. | `test_release_rearms_detection` | Pass 2026-12-15 |

## Stage 6: Cloud detection

The automated tests are in `backend/tests/test_theft_cloud.py`.

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-70 | A theft decided in the cloud | `make sim scenario=theft speed=4 detect=cloud` | The backend decides at sample time 89 s, the same as edge mode. The bike logs `SIREN ON (backend)`; the siren sounds 13 s after the theft started (one-second batches at four times real speed). The alert is recorded as `cloud`, and B001 is `frozen`. | `test_backend_decides_theft_and_sends_siren_on`, `test_siren_on_from_the_backend_freezes_the_bike` | Pass 2026-12-15 |
| TD-71 | Edge against cloud during an outage | As TD-52, with `detect=cloud`. | In cloud mode there is no siren and no alert during the outage. After `make netem p=clear`, the backend decides and the siren sounds, 136 s after the theft started. In edge mode (TD-52), the siren sounded during the outage, 10 s after the theft started. | – | Pass 2026-12-15 |
| TD-72 | Harmless scenarios in the cloud | Automated: stream drift, knock and jump. | No alert. | `test_benign_scenarios_raise_nothing_in_the_cloud` | Pass 2026-12-15 |
| TD-73 | A cloud bike never decides by itself | Automated. | It sends only `MOTION_TELEMETRY` and never freezes on its own. | `test_cloud_bike_streams_and_does_not_decide` | Pass 2026-12-15 |
| TD-74 | Tracking from the stream | Automated. | Positions are added to `alert_positions` while the alert is open. | `test_stream_tracks_the_bike_while_the_alert_is_open` | Pass 2026-12-15 |
| TD-75 | Resolving a cloud alert | Automated: resolve; the bike confirms the `RELEASE`; the next batch arrives. | The bike is `available`, and the backend's detector is watching again. | `test_resolved_cloud_alert_unfreezes_and_rearms` | Pass 2026-12-15 |
| TD-76 | Telemetry during a ride | Automated: the bike is `in_ride`. | No parked-theft alert. | `test_in_ride_telemetry_is_ignored_by_the_parked_detector` | Pass 2026-12-15 |
| TD-77 | Polling and forged telemetry | Automated. | A polling bike's `POST /bikes/B001/telemetry` returns 204; a wrongly signed batch is refused. | `test_polling_bike_posts_telemetry`, `test_forged_telemetry_is_refused` | Pass 2026-12-15 |

## Stage 7: The live experiment runner

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-80 | The short run | `make sim`, then `make exp2-smoke` | 4 theft runs and 2 parked runs. `experiments/results/exp2/smoke/live_summary.csv`, `live_idle_bytes.csv` and `live_time_to_siren.png` are written. | – | Pass 2026-12-15 |
| TD-81 | The edge siren during an outage | Read the short run's summary. | Edge, outage: the siren sounded during the outage (1 of 1), and the alert was stored after the network returned. | – | Pass 2026-12-15 (siren at 10.0 s; alert stored 39.7 s after the decision) |
| TD-82 | The cloud siren waits for the network | Read the short run's summary. | Cloud, outage: no siren during the outage (0 of 1); the siren sounded only after the network returned. | – | Pass 2026-12-15 (78.0 s) |
| TD-83 | The cost of watching a parked bike | Read `live_idle_bytes.csv`. | Cloud mode sends far more data than edge mode while parked. | – | Pass 2026-12-15 (17,800 against 752 bytes a minute) |

## Stage 8: Leaving the service area during a ride

The automated tests are in `backend/tests/test_theft_ride.py`.

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-90 | A ride leaves and does not come back | `make theft-reset`; `make sim scenario=ride_out speed=4`; unlock `BIKE-B001` as rider1. | The bike log shows, in order: ride started, left the area, chirp, siren, `LOCK_WHEN_STOPPED … ok`, stopped, `LOCKED at stop`. The ride is `ended` with `system_theft`, flagged, and the fare is charged. B001 is `frozen`, and a `geofence_exit_ride` alert is open with the siren on. | `test_ride_out_escalates_in_order_and_locks_only_when_stopped`, `test_backend_ends_the_ride_for_the_system` | Pass 2026-12-15 (live: left the area at 74 s, chirp at 170 s, siren at 200 s, locked at 348 s) |
| TD-91 | The lock never closes while moving | Automated. | Every sample in the 10 s before the lock closes is slower than 0.5 m/s. | `test_ride_out_escalates_in_order_and_locks_only_when_stopped` | Pass 2026-12-15 |
| TD-92 | The ride warning does not freeze the bike | Automated. | A `geofence_exit_ride` alert naming the ride; the lock stays open. | `test_ride_warning_alert_does_not_freeze` | Pass 2026-12-15 |
| TD-93 | A ride that stays inside the area | `make sim scenario=ride_in speed=4`, then unlock. | No ride alert. | `test_ride_inside_raises_nothing` | Pass 2026-12-15 |
| TD-94 | A cloud-mode bike in a ride | Automated. | The bike still escalates and locks by itself. | `test_cloud_bike_still_escalates_on_its_own_in_a_ride` | Pass 2026-12-15 |
| TD-95 | LOCK_WHEN_STOPPED on a parked bike | Automated. | `rejected`. | `test_parked_bike_refuses_lock_when_stopped` | Pass 2026-12-15 |

## Stage 9: The operator page and failures

Open `localhost:8000/ops` and sign in as the operator. The automated tests are in `backend/tests/test_theft_ops.py`.

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-100 | A live alert on the map | With the page open, run `make sim scenario=theft speed=4`. | B001 turns red and the alert card appears within 3 s. Selecting it draws the trail and the timeline. | `test_state_has_area_bikes_and_open_alerts`, `test_alert_detail_has_trail_and_audit` | Pass 2026-12-15 (headless Chromium: the card appeared with the siren on and two timeline entries) |
| TD-101 | Actions from the page | Press Silence, then Resolve, on the card. | The card turns amber, then disappears; B001 turns green again; the timeline lists both actions with the operator's name. | (Stage 5 tests) | Pass 2026-12-15 (headless Chromium: Silence showed "silenced"; Resolve removed the card) |
| TD-102 | Only operators | Open `/ops/state` with no token and with a rider's token; then sign in to the page as rider1. | 401 and 403; the page says "This account is not an operator". | `test_state_needs_an_operator`, `test_page_is_served_without_data`, `test_page_reads_the_role_from_an_endpoint_that_exists` | Pass 2026-12-15. The browser check found that the page asked `/auth/me`, which does not exist, so every account, the operator included, was refused. Fixed to `/me`. |
| TD-103 | The backend goes down | With the page open, `docker compose stop backend`, then `start` it again. | A "Backend unreachable … showing data from …" banner, which clears when the backend is back. | – | Pass 2026-12-15 (headless Chromium: the banner appeared after 1.5 s and cleared 3.1 s after the restart) |
| TD-104 | The database goes down during a theft | `make sim scenario=theft speed=4`; `docker compose stop postgres`; wait 40 s; `docker compose start postgres`. | The siren sounds during the outage, and the alert is stored once afterwards. | – | Pass 2026-12-15 (stored 21 s after the decision) |
| TD-105 | The broker goes down during a theft | As TD-104, with `mosquitto`. | The siren sounds during the outage, and the alert is delivered once the broker is back. | – | Pass 2026-12-15 (21 s) |

## Rider app

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-110 | The rider sees why the ride ended | `make theft-reset`; `make sim scenario=ride_out speed=4`; unlock `BIKE-B001` in the app and stay on the ride screen. | Within 5 s of the bike locking, the app opens "Your ride was ended" with the ride number, end time, fare and "Under review". | `test_backend_ends_the_ride_for_the_system` (API) | Pass 2026-12-15 (API and emulator: ride #5 ended by the system, fare Rs 60.00, "Under review" shown) |
| TD-111 | Riders see only their own rides | `GET /rides/{id}` with another rider's token, and with an unknown ID. | 404 `ride_not_found` both times. | `test_rider_cannot_read_another_riders_ride` | Pass 2026-12-15 |
| TD-112 | The service area on the home screen | Sign in as rider1. | The home screen shows "Service area · Colombo central" and the dashed outline on a map. | – | Pass 2026-12-15 (emulator) |
| TD-113 | The map fails to load | Open the home screen with `/geofences/active` unreachable. | The map is hidden; the wallet, the package and "Scan to unlock" still work. | – | |
| TD-114 | The Rōda logo | Open the app signed out. | The sign-in screen shows the Rōda logo: the ō drawn as a wheel with a green hub and a bar above it, and රෝද in green beneath. | – | Pass 2026-12-15 (emulator) |

## Delivery after an outage

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-120 | An alert decided late in an outage | `exp2_live.py --kinds tow_out --runs 1 --profiles outage` | The siren sounds during the outage, and the alert is stored after the network returns. If the broker's confirmation is lost, the bike logs "not confirmed within 10 s; reconnecting", reconnects and resends. | – | Failed before the fix: for tow_out_001 and 004, the alert was never stored and the cloud never decided. Passed on 2026-12-15 after the fix: in edge mode the alert was stored 32 s after the decision; in cloud mode the siren sounded at 47 s. |

## Full bug test before the merge (2026-12-16)

Run on branch `ovini` before pull request #8 is merged, against the live Docker stack. Each part was run in order.

| Part | What was run | Result |
| --- | --- | --- |
| 1. Automated tests | `make test`, the app typecheck (`tsc`) and the app linter (`eslint`) | All 249 backend tests passed and the typecheck passed. The linter found 3 errors in `unlock.tsx` from the restyle (state read and set in a way the hooks rules forbid); they were fixed without changing the unlock timing, and the linter is now clean. |
| 2. Short experiment runs | `make exp1-smoke` and `make exp2-smoke` | Experiment 1: every unlock succeeded for MQTT and 5 s polling, on good 4G and in an outage, with no expired or rejected commands. Experiment 2: edge sounded the siren at 10 s in both profiles; cloud at 10 s on good 4G and at 47 s in the outage. All four alerts were stored. |
| 3. Theft use cases through the API | Parked theft, Silence, Resolve, False alarm, Release, leaving the area during a ride, and the 401/403 checks | 23 of 23 checks passed. A stolen bike is frozen and its unlock is refused with `bike_unavailable`; each operator action returns the bike to the right status; a ride that leaves the area ends as `system_theft` and is flagged; another rider cannot read that ride. |
| 4. Operator page in a browser | TD-100, TD-101 and TD-103 in headless Chromium | All passed. The alert card appeared 23.5 s after the scenario started; Silence and Resolve worked; the "Backend unreachable" banner appeared 1.6 s after the backend stopped and cleared 2.6 s after it restarted. |
| 5. Recovery | Theft with the database stopped, theft with the broker stopped, and a ride across a backend restart | 10 of 10 checks passed. With either service stopped, the bike still decided theft and sounded the siren; the alert was stored once, 4 s (database) and 1 s (broker) after the service came back. The ride stayed active across the backend restart and parked normally afterwards. |

Two findings, neither a bug:

- **Resolving while a theft recording is still playing raises a new alert a few seconds later**, because the bike is still being moved. This is the expected behaviour. When showing the operator actions, wait for `scenario … finished` in the bike log before pressing Resolve.
- **`end_reason` is empty for a ride the rider parked.** Only the theft path sets it (`system_theft`), and setting it on a normal park would need a change to the parking code. The docs now describe it this way.

On this machine Experiment 1 was run from a temporary copy with the database port changed to 5433, because `e2e_unlock.py` fixes the port at 5432 and another PostgreSQL uses that port here. The repository was not changed for this.

**Bug found afterwards, while tapping through the rider app:** the "Thanks for riding" screen sometimes went straight to the home screen. The ride screen checks every 5 s whether the system has ended the ride, and it kept checking while the park and summary screens were open on top of it, so once the park succeeded it sent the rider home. The check now runs only while the ride screen is shown. Retested on the emulator: the summary stayed up for over 30 s after parking at SPOT-001, and the leave-the-area scenario still switched the ride screen to "Your ride was ended" (after 25 s).

## Bug cycle across the whole scope (2026-12-16)

Checked: the automated tests, 36 API probes (login, unlock, park, rides, alerts and the bike endpoints, including concurrent unlocks of one bike and concurrent parks at one spot), the broker check and a theft in `security=tls` mode, a theft and the operator's commands in 5 s polling mode, an operator acting during a 50 s outage, the rider app's back button, restarting the app mid-ride and unlocking with the backend stopped, and a rerun of `make exp2-offline` (identical results).

| ID | Severity | Bug | Owner | State |
| --- | --- | --- | --- | --- |
| BC-1 | High | An operator's Resolve, False alarm, Release or Silence was lost if the bike was offline for longer than the command's 30 s lifetime. The bike stayed frozen (or sounding) for good, and the alert was already closed, so the operator could not try again. | Theft detection | **Fixed.** The sweeper resends such a command until the bike answers it. Retested live: resolve during a 50 s outage, and B001 was available again once the network returned. |
| BC-2 | High | In `security=tls` mode the generated certificates have no Authority Key Identifier, which Python 3.13+ refuses. The backend's health check fails (so `make sim security=tls` stops with an error), the bike cannot download the service area (the geofence rule is off), and polling bikes cannot reach the backend. MQTT over TLS still works. Seen with OpenSSL 4.1.1, which no longer adds the field by default. | Unlock feature (`make_certs.sh`) | Open: needs `subjectKeyIdentifier=hash` and `authorityKeyIdentifier=keyid,issuer` in the certificate extensions, then new certificates. |
| BC-3 | Medium | The operator page shows a stale detection mode and rule: a bike that ever ran cloud detection shows `cloud` from then on, and the rule always shows `fusion`. Display only. | Theft detection | Open |
| BC-4 | Low | Typed codes are case-sensitive: `bike-b001` gives "That QR code is not a bike". Camera scans are not affected. | Unlock feature | Open |
| BC-5 | Low | With the backend unreachable, the unlock screen ticks "Request sent" and then says "The bike did not unlock", although the request never reached the server. | Unlock feature | Open |

Not bugs: the first Android back press after a test was taken by Expo's development overlay; `make broker-check` briefly disconnects the real B001 because it logs in as B001; two broker tests failed only because the broker was switched to secure mode while they ran, and pass on the open broker.
