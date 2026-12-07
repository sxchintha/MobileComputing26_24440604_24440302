"""The runner's estimate of how far it is."""

import io
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "experiments" / "scripts"))
import exp1_progress as progress  # noqa: E402
import exp1_trial as trial  # noqa: E402


def condition(variant: str, profile: str = "good4g", ttl: int = 30) -> trial.Condition:
    return trial.Condition(variant, profile, ttl_s=ttl, grace_s=5)


@pytest.mark.parametrize(
    ("variant", "profile", "ttl", "seconds"),
    [
        ("mqtt-qos1", "good4g", 30, 3),
        ("poll-30s", "good4g", 30, 61),
        ("poll-60s", "good4g", 30, 86),  # half expire before the next poll
        ("poll-60s", "good4g", 90, 121),  # none expire
        ("mqtt-qos1", "outage", 30, 23),
    ],
)
def test_one_run_is_estimated_from_its_waits(variant, profile, ttl, seconds):
    assert progress.run_seconds(condition(variant, profile, ttl)) == pytest.approx(seconds)


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_progress_is_weighed_by_time_and_corrected_by_timed_runs():
    quick, slow = condition("mqtt-qos1"), condition("poll-30s")
    clock = Clock()
    overall = progress.Progress(
        {quick: progress.Part(10, total=100, done=0), slow: progress.Part(90, total=100, done=0)}, "runs", clock
    )
    assert str(overall) == "overall 0% (0/200 runs), about 2 h 47 min left"

    for _ in range(100):
        clock.now += 10
        overall.add(quick)

    # Half of the runs, but a tenth of the time.
    assert str(overall) == "overall 10% (100/200 runs), about 2 h 30 min left"

    clock.now += 100 * 5  # as if every run so far had taken 5 s longer than estimated
    assert overall.seconds_left() == pytest.approx(100 * 95)


def test_earlier_runs_count_as_done_but_are_not_timed():
    only = condition("poll-5s")
    clock = Clock()
    overall = progress.Progress({only: progress.Part(60, total=10, done=9)}, "runs", clock)
    clock.now += 3600

    assert str(overall) == "overall 90% (9/10 runs), about 1 min left"


def test_the_status_line_rewrites_itself_and_leaves_the_log_alone(capsys):
    terminal = io.StringIO()
    status = progress.StatusLine(terminal)

    status.show("first")
    status.show("x" * 200)
    status.log("DONE one condition")

    assert terminal.getvalue() == "\r\033[Kfirst\r\033[K" + "x" * 79 + "\r\033[K"
    assert capsys.readouterr().out == "DONE one condition\n"


def test_without_a_terminal_every_status_is_printed(capsys):
    progress.StatusLine(None).show("overall 4%")

    assert capsys.readouterr().out == "overall 4%\n"


@pytest.mark.parametrize(("seconds", "text"), [(20, "under a minute"), (150, "2 min"), (3660, "1 h 01 min")])
def test_durations_are_readable(seconds, text):
    assert progress.format_duration(seconds) == text
