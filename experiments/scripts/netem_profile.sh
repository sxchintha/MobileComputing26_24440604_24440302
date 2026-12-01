#!/usr/bin/env bash
# Apply a network profile to all lock traffic by shaping both router interfaces.
set -euo pipefail

usage() { echo "usage: $0 {good4g|weak3g|lossy|outage|clear}" >&2; exit 1; }
[ $# -eq 1 ] || usage

# Starting values; cite published measurements for each in the report.
case "$1" in
  good4g) down="delay 25ms 5ms rate 20mbit";            up="delay 25ms 5ms rate 10mbit" ;;
  weak3g) down="delay 150ms 40ms rate 1mbit loss 1%";   up="delay 150ms 40ms rate 384kbit loss 1%" ;;
  lossy)  down="delay 300ms 100ms rate 256kbit loss 5%"; up="delay 300ms 100ms rate 128kbit loss 5%" ;;
  outage) down="loss 100%";                             up="loss 100%" ;;
  clear)  down="";                                      up="" ;;
  *) usage ;;
esac

cd "$(dirname "$0")/../.."

router() { docker compose exec -T router "$@"; }
iface_for() { router ip -o -4 addr show to "$1" | awk '{print $2}'; }

# Interface names depend on attach order, so find them by subnet.
lock_if=$(iface_for 172.30.0.0/24)    # leaves toward the locks: downlink
server_if=$(iface_for 172.31.0.0/24)  # leaves toward broker/backend: uplink

shape() {
  router tc qdisc del dev "$1" root 2>/dev/null || true
  # $2 is intentionally unquoted so it splits into netem arguments.
  [ -z "$2" ] || router tc qdisc add dev "$1" root netem $2
}

shape "$lock_if" "$down"
shape "$server_if" "$up"

echo "profile $1"
echo "  downlink ($lock_if): ${down:-none}"
echo "  uplink ($server_if): ${up:-none}"
