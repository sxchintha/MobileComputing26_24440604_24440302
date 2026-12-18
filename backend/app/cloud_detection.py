"""Cloud detection: the backend runs the shared detector on the samples a bike streams (MOTION_TELEMETRY).

The same `theft_detection` module as on the bike, so edge and cloud differ only in where it runs. On theft the
backend stores the alert (decided_on = cloud), freezes the bike and queues a signed SIREN_ON naming the alert.
While the alert is open the stream doubles as tracking: positions go to `alert_positions` every few seconds.

Detector state is kept in memory, one per bike. If the backend restarts, a bike's state starts again from its
parked position: an in-progress motion episode is forgotten, which a real deployment would persist.
"""

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.alerts import FREEZING
from app.commands import add_command
from app.models import OPEN_ALERT_STATUSES, Alert, AlertPosition, Bike, Geofence
from app.park import release_spots
from app.reconcile import lock_bike_row
from protocol.bodies import AlertType, MotionTelemetryBody
from protocol.envelope import MessageType
from theft_detection.detector import ActionKind, Config, Mode, Reason, Rule, Sample, State, release, step
from theft_detection.rules import AccelWindow, Fix

logger = logging.getLogger(__name__)

AREA_REFRESH_SECONDS = 60
TRACK_SECONDS = 5.0
REASON_TO_ALERT = {Reason.MOTION_THEFT: AlertType.MOTION_THEFT, Reason.GEOFENCE_EXIT_PARKED: AlertType.GEOFENCE_EXIT_PARKED}


@dataclass
class _BikeWatch:
    state: State
    last_track_t: float = -1e9
    last_t: float = -1e9  # the bike's sensor clock; going backwards means the bike restarted


@dataclass
class CloudDetector:
    watches: dict[str, _BikeWatch] = field(default_factory=dict)
    area: tuple[tuple[float, float], ...] | None = None
    margin_m: float | None = None
    area_loaded_at: float = -1e9

    async def _service_area(self, session: AsyncSession) -> None:
        if time.monotonic() - self.area_loaded_at < AREA_REFRESH_SECONDS:
            return
        fence = await session.scalar(select(Geofence).where(Geofence.active))
        self.area = tuple((float(lat), float(lon)) for lat, lon in fence.polygon) if fence else None
        self.margin_m = fence.margin_m if fence else None
        self.area_loaded_at = time.monotonic()

    def config(self, rule: str) -> Config:
        extra = {"geofence_margin_m": self.margin_m} if self.margin_m is not None else {}
        return Config(rule=Rule(rule), service_area=self.area, **extra)

    async def handle(self, session: AsyncSession, bike_code: str, body: MotionTelemetryBody, now: datetime) -> int | None:
        """Run the detector over one batch. Returns the id of an alert raised by it, if any."""
        await self._service_area(session)
        bike = await lock_bike_row(session, bike_code)
        if bike is None:
            return None
        bike.detection_mode = "cloud"
        samples = [_sample(row) for row in body.samples]
        samples = [s for s in samples if s is not None]
        if not samples:
            await session.commit()
            return None
        watch = self.watches.get(bike_code)
        if watch is not None and samples[0].t < watch.last_t - 1:
            watch = None  # the bike restarted: watch it afresh from its parked position
        if watch is None:
            anchor = (bike.last_lat, bike.last_lon) if bike.last_lat is not None else None
            first_fix = next((s.fix for s in samples if s.fix), None)
            watch = self.watches[bike_code] = _BikeWatch(State(anchor=anchor or (first_fix.point if first_fix else None)))

        open_alert = await session.scalar(
            select(Alert).where(Alert.bike_id == bike.id, Alert.decided_on == "cloud",
                                Alert.status.in_(OPEN_ALERT_STATUSES)).order_by(Alert.id.desc())
        )
        if watch.state.mode == Mode.SIREN and open_alert is None and bike.status != "frozen":
            # The operator resolved it and the bike acknowledged the RELEASE: watch again from here.
            last = next((s.fix for s in reversed(samples) if s.fix), None)
            watch.state = release(watch.state, last.point if last else None)

        if bike.status == "in_ride":
            await session.commit()
            return None  # in-ride geofence is the bike's job (Stage 8)

        raised = None
        config = self.config(body.rule)
        for sample in samples:
            if watch.state.mode == Mode.SIREN:
                if open_alert is not None and sample.fix and sample.t - watch.last_track_t >= TRACK_SECONDS:
                    watch.last_track_t = sample.t
                    session.add(AlertPosition(alert_id=open_alert.id, t=now, lat=sample.fix.lat, lon=sample.fix.lon,
                                              speed_mps=sample.fix.speed_mps))
                    bike.last_lat, bike.last_lon, bike.last_fix_at = sample.fix.lat, sample.fix.lon, now
                continue
            watch.state, actions = step(watch.state, sample, config)
            for action in actions:
                if action.kind == ActionKind.THEFT:
                    open_alert = await self._theft(session, bike, action.reason, action.distance_m, sample, config, now)
                    raised = open_alert.id
                    watch.last_track_t = sample.t
        watch.last_t = samples[-1].t
        await session.commit()
        return raised

    async def _theft(self, session: AsyncSession, bike: Bike, reason: Reason | None, distance: float | None,
                     sample: Sample, config: Config, now: datetime) -> Alert:
        alert_type = REASON_TO_ALERT.get(reason, AlertType.MOTION_THEFT)
        fix = sample.fix
        alert = Alert(bike_id=bike.id, type=alert_type.value, status="open", decided_on="cloud", rule=config.rule.value,
                      detected_at=now, received_at=now, lat=fix.lat if fix else bike.last_lat,
                      lon=fix.lon if fix else bike.last_lon,
                      distance_m=round(distance, 1) if distance is not None else None, siren_on=True)
        session.add(alert)
        await session.flush()
        if alert_type in FREEZING and bike.status != "in_ride":
            bike.status = "frozen"
            await release_spots(session, bike.id)
        if fix:
            session.add(AlertPosition(alert_id=alert.id, t=now, lat=fix.lat, lon=fix.lon, speed_mps=fix.speed_mps))
            bike.last_lat, bike.last_lon, bike.last_fix_at = fix.lat, fix.lon, now
        add_command(session, bike, None, MessageType.SIREN_ON, now, alert_id=alert.id)
        logger.warning("alert %s: %s on bike %s (cloud, %s) at sample t=%.1f", alert.id, alert_type, bike.lock_id,
                       config.rule.value, sample.t)
        return alert


def _sample(row: list[float | None]) -> Sample | None:
    if len(row) != 5 or row[0] is None:
        return None
    t, lat, lon, speed, accel = row
    fix = Fix(t=t, lat=lat, lon=lon, speed_mps=speed) if lat is not None and lon is not None else None
    window = AccelWindow(t=t, std=accel) if accel is not None else None
    if fix is None and window is None:
        return None
    return Sample(fix=fix, accel=window)

