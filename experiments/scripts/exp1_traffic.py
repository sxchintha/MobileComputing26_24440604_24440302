"""The lock's traffic, from the router's packet captures: bytes, and radio-on time from a model.

    cd backend && uv run python ../experiments/scripts/exp1_traffic.py ../experiments/data/exp1/unlocks_pcap

Reads the folder's captures.csv and writes one summary row per capture.
"""

import argparse
import csv
import socket
import struct
from dataclasses import asdict, dataclass, fields
from pathlib import Path

BIKE_IP = "172.30.0.11"
INDEX = "captures.csv"

PCAP_MAGIC = 0xA1B2C3D4  # microsecond timestamps, as tcpdump writes on this little-endian machine
ETHERNET = 1
IPV4 = b"\x08\x00"
DEFAULT_OUT = Path(__file__).resolve().parents[1] / "results" / "exp1" / "traffic.csv"


@dataclass(frozen=True)
class Packet:
    time: float
    size: int  # IP packet, headers included
    sent: bool  # by the bike


@dataclass(frozen=True)
class RadioModel:
    """The radio takes `promotion_s` to wake, then stays on until `tail_s` after the last packet."""

    promotion_s: float
    tail_s: float


# Huang, "Performance and Power Characterization of Cellular Networks and Mobile Application
# Optimizations" (PhD thesis, University of Michigan, 2013), Table 6.1: one phone on a US carrier.
# The 3G tail is the high-power (8.088 s) and the shared-channel state (0.824 s) together.
LTE = RadioModel(promotion_s=0.2601, tail_s=11.576)
UMTS = RadioModel(promotion_s=0.5821, tail_s=8.088 + 0.824)


@dataclass(frozen=True)
class Capture:
    """A line of captures.csv. Times are seconds since 1970."""

    file: str
    kind: str  # "runs": during unlocks; "idle": with no unlocks
    variant: str
    profile: str
    ttl_s: int
    started: float
    ended: float


@dataclass(frozen=True)
class Summary:
    file: str
    kind: str
    variant: str
    profile: str
    ttl_s: int
    duration_s: float
    packets_sent: int
    packets_received: int
    bytes_sent: int
    bytes_received: int
    bytes_per_hour: float
    lte_on_s: float
    lte_on_share: float
    lte_wakeups: int
    umts_on_s: float
    umts_on_share: float
    umts_wakeups: int


def read_packets(path: Path, bike_ip: str = BIKE_IP) -> list[Packet]:
    data = path.read_bytes()
    if len(data) < 24:
        raise ValueError(f"{path} is not a capture")
    magic, *_, link_type = struct.unpack_from("<IHHiIII", data)
    if magic != PCAP_MAGIC or link_type != ETHERNET:
        raise ValueError(f"{path} is not an Ethernet pcap file")
    bike = socket.inet_aton(bike_ip)
    packets = []
    offset = 24
    while offset + 16 <= len(data):
        seconds, microseconds, kept, _ = struct.unpack_from("<IIII", data, offset)
        frame = data[offset + 16 : offset + 16 + kept]
        offset += 16 + kept
        # A recording that was stopped abruptly can end in half a packet.
        if len(frame) < kept or len(frame) < 34 or frame[12:14] != IPV4:
            continue
        source, destination = frame[26:30], frame[30:34]
        if bike in (source, destination):
            size = int.from_bytes(frame[16:18])
            packets.append(Packet(seconds + microseconds / 1e6, size, source == bike))
    return packets


def radio_on(times: list[float], model: RadioModel, start: float, end: float) -> tuple[float, int]:
    """Seconds between `start` and `end` with the radio on, and how often it woke in that time."""
    periods: list[list[float]] = []
    for time in sorted(times):
        if periods and time <= periods[-1][1]:
            periods[-1][1] = max(periods[-1][1], time + model.tail_s)
        else:
            periods.append([time, time + model.promotion_s + model.tail_s])
    seconds = sum(max(0.0, min(off, end) - max(on, start)) for on, off in periods)
    return seconds, sum(start <= on < end for on, _ in periods)


def summarize(capture: Capture, packets: list[Packet]) -> Summary:
    inside = [p for p in packets if capture.started <= p.time < capture.ended]
    duration = capture.ended - capture.started
    times = [p.time for p in inside]
    lte_on, lte_wakeups = radio_on(times, LTE, capture.started, capture.ended)
    umts_on, umts_wakeups = radio_on(times, UMTS, capture.started, capture.ended)
    sent = [p.size for p in inside if p.sent]
    received = [p.size for p in inside if not p.sent]
    return Summary(
        file=capture.file,
        kind=capture.kind,
        variant=capture.variant,
        profile=capture.profile,
        ttl_s=capture.ttl_s,
        duration_s=round(duration, 1),
        packets_sent=len(sent),
        packets_received=len(received),
        bytes_sent=sum(sent),
        bytes_received=sum(received),
        bytes_per_hour=round((sum(sent) + sum(received)) * 3600 / duration),
        lte_on_s=round(lte_on, 1),
        lte_on_share=round(lte_on / duration, 4),
        lte_wakeups=lte_wakeups,
        umts_on_s=round(umts_on, 1),
        umts_on_share=round(umts_on / duration, 4),
        umts_wakeups=umts_wakeups,
    )


def read_index(folder: Path) -> list[Capture]:
    path = folder / INDEX
    if not path.exists():
        return []
    with path.open(newline="") as file:
        return [
            Capture(
                file=row["file"],
                kind=row["kind"],
                variant=row["variant"],
                profile=row["profile"],
                ttl_s=int(row["ttl_s"]),
                started=float(row["started"]),
                ended=float(row["ended"]),
            )
            for row in csv.DictReader(file)
        ]


def append_index(folder: Path, capture: Capture) -> None:
    path = folder / INDEX
    new = not path.exists()
    with path.open("a", newline="") as file:
        writer = csv.DictWriter(file, [field.name for field in fields(Capture)])
        if new:
            writer.writeheader()
        writer.writerow(asdict(capture))


def main() -> None:
    parser = argparse.ArgumentParser(description="Summarize the lock's recorded traffic.")
    parser.add_argument("folder", type=Path, help=f"folder holding {INDEX} and the captures")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"summary CSV (default {DEFAULT_OUT})")
    args = parser.parse_args()
    captures = read_index(args.folder)
    if not captures:
        raise SystemExit(f"no captures listed in {args.folder / INDEX}")
    summaries = [summarize(capture, read_packets(args.folder / capture.file)) for capture in captures]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", newline="") as file:
        writer = csv.DictWriter(file, [field.name for field in fields(Summary)])
        writer.writeheader()
        writer.writerows(asdict(summary) for summary in summaries)
    for s in summaries:
        print(
            f"{s.kind} {s.variant} {s.profile}: {s.bytes_per_hour / 1000:.1f} kB/h, "
            f"radio on {s.lte_on_share:.0%} (LTE), {s.umts_on_share:.0%} (3G)"
        )
    print(f"Wrote {args.out}")


if __name__ == "__main__":
    main()
