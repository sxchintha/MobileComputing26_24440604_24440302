"""Experiment 2, offline: replay the labelled scenarios through the detector and sweep its thresholds.

    cd backend && uv run --with matplotlib python ../experiments/scripts/exp2_offline.py

Reads experiments/data/exp2/scenarios/ (made by exp2_data.py) and writes to experiments/results/exp2/:
- detection.csv: one row per GPS-only or fusion configuration, over the parked scenarios.
- detection_by_kind.csv: the default configuration of each rule, per scenario kind.
- geofence.csv: one row per boundary margin, over the boundary, tow-out and ride scenarios.
- tradeoff.png, geofence_margin.png, delay.png.

Detection rates have 95% Wilson intervals. A theft decided before the theft starts counts as a
false alarm, not a detection.
"""

import argparse
import csv
import itertools
import json
import math
import multiprocessing
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from theft_detection.detector import ActionKind, Config, Reason, Rule, Sample, State, start_ride, step  # noqa: E402
from theft_detection.rules import AccelWindow, Fix  # noqa: E402

SCENARIOS = ROOT / "experiments" / "data" / "exp2" / "scenarios"
RESULTS = ROOT / "experiments" / "results" / "exp2"
DRIFT = RESULTS / "drift.csv"

PARKED_KINDS = ["theft_carry", "drift_only", "jostle", "knock", "wind", "multipath"]
GEOFENCE_KINDS = ["boundary_parked", "tow_out", "ride_exit", "ride_inside"]
ANCHOR_FIXES = 10  # parked position = median of the first fixes, as on the bike
SIREN_MAX_S = 60  # longest a siren sounds without an operator; prices a false alarm
Z = 1.96

DEFAULTS = {Rule.GPS_ONLY: Config(rule=Rule.GPS_ONLY), Rule.FUSION: Config(rule=Rule.FUSION)}


@dataclass
class Scenario:
    id: str
    kind: str
    label: str
    seconds: int
    synthetic: str
    theft_start: float | None
    stop_at: float | None
    samples: list[Sample]


def load() -> tuple[list[Scenario], tuple]:
    area = json.loads((SCENARIOS / "area.json").read_text())
    polygon = tuple(tuple(p) for p in area["polygon"])
    out = []
    with open(SCENARIOS / "index.csv") as f:
        for meta in csv.DictReader(f):
            samples = []
            with open(SCENARIOS / f"{meta['id']}.csv") as sf:
                for row in csv.DictReader(sf):
                    t = float(row["t"])
                    speed = float(row["speed_mps"]) if row["speed_mps"] else None
                    fix = Fix(t, float(row["lat"]), float(row["lon"]), speed)
                    accel = AccelWindow(t, float(row["accel_std"])) if row["accel_std"] else None
                    samples.append(Sample(fix=fix, accel=accel))
            out.append(Scenario(
                meta["id"], meta["kind"], meta["label"], int(meta["seconds"]), meta["synthetic"],
                float(meta["theft_start"]) if meta["theft_start"] else None,
                float(meta["stop_at"]) if meta["stop_at"] else None,
                samples,
            ))
    return out, polygon


def anchor(sc: Scenario) -> tuple[float, float]:
    fixes = [s.fix for s in sc.samples[:ANCHOR_FIXES] if s.fix is not None]
    return (statistics.median(f.lat for f in fixes), statistics.median(f.lon for f in fixes))


def replay(sc: Scenario, cfg: Config) -> list:
    state = start_ride(State()) if sc.label.startswith("ride") else State(anchor=anchor(sc))
    actions = []
    for sample in sc.samples:
        state, new = step(state, sample, cfg)
        actions.extend(new)
    return actions


# --- parked: GPS-only vs fusion -------------------------------------------------------------------


def wilson(successes: int, n: int) -> tuple[float, float]:
    if n == 0:
        return (math.nan, math.nan)
    p = successes / n
    centre = (p + Z * Z / (2 * n)) / (1 + Z * Z / n)
    half = Z * math.sqrt(p * (1 - p) / n + Z * Z / (4 * n * n)) / (1 + Z * Z / n)
    return (max(0.0, centre - half), min(1.0, centre + half))


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return math.nan
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    below = math.floor(position)
    above = min(below + 1, len(ordered) - 1)
    return ordered[below] + (ordered[above] - ordered[below]) * (position - below)


def score_parked(cfg: Config, scenarios: list[Scenario]) -> tuple[dict, dict]:
    """Totals for one configuration, and the same broken down by scenario kind."""
    by_kind: dict[str, dict] = {}
    for sc in scenarios:
        actions = replay(sc, cfg)
        thefts = [a for a in actions if a.kind == ActionKind.THEFT]
        k = by_kind.setdefault(sc.kind, {"n": 0, "seconds": 0, "alarms": 0, "detected": 0, "chirps": 0, "delays": []})
        k["n"] += 1
        k["chirps"] += sum(a.kind == ActionKind.CHIRP for a in actions)
        if sc.label == "theft":
            assert sc.theft_start is not None
            k["seconds"] += sc.theft_start  # time parked before the theft also counts towards false alarms
            if thefts and thefts[0].t >= sc.theft_start:
                k["detected"] += 1
                k["delays"].append(thefts[0].t - sc.theft_start)
            elif thefts:
                k["alarms"] += 1
        else:
            k["seconds"] += sc.seconds
            k["alarms"] += 1 if thefts else 0
    total = {"n_theft": 0, "detected": 0, "n_benign": 0, "benign_alarms": 0, "seconds": 0, "chirps_benign": 0, "delays": []}
    for kind, k in by_kind.items():
        total["seconds"] += k["seconds"]
        if kind in ("theft_carry",):
            total["n_theft"] += k["n"]
            total["detected"] += k["detected"]
            total["delays"] += k["delays"]
            total["benign_alarms_in_theft"] = k["alarms"]
        else:
            total["n_benign"] += k["n"]
            total["benign_alarms"] += k["alarms"]
            total["chirps_benign"] += k["chirps"]
    return total, by_kind


def parked_row(name: str, cfg: Config, total: dict) -> dict:
    hours = total["seconds"] / 3600
    alarms = total["benign_alarms"] + total.get("benign_alarms_in_theft", 0)
    lo, hi = wilson(total["detected"], total["n_theft"])
    per_hour = alarms / hours
    return {
        "config": name,
        "rule": cfg.rule.value,
        "gps_distance_m": cfg.gps_distance_m if cfg.rule == Rule.GPS_ONLY else "",
        "gps_k": cfg.gps_k if cfg.rule == Rule.GPS_ONLY else "",
        "motion_std": cfg.motion_std if cfg.rule == Rule.FUSION else "",
        "sustain_s": cfg.sustain_s if cfg.rule == Rule.FUSION else "",
        "fused_distance_m": cfg.fused_distance_m if cfg.rule == Rule.FUSION else "",
        "theft_scenarios": total["n_theft"],
        "detected": total["detected"],
        "detection_rate": round(total["detected"] / total["n_theft"], 3),
        "detection_ci_low": round(lo, 3),
        "detection_ci_high": round(hi, 3),
        "benign_scenarios": total["n_benign"],
        "benign_with_alarm": total["benign_alarms"],
        "false_alarm_rate": round(total["benign_alarms"] / total["n_benign"], 3),
        "parked_hours": round(hours, 2),
        "false_alarms_per_hour": round(per_hour, 3),
        "siren_s_per_bike_day": round(per_hour * 24 * SIREN_MAX_S, 1),
        "chirps_per_benign_hour": round(total["chirps_benign"] / hours, 2),
        "delay_p50_s": round(percentile(total["delays"], 0.5), 1),
        "delay_p95_s": round(percentile(total["delays"], 0.95), 1),
    }


def configs() -> list[tuple[str, Config]]:
    out = []
    for d, k in itertools.product([10, 15, 20, 25, 30, 40, 50], [1, 3, 5]):
        out.append((f"gps d={d} k={k}", Config(rule=Rule.GPS_ONLY, gps_distance_m=d, gps_k=k)))
    for std, sustain, dist in itertools.product([0.3, 0.5, 0.8, 1.2, 1.6], [4, 6, 10], [5, 10, 15, 20]):
        out.append((f"fusion std={std} sustain={sustain} d={dist}",
                    Config(rule=Rule.FUSION, motion_std=std, sustain_s=sustain, fused_distance_m=dist)))
    return out


# --- geofence margin ------------------------------------------------------------------------------


def score_geofence(margin: float, scenarios: list[Scenario], polygon: tuple) -> dict:
    cfg = Config(rule=Rule.FUSION, service_area=polygon, geofence_margin_m=margin)
    row = {"margin_m": margin, "boundary_parked": 0, "boundary_parked_alarms": 0, "tow_out": 0, "tow_out_detected": 0, "tow_out_geofence": 0,
           "ride_inside": 0, "ride_inside_warnings": 0, "ride_exit": 0, "ride_exit_warned": 0, "ride_exit_locked": 0,
           "locked_while_moving": 0}
    for sc in scenarios:
        actions = replay(sc, cfg)
        kinds = [a.kind for a in actions]
        row[sc.kind] += 1
        if sc.kind == "boundary_parked":
            row["boundary_parked_alarms"] += any(a.kind == ActionKind.THEFT for a in actions)
        elif sc.kind == "tow_out":
            row["tow_out_detected"] += any(a.kind == ActionKind.THEFT for a in actions)
            row["tow_out_geofence"] += any(a.reason == Reason.GEOFENCE_EXIT_PARKED for a in actions)
        elif sc.kind == "ride_inside":
            row["ride_inside_warnings"] += ActionKind.RIDE_WARNING in kinds
        elif sc.kind == "ride_exit":
            row["ride_exit_warned"] += ActionKind.RIDE_WARNING in kinds
            locks = [a for a in actions if a.kind == ActionKind.LOCK_NOW]
            row["ride_exit_locked"] += bool(locks)
            assert sc.stop_at is not None
            row["locked_while_moving"] += sum(a.t < sc.stop_at for a in locks)
    row["boundary_false_alarm_rate"] = round(row["boundary_parked_alarms"] / row["boundary_parked"], 3)
    row["ride_inside_warning_rate"] = round(row["ride_inside_warnings"] / row["ride_inside"], 3)
    return row


# --- workers --------------------------------------------------------------------------------------

_SCENARIOS: list[Scenario] = []
_POLYGON: tuple = ()


def _init() -> None:
    global _SCENARIOS, _POLYGON
    _SCENARIOS, _POLYGON = load()


def _parked_job(item: tuple[str, Config]) -> tuple[dict, dict]:
    name, cfg = item
    total, by_kind = score_parked(cfg, [s for s in _SCENARIOS if s.kind in PARKED_KINDS])
    return parked_row(name, cfg, total), by_kind


def _geofence_job(margin: float) -> dict:
    return score_geofence(margin, [s for s in _SCENARIOS if s.kind in GEOFENCE_KINDS], _POLYGON)


# --- plots ----------------------------------------------------------------------------------------

BLUE, ORANGE = "#257de0", "#f47230"  # categorical slots 1 and 2 (validated: CVD ΔE 26.6)
INK, INK2, GRID = "#191919", "#666666", "#e5e5e5"


def _axes(ax, title: str, xlabel: str, ylabel: str) -> None:
    ax.set_title(title, loc="left", color=INK, fontsize=12, fontweight="bold")
    ax.set_xlabel(xlabel, color=INK2)
    ax.set_ylabel(ylabel, color=INK2)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=INK2)
    ax.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def plot(rows: list[dict], geofence: list[dict], delays: dict[str, list[float]], drift_p95: float) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    # 1. Trade-off. Every setting detects nearly every theft, so the cost is speed vs false alarms.
    fig, ax = plt.subplots(figsize=(8, 5), dpi=150)
    for rule, color, marker, name in ((Rule.GPS_ONLY, BLUE, "o", "GPS only"), (Rule.FUSION, ORANGE, "^", "GPS + accelerometer")):
        pts = [r for r in rows if r["rule"] == rule.value]
        ax.scatter([r["delay_p50_s"] for r in pts], [r["false_alarms_per_hour"] for r in pts], s=48, color=color,
                   marker=marker, edgecolors="white", linewidths=1.5, label=name, zorder=3)
        d = next(r for r in pts if r["config"] == _default_name(rule))
        ax.scatter([d["delay_p50_s"]], [d["false_alarms_per_hour"]], s=160, facecolors="none", edgecolors=INK, linewidths=1.5, zorder=4)
        ax.annotate(f"{name} default", (d["delay_p50_s"], d["false_alarms_per_hour"]), xytext=(12, 8),
                    textcoords="offset points", color=INK, fontsize=9)
    low = min(r["detection_rate"] for r in rows)
    _axes(ax, "False alarms vs time to detect, every threshold setting", "Median time from theft start to siren (s)",
          "False alarms per parked hour")
    note = "Every setting detects all theft scenarios" if low == 1 else f"Every setting detects at least {low:.0%} of thefts"
    ax.text(0, 1.01, note, transform=ax.transAxes, color=INK2, fontsize=9, va="bottom")
    ax.set_title(ax.get_title(loc="left"), loc="left", color=INK, fontsize=12, fontweight="bold", pad=20)
    ax.set_ylim(bottom=-0.05)
    ax.legend(frameon=False, loc="upper right", labelcolor=INK)
    fig.tight_layout()
    fig.savefig(RESULTS / "tradeoff.png")
    plt.close(fig)

    # 2. Geofence margin: false boundary alarms (parked) and false ride warnings.
    fig, ax = plt.subplots(figsize=(8, 4.5), dpi=150)
    margins = [g["margin_m"] for g in geofence]
    series = ((BLUE, "o", "Parked near boundary: false theft", "boundary_false_alarm_rate"),
              (ORANGE, "^", "Riding along boundary: false warning", "ride_inside_warning_rate"))
    for (color, marker, name, key), dy in zip(series, (14, -16), strict=True):
        ys = [g[key] for g in geofence]
        ax.plot(margins, ys, color=color, linewidth=2, marker=marker, markersize=8, markeredgecolor="white", markeredgewidth=1.5)
        at = 0 if dy > 0 else len(margins) - 1  # parked label at the left, above; riding label at the right, below
        ax.annotate(name, (margins[at], ys[at]), xytext=(8 if dy > 0 else -4, dy), textcoords="offset points",
                    ha="left" if dy > 0 else "right", color=INK, fontsize=9)
    ax.axvline(drift_p95, color=INK2, linestyle="--", linewidth=1)
    ax.annotate(f"p95 GPS drift {drift_p95:.1f} m", (drift_p95, 0.36), xytext=(6, 0), textcoords="offset points", color=INK2, fontsize=9)
    ax.set_ylim(-0.08, 0.4)
    _axes(ax, "False boundary crossings vs geofence margin", "Margin past the boundary (m)", "Scenarios affected")
    ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0, decimals=0))
    fig.tight_layout()
    fig.savefig(RESULTS / "geofence_margin.png")
    plt.close(fig)

    # 3. Time to detect at the default thresholds.
    fig, ax = plt.subplots(figsize=(8, 3.6), dpi=150)
    labels = ["GPS only", "GPS + accelerometer"]
    data = [delays[Rule.GPS_ONLY.value], delays[Rule.FUSION.value]]
    bp = ax.boxplot(data, orientation="horizontal", widths=0.5, patch_artist=True, tick_labels=labels,
                    medianprops={"color": INK, "linewidth": 2}, whiskerprops={"color": INK2}, capprops={"color": INK2},
                    flierprops={"marker": "o", "markersize": 4, "markerfacecolor": INK2, "markeredgecolor": "white"})
    for patch, color in zip(bp["boxes"], (BLUE, ORANGE), strict=True):
        patch.set_facecolor(color)
        patch.set_edgecolor("white")
    for i, values in enumerate(data, start=1):
        if values:
            ax.annotate(f"median {statistics.median(values):g} s", (statistics.median(values), i + 0.3), ha="center", color=INK, fontsize=9)
    _axes(ax, "Time from theft start to siren, default thresholds", "Seconds", "")
    ax.grid(True, axis="x", color=GRID)
    ax.grid(False, axis="y")
    fig.tight_layout()
    fig.savefig(RESULTS / "delay.png")
    plt.close(fig)


def _default_name(rule: Rule) -> str:
    c = DEFAULTS[rule]
    if rule == Rule.GPS_ONLY:
        return f"gps d={c.gps_distance_m:g} k={c.gps_k}"
    return f"fusion std={c.motion_std:g} sustain={c.sustain_s:g} d={c.fused_distance_m:g}"


def write_csv(path: Path, rows: list[dict]) -> None:
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--no-plots", action="store_true")
    args = parser.parse_args()
    RESULTS.mkdir(parents=True, exist_ok=True)

    items = configs()
    print(f"Sweeping {len(items)} configurations over the parked scenarios")
    with multiprocessing.Pool(initializer=_init) as pool:
        results = pool.map(_parked_job, items, chunksize=1)
        margins = [0, 2, 5, 8, 10, 15, 20, 25, 30]
        geofence = pool.map(_geofence_job, margins)

    rows = [r for r, _ in results]
    write_csv(RESULTS / "detection.csv", rows)
    write_csv(RESULTS / "geofence.csv", geofence)

    kind_rows, delays = [], {}
    for (row, by_kind) in results:
        for rule in DEFAULTS:
            if row["config"] == _default_name(rule):
                delays[rule.value] = by_kind["theft_carry"]["delays"]
                for kind, k in by_kind.items():
                    kind_rows.append({"rule": rule.value, "kind": kind, "scenarios": k["n"], "alarms_before_theft_or_benign": k["alarms"],
                                      "detected": k["detected"] if kind == "theft_carry" else "",
                                      "chirps": k["chirps"], "hours": round(k["seconds"] / 3600, 2)})
    write_csv(RESULTS / "detection_by_kind.csv", kind_rows)

    drift_p95 = math.nan
    with open(DRIFT) as f:
        for r in csv.DictReader(f):
            if r["phone"] == "all":
                drift_p95 = float(r["p95_m"])
    if not args.no_plots:
        plot(rows, geofence, delays, drift_p95)

    print("\nDefault thresholds")
    print(f"  {'rule':<10}{'detected':>12}{'false alarms':>15}{'per hour':>10}{'siren s/day':>13}{'delay p50':>11}{'p95':>7}")
    for rule in DEFAULTS:
        r = next(x for x in rows if x["config"] == _default_name(rule))
        print(f"  {rule.value:<10}{r['detected']:>5}/{r['theft_scenarios']:<6}{r['benign_with_alarm']:>8}/{r['benign_scenarios']:<6}"
              f"{r['false_alarms_per_hour']:>10}{r['siren_s_per_bike_day']:>13}{r['delay_p50_s']:>10}s{r['delay_p95_s']:>6}s")
    print("\nFalse alarms by scenario kind (default thresholds)")
    kinds = [k for k in PARKED_KINDS if k != "theft_carry"]
    print(f"  {'rule':<10}" + "".join(f"{k:>12}" for k in kinds))
    for rule in DEFAULTS:
        cells = {r["kind"]: r for r in kind_rows if r["rule"] == rule.value}
        print(f"  {rule.value:<10}" + "".join(f"{cells[k]['alarms_before_theft_or_benign']:>8}/{cells[k]['scenarios']:<3}" for k in kinds))
    print("\nBest setting per rule: most thefts detected with no false alarm")
    for rule in DEFAULTS:
        clean = [r for r in rows if r["rule"] == rule.value and r["benign_with_alarm"] == 0 and r["false_alarms_per_hour"] == 0]
        if clean:
            best = max(clean, key=lambda r: (r["detection_rate"], -r["delay_p50_s"]))
            print(f"  {best['config']:<40} detected {best['detected']}/{best['theft_scenarios']}, delay p50 {best['delay_p50_s']} s")
        else:
            print(f"  {rule.value}: no setting without false alarms")
    print("\nGeofence margin")
    print(f"  {'margin':>6}{'parked false':>14}{'tow-out caught':>16}{'by geofence':>13}{'ride false warn':>17}{'ride exit locked':>18}{'locked moving':>15}")
    for g in geofence:
        print(f"  {g['margin_m']:>5}m{g['boundary_parked_alarms']:>8}/{g['boundary_parked']:<5}{g['tow_out_detected']:>10}/{g['tow_out']:<5}"
              f"{g['tow_out_geofence']:>8}/{g['tow_out']:<4}"
              f"{g['ride_inside_warnings']:>11}/{g['ride_inside']:<5}{g['ride_exit_locked']:>12}/{g['ride_exit']:<5}{g['locked_while_moving']:>10}")
    print(f"\nWritten to {RESULTS.relative_to(ROOT)}/")


if __name__ == "__main__":
    main()
