"""Theft detection on the bike.

- Edge mode: sensors → shared detector → siren, freeze, alert, tracking. Runs independently of the network
  connection, so the siren still sounds during an outage. Alerts are queued on disk and sent when connected.
- Cloud mode: the bike only streams its samples (MOTION_TELEMETRY, once a second). The backend runs the same
  detector and sends SIREN_ON; during an outage nothing sounds.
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
from protocol.bodies import AlertBody, AlertType, AlertUpdateBody, LockState, MotionTelemetryBody
from theft_detection.detector import (
    ActionKind,
    Config,
    Mode,
    Reason,
    Sample,
    State,
    end_ride,
    lock_when_stopped,
    release,
    start_ride,
    step,
)
from theft_detection.rules import Fix

logger = logging.getLogger(__name__)

TRACK_SECONDS = 5.0  # tracking-mode position interval
TRACK_SECONDS_LOW_BATTERY = 30.0
TRAFFIC_LOG_SECONDS = 5
REASON_TO_ALERT = {Reason.MOTION_THEFT: AlertType.MOTION_THEFT, Reason.GEOFENCE_EXIT_PARKED: AlertType.GEOFENCE_EXIT_PARKED}


@dataclass
class TheftUnit:
    bike: Bike
    config: Config
    home: tuple[float, float]
    scenario: Scenario | None = None
    speed: float = 1.0  # replay speed; 1 is real time
    track_seconds: float = TRACK_SECONDS
    mode: str = "edge"  # edge | cloud
    skip_s: float = 0.0  # samples before this scenario time are fed at once, without waiting (Experiment 2 runs)
    state: State = field(init=False)
    last_fix: Fix | None = field(init=False, default=None)
    last_track: float = field(init=False, default=-1e9)
    events: list[tuple[str, float]] = field(init=False, default_factory=list)  # (event, scenario seconds)
    t_now: float = field(init=False, default=0.0)  # scenario time of the latest sample
    batch: list[list[float | None]] = field(init=False, default_factory=list)  # cloud mode: samples not yet sent

    def __post_init__(self) -> None:
        self.bike.theft_enabled = True
        self.bike.on_release = self._released
        self.bike.on_cloud_theft = self._cloud_theft
        self.bike.on_lock_change = self._lock_changed
        self.bike.on_lock_when_stopped = self._lock_when_stopped
        if self.bike.state.lock_state == LockState.UNLOCKED and not self.bike.state.frozen:
            self.state = start_ride(self.state)
        self.state = State(mode=Mode.SIREN if self.bike.state.frozen else Mode.PARKED_IDLE, anchor=self.home)

    # --- one sensor sample ------------------------------------------------------------------------

    def on_sample(self, sample: Sample, now: float) -> None:
        """Feed one sample. `now` is the monotonic wall clock, for the siren's limits."""
        self.t_now = sample.t
        if sample.fix is not None:
            self.last_fix = sample.fix
        riding = self.state.mode in (Mode.IN_RIDE, Mode.RIDE_ESCALATION, Mode.LOCK_PENDING)
        if self.mode == "cloud" and not riding:
            # Parked: streamed, even when frozen, as the backend tracks the bike from it. In a ride the
            # service-area escalation always runs on the bike, so the rider is never at the network's mercy.
            self.batch.append(_row(sample))
            return
        if self.bike.state.frozen:
            return  # already decided; tracking continues on the ticker
        self.state, actions = step(self.state, sample, self.config)
        for action in actions:
            if action.kind == ActionKind.CHIRP:
                self.bike.siren.chirp(now)
                self._event("chirp", action.t)
            elif action.kind == ActionKind.THEFT:
                self._theft(action.reason, action.distance_m, action.t, now)
            else:
                self._ride_action(action.kind, action.distance_m, action.t, now)

    def _theft(self, reason: Reason | None, distance: float | None, t: float, now: float) -> None:
        started = self.bike.siren.start(now, str(reason))
        self._event("theft", t)
        if self.scenario and self.scenario.theft_start is not None:
            logger.warning("THEFT decided at %.1f s in %s, %.1f s after the theft started",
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

    def _ride_action(self, kind: ActionKind, distance: float | None, t: float, now: float) -> None:
        fix = self.last_fix
        if kind == ActionKind.RIDE_WARNING:
            logger.warning("RIDE left the service area at %.1f s (%.0f m out): rider warned, grace period starts",
                           t, distance or 0)
            self.bike.raise_alert(AlertBody(
                alert_type=AlertType.GEOFENCE_EXIT_RIDE, detected_at=now_ms(), decided_on="edge",
                rule="geofence", ride_id=self.bike.state.ride_id, lat=fix.lat if fix else None,
                lon=fix.lon if fix else None, distance_m=round(distance, 1) if distance is not None else None,
                siren_on=False,
            ), freeze=False)
        elif kind == ActionKind.RETURNED:
            logger.warning("RIDE back inside the service area at %.1f s: escalation stopped", t)
        elif kind == ActionKind.RIDE_CHIRP:
            logger.warning("RIDE still outside at %.1f s: chirp", t)
            self.bike.siren.chirp(now)
        elif kind == ActionKind.RIDE_SIREN:
            started = self.bike.siren.start(now, "geofence_exit_ride")
            logger.warning("RIDE siren at %.1f s; the lock closes at the next stop", t)
            self._send_position(siren_on=started)
        elif kind == ActionKind.LOCK_NOW:
            logger.warning("RIDE stopped at %.1f s: closing the lock", t)
            self.bike.lock_now()
            self._send_position(siren_on=self.bike.siren.on)
        self._event(kind.value, t)

    def _send_position(self, siren_on: bool) -> None:
        fix, seq = self.last_fix, self.bike.state.open_alert_seq
        if fix is not None and seq is not None:
            self.bike.track(AlertUpdateBody(alert_seq=seq, t=now_ms(), lat=fix.lat, lon=fix.lon,
                                            speed_mps=fix.speed_mps, siren_on=siren_on))

    def _lock_changed(self, lock: LockState) -> None:
        if lock == LockState.UNLOCKED:
            self.state = start_ride(self.state)
            logger.info("ride started: watching the service area")
        elif self.state.mode in (Mode.IN_RIDE, Mode.RIDE_ESCALATION, Mode.LOCK_PENDING):
            self.state = end_ride(self.state)  # parked by the rider: watch for theft from here

    def _lock_when_stopped(self) -> bool:
        if self.state.mode not in (Mode.IN_RIDE, Mode.RIDE_ESCALATION, Mode.LOCK_PENDING):
            return False
        if self.state.mode != Mode.LOCK_PENDING:
            self.state = lock_when_stopped(self.state)
            logger.warning("LOCK_WHEN_STOPPED from the backend: the lock closes at the next stop")
        return True

    def _cloud_theft(self, alert_id: int) -> None:
        self._event("theft", self.t_now)
        if self.scenario and self.scenario.theft_start is not None:
            logger.warning("THEFT decided by the backend (alert %s): siren at %.1f s in %s, %.1f s after the theft "
                           "started", alert_id, self.t_now, self.scenario.id, self.t_now - self.scenario.theft_start)

    def flush(self) -> None:
        """Cloud mode: send the samples gathered since the last call."""
        if self.batch:
            self.bike.send_telemetry(MotionTelemetryBody(rule=self.config.rule.value, samples=self.batch))
            self.batch = []

    def _released(self) -> None:
        anchor = self.last_fix.point if self.last_fix else self.home
        self.state = release(self.state, anchor)
        self._event("released", self.events[-1][1] if self.events else 0.0)

    def _event(self, name: str, t: float) -> None:
        self.events.append((name, t))

    # --- once a second ----------------------------------------------------------------------------

    def tick(self, now: float, dt: float = 1.0) -> None:
        self.bike.siren.tick(now, dt)
        if self.mode == "cloud":
            self.flush()
            return  # the backend tracks the bike from the stream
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
        seconds = 0
        while True:
            self.tick(time.monotonic())
            seconds += 1
            if seconds % TRAFFIC_LOG_SECONDS == 0:
                # Read by experiments/scripts/exp2_live.py: payload bytes sent so far, by message type.
                logger.info("TRAFFIC %s", json.dumps(self.bike.sent_bytes, sort_keys=True))
            await asyncio.sleep(1)

    async def _replay(self) -> None:
        loop = asyncio.get_running_loop()
        started = loop.time()
        if self.scenario is None:
            # No scenario: a quiet parked bike, so heartbeats carry a position.
            self.on_sample(parked_at(self.home, 0.0), time.monotonic())
            return
        if self.scenario.kind.startswith("ride"):
            logger.info("waiting for a ride: unlock BIKE-%s in the rider app", self.bike.id)
            while self.bike.state.lock_state != LockState.UNLOCKED:
                await asyncio.sleep(0.5)
            started = loop.time()
        logger.info("replaying %s (%s, %d samples) at %gx", self.scenario.id, self.scenario.label,
                    len(self.scenario.samples), self.speed)
        if self.skip_s:
            logger.info("fast-forwarding to %.0f s", self.skip_s)
        for sample in self.scenario.samples:
            if sample.t < self.skip_s:
                self.on_sample(sample, time.monotonic())
                continue
            await asyncio.sleep(max(0.0, started + (sample.t - self.skip_s) / self.speed - loop.time()))
            self.on_sample(sample, time.monotonic())
        logger.info("scenario %s finished", self.scenario.id)


def _row(sample: Sample) -> list[float | None]:
    fix, accel = sample.fix, sample.accel
    return [
        round(sample.t, 2),
        round(fix.lat, 7) if fix else None,
        round(fix.lon, 7) if fix else None,
        round(fix.speed_mps, 2) if fix and fix.speed_mps is not None else None,
        round(accel.std, 3) if accel else None,
    ]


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
