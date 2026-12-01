#!/bin/sh
set -eu

# NAT lets the broker and backend reply through the router without a route back to lock_net.
iptables -t nat -A POSTROUTING -s 172.30.0.0/24 -d 172.31.0.0/24 -j MASQUERADE

trap 'exit 0' TERM INT
while :; do sleep 3600 & wait $!; done
