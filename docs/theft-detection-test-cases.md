# Theft Detection: Test Cases

Test cases for the theft detection feature (RQ2 and the service-area geofence), grouped by implementation stage. Stages are described in [theft-detection-implementation.md](theft-detection-implementation.md).

Each case lists the automated test that covers it, if any, and has a column for recording a manual run.

**Result column:** `Pass`, `Fail` (with a note), or blank if not run yet. Add the date and tester initials, e.g. `Pass 2026-12-15 OM`.

## How to run

All commands run from `backend/`.

| What | Command |
| --- | --- |
| Automated Stage 1 tests | `uv run pytest --noconftest tests/test_theft_detection.py -v` |
| One test | `uv run pytest --noconftest tests/test_theft_detection.py -v -k <test name>` |
| Trace table | `uv run python -m theft_detection.traces` |

`--noconftest` skips the shared database setup, which Stage 1 tests do not need.

## Shared test data

- **Parking spot (HOME):** 6.9271, 79.8612 (Colombo).
- **Test service area:** a 400 m × 400 m square centred on HOME. The boundary is 200 m from HOME on each side.
- **Synthetic traces** (in `theft_detection/traces.py`): one GPS fix per second with Gaussian drift (σ = 3 m), and one accelerometer window every 2 s.

| Trace | Content | Is theft? |
| --- | --- | --- |
| Theft | Parked for 30 s, then wheeled away east at 1.3 m/s with strong shaking (2.5 m/s²) | Yes |
| Drift only | Parked for 10 min, still | No |
| Multipath jump | Parked and still, but GPS reports a position 35 m away for 8 s | No |
| Knock | Parked, 4 s of strong shaking (3.0 m/s²), no movement | No |
| Wind | Parked, steady light shaking (0.4 m/s²) for 5 min | No |

## Default thresholds

| Setting | Value |
| --- | --- |
| GPS-only: distance, consecutive fixes | 25 m, 3 |
| Fusion: motion threshold (spread of \|a\| − g) | 0.8 m/s² |
| Fusion: sustained motion before chirp | 6 s |
| Fusion: distance after chirp, consecutive fixes | 10 m, 2 |
| Fusion: motion alone counts as theft after | 30 s |
| Fusion: quiet time to return to idle after a chirp | 20 s |
| Geofence: margin, consecutive fixes | 15 m, 3 |
| Ride: grace period, outer limit, chirp duration | 120 s, 500 m, 30 s |
| Stopped check: speed, duration | below 1 km/h (0.28 m/s), 10 s |

## Stage 1: Detector module

### Geometry and sensor processing

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-01 | Distance of one degree of latitude | Compute the distance from (0, 0) to (1, 0) | About 111.2 km | `test_haversine_one_degree_latitude` | |
| TD-02 | Metre offsets convert correctly | Offset HOME by 30 m east and 40 m north, then measure the distance | 50 m (±0.1 m) | `test_offset_round_trip` | |
| TD-03 | Inside / outside the service area | Check HOME, and a point 300 m east | HOME inside, 200 m from the boundary. A point 250 m east is outside by 50 m | `test_point_in_polygon_and_signed_distance` | |
| TD-04 | A still bike has no shaking | 4 s of constant gravity readings | 2 windows, both with spread 0 | `test_accel_windows_still_bike_has_no_spread` | |
| TD-05 | A shaking bike has shaking | Readings alternating ±3 m/s² around gravity | Spread about 3 m/s² | `test_accel_windows_shaking_has_spread` | |

### Parked: GPS-only vs fusion

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-06 | Theft, GPS-only rule | Replay the theft trace with GPS-only | One theft, reason `motion_theft` (trace table: at 59 s) | `test_theft_is_detected_by_both_rules[gps_only]` | |
| TD-07 | Theft, fusion rule | Replay the theft trace with fusion | One theft, reason `motion_theft` (trace table: at 42 s) | `test_theft_is_detected_by_both_rules[fusion]` | |
| TD-08 | Fusion warns first and is faster | Replay the theft trace under both rules | Fusion gives a chirp then theft, earlier than GPS-only | `test_fusion_chirps_first_and_detects_sooner` | |
| TD-09 | No false alarm from drift | Replay the drift trace under both rules | No theft | `test_no_false_alarm_on_benign_traces[*-drift_only]` | |
| TD-10 | No false alarm from a knock | Replay the knock trace under both rules | No theft | `test_no_false_alarm_on_benign_traces[*-knock]` | |
| TD-11 | No false alarm from wind | Replay the wind trace under both rules | No theft | `test_no_false_alarm_on_benign_traces[*-wind]` | |
| TD-12 | GPS jump | Replay the multipath trace under both rules | GPS-only: theft (a false alarm). Fusion: nothing | `test_gps_jump_fools_gps_only_but_not_fusion` | |
| TD-13 | A knock does not chirp | Replay the knock trace with fusion | No actions at all | `test_knock_does_not_even_chirp` | |
| TD-14 | Motion with no GPS | Strong shaking for 60 s, no GPS fixes | Chirp, then theft at 30 s or later | `test_long_motion_without_gps_is_theft` | |
| TD-15 | Calm after a chirp | 10 s of shaking, then 30 s quiet | Chirp, no theft, back to `PARKED_IDLE` | `test_chirp_then_calm_returns_to_idle` | |
| TD-16 | The detector does not change its input | Call `step` with a shaking sample | Original state unchanged; new state records the motion | `test_step_does_not_change_the_input_state` | |

### Geofence while parked

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-17 | Towed out of the area, no shaking | Parked 10 m inside the boundary; fixes 30 m outside | Theft, reason `geofence_exit_parked` | `test_parked_bike_taken_out_of_area_is_theft` | |
| TD-18 | Drift near the boundary | Parked 5 m inside; GPS wanders up to 5 m outside for 60 s | No actions (within the 15 m margin) | `test_parked_near_boundary_drift_within_margin_is_ignored` | |

### In a ride: leaving the service area

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-19 | Ride out and stop | Ride east at 5 m/s for 250 s, out of the area, then stop for 30 s | In order: rider warning, ride chirp (≥ 120 s after the warning), ride siren (≥ 30 s after the chirp), lock pending, lock now. Never locks while moving. Locks only after 10 s stopped | `test_ride_out_of_area_escalates_then_locks_only_when_stopped` | |
| TD-20 | Far outside skips the grace period | Same ride with the outer limit set to 300 m | Ride chirp comes before the 120 s grace period ends | `test_far_outside_skips_the_grace_period` | |
| TD-21 | Rider comes back | Ride 300 m east, then back to HOME | Rider warning, then `returned`. Ends in `IN_RIDE` | `test_rider_who_comes_back_is_not_escalated` | |
| TD-22 | No service area set | Same ride as TD-19 with no area | No actions | `test_ride_without_service_area_never_escalates` | |
| TD-23 | Cloud "lock when stopped" | Backend command during a ride; ride 20 s, then stop for 20 s | No lock while moving; `lock_now` after the stop | `test_cloud_lock_when_stopped_waits_for_stop` | |
| TD-24 | End of ride parks the bike | End a ride at a given spot | `PARKED_IDLE`, watching from that spot | `test_end_ride_parks_at_the_given_spot` | |

### Trace table

| ID | Scenario | Steps | Expected | Result |
| --- | --- | --- | --- | --- |
| TD-25 | Trace table | Run `uv run python -m theft_detection.traces` | 10 rows. All `correct`, except multipath jump with GPS-only, which is `FALSE ALARM`. Fusion detects the theft earlier than GPS-only | |

## Stage 2: Sensor data and offline evaluation

Run from the repository root. `make exp2-data` downloads about 120 MB on its first run.

| ID | Scenario | Steps | Expected | Result |
| --- | --- | --- | --- | --- |
| TD-30 | Drift statistics | `make exp2-data` | Prints drift from the parked position and from the surveyed point. `experiments/results/exp2/drift.csv` has one row per phone and session plus an `all` row. Recorded: p50 1.27 m, p95 7.37 m, p99 14.03 m (12 sessions, 202.7 h) | Pass 2026-12-14 |
| TD-31 | Scenarios composed | Same run; open `experiments/data/exp2/scenarios/index.csv` | 300 scenarios, counts per kind as in the implementation doc | Pass 2026-12-14 |
| TD-32 | Offline sweep outputs | `make exp2-offline` | `detection.csv`, `detection_by_kind.csv`, `geofence.csv`, `tradeoff.png`, `geofence_margin.png`, `delay.png` written | Pass 2026-12-14 |
| TD-33 | Fusion beats GPS-only at the defaults | Read the "Default thresholds" table printed by TD-32 | Both detect 40/40 thefts. GPS-only: 27/160 benign scenarios alarm, all GPS jumps. Fusion: 0/160. Median time to siren: GPS-only 24.5 s, fusion 10 s | Pass 2026-12-14 |
| TD-34 | GPS-only can't match fusion by tuning | Read `detection.csv`, GPS-only rows | GPS-only reaches 0 false alarms only at 50 m, with a median time to siren of 44.5 s or more | Pass 2026-12-14 |
| TD-35 | Motion threshold too low | Read `detection.csv`, fusion rows with `motion_std` 0.3 and 0.5 | False alarms appear, all from wind: 25/30 wind scenarios at 0.3 and 11/30 at 0.5. Steady wind above the threshold counts as 30 s of continuous motion, which the rule treats as theft. From 0.8 upwards, none | Pass 2026-12-14 |
| TD-36 | Geofence margin | Read the "Geofence margin" table printed by TD-32 | Parked false alarms near the boundary: 4/40 at 0 m, 0/40 from 15 m (about twice the p95 drift). All 20 tow-outs caught at every margin | Pass 2026-12-14 |
| TD-37 | Lock never closes while moving | Same table, `ride_exit` columns | 20/20 rides out of the area end locked; 0 locked while moving. Riding along the boundary gives no false warning from a 2 m margin | Pass 2026-12-14 |

## Stage 3: Database and geofence API

Run from the repository root with the stack up (`make up`). Automated tests are in `backend/tests/test_geofence.py`.

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-40 | Migration and seed | `make migrate seed` | Succeeds. On a database seeded before: "added the operator and service area" | – | Pass 2026-12-14 |
| TD-41 | Migration round trip | `cd backend && uv run alembic downgrade -1 && uv run alembic upgrade head && uv run alembic check` | Both directions run; "No new upgrade operations detected" | – | Pass 2026-12-14 |
| TD-42 | Geofence API | `curl localhost:8000/geofences/active` | Version 1, "Colombo central", 5 corners, margin 15 | `test_active_geofence`, `test_geofence_needs_no_login` | Pass 2026-12-14 |
| TD-43 | Spots well inside the area | Automated | Every seeded spot is more than 100 m inside the boundary | `test_every_spot_is_well_inside_the_service_area` | Pass 2026-12-14 |
| TD-44 | No active area | Automated | 404 `no_active_geofence` | `test_no_active_geofence_is_404` | Pass 2026-12-14 |
| TD-45 | One active area only | Automated | A second active version is refused by the database | `test_only_one_geofence_can_be_active` | Pass 2026-12-14 |
| TD-46 | Role in the login token | Sign in as `rider1@example.com` / `rider-pass` and as `operator@example.com` / `operator-pass`; decode the token's middle part | Role claim `rider` and `operator`; `GET /me` shows the same role | `test_token_carries_role` | Pass 2026-12-14 |
| TD-47 | Operator check | Automated | Operator passes; rider gets 403 `operator_only` | `test_require_operator` | Pass 2026-12-14 |
| TD-48 | Frozen bike can't be rented | Set B001's status to `frozen`; unlock it as rider1 | 409 `bike_unavailable` | `test_frozen_bike_cannot_be_rented` | Pass 2026-12-14 |
| TD-49 | Existing tests unaffected | `TEST_POSTGRES_PORT=5433 make test` | All tests pass (189) | – | Pass 2026-12-14 |

## Stage 4: Edge detection, siren, alert and freeze

Run from the repository root with the Docker stack. Watch the bike with `docker compose --profile app logs -f bike`. Reset B001 between live runs with `make theft-reset`. Automated tests are in `backend/tests/test_theft_edge.py`.

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-50 | Theft on a parked bike | `make sim scenario=theft speed=4` | Bike log: `SIREN chirp`, `SIREN ON`, `THEFT decided at 89 s ... 10 s after the theft started`, `ALERT ... acknowledged`. One open `motion_theft` alert (edge, fusion, siren on). B001 `frozen`, its spot released | `test_alert_is_stored_freezes_the_bike_and_is_acknowledged` | Pass 2026-12-15 |
| TD-51 | Frozen bike can't be rented | Scan `BIKE-B001` in the rider app, or unlock it through the API | "This bike is unavailable" / 409 `bike_unavailable` | `test_frozen_bike_is_refused_by_the_unlock_api` | Pass 2026-12-15 (API) |
| TD-52 | Theft during a network outage | `make theft-reset`; `make sim scenario=theft speed=4`; at once `make netem p=outage`; wait 45 s; `make netem p=clear` | Siren sounds during the outage; no alert in the database. The alert arrives about 1 s after the network returns (27.6 s after it was raised) | – | Pass 2026-12-15 |
| TD-53 | Duplicate alert | Automated: the same `ALERT` sent twice | One `alerts` row; both get the same `ALERT_ACK` | `test_resent_alert_is_stored_once_and_acknowledged_again` | Pass 2026-12-15 |
| TD-54 | Contact lost | Automated: heartbeat older than 120 s, then a heartbeat | One `contact_lost` alert (decided on the backend); closed by the next heartbeat. Bikes that never sent a heartbeat raise nothing | `test_contact_lost_is_raised_once_and_closed_by_the_next_heartbeat`, `test_bikes_without_theft_detection_never_lose_contact` | Pass 2026-12-15 |
| TD-55 | Polling bike | `make theft-reset`; `make sim mode=poll scenario=theft speed=4` | Same as TD-50; the `ALERT_ACK` comes back in the HTTP response (12 ms) | `test_polling_bike_gets_its_alert_ack_in_the_response` | Pass 2026-12-15 |
| TD-56 | Siren limits | Automated | Stops itself after 60 s; 30 s cooldown; at most 6 starts an hour; a tampered siren never sounds; sounding drains the battery faster | `test_siren_*`, `test_tampered_siren_never_sounds` | Pass 2026-12-15 |
| TD-57 | Frozen survives a reboot | Automated: raise an alert, restart the bike | Still frozen; the alert is still queued; no second alert from the same scenario | `test_alert_freezes_the_bike_and_survives_a_reboot`, `test_frozen_bike_does_not_decide_again_after_a_reboot` | Pass 2026-12-15 |
| TD-58 | Forged ALERT_ACK | Automated | Ignored; the alert stays queued | `test_alert_ack_stops_the_resends` | Pass 2026-12-15 |
| TD-59 | Benign scenarios on the bike | Automated: `drift`, `knock`, `jump` replayed on the bike | No alert, not frozen | `test_edge_detection_on_replayed_scenarios` | Pass 2026-12-15 |
| TD-50b | Experiment 1 traffic unchanged | `make sim` without `scenario`/`theft` | Bike log has no `theft detection on`; no heartbeats | `test_heartbeat_carries_health_only_with_theft_detection` | Pass 2026-12-15 |

## Stage 5: Operator actions

Operator: `operator@example.com` / `operator-pass`. Get a token with `POST /auth/login`, or use the API docs at `localhost:8000/docs` (Authorize button). Automated tests are in `backend/tests/test_theft_operator.py`.

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-60 | Operator lists open alerts | After TD-50, `GET /alerts` as operator | The B001 `motion_theft` alert, `open`, siren on | `test_operator_lists_open_alerts` | Pass 2026-12-15 |
| TD-61 | Only operators can act | `POST /alerts/{id}/silence` with no token, then with a rider token | 401, then 403 | `test_alerts_need_the_operator_role` | Pass 2026-12-15 |
| TD-62 | Silence | `POST /alerts/{id}/silence` | Alert `silenced`; bike log `SIREN OFF (operator)`; command `SIREN_OFF` acked `ok`; B001 still `frozen`; audit row `silence` | `test_silence_queues_siren_off_and_is_audited`, `test_siren_off_ack_is_recorded`, `test_theft_commands_go_out_over_mqtt` | Pass 2026-12-15 (live) |
| TD-63 | Resolve | `POST /alerts/{id}/resolve`, then scan BIKE-B001 as rider1 | Bike log `RELEASED by operator`; B001 `available`; unlock returns 201 | `test_resolve_unfreezes_the_bike_once_it_acknowledges_the_release` | Pass 2026-12-15 (live) |
| TD-64 | False alarm | `POST /alerts/{id}/false-alarm` | Alert `false_alarm`; B001 `available` | `test_false_alarm_is_recorded_as_such` | Pass 2026-12-15 |
| TD-65 | Release for recovery | `POST /alerts/{id}/release` without a reason, then with `{"reason":"recovery team"}` | 422, then RELEASE + UNLOCK: lock open, B001 `maintenance`, audit row with the reason | `test_release_needs_a_reason_and_opens_the_lock` | Pass 2026-12-15 |
| TD-66 | Closed or unknown alert | Act on a resolved alert; on id 9999 | 409 `alert_not_open`; 404 | `test_closed_or_missing_alerts_are_refused` | Pass 2026-12-15 |
| TD-67 | Wrong or forged RELEASE | Automated: RELEASE naming another alert; unsigned RELEASE | `rejected`; `bad_sig`; bike stays frozen | `test_release_for_another_alert_is_refused`, `test_unsigned_release_is_refused` | Pass 2026-12-15 |
| TD-68 | Second open theft alert | Automated: two alerts, resolve one | Bike stays `frozen` | `test_another_open_theft_alert_keeps_the_bike_frozen` | Pass 2026-12-15 |
| TD-69 | Polling bike | Automated: B001 in poll mode, resolve | RELEASE handed out by `GET /bikes/B001/commands` | `test_theft_commands_go_to_polling_bikes` | Pass 2026-12-15 |
| TD-69b | Release re-arms detection | Automated | Detector back to `PARKED_IDLE` at the bike's position | `test_release_rearms_detection` | Pass 2026-12-15 |

## Stage 6: Cloud detection

Automated tests are in `backend/tests/test_theft_cloud.py`. Reset B001 between live runs with `make theft-reset`.

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-70 | Cloud theft | `make sim scenario=theft speed=4 detect=cloud` | Backend decides at sample t = 89 s (same as edge); bike `SIREN ON (backend)`, siren 13 s after the theft started (1 s batching at 4× replay); alert `cloud`, B001 `frozen` | `test_backend_decides_theft_and_sends_siren_on`, `test_siren_on_from_the_backend_freezes_the_bike` | Pass 2026-12-15 |
| TD-71 | Edge vs cloud in an outage | As TD-52, with `detect=cloud` | Cloud: no siren and no alert during the outage; after `make netem p=clear` the backend decides and the siren sounds 136 s after the theft started. Edge (TD-52): siren during the outage, 10 s after | – | Pass 2026-12-15 |
| TD-72 | Benign scenarios in the cloud | Automated: drift, knock, jump streamed | No alert | `test_benign_scenarios_raise_nothing_in_the_cloud` | Pass 2026-12-15 |
| TD-73 | Cloud bike never decides | Automated | Only `MOTION_TELEMETRY` sent; never frozen by itself | `test_cloud_bike_streams_and_does_not_decide` | Pass 2026-12-15 |
| TD-74 | Tracking from the stream | Automated | Positions in `alert_positions` while the alert is open | `test_stream_tracks_the_bike_while_the_alert_is_open` | Pass 2026-12-15 |
| TD-75 | Resolve a cloud alert | Automated: resolve, RELEASE acked, next batch | Bike `available`; the backend's detector is back to watching | `test_resolved_cloud_alert_unfreezes_and_rearms` | Pass 2026-12-15 |
| TD-76 | Ride telemetry | Automated: bike `in_ride` | No parked-theft alert | `test_in_ride_telemetry_is_ignored_by_the_parked_detector` | Pass 2026-12-15 |
| TD-77 | Polling and forged telemetry | Automated | Polling `POST /bikes/B001/telemetry` 204; bad signature refused | `test_polling_bike_posts_telemetry`, `test_forged_telemetry_is_refused` | Pass 2026-12-15 |

## Stage 7: Experiment 2 live runner

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-80 | Smoke run | `make sim`, then `make exp2-smoke` | 4 theft runs and 2 idle runs; `experiments/results/exp2/smoke/live_summary.csv`, `live_idle_bytes.csv`, `live_time_to_siren.png` written | – | Pass 2026-12-15 |
| TD-81 | Edge siren during an outage | In the smoke summary | edge/outage: siren during outage 1/1, alert stored after the network returned | – | Pass 2026-12-15 (10.0 s; alert after 39.7 s) |
| TD-82 | Cloud siren waits for the network | In the smoke summary | cloud/outage: siren during outage 0/1, siren only after the network returned | – | Pass 2026-12-15 (78.0 s) |
| TD-83 | Parked cost | `live_idle_bytes.csv` | Cloud sends far more than edge while parked | – | Pass 2026-12-15 (17,800 vs 752 B/min) |

## Stage 8: Leaving the service area during a ride

Automated tests are in `backend/tests/test_theft_ride.py`.

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-90 | Ride leaves and does not return | `make theft-reset`; `make sim scenario=ride_out speed=4`; unlock BIKE-B001 as rider1 | Bike log in order: ride started, left the area, chirp, siren, `LOCK_WHEN_STOPPED … ok`, stopped, `LOCKED at stop`. Ride `ended`, `system_theft`, flagged, fare charged; B001 `frozen`; alert `geofence_exit_ride` open with siren on | `test_ride_out_escalates_in_order_and_locks_only_when_stopped`, `test_backend_ends_the_ride_for_the_system` | Pass 2026-12-15 (live: left at 74 s, chirp 170 s, siren 200 s, locked 348 s) |
| TD-91 | Never locks while moving | Automated | Every sample in the 10 s before the lock is under 0.5 m/s | `test_ride_out_escalates_in_order_and_locks_only_when_stopped` | Pass 2026-12-15 |
| TD-92 | Warning does not freeze | Automated | `geofence_exit_ride` alert with the ride id; lock still open | `test_ride_warning_alert_does_not_freeze` | Pass 2026-12-15 |
| TD-93 | Ride inside the area | `make sim scenario=ride_in speed=4`, unlock | No ride alert | `test_ride_inside_raises_nothing` | Pass 2026-12-15 |
| TD-94 | Cloud bike in a ride | Automated | The bike still escalates and locks by itself | `test_cloud_bike_still_escalates_on_its_own_in_a_ride` | Pass 2026-12-15 |
| TD-95 | LOCK_WHEN_STOPPED on a parked bike | Automated | `rejected` | `test_parked_bike_refuses_lock_when_stopped` | Pass 2026-12-15 |

## Stage 9: Operator dashboard and fallbacks

Open `localhost:8000/ops` and sign in as `operator@example.com` / `operator-pass`. Automated tests are in `backend/tests/test_theft_ops.py`.

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-100 | Live alert on the map | Page open; `make sim scenario=theft speed=4` | B001 turns red; the alert card appears within 3 s; selecting it draws the trail and timeline | `test_state_has_area_bikes_and_open_alerts`, `test_alert_detail_has_trail_and_audit` | Pass 2026-12-15 (headless Chromium: card for alert #214 appeared, siren on, 2 timeline entries) |
| TD-101 | Actions from the page | Silence, then Resolve on the card | Card turns amber, then disappears; B001 back to green; timeline lists both with the operator | (Stage 5 tests) | Pass 2026-12-15 (headless Chromium: Silence showed "silenced", Resolve removed the card) |
| TD-102 | Only operators | Open `/ops/state` with no token / a rider token; sign in on the page as rider1 | 401 / 403; "This account is not an operator" | `test_state_needs_an_operator`, `test_page_is_served_without_data`, `test_page_reads_the_role_from_an_endpoint_that_exists` | Pass 2026-12-15 (API). The browser check found the page asked `/auth/me` (404), so every account, the operator included, was refused; fixed to `/me` |
| TD-103 | Backend down | Page open; `docker compose stop backend`; then `start` | Banner "Backend unreachable … showing data from …"; clears when the backend is back | – | Pass 2026-12-15 (headless Chromium: banner after 1.5 s, cleared 3.1 s after restart) |
| TD-104 | Database down during a theft | `make sim scenario=theft speed=4`; `docker compose stop postgres`; 40 s; `docker compose start postgres` | Siren during the outage; alert stored after it, once | – | Pass 2026-12-15 (stored 21 s after the decision) |
| TD-105 | Broker down during a theft | As TD-104 with `mosquitto` | Siren during the outage; alert delivered after the broker is back | – | Pass 2026-12-15 (21 s) |

## Rider app

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-110 | Rider sees why the ride ended | `make theft-reset`; `make sim scenario=ride_out speed=4`; unlock BIKE-B001 in the app and stay on the ride screen | Within 5 s of the bike locking, the app opens "Your ride was ended" with the ride number, end time, fare and "Under review" | `test_backend_ends_the_ride_for_the_system` (API) | Pass 2026-12-15 (API and emulator: ride #5 ended by the system, fare Rs 60.00, "Under review" shown) |
| TD-111 | Riders only see their own rides | `GET /rides/{id}` with another rider's token, and with an unknown id | 404 `ride_not_found` | `test_rider_cannot_read_another_riders_ride` | Pass 2026-12-15 |
| TD-112 | Service area on the home screen | Sign in as rider1 | Home shows "Service area · Colombo central" and the dashed polygon on the map | – | Pass 2026-12-15 (emulator) |
| TD-113 | Map fails to load | Home with `/geofences/active` unreachable | The map block is hidden; wallet, package and Scan to unlock still work | – | |

## Delivery after an outage

| ID | Scenario | Steps | Expected | Automated test | Result |
| --- | --- | --- | --- | --- | --- |
| TD-120 | Alert decided late in an outage | `exp2_live.py --kinds tow_out --runs 1 --profiles outage` | The siren sounds during the outage; the alert is stored after the network returns. If the broker's confirmation is lost, the bike logs "not confirmed within 10 s; reconnecting", reconnects and resends | – | Fail before the fix (tow_out_001 and 004: alert never stored, cloud never decided); pass 2026-12-15 after it (edge stored 32 s after the decision, cloud siren at 47 s) |

