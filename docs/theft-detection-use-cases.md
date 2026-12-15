# Theft Detection: Use Cases

The main use cases for RQ2 (theft detection and the service-area geofence), how to run each one, and the key results. Details: [theft-detection-implementation.md](theft-detection-implementation.md); manual checks: [theft-detection-test-cases.md](theft-detection-test-cases.md).

## The story in 30 seconds

Each bike watches its own GPS and accelerometer. **GPS alone** cries wolf when GPS jumps; **GPS + accelerometer (fusion)** only acts when the bike is really moving, so it is both faster and quieter. The same detector code runs **on the bike (edge)** or **on the backend (cloud)**. Edge keeps working when the network is down and sends 24× less data while parked; cloud needs the network to sound the siren. A **service-area geofence** catches a bike towed away, and during a ride it warns, then chirps, sounds the siren and locks the bike only once it has stopped. All commands (siren off, release, lock when stopped) are **signed, per bike, operator-only and audited**.

## Setup (once)

```bash
make up migrate seed          # database, broker, router; tables and seed data
make sim                      # backend + bike B001 in Docker
```

- Rider app: rider1@example.com / rider-pass. Operator page: [localhost:8000/ops](http://localhost:8000/ops), operator@example.com / operator-pass.
- Watch the bike: `docker compose --profile app logs -f bike`.
- Between runs: `make theft-reset` (development only: closes B001's alerts, ends a test ride, clears the bike's saved state).

## Use case walkthrough (about 8 minutes)

| # | Show | Do | Point out |
| --- | --- | --- | --- |
| 1 | Operator page | Sign in at `/ops` | Service area (dashed), bikes by status, no open alerts |
| 2 | Theft, edge | `make sim scenario=theft speed=4` | Bike log: chirp → `SIREN ON` → `THEFT decided … 10.0 s after the theft started` → alert acknowledged. On the page B001 turns red, the alert appears, the trail grows |
| 3 | Frozen bike | Scan BIKE-B001 in the rider app | "This bike is unavailable" |
| 4 | Operator actions | Silence, then Resolve on the card | Bike log `SIREN OFF (operator)`, `RELEASED by operator`; timeline shows who did what; B001 green again |
| 5 | Edge in an outage | `make theft-reset`; `make sim scenario=theft speed=4`; at once `make netem p=outage`; after 45 s `make netem p=clear` | Siren sounds with no network; the alert arrives after the network returns |
| 6 | Cloud in an outage | Same with `detect=cloud` | No siren until the network returns: the weakness of cloud detection |
| 7 | Ride leaves the area | `make theft-reset`; `make sim scenario=ride_out speed=4`; unlock BIKE-B001 in the app | Log: left the area → chirp → siren → `LOCK_WHEN_STOPPED` → `LOCKED at stop`. The ride ends as `system_theft`, flagged for review |
| 8 | Security | `curl -X POST localhost:8000/alerts/1/silence` (401); with a rider token (403) | Only operators act; every command to the bike is signed, and the bike refuses a forged or mismatched RELEASE (tests TD-67) |

Finish with `make theft-reset` and `make sim`.

## Data to show

| Result | File | Headline |
| --- | --- | --- |
| GPS drift (sets radii) | `experiments/results/exp2/drift.csv` | 6 phones, 203 h: p50 1.3 m, **p95 7.4 m**, p99 14 m → geofence margin 15 m, park radius 15 m |
| GPS-only vs fusion | `experiments/results/exp2/tradeoff.png`, `detection.csv` | 40 thefts, 160 benign scenarios (28 parked hours). GPS-only (25 m, 3 fixes): 100 % detected, **16.9 % of benign scenarios false-alarm**, median 24.5 s. Fusion: 100 % detected, **0 false alarms**, median **10 s** |
| Detection delay | `experiments/results/exp2/delay.png` | Fusion p95 14 s vs GPS-only p95 32 s |
| Geofence margin | `experiments/results/exp2/geofence_margin.png`, `geofence.csv` | 0 m margin: 10 % false alarms at the boundary; **15 m: 0 %**; towed bikes 20/20 detected; ride exits 20/20 warned and locked, **0 locked while moving** |
| Edge vs cloud, live | `experiments/results/exp2/live_summary.csv`, `live_time_to_siren.png` | 80 runs (carried and towed × edge/cloud × 4 profiles, 5 each): **all detected, all alerts stored**. Median time to siren 10–12 s on good 4G, weak 3G and lossy for both modes. **Outage: edge 10–12 s with the siren during the outage (10/10); cloud 47 s, only after the network returned (0/10 during the outage)**. Edge alert reached the database a median 37–40 s after the decision |
| Parked cost | `experiments/results/exp2/live_idle_bytes.csv` | **Edge 752 B/min** (heartbeats) vs **cloud 18,694 B/min** (heartbeats + motion stream), about 25× more |
| Fallbacks | implementation doc, "Fallback checklist" | DB down and broker down during a theft: siren still sounds; alert stored 21 s later, once |

The live numbers above are from the full `make exp2` run on 2026-12-15 (80 theft runs plus two 2-minute parked runs). The first full run exposed a bug: after an outage the bike could wait forever for a lost broker confirmation, so some alerts never arrived. It was fixed (the bike reconnects after 10 s and resends) and the whole live run was repeated; see TD-120.

## Re-run it yourself

```bash
make exp2-data        # download GNSS + WISDM, drift stats, 300 scenarios (first run ~120 MB)
make exp2-offline     # threshold sweep, CSVs and plots (~1 min)
make sim
make exp2-smoke       # live edge vs cloud, short (~8 min)
make exp2             # live, full (~2.5 h)
cd backend && uv run python -m theft_detection.traces   # detector on built-in traces, no Docker
```

## Common questions

- **Why fusion?** GPS drifts (p95 7.4 m) and sometimes jumps 30+ m. The accelerometer proves the bike is really moving, so fusion can use a smaller distance (10 m) without false alarms, which makes it faster too.
- **Why edge by default?** The siren must sound when the thief is there, and thieves can be where signal is weak. Edge works with no network, and it is cheaper on data and battery. Cloud is easier to update and audit, but measurably slower to raise the siren under poor networks.
- **Could someone abuse the siren or the release?** Commands are HMAC-signed per bike, with an ID and an expiry. Broker access rules stop a bike from publishing as another. Operator actions need the operator role and are audited. The bike enforces its own siren limits (60 s on, 30 s cooldown, 6 an hour), which no command can override.
- **Why not lock immediately when a rider leaves the area?** Locking a moving wheel could injure the rider. The bike warns, waits through a grace period, then locks only after 10 s stopped.
- **What if the network, DB or broker fails?** The bike decides by itself and queues the signed alert on disk, resending it until it is acknowledged; the backend stores it once (by sequence number). Tested live (F1–F4).

## Limitations to state

- Simulated bikes in Docker; netem profiles approximate real networks; one bike per live run.
- GPS drift comes from phones (not a bike-mounted receiver). Motion comes from WISDM (a phone in a pocket, not a bike frame). Knocks, wind, GPS jumps and ride vibration are synthetic.
- Live results have 5 runs per cell, enough for the large edge vs cloud differences but not for fine comparisons between profiles; scenario time has 1 s resolution; cloud batches once a second.
- Payload bytes leave out MQTT/TCP/TLS overhead.
- The backend's cloud detector state is in memory.
- Not built: rider-app warnings, ride position stream, dashboard history and service-area editor, real hardware.
