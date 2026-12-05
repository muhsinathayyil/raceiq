"""Strategy analytics: tyre degradation, pit-stop loss and the pit window.

The maths lives in small pure functions (easy to test with made-up numbers).
The `*_for_race` wrappers at the bottom read the database and call them.

Lap-time model used throughout:

    lap_time(compound, tyre_age) = base_pace[compound] + degradation[compound] * tyre_age

It's deliberately simple (straight-line wear, no "cliff"), so every number it
produces can be explained and checked.
"""

from dataclasses import dataclass, field
from functools import lru_cache

import numpy as np
import pandas as pd

from raceiq import db
from raceiq.config import DEFAULT_PIT_LOSS_S, DRY_COMPOUNDS, FUEL_EFFECT_S_PER_LAP, WET_COMPOUNDS

# --------------------------------------------------------------------------
# Tyre degradation
# --------------------------------------------------------------------------


def fuel_corrected(lap_time: pd.Series, lap_number: pd.Series) -> pd.Series:
    """Add back the time the car gains from burning fuel, so laps are comparable."""
    return lap_time + FUEL_EFFECT_S_PER_LAP * (lap_number - 1)


def fit_degradation(clean_laps: pd.DataFrame, min_laps: int = 6) -> pd.DataFrame:
    """Seconds lost per lap of tyre age, per compound.

    For every stint with enough clean laps we fit a straight line
    (fuel-corrected lap time vs tyre age). A compound's degradation is the
    median slope across its stints, which is robust to the odd strange stint.
    """
    df = clean_laps.dropna(subset=["lap_time_s", "tyre_age", "compound"]).copy()
    df["corrected"] = fuel_corrected(df["lap_time_s"], df["lap_number"])
    stint_fits = []
    for (driver, stint, compound), g in df.groupby(["driver_number", "stint_number", "compound"]):
        if len(g) < min_laps or g["tyre_age"].nunique() < 3:
            continue
        slope, intercept = np.polyfit(g["tyre_age"], g["corrected"], 1)
        stint_fits.append({"compound": compound, "driver_number": driver, "slope": slope, "intercept": intercept, "laps": len(g)})
    fits = pd.DataFrame(stint_fits)
    if fits.empty:
        return pd.DataFrame(columns=["compound", "deg_s_per_lap", "base_pace_s", "stints", "laps"])
    out = fits.groupby("compound").agg(
        deg_s_per_lap=("slope", "median"),
        base_pace_s=("intercept", "median"),
        stints=("slope", "size"),
        laps=("laps", "sum"),
    ).reset_index()
    out["deg_s_per_lap"] = out["deg_s_per_lap"].round(3)
    out["base_pace_s"] = out["base_pace_s"].round(3)
    return out.sort_values("deg_s_per_lap", ascending=False).reset_index(drop=True)


# --------------------------------------------------------------------------
# Pit-stop loss
# --------------------------------------------------------------------------


def estimate_pit_loss(laps: pd.DataFrame, pit_stops: pd.DataFrame) -> dict:
    """Time lost by making a pit stop, compared with staying on track.

    Classic method: (in-lap + out-lap) minus two normal laps for that driver.
    Only green-flag stops count; Safety Car stops are "cheap" and would make
    the estimate too low. Falls back to the median pit-lane time minus ~2 s,
    then to a default.
    """
    ref = laps[laps["is_clean"] == 1].groupby("driver_number")["lap_time_s"].median()
    losses = []
    for _, stop in pit_stops.iterrows():
        d, n = stop["driver_number"], stop["lap_number"]
        in_lap = laps[(laps["driver_number"] == d) & (laps["lap_number"] == n)]
        out_lap = laps[(laps["driver_number"] == d) & (laps["lap_number"] == n + 1)]
        if in_lap.empty or out_lap.empty or d not in ref:
            continue
        if in_lap["neutralised"].notna().any() or out_lap["neutralised"].notna().any():
            continue
        loss = in_lap["lap_time_s"].iloc[0] + out_lap["lap_time_s"].iloc[0] - 2 * ref[d]
        if 10 <= loss <= 40:  # drop penalties, damage and timing glitches
            losses.append(loss)
    if len(losses) >= 3:
        return {"pit_loss_s": round(float(np.median(losses)), 1), "method": "in-lap + out-lap vs normal laps", "stops_used": len(losses)}
    lane = pit_stops["lane_s"].dropna()
    lane = lane[(lane > 15) & (lane < 45)]
    if len(lane) >= 3:
        return {"pit_loss_s": round(float(lane.median()) - 2.0, 1), "method": "median pit-lane time - 2 s", "stops_used": int(len(lane))}
    return {"pit_loss_s": DEFAULT_PIT_LOSS_S, "method": "default assumption", "stops_used": 0}


# --------------------------------------------------------------------------
# Pit window
# --------------------------------------------------------------------------


@dataclass
class PitOption:
    compound: str
    best_lap: int
    window: tuple[int, int]
    total_time_s: float
    cost_curve: list[tuple[int, float]] = field(default_factory=list)


@dataclass
class PitPlan:
    current_lap: int
    laps_remaining: int
    current_compound: str
    tyre_age: int
    pit_loss_s: float
    must_stop: bool
    reason: str
    options: list[PitOption]
    no_stop_time_s: float | None
    recommendation: str


def _stint_time(base: float, deg: float, start_age: int, laps: int) -> float:
    """Total time for `laps` laps starting at tyre age start_age + 1."""
    if laps <= 0:
        return 0.0
    ages = np.arange(start_age + 1, start_age + laps + 1)
    return float(np.sum(base + deg * ages))


def plan_pit_window(
    current_lap: int,
    total_laps: int,
    current_compound: str,
    tyre_age: int,
    tyre_model: dict[str, tuple[float, float]],
    pit_loss_s: float,
    compounds_used: set[str],
    window_tolerance_s: float = 1.0,
) -> PitPlan:
    """Best lap to make (at most) one more stop, for each possible next tyre.

    tyre_model maps compound -> (base_pace_s, deg_s_per_lap).
    The stop happens at the end of lap L (L = current_lap means "box now").
    Total remaining time =
        time on current tyres until L + pit loss + time on new tyres to the flag.
    The window is every lap within `window_tolerance_s` of the best lap.
    """
    remaining = total_laps - current_lap
    used_dry = {c for c in compounds_used if c in DRY_COMPOUNDS}
    wet_race = bool(set(compounds_used) & set(WET_COMPOUNDS)) or current_compound in WET_COMPOUNDS
    must_stop = (not wet_race) and len(used_dry) < 2

    if current_compound not in tyre_model:
        raise ValueError(f"No tyre model for {current_compound}")
    base_now, deg_now = tyre_model[current_compound]

    options = []
    for compound, (base_new, deg_new) in tyre_model.items():
        if compound in WET_COMPOUNDS and not wet_race:
            continue
        if must_stop and compound in used_dry:
            continue  # must switch to a dry compound not yet used
        curve = []
        for stop_lap in range(current_lap, total_laps):
            laps_now = stop_lap - current_lap
            laps_new = total_laps - stop_lap
            t = (_stint_time(base_now, deg_now, tyre_age, laps_now)
                 + pit_loss_s
                 + _stint_time(base_new, deg_new, 0, laps_new))
            curve.append((stop_lap, round(t, 2)))
        if not curve:
            continue
        best_lap, best_t = min(curve, key=lambda x: x[1])
        in_window = [lap for lap, t in curve if t <= best_t + window_tolerance_s]
        options.append(PitOption(compound, best_lap, (min(in_window), max(in_window)), best_t, curve))

    options.sort(key=lambda o: o.total_time_s)
    no_stop = None if must_stop else round(_stint_time(base_now, deg_now, tyre_age, remaining), 2)

    if remaining <= 0:
        rec, reason = "Race is over: no decision to make.", "no laps remaining"
        options = []
    elif must_stop:
        reason = "Two different dry compounds are mandatory in a dry race, and only one has been used."
        best = options[0] if options else None
        rec = (f"Box between laps {best.window[0]} and {best.window[1]} for {best.compound} (best: lap {best.best_lap})."
               if best else "No eligible tyre data to plan a stop.")
    else:
        reason = "Tyre rule already met, so staying out is allowed." if not wet_race else "Wet race: the two-compound rule does not apply."
        best = options[0] if options else None
        if best is None or (no_stop is not None and no_stop <= best.total_time_s):
            rec = "Stay out to the finish: a further stop costs more than it gains."
        else:
            gain = round(no_stop - best.total_time_s, 1)
            rec = (f"Box between laps {best.window[0]} and {best.window[1]} for {best.compound} "
                   f"(best: lap {best.best_lap}), about {gain} s faster than staying out.")

    return PitPlan(current_lap, remaining, current_compound, int(tyre_age), pit_loss_s, must_stop, reason, options, no_stop, rec)


# --------------------------------------------------------------------------
# Database-backed helpers (used by the app and the agent's tools)
# --------------------------------------------------------------------------


@lru_cache(maxsize=32)
def degradation_for_race(session_key: int) -> pd.DataFrame:
    laps = db.laps(session_key)
    return fit_degradation(laps[laps["is_clean"] == 1])


@lru_cache(maxsize=32)
def pit_loss_for_race(session_key: int) -> dict:
    return estimate_pit_loss(db.laps(session_key), db.pit_stops(session_key))


def tyre_model_for_race(session_key: int) -> dict[str, tuple[float, float]]:
    deg = degradation_for_race(session_key)
    # Negative slopes happen when track grip improves faster than tyres wear.
    # Floor at 0 so the model never claims old tyres are faster.
    return {r.compound: (r.base_pace_s, max(r.deg_s_per_lap, 0.0)) for r in deg.itertuples()}


def pit_window_for_race(session_key: int, driver_number: int, lap: int) -> dict:
    """Pit window for a driver as if we were on the pit wall at `lap`."""
    race = db.race(session_key)
    total = int(race["total_laps"])
    laps = db.laps(session_key, driver_number)
    if laps.empty:
        raise ValueError("No laps for this driver in this race.")
    lap = max(1, min(int(lap), int(laps["lap_number"].max())))
    row = laps[laps["lap_number"] == lap].iloc[0]
    if pd.isna(row["compound"]):
        raise ValueError(f"No tyre data on lap {lap}.")

    stints = db.stints(session_key, driver_number)
    used = set(stints[stints["lap_start"] <= lap]["compound"])
    model = tyre_model_for_race(session_key)
    loss = pit_loss_for_race(session_key)
    plan = plan_pit_window(lap, total, row["compound"], int(row["tyre_age"]), model, loss["pit_loss_s"], used)

    actual = db.pit_stops(session_key, driver_number)
    next_actual = actual[actual["lap_number"] >= lap]["lap_number"]
    return {
        "race": race["name"],
        "driver_number": int(driver_number),
        "lap": lap,
        "total_laps": total,
        "current_compound": plan.current_compound,
        "tyre_age": plan.tyre_age,
        "compounds_used": sorted(used),
        "must_stop": plan.must_stop,
        "rule_note": plan.reason,
        "pit_loss_s": plan.pit_loss_s,
        "pit_loss_method": loss["method"],
        "recommendation": plan.recommendation,
        "options": [
            {"compound": o.compound, "best_lap": o.best_lap, "window_start": o.window[0],
             "window_end": o.window[1], "total_time_s": o.total_time_s}
            for o in plan.options
        ],
        "no_stop_time_s": plan.no_stop_time_s,
        "actual_next_stop_lap": int(next_actual.iloc[0]) if not next_actual.empty else None,
        "assumptions": [
            "Straight-line tyre wear per compound, fitted on clean green-flag laps.",
            f"Fuel effect of {FUEL_EFFECT_S_PER_LAP} s/lap removed before fitting.",
            "At most one more stop; no Safety Car or traffic modelled.",
        ],
        "_curves": {o.compound: o.cost_curve for o in plan.options},
    }


def stint_pace(session_key: int, driver_number: int) -> pd.DataFrame:
    """Average clean-lap pace for each of a driver's stints."""
    laps = db.laps(session_key, driver_number)
    stints = db.stints(session_key, driver_number)
    clean = laps[laps["is_clean"] == 1]
    pace = clean.groupby("stint_number")["lap_time_s"].agg(["mean", "count"]).reset_index()
    pace.columns = ["stint_number", "avg_clean_lap_s", "clean_laps"]
    out = stints.merge(pace, on="stint_number", how="left")
    out["avg_clean_lap_s"] = out["avg_clean_lap_s"].round(3)
    return out[["stint_number", "compound", "lap_start", "lap_end", "laps", "tyre_age_at_start", "avg_clean_lap_s", "clean_laps"]]


def running_order(session_key: int, lap: int) -> pd.DataFrame:
    """Classification at the end of `lap`, with gap to the leader in seconds."""
    laps = db.laps(session_key)
    laps["lap_start"] = pd.to_datetime(laps["lap_start"], utc=True, format="ISO8601")
    laps = laps.sort_values(["driver_number", "lap_number"])
    nxt = laps.groupby("driver_number")["lap_start"].shift(-1)
    laps["lap_end"] = nxt.fillna(laps["lap_start"] + pd.to_timedelta(laps["lap_time_s"], unit="s"))
    done = laps[laps["lap_number"] <= lap].dropna(subset=["lap_end"])
    last = done.sort_values("lap_number").groupby("driver_number").tail(1)
    last = last.sort_values(["lap_number", "lap_end"], ascending=[False, True])
    leader_end = last[last["lap_number"] == last["lap_number"].max()]["lap_end"].min()
    last["gap_s"] = np.where(
        last["lap_number"] == last["lap_number"].max(),
        (last["lap_end"] - leader_end).dt.total_seconds().round(3),
        np.nan,
    )
    last["laps_down"] = last["lap_number"].max() - last["lap_number"]
    last["position"] = range(1, len(last) + 1)
    drivers = db.drivers(session_key)[["driver_number", "acronym", "team", "team_colour"]]
    out = last.merge(drivers, on="driver_number", how="left")
    return out[["position", "driver_number", "acronym", "team", "team_colour", "lap_number", "gap_s", "laps_down", "compound", "tyre_age"]]
