"""Theft detection on the bike (edge mode): sensors → shared detector → siren, freeze, alert, tracking.

Runs independently of the network connection, so the siren still sounds during an outage. Alerts are
queued on disk and sent whenever the bike is connected.
"""

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from bike_simulator.bike import Bike, now_ms
from bike_simulator.sensors import Scenario, parked_at
from protocol.bodies import AlertBody, AlertType, AlertUpdateBody
from theft_detection.detector import ActionKind, Config, Mode, Reason, Sample, State, release, step
from theft_detection.rules import Fix

logger = logging.getLogger(__name__)

TRACK_SECONDS = 5.0  # tracking-mode position interval
TRACK_SECONDS_LOW_BATTERY = 30.0
REASON_TO_ALERT = {Reason.MOTION_THEFT: AlertType.MOTION_THEFT, Reason.GEOFENCE_EXIT_PARKED: AlertType.GEOFENCE_EXIT_PARKED}


@dataclass
class TheftUnit:
    bike: Bike
    config: Config
    home: tuple[float, float]
    scenario: Scenario | None = None
    speed: float = 1.0  # replay speed; 1 is real time
    track_seconds: float = TRACK_SECONDS
    state: State = field(init=False)
    last_fix: Fix | None = field(init=False, default=None)
    last_track: float = field(init=False, default=-1e9)
    events: list[tuple[str, float]] = field(init=False, default_factory=list)  # (event, scenario seconds)

    def __post_init__(self) -> None:
        self.bike.theft_enabled = True
        self.bike.on_release = self._released
        self.state = State(mode=Mode.SIREN if self.bike.state.frozen else Mode.PARKED_IDLE, anchor=self.home)

    # --- one sensor sample ------------------------------------------------------------------------

    def on_sample(self, sample: Sample, now: float) -> None:
        """Feed one sample. `now` is the monotonic wall clock, for the siren's limits."""
        if sample.fix is not None:
            self.last_fix = sample.fix
        if self.bike.state.frozen:
            return  # already decided; tracking continues on the ticker
        self.state, actions = step(self.state, sample, self.config)
        for action in actions:
            if action.kind == ActionKind.CHIRP:
                self.bike.siren.chirp(now)
                self._event("chirp", action.t)
            elif action.kind == ActionKind.THEFT:
                self._theft(action.reason, action.distance_m, action.t, now)

    def _theft(self, reason: Reason | None, distance: float | None, t: float, now: float) -> None:
        started = self.bike.siren.start(now, str(reason))
        self._event("theft", t)
        if self.scenario and self.scenario.theft_start is not None:
            logger.warning("THEFT decided at %.0f s in %s, %.0f s after the theft started",
                           t, self.scenario.id, t - self.scenario.theft_start)
        fix = self.last_fix
        self.bike.raise_alert(AlertBody(
            alert_type=REASON_TO_ALERT.get(reason, AlertType.MOTION_THEFT),
            detected_at=now_ms(),
            decided_on="edge",
            rule=self.config.rule.value,
            lat=fix.lat if fix else None,
            lon=fix.lon if fix else None,
            distance_m=round(distance, 1) if distance is not None else None,
            siren_on=started,
        ))

    def _released(self) -> None:
        anchor = self.last_fix.point if self.last_fix else self.home
        self.state = release(self.state, anchor)
        self._event("released", self.events[-1][1] if self.events else 0.0)

    def _event(self, name: str, t: float) -> None:
        self.events.append((name, t))

    # --- once a second ----------------------------------------------------------------------------

    def tick(self, now: float, dt: float = 1.0) -> None:
        self.bike.siren.tick(now, dt)
        if not self.bike.state.frozen or self.bike.state.open_alert_seq is None or self.last_fix is None:
            return
        interval = TRACK_SECONDS_LOW_BATTERY if self.bike.siren.low_battery else self.track_seconds
        if now - self.last_track >= interval:
            self.last_track = now
            fix = self.last_fix
            self.bike.track(AlertUpdateBody(alert_seq=self.bike.state.open_alert_seq, t=now_ms(), lat=fix.lat, lon=fix.lon,
                                            speed_mps=fix.speed_mps, siren_on=self.bike.siren.on))

    # --- running ----------------------------------------------------------------------------------

    async def run(self) -> None:
        ticker = asyncio.create_task(self._ticker())
        try:
            await self._replay()
            await asyncio.Event().wait()  # keep ticking: siren limits and tracking
        finally:
            ticker.cancel()

    async def _ticker(self) -> None:
        while True:
            self.tick(time.monotonic())
            await asyncio.sleep(1)

    async def _replay(self) -> None:
        loop = asyncio.get_running_loop()
        started = loop.time()
        if self.scenario is None:
            # No scenario: a quiet parked bike, so heartbeats carry a position.
            self.on_sample(parked_at(self.home, 0.0), time.monotonic())
            return
        logger.info("replaying %s (%s, %d samples) at %gx", self.scenario.id, self.scenario.label,
                    len(self.scenario.samples), self.speed)
        for sample in self.scenario.samples:
            await asyncio.sleep(max(0.0, started + sample.t / self.speed - loop.time()))
            self.on_sample(sample, time.monotonic())
        logger.info("scenario %s finished", self.scenario.id)


def load_area(
    api_url: str, cache: Path, ca: str | None = None, attempts: int = 10, wait_s: float = 2.0
) -> tuple[tuple[tuple[float, float], ...] | None, float | None]:
    """The service area from the backend, or the last cached copy if the backend can't be reached.

    Retries for a while first, as the bike and the backend often start together.
    """
    for attempt in range(1, attempts + 1):
        try:
            response = httpx.get(f"{api_url}/geofences/active", timeout=5, verify=ca or True)
            response.raise_for_status()
            break
        except httpx.HTTPError as error:
            if attempt == attempts:
                return _cached_area(cache, error)
            time.sleep(wait_s)
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(response.text)
        data = response.json()
        logger.info("service area version %s", data["version"])
    except ValueError as error:
        return _cached_area(cache, error)
    return _area(data)


def _cached_area(cache: Path, error: Exception) -> tuple[tuple[tuple[float, float], ...] | None, float | None]:
    if not cache.exists():
        logger.warning("no service area (backend unreachable: %r); geofence off", error)
        return None, None
    data = json.loads(cache.read_text())
    logger.warning("backend unreachable; using cached service area version %s", data["version"])
    return _area(data)


def _area(data: dict) -> tuple[tuple[tuple[float, float], ...], float]:
    return tuple((float(lat), float(lon)) for lat, lon in data["polygon"]), float(data["margin_m"])
