"""The siren on the bike, with the limits the bike enforces itself.

A signed command can't override these limits, so the siren can't be used to drain the battery or
as a nuisance. The sound is simulated: each change is logged.
"""

import logging
from dataclasses import dataclass, field

from protocol.bodies import SirenHealth

logger = logging.getLogger(__name__)


@dataclass
class SirenLimits:
    max_on_s: float = 60.0  # stops by itself after this long, even if no SIREN_OFF arrives
    cooldown_s: float = 30.0  # after stopping, it can't start again for this long
    max_starts_per_hour: int = 6
    reserve_pct: float = 10.0  # below this battery level only the siren draws power


@dataclass
class Siren:
    limits: SirenLimits = field(default_factory=SirenLimits)
    battery_pct: float = 100.0
    tampered: bool = False
    on_since: float | None = None
    stopped_at: float | None = None
    starts: list[float] = field(default_factory=list)
    chirps: int = 0

    @property
    def on(self) -> bool:
        return self.on_since is not None

    @property
    def health(self) -> SirenHealth:
        return SirenHealth.TAMPERED if self.tampered else SirenHealth.OK

    @property
    def low_battery(self) -> bool:
        return self.battery_pct < self.limits.reserve_pct

    def chirp(self, now: float) -> bool:
        if self.tampered or self.on:
            return False
        self.chirps += 1
        logger.warning("SIREN chirp")
        return True

    def start(self, now: float, reason: str) -> bool:
        """Sound the full siren. False if a limit stops it."""
        if self.on:
            return True
        if self.tampered:
            logger.warning("SIREN cannot start (%s): tampered", reason)
            return False
        if self.stopped_at is not None and now - self.stopped_at < self.limits.cooldown_s:
            logger.warning("SIREN cannot start (%s): cooling down", reason)
            return False
        self.starts = [t for t in self.starts if now - t < 3600]
        if len(self.starts) >= self.limits.max_starts_per_hour:
            logger.warning("SIREN cannot start (%s): %d starts in the last hour", reason, len(self.starts))
            return False
        self.on_since = now
        self.starts.append(now)
        logger.warning("SIREN ON (%s)", reason)
        return True

    def stop(self, now: float, reason: str) -> None:
        if not self.on:
            return
        self.on_since = None
        self.stopped_at = now
        logger.warning("SIREN OFF (%s)", reason)

    def tick(self, now: float, dt: float) -> None:
        """Called about once a second: drains the battery and enforces the on-time limit."""
        self.battery_pct = max(0.0, self.battery_pct - (0.02 if self.on else 0.0002) * dt)
        if self.on and self.on_since is not None and now - self.on_since >= self.limits.max_on_s:
            self.stop(now, "on-time limit")
