# Smart Bike-Share for Sri Lanka

MCS4302 Mobile Computing group project: QR scan-to-unlock bike-share with simulated IoT smart locks and theft alerts. Scope: [docs/project-scope.md](docs/project-scope.md).

## Layout

- `mobile_app/` — React Native rider app
- `backend/` — FastAPI backend, lock simulator, shared theft-detection module
- `experiments/scripts/` — experiment runners
- `experiments/data/` — input datasets and raw measurements
- `experiments/results/` — processed results and plots
- `docs/` — scope, report, design notes

## Running locally

```bash
cp .env.example .env
docker compose up -d --build
```

This starts PostgreSQL (`localhost:5432`), Mosquitto (`localhost:1883`) and a router container.

### Network shaping

Locks run on `lock_net` (172.30.0.0/24) and reach the broker (172.31.0.11) and backend on `server_net` (172.31.0.0/24) only through the router (172.30.0.2 / 172.31.0.2). The router applies tc/netem to both directions, because Docker Desktop's kernel has no `ifb` for shaping a container's incoming traffic.

A lock container joins `lock_net`, needs `cap_add: NET_ADMIN`, and at startup sends server traffic through the router and drops its default route so nothing bypasses it:

```bash
ip route add 172.31.0.0/24 via 172.30.0.2 && ip route del default
```

Switch the profile for all locks:

```bash
experiments/scripts/netem_profile.sh weak3g   # good4g | weak3g | lossy | outage | clear
```
