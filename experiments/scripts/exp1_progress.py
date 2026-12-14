"""How far a command of the experiment is, and roughly how long it still needs.

Conditions differ widely in length, so progress is weighed by time rather than by runs: each starts
from an estimate built from its waits, and the runs timed so far correct it.
"""

import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TextIO

import exp1_trial as trial

# One command and its answer, when there is no poll to wait for.
QUICK_SECONDS = 0.5
# Database checks, and the runner's own requests.
OVERHEAD_SECONDS = 1


def run_seconds(condition: trial.Condition) -> float:
    """The expected length of one run: the delay, the unlock, locking again and any outage."""
    poll = trial.VARIANTS[condition.variant].poll_seconds
    delay = max(poll or 0, trial.MIN_DELAY_SPREAD_SECONDS) / 2
    if poll:
        # A command that expires before the next poll fails, and then there is nothing to lock again.
        success = min(1, condition.ttl_s / poll)
        unlock = success * min(poll, condition.ttl_s) / 2 + (1 - success) * (condition.ttl_s + condition.grace_s)
        lock = success * poll
    else:
        unlock = lock = QUICK_SECONDS
    outage = sum(trial.OUTAGE_SECONDS) / 2 if condition.profile == "outage" else 0
    return delay + unlock + lock + outage + OVERHEAD_SECONDS


@dataclass
class Part:
    """The runs of one condition, or its one idle recording."""

    seconds_each: float
    total: int
    done: int


def format_duration(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 1:
        return "under a minute"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes:02d} min" if hours else f"{minutes} min"


def open_terminal() -> TextIO | None:
    """The terminal itself, if there is one, even when the output is piped to `tee`."""
    try:
        return open("/dev/tty", "w")
    except OSError:
        return None


class StatusLine:
    """One line that rewrites itself on the terminal, so that it stays out of a saved log.

    Without a terminal, every status is printed as a line of its own.
    """

    def __init__(self, terminal: TextIO | None) -> None:
        self.terminal = terminal

    def show(self, text: str) -> None:
        if self.terminal is None:
            print(text, flush=True)
            return
        try:
            width = os.get_terminal_size(self.terminal.fileno()).columns or 80  # 0 if the size is not set
        except (OSError, ValueError):
            width = 80
        # A line that wrapped could not be rewritten.
        self.terminal.write(f"\r\033[K{text[: width - 1]}")
        self.terminal.flush()

    def clear(self) -> None:
        """Call before anything else is printed."""
        if self.terminal is not None:
            self.terminal.write("\r\033[K")
            self.terminal.flush()

    def log(self, text: str) -> None:
        """Print a line that stays."""
        self.clear()
        print(text, flush=True)


class Progress:
    def __init__(
        self,
        parts: dict[trial.Condition, Part],
        unit: str,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.parts = parts
        self.unit = unit
        self.clock = clock
        self.started = clock()
        self.timed = 0
        self.timed_estimate = 0.0

    def add(self, condition: trial.Condition) -> None:
        part = self.parts[condition]
        part.done += 1
        self.timed += 1
        self.timed_estimate += part.seconds_each

    def _correction(self) -> float:
        """Seconds each timed run took beyond its estimate. A slow machine adds to every run alike."""
        return (self.clock() - self.started - self.timed_estimate) / self.timed if self.timed else 0

    def seconds_left(self) -> float:
        correction = self._correction()
        return sum(
            (part.total - part.done) * max(part.seconds_each + correction, OVERHEAD_SECONDS)
            for part in self.parts.values()
        )

    def __str__(self) -> str:
        done = sum(part.done for part in self.parts.values())
        total = sum(part.total for part in self.parts.values())
        if done == total:
            return f"overall 100% ({done}/{total} {self.unit})"
        left = self.seconds_left()
        correction = self._correction()
        whole = sum(part.total * max(part.seconds_each + correction, OVERHEAD_SECONDS) for part in self.parts.values())
        # Rounded down, so that 100% is only shown when nothing is left.
        percent = int(100 * (whole - left) // whole)
        return f"overall {percent}% ({done}/{total} {self.unit}), about {format_duration(left)} left"
