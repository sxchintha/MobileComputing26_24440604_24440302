# Smart Bike-Share for Sri Lanka

MCS4302 Mobile Computing group project: QR scan-to-unlock bike-share with simulated IoT smart locks and theft alerts. Scope: [docs/project-scope.md](docs/project-scope.md).

## Layout

- `mobile_app/` — React Native rider app
- `backend/` — FastAPI backend, lock simulator, shared theft-detection module
- `experiments/scripts/` — experiment runners
- `experiments/data/` — input datasets and raw measurements
- `experiments/results/` — processed results and plots
- `docs/` — scope, report, design notes; app and dashboard wireframes in [docs/wireframes.md](docs/wireframes.md); name and logo options in [docs/logo-options.md](docs/logo-options.md)

## Running locally

```bash
cp .env.example .env   # then replace the two change-me secrets
make up migrate seed
```

This starts PostgreSQL (`localhost:5432`), Mosquitto (`localhost:1883`) and a router container, then creates the database tables and test data. Run the backend (`localhost:8000`, API docs at `/docs`) in one of two ways, not both at once:

- **On the host, for development:** `make api`, and `make bike id=B001` in a second terminal. Network profiles do not affect this bike.
- **In Docker, with a shaped network:** `make sim` starts the backend and bike B001 in containers. `make logs` follows them and `make down` stops everything.

`make test` runs the backend tests. `make e2e` sends unlocks through the containers under outage and good 4G profiles in each delivery mode; it uses its own database and bike, and removes any running backend and bike containers.

### Delivery modes

A bike gets its commands over MQTT (`mqtt`, the default), by asking over HTTP every few seconds (`poll`), or with HTTP requests the backend holds open for up to 25 s (`longpoll`):

```bash
make sim mode=poll interval=5
make bike id=B001 mode=longpoll
```

Both targets also set the bike's `delivery_mode` in the database, which decides where the backend sends its commands. Run without `mode`, they switch the bike back to MQTT.

### Network shaping

Locks run on `lock_net` (172.30.0.0/24) and reach the broker (172.31.0.11) and backend on `server_net` (172.31.0.0/24) only through the router (172.30.0.2 / 172.31.0.2). The router applies tc/netem to both directions, because Docker Desktop's kernel has no `ifb` for shaping a container's incoming traffic.

A lock container joins `lock_net`, needs `cap_add: NET_ADMIN`, and at startup sends server traffic through the router and drops its default route so nothing bypasses it (see [entrypoint.sh](backend/bike_simulator/entrypoint.sh)).

Switch the profile for all locks:

```bash
experiments/scripts/netem_profile.sh weak3g   # good4g | weak3g | lossy | outage | clear
```

## Theft detection

The shared detector is in `backend/theft_detection/` and runs on the bike (edge, the default) or on the backend (cloud). To replay a scenario on bike B001:

```bash
make theft-reset                          # close alerts, end test rides, reset B001
make sim scenario=theft speed=4           # also: tow, knock, wind, drift, ride_out, ride_in
make sim scenario=theft detect=cloud      # let the backend decide instead of the bike
make netem p=outage                       # cut the bike's network; make netem p=clear restores it
```

The operator page is at http://localhost:8000/ops. Details: [docs/theft-detection-use-cases.md](docs/theft-detection-use-cases.md).

## Experiments

| Experiment | Command | Results |
| --- | --- | --- |
| Experiment 1: unlock delivery | `make exp1` (smoke run: `make exp1-smoke`) | `experiments/results/exp1/`, `experiments/results/exp1_keepalive/` |
| Experiment 2: theft detection, offline | `make exp2-data`, then `make exp2-offline` | `experiments/results/exp2/` |
| Experiment 2: edge vs cloud, live | `make exp2` (smoke run: `make exp2-smoke`) | `experiments/results/exp2/live_*` |
| Park validation | `cd backend && PYTHONPATH=. uv run python ../experiments/scripts/park_validation.py` | `experiments/results/park_validation/` |
