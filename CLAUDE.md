# MCS4302 Mobile Computing — Group Project

## Status
No code yet.

## Project: Smart Bike-Share for Sri Lanka
QR scan-to-unlock bike-share with simulated IoT smart locks and theft alerts. The scope is final: [docs/project-scope.md](docs/project-scope.md). If a change to the scope is made, add a dated entry to its "Revised summary" section with what changed and why. Submission deadline is **Dec 20, 2026**, with a final viva as the evaluation. Feature freeze Dec 7.

Research questions:
- **RQ1 — Unlock delivery:** MQTT push (QoS 0/1) vs HTTP polling (2–60 s) and long-polling under good 4G, weak 3G, lossy rural and outage network profiles. Measure unlock latency, success rate, expired/rejected commands, lock bytes, and radio-on time (RRC state model as battery proxy).
- **RQ2 — Theft detection:** GPS-only vs GPS + accelerometer fusion (threshold sweeps), and detection on the lock (edge, default) vs on the backend (cloud). Plus a service-area geofence: leaving it while locked is theft; in a ride it warns, then escalates. Measure detection vs false alarm rate, time to siren, siren success during outages, parked telemetry bytes.
- **Security:** park validation (spot empty + GPS within a radius set from measured drift; count false rejections) and command channel (per-lock MQTT credentials, topic access rules, TLS, HMAC-signed commands with ID + expiry). Measure TLS/signing overhead.

Stack and setup:
- React Native rider app, Python FastAPI backend, PostgreSQL (row locking for spot claims), Mosquitto MQTT, Leaflet operator dashboard.
- One Python lock simulator per bike, run in Docker with `cap_add: NET_ADMIN` so tc/netem can shape each lock's network (the dev machine is macOS).
- Theft detection is one shared Python module that runs on either the lock or the backend.
- No manual data collection (no time). GPS drift and accelerometer data come from public datasets (e.g. Mimir static GNSS, WISDM, Bike&Safe), replayed by the simulator; theft scenarios are composed from them, and knock/wind events are synthetic. State this as a limitation.
- Mocked: payments, packages (seeded plans), lock motor, notifications. Out of scope: BLE offline unlock, real hardware (ESP32 is a stretch goal), iOS, KYC.

## Project specification
Check work against the course project specification and read it before planning or making design decisions.

Key constraints to keep in mind:
- Assessment emphasis is **Design → Implement → Measure → Compare → Analyze → Conclude**, not UI polish. A basic mobile app alone is not enough.
- Experimentally evaluate **at least two** relevant technical measures (e.g. latency, CPU/memory, sync time, behavior under intermittent connectivity), with justification.
- Simulators/emulators are allowed; their limitations must be stated in the analysis.
- Private GitHub repo named `MobileComputing26_StudentID1_StudentID2`; commit throughout (history is reviewed); final version tagged `v1.0-final`.
- Recommended layout: `mobile_app/`, `backend/`, `experiments/{scripts,data,results}/`, `docs/`, `README.md`.
- Deliverables: report, repo, unlisted YouTube demo video, slides, `project_info.txt`.
