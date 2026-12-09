"""Reading the router's captures, and the radio-on model."""

import socket
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "experiments" / "scripts"))
import exp1_traffic as traffic  # noqa: E402

BIKE, BACKEND, OTHER = traffic.BIKE_IP, "172.31.0.12", "172.30.0.99"
MODEL = traffic.RadioModel(promotion_s=0.5, tail_s=10)


def frame(source: str, destination: str, size: int, ether_type: bytes = traffic.IPV4) -> bytes:
    header = bytes([0x45, 0]) + size.to_bytes(2) + bytes(8) + socket.inet_aton(source) + socket.inet_aton(destination)
    return bytes(12) + ether_type + header


def capture(path: Path, *packets: tuple[float, bytes], cut: int = 0) -> Path:
    data = struct.pack("<IHHiIII", traffic.PCAP_MAGIC, 2, 4, 0, 0, 96, traffic.ETHERNET)
    for time, content in packets:
        # The original length is longer than what was kept, as with a short snapshot length.
        data += struct.pack("<IIII", int(time), round(time % 1 * 1e6), len(content), len(content) + 500) + content
    path.write_bytes(data[: len(data) - cut])
    return path


def test_the_bikes_packets_are_read_with_their_direction_and_size(tmp_path):
    path = capture(
        tmp_path / "a.pcap",
        (100.25, frame(BIKE, BACKEND, 152)),
        (101.0, frame(BACKEND, BIKE, 60)),
        (102.0, frame(OTHER, BACKEND, 60)),
        (103.0, frame(BIKE, BACKEND, 60, ether_type=b"\x08\x06")),
    )

    assert traffic.read_packets(path) == [traffic.Packet(100.25, 152, True), traffic.Packet(101.0, 60, False)]


def test_half_a_packet_at_the_end_is_ignored(tmp_path):
    path = capture(tmp_path / "a.pcap", (100, frame(BIKE, BACKEND, 60)), (101, frame(BIKE, BACKEND, 60)), cut=7)

    assert [p.time for p in traffic.read_packets(path)] == [100]


def test_a_file_that_is_not_a_capture_is_refused(tmp_path):
    (tmp_path / "a.pcap").write_bytes(b"not a capture, though long enough to look at")

    with pytest.raises(ValueError):
        traffic.read_packets(tmp_path / "a.pcap")


@pytest.mark.parametrize(
    ("times", "seconds", "wakeups"),
    [
        ([], 0, 0),
        ([20], 10.5, 1),
        ([20, 25], 15, 1),  # the second packet restarts the tail
        ([20, 20.1], 10.5, 1),  # during the wake-up, which already ends later
        ([20, 50], 21, 2),
        ([95], 5, 1),  # cut off at the end of the window
        ([-5], 5.5, 0),  # still on from before the window
    ],
)
def test_radio_on_time(times, seconds, wakeups):
    on, woke = traffic.radio_on(times, MODEL, 0, 100)

    assert (on, woke) == (pytest.approx(seconds), wakeups)


def test_a_recording_is_summarized_over_its_window(tmp_path):
    path = capture(
        tmp_path / "a.pcap",
        (990, frame(BIKE, BACKEND, 1000)),  # before the recording was counted
        (1010, frame(BIKE, BACKEND, 100)),
        (1010, frame(BACKEND, BIKE, 50)),
    )
    recorded = traffic.Capture("a.pcap", "idle", "poll-30s", "good4g", 30, 1000, 1360)
    traffic.append_index(tmp_path, recorded)

    [listed] = traffic.read_index(tmp_path)
    summary = traffic.summarize(listed, traffic.read_packets(path))

    assert listed == recorded
    assert (summary.packets_sent, summary.packets_received) == (1, 1)
    assert (summary.bytes_sent, summary.bytes_received, summary.bytes_per_hour) == (100, 50, 1500)
    assert (summary.lte_wakeups, summary.lte_on_s) == (1, pytest.approx(11.8))
    assert summary.umts_on_s == pytest.approx(9.5)
