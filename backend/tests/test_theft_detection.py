"""Stage 1: the shared theft detection module. Pure Python, no database or broker needed."""

import math

import pytest

from theft_detection import (
    AccelWindow,
    ActionKind,
    Config,
    Fix,
    Mode,
    Reason,
    Rule,
    Sample,
    State,
    accel_windows,
    end_ride,
    lock_when_stopped,
    start_ride,
    step,
)
from theft_detection.traces import HOME, drift_only, knock, multipath_jump, offset, run, theft, wind
from theft_detection.geo import haversine_m, point_in_polygon, signed_boundary_distance_m

# A 400 m square service area centred on HOME.
AREA = (offset(HOME, -200, -200), offset(HOME, 200, -200), offset(HOME, 200, 200), offset(HOME, -200, 200))


def kinds(actions):
    return [a.kind for a in actions]


def fix_at(t: float, east: float, north: float = 0.0, speed: float | None = None) -> Fix:
    lat, lon = offset(HOME, east, north)
    return Fix(t, lat, lon, speed)


# --- geometry -------------------------------------------------------------------------------------


def test_haversine_one_degree_latitude():
    assert haversine_m((0.0, 0.0), (1.0, 0.0)) == pytest.approx(111_195, rel=1e-3)


def test_offset_round_trip():
    assert haversine_m(HOME, offset(HOME, 30, 40)) == pytest.approx(50, abs=0.1)


def test_point_in_polygon_and_signed_distance():
    assert point_in_polygon(HOME, list(AREA))
    assert not point_in_polygon(offset(HOME, 300, 0), list(AREA))
    assert signed_boundary_distance_m(HOME, list(AREA)) == pytest.approx(-200, abs=1)
    assert signed_boundary_distance_m(offset(HOME, 250, 0), list(AREA)) == pytest.approx(50, abs=1)


def test_accel_windows_still_bike_has_no_spread():
    readings = [(i * 0.1, 0.0, 0.0, 9.80665) for i in range(40)]
    windows = list(accel_windows(readings))
    assert len(windows) == 2
    assert all(w.std == pytest.approx(0, abs=1e-9) for w in windows)


def test_accel_windows_shaking_has_spread():
    readings = [(i * 0.1, 0.0, 0.0, 9.80665 + (3 if i % 2 else -3)) for i in range(20)]
    assert next(accel_windows(readings)).std == pytest.approx(3, abs=0.01)


# --- parked: GPS-only vs fusion -------------------------------------------------------------------


@pytest.mark.parametrize("rule", [Rule.GPS_ONLY, Rule.FUSION])
def test_theft_is_detected_by_both_rules(rule):
    thefts = [a for a in run(theft(), Config(rule=rule)) if a.kind == ActionKind.THEFT]
    assert len(thefts) == 1
    assert thefts[0].reason == Reason.MOTION_THEFT


def test_fusion_chirps_first_and_detects_sooner():
    fusion = run(theft(), Config(rule=Rule.FUSION))
    gps = run(theft(), Config(rule=Rule.GPS_ONLY))
    assert kinds(fusion) == [ActionKind.CHIRP, ActionKind.THEFT]
    assert fusion[-1].t < gps[-1].t


@pytest.mark.parametrize("make", [drift_only, knock, wind])
@pytest.mark.parametrize("rule", [Rule.GPS_ONLY, Rule.FUSION])
def test_no_false_alarm_on_benign_traces(make, rule):
    assert ActionKind.THEFT not in kinds(run(make(), Config(rule=rule)))


def test_gps_jump_fools_gps_only_but_not_fusion():
    assert ActionKind.THEFT in kinds(run(multipath_jump(), Config(rule=Rule.GPS_ONLY)))
    assert run(multipath_jump(), Config(rule=Rule.FUSION)) == []


def test_knock_does_not_even_chirp():
    assert run(knock(), Config(rule=Rule.FUSION)) == []


def test_long_motion_without_gps_is_theft():
    """A thief who blocks GPS (or carries the bike indoors) is still caught by motion alone."""
    cfg = Config(rule=Rule.FUSION)
    state, out = State(anchor=HOME), []
    for t in range(0, 60, 2):
        state, actions = step(state, Sample(accel=AccelWindow(float(t), 2.5)), cfg)
        out.extend(actions)
    assert kinds(out) == [ActionKind.CHIRP, ActionKind.THEFT]
    assert out[-1].t >= cfg.long_motion_s


def test_chirp_then_calm_returns_to_idle():
    cfg = Config(rule=Rule.FUSION)
    state = State(anchor=HOME)
    for t in range(0, 10, 2):
        state, _ = step(state, Sample(accel=AccelWindow(float(t), 2.5)), cfg)
    assert state.mode == Mode.PARKED_MOTION
    for t in range(10, 40, 2):
        state, actions = step(state, Sample(accel=AccelWindow(float(t), 0.05)), cfg)
        assert ActionKind.THEFT not in kinds(actions)
    assert state.mode == Mode.PARKED_IDLE


def test_step_does_not_change_the_input_state():
    before = State(anchor=HOME)
    after, _ = step(before, Sample(accel=AccelWindow(0.0, 2.5)), Config())
    assert before.motion_start is None and after.motion_start == 0.0


# --- geofence while parked ------------------------------------------------------------------------


def test_parked_bike_taken_out_of_area_is_theft():
    """Towed out in a van: no shaking, so only the geofence catches it before the GPS-only distance."""
    cfg = Config(rule=Rule.FUSION, service_area=AREA)
    state, out = State(anchor=offset(HOME, 190, 0)), []
    for t in range(10):
        state, actions = step(state, Sample(fix=fix_at(float(t), 230)), cfg)
        out.extend(actions)
    assert kinds(out) == [ActionKind.THEFT]
    assert out[0].reason == Reason.GEOFENCE_EXIT_PARKED


def test_parked_near_boundary_drift_within_margin_is_ignored():
    cfg = Config(rule=Rule.FUSION, service_area=AREA)
    state = State(anchor=offset(HOME, 195, 0))
    for t in range(60):
        east = 195 + 10 * math.sin(t)  # wanders up to 5 m outside, inside the 15 m margin
        state, actions = step(state, Sample(fix=fix_at(float(t), east)), cfg)
        assert actions == []


# --- in a ride: escalation and lock at the next stop ----------------------------------------------


def ride_out_and_stop(cfg: Config, ride_s: int = 250, stop_s: int = 30) -> list:
    """Ride east at 5 m/s from the centre, out of the area, then stop."""
    state = start_ride(State(anchor=HOME))
    out = []
    for t in range(ride_s):
        state, actions = step(state, Sample(fix=fix_at(float(t), 5.0 * t, speed=5.0)), cfg)
        out.extend(actions)
        if ActionKind.LOCK_NOW in kinds(actions):
            pytest.fail("locked while moving")
    for t in range(ride_s, ride_s + stop_s):
        state, actions = step(state, Sample(fix=fix_at(float(t), 5.0 * ride_s, speed=0.0)), cfg)
        out.extend(actions)
    return out


def test_ride_out_of_area_escalates_then_locks_only_when_stopped():
    cfg = Config(service_area=AREA, ride_outer_m=10_000)
    out = ride_out_and_stop(cfg)
    assert kinds(out) == [
        ActionKind.RIDE_WARNING,
        ActionKind.RIDE_CHIRP,
        ActionKind.RIDE_SIREN,
        ActionKind.LOCK_PENDING,
        ActionKind.LOCK_NOW,
    ]
    warning, chirp, siren, _, lock = out
    assert chirp.t - warning.t >= cfg.ride_grace_s
    assert siren.t - chirp.t >= cfg.ride_chirp_s
    assert lock.t >= 250 + cfg.stop_s - 1  # only after standing still for stop_s


def test_far_outside_skips_the_grace_period():
    cfg = Config(service_area=AREA, ride_outer_m=300)
    out = ride_out_and_stop(cfg)
    warning, chirp = out[0], out[1]
    assert chirp.kind == ActionKind.RIDE_CHIRP
    assert chirp.t - warning.t < cfg.ride_grace_s


def test_rider_who_comes_back_is_not_escalated():
    cfg = Config(service_area=AREA)
    state, out = start_ride(State(anchor=HOME)), []
    path = [5.0 * t for t in range(60)] + [300 - 5.0 * t for t in range(60)]  # out to 300 m, then back
    for t, east in enumerate(path):
        state, actions = step(state, Sample(fix=fix_at(float(t), east, speed=5.0)), cfg)
        out.extend(actions)
    assert kinds(out) == [ActionKind.RIDE_WARNING, ActionKind.RETURNED]
    assert state.mode == Mode.IN_RIDE


def test_ride_without_service_area_never_escalates():
    assert ride_out_and_stop(Config(service_area=None)) == []


def test_cloud_lock_when_stopped_waits_for_stop():
    cfg = Config()
    state = lock_when_stopped(start_ride(State()))
    out = []
    for t in range(20):
        state, actions = step(state, Sample(fix=fix_at(float(t), 5.0 * t, speed=5.0)), cfg)
        out.extend(actions)
    assert out == []
    for t in range(20, 40):
        state, actions = step(state, Sample(fix=fix_at(float(t), 100.0, speed=0.0)), cfg)
        out.extend(actions)
    assert kinds(out) == [ActionKind.LOCK_NOW]


def test_end_ride_parks_at_the_given_spot():
    state = end_ride(start_ride(State()), anchor=offset(HOME, 10, 10))
    assert state.mode == Mode.PARKED_IDLE
    assert state.anchor == offset(HOME, 10, 10)
