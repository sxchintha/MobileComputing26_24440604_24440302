"""The theft detection state machine: feed it samples in time order, act on the actions it returns."""

import dataclasses
from dataclasses import dataclass, field
from enum import StrEnum

from theft_detection.geo import Point
from theft_detection.rules import AccelWindow, Fix, distance_m, is_moving, outside_by_m, speed_mps


class Mode(StrEnum):
    PARKED_IDLE = "PARKED_IDLE"
    PARKED_MOTION = "PARKED_MOTION"
    SIREN = "SIREN"
    IN_RIDE = "IN_RIDE"
    RIDE_ESCALATION = "RIDE_ESCALATION"
    LOCK_PENDING = "LOCK_PENDING"


class Rule(StrEnum):
    GPS_ONLY = "gps_only"
    FUSION = "fusion"


class ActionKind(StrEnum):
    CHIRP = "chirp"  # sustained motion while parked: short warning sound
    THEFT = "theft"  # siren, freeze, tracking mode, alert
    RIDE_WARNING = "ride_warning"  # left the service area in a ride: warn the rider, alert the operator
    RETURNED = "returned"  # back inside before escalation finished
    RIDE_CHIRP = "ride_chirp"
    RIDE_SIREN = "ride_siren"
    LOCK_PENDING = "lock_pending"  # lock at the next stop
    LOCK_NOW = "lock_now"  # the bike has stopped: close the lock


class Reason(StrEnum):
    MOTION_THEFT = "motion_theft"
    GEOFENCE_EXIT_PARKED = "geofence_exit_parked"
    GEOFENCE_EXIT_RIDE = "geofence_exit_ride"


@dataclass(frozen=True)
class Config:
    rule: Rule = Rule.FUSION
    # GPS-only: theft when gps_k fixes in a row are at least gps_distance_m from the parked position.
    gps_distance_m: float = 25.0
    gps_k: int = 3
    # Fusion: an accelerometer window with this spread counts as motion.
    motion_std: float = 0.8
    sustain_s: float = 6.0  # motion this long gives a chirp
    motion_gap_s: float = 4.0  # a quiet gap this long ends a motion episode
    calm_reset_s: float = 20.0  # quiet this long after a chirp returns to idle
    fused_distance_m: float = 10.0  # with sustained motion, moving this far is theft
    fused_k: int = 2
    long_motion_s: float = 30.0  # motion this long is theft even without GPS movement
    # Service area, as (lat, lon) corners. None turns the geofence off.
    service_area: tuple[Point, ...] | None = None
    geofence_margin_m: float = 15.0  # outside by at least this much counts as outside
    geofence_k: int = 3
    ride_grace_s: float = 120.0
    ride_outer_m: float = 500.0  # this far outside skips the rest of the grace period
    ride_chirp_s: float = 30.0
    stop_speed_mps: float = 0.28  # 1 km/h
    stop_s: float = 10.0


@dataclass(frozen=True)
class Sample:
    fix: Fix | None = None
    accel: AccelWindow | None = None

    @property
    def t(self) -> float:
        if self.fix is not None:
            return self.fix.t
        assert self.accel is not None
        return self.accel.t


@dataclass(frozen=True)
class Action:
    kind: ActionKind
    t: float
    reason: Reason | None = None
    distance_m: float | None = None


@dataclass
class State:
    mode: Mode = Mode.PARKED_IDLE
    anchor: Point | None = None  # where the bike was parked
    last_fix: Fix | None = None
    far_count: int = 0
    fused_far_count: int = 0
    outside_count: int = 0
    inside_count: int = 0
    motion_start: float | None = None
    last_motion: float | None = None
    escalated_at: float | None = None
    chirped_at: float | None = None
    still_since: float | None = None
    history: list[str] = field(default_factory=list)


PARKED = (Mode.PARKED_IDLE, Mode.PARKED_MOTION)


def step(state: State, sample: Sample, cfg: Config) -> tuple[State, list[Action]]:
    s = dataclasses.replace(state, history=list(state.history))
    actions: list[Action] = []
    if sample.accel is not None:
        _track_motion(s, sample.accel, cfg)
    if s.mode in PARKED:
        _parked(s, sample, cfg, actions)
    elif s.mode == Mode.IN_RIDE and sample.fix is not None:
        _in_ride(s, sample.fix, cfg, actions)
    elif s.mode == Mode.RIDE_ESCALATION and sample.fix is not None:
        _escalation(s, sample.fix, cfg, actions)
    elif s.mode == Mode.LOCK_PENDING:
        _lock_pending(s, sample, cfg, actions)
    if sample.fix is not None:
        s.last_fix = sample.fix
    return s, actions


def start_ride(state: State) -> State:
    return State(mode=Mode.IN_RIDE, last_fix=state.last_fix)


def end_ride(state: State, anchor: Point | None = None) -> State:
    """Parked again, normally after the rider ends the ride at a spot."""
    return State(anchor=anchor or (state.last_fix.point if state.last_fix else None), last_fix=state.last_fix)


def release(state: State, anchor: Point | None = None) -> State:
    """The operator resolved or released the alert: watch the bike from where it is now."""
    return end_ride(state, anchor)


def lock_when_stopped(state: State) -> State:
    """The backend decided (cloud mode): close the lock at the next stop."""
    return dataclasses.replace(state, mode=Mode.LOCK_PENDING, still_since=None, history=list(state.history))


def _sustained_s(s: State) -> float:
    if s.motion_start is None or s.last_motion is None:
        return 0.0
    return s.last_motion - s.motion_start


def _track_motion(s: State, window: AccelWindow, cfg: Config) -> None:
    if is_moving(window, cfg.motion_std):
        gap = s.last_motion is not None and window.t - s.last_motion > cfg.motion_gap_s
        if s.motion_start is None or gap:
            s.motion_start = window.t
        s.last_motion = window.t
        s.still_since = None
    elif s.last_motion is not None and window.t - s.last_motion > cfg.motion_gap_s:
        s.motion_start = None


def _theft(s: State, t: float, reason: Reason, distance: float | None, actions: list[Action]) -> None:
    s.mode = Mode.SIREN
    s.history.append(f"{t:.1f}s theft:{reason}")
    actions.append(Action(ActionKind.THEFT, t, reason, distance))


def _parked(s: State, sample: Sample, cfg: Config, actions: list[Action]) -> None:
    fix = sample.fix
    if fix is not None:
        if s.anchor is None:
            s.anchor = fix.point
        if cfg.service_area is not None:
            outside = outside_by_m(fix, list(cfg.service_area))
            if outside >= cfg.geofence_margin_m:
                s.outside_count += 1
            elif outside < 0:
                s.outside_count = 0
            if s.outside_count >= cfg.geofence_k:
                _theft(s, fix.t, Reason.GEOFENCE_EXIT_PARKED, outside, actions)
                return
        moved = distance_m(s.anchor, fix.point)
        if cfg.rule == Rule.GPS_ONLY:
            s.far_count = s.far_count + 1 if moved >= cfg.gps_distance_m else 0
            if s.far_count >= cfg.gps_k:
                _theft(s, fix.t, Reason.MOTION_THEFT, moved, actions)
                return
        elif s.mode == Mode.PARKED_MOTION:
            s.fused_far_count = s.fused_far_count + 1 if moved >= cfg.fused_distance_m else 0
            if s.fused_far_count >= cfg.fused_k:
                _theft(s, fix.t, Reason.MOTION_THEFT, moved, actions)
                return

    if cfg.rule != Rule.FUSION or sample.accel is None:
        return
    t = sample.accel.t
    if s.mode == Mode.PARKED_IDLE and _sustained_s(s) >= cfg.sustain_s:
        s.mode = Mode.PARKED_MOTION
        s.fused_far_count = 0
        s.history.append(f"{t:.1f}s chirp")
        actions.append(Action(ActionKind.CHIRP, t))
    elif s.mode == Mode.PARKED_MOTION:
        if _sustained_s(s) >= cfg.long_motion_s:
            _theft(s, t, Reason.MOTION_THEFT, None, actions)
        elif s.last_motion is not None and t - s.last_motion >= cfg.calm_reset_s:
            s.mode = Mode.PARKED_IDLE
            s.fused_far_count = 0
            s.history.append(f"{t:.1f}s calm")


def _in_ride(s: State, fix: Fix, cfg: Config, actions: list[Action]) -> None:
    if cfg.service_area is None:
        return
    outside = outside_by_m(fix, list(cfg.service_area))
    if outside >= cfg.geofence_margin_m:
        s.outside_count += 1
    elif outside < 0:
        s.outside_count = 0
    if s.outside_count >= cfg.geofence_k:
        s.mode = Mode.RIDE_ESCALATION
        s.escalated_at = fix.t
        s.chirped_at = None
        s.inside_count = 0
        s.history.append(f"{fix.t:.1f}s left area")
        actions.append(Action(ActionKind.RIDE_WARNING, fix.t, Reason.GEOFENCE_EXIT_RIDE, outside))


def _escalation(s: State, fix: Fix, cfg: Config, actions: list[Action]) -> None:
    assert cfg.service_area is not None and s.escalated_at is not None
    outside = outside_by_m(fix, list(cfg.service_area))
    s.inside_count = s.inside_count + 1 if outside < 0 else 0
    if s.inside_count >= cfg.geofence_k:
        s.mode = Mode.IN_RIDE
        s.outside_count = 0
        s.history.append(f"{fix.t:.1f}s returned")
        actions.append(Action(ActionKind.RETURNED, fix.t))
        return
    if s.chirped_at is None:
        if fix.t - s.escalated_at >= cfg.ride_grace_s or outside >= cfg.ride_outer_m:
            s.chirped_at = fix.t
            s.history.append(f"{fix.t:.1f}s ride chirp")
            actions.append(Action(ActionKind.RIDE_CHIRP, fix.t, Reason.GEOFENCE_EXIT_RIDE, outside))
    elif fix.t - s.chirped_at >= cfg.ride_chirp_s:
        s.mode = Mode.LOCK_PENDING
        s.still_since = None
        s.history.append(f"{fix.t:.1f}s ride siren")
        actions.append(Action(ActionKind.RIDE_SIREN, fix.t, Reason.GEOFENCE_EXIT_RIDE, outside))
        actions.append(Action(ActionKind.LOCK_PENDING, fix.t, Reason.GEOFENCE_EXIT_RIDE))


def _lock_pending(s: State, sample: Sample, cfg: Config, actions: list[Action]) -> None:
    """Close the lock only after the bike has stood still for stop_s: never while it moves."""
    if sample.accel is not None and is_moving(sample.accel, cfg.motion_std):
        s.still_since = None
    if sample.fix is not None:
        speed = speed_mps(sample.fix, s.last_fix)
        if speed is not None and speed < cfg.stop_speed_mps:
            s.still_since = s.still_since if s.still_since is not None else sample.fix.t
        else:
            s.still_since = None
    if s.still_since is not None and sample.t - s.still_since >= cfg.stop_s:
        s.mode = Mode.SIREN
        s.anchor = sample.fix.point if sample.fix else (s.last_fix.point if s.last_fix else None)
        s.history.append(f"{sample.t:.1f}s locked at stop")
        actions.append(Action(ActionKind.LOCK_NOW, sample.t, Reason.GEOFENCE_EXIT_RIDE))
