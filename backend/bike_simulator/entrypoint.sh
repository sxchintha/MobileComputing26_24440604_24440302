#!/bin/sh
# Send server traffic through the router, where netem shapes it, and remove every other way out.
set -eu
ip route replace 172.31.0.0/24 via 172.30.0.2
ip route del default 2>/dev/null || true
[ -z "$(ip route show default)" ] || { echo "a default route remains" >&2; exit 1; }
exec python -m bike_simulator
