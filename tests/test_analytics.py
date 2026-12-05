"""Unit tests for the strategy maths, using small made-up numbers."""

import pandas as pd
import pytest

from raceiq.analytics import estimate_pit_loss, fit_degradation, fuel_corrected, plan_pit_window

MODEL = {"SOFT": (90.0, 0.15), "MEDIUM": (90.4, 0.08), "HARD": (90.8, 0.04)}


def test_fuel_correction_adds_time_for_later_laps():
    out = fuel_corrected(pd.Series([90.0, 90.0]), pd.Series([1, 11]))
    assert out.iloc[0] == 90.0
    assert out.iloc[1] > 90.0


def test_fit_degradation_recovers_known_slope():
    # Two stints with exactly 0.10 s/lap of wear after fuel correction
    rows = []
    for driver in (1, 2):
        for age in range(1, 15):
            lap = age + 1
            corrected = 90 + 0.10 * age
            raw = corrected - 0.055 * (lap - 1)
            rows.append({"driver_number": driver, "stint_number": 1, "compound": "MEDIUM",
                         "tyre_age": age, "lap_number": lap, "lap_time_s": raw})
    deg = fit_degradation(pd.DataFrame(rows))
    assert deg.loc[0, "compound"] == "MEDIUM"
    assert deg.loc[0, "deg_s_per_lap"] == pytest.approx(0.10, abs=1e-3)


def test_pit_window_is_inside_the_race():
    plan = plan_pit_window(10, 58, "MEDIUM", 9, MODEL, 22.0, {"MEDIUM"})
    for opt in plan.options:
        assert 10 <= opt.window[0] <= opt.best_lap <= opt.window[1] < 58


def test_must_stop_when_only_one_dry_compound_used():
    plan = plan_pit_window(40, 58, "HARD", 39, MODEL, 22.0, {"HARD"})
    assert plan.must_stop
    assert plan.no_stop_time_s is None
    assert all(o.compound != "HARD" for o in plan.options)


def test_no_stop_allowed_after_two_compounds():
    plan = plan_pit_window(50, 58, "HARD", 10, MODEL, 22.0, {"MEDIUM", "HARD"})
    assert not plan.must_stop
    assert "Stay out" in plan.recommendation  # 8 laps left: a stop can't pay back 22 s


def test_higher_wear_means_earlier_stop():
    low = plan_pit_window(5, 58, "MEDIUM", 4, {**MODEL, "MEDIUM": (90.4, 0.05)}, 22.0, {"MEDIUM"})
    high = plan_pit_window(5, 58, "MEDIUM", 4, {**MODEL, "MEDIUM": (90.4, 0.20)}, 22.0, {"MEDIUM"})
    best_low = next(o for o in low.options if o.compound == "HARD").best_lap
    best_high = next(o for o in high.options if o.compound == "HARD").best_lap
    assert best_high < best_low


def test_wet_race_has_no_compound_rule():
    model = {"INTERMEDIATE": (95.0, 0.05), "WET": (99.0, 0.02)}
    plan = plan_pit_window(20, 69, "INTERMEDIATE", 19, model, 23.0, {"INTERMEDIATE"})
    assert not plan.must_stop


def test_pit_loss_from_in_and_out_laps():
    laps, stops = [], []
    for d in (1, 2, 3):
        for n in range(2, 30):
            t = 90.0
            if n == 15:
                t = 101.0  # in-lap
            if n == 16:
                t = 101.0  # out-lap
            laps.append({"driver_number": d, "lap_number": n, "lap_time_s": t,
                         "is_clean": int(n not in (15, 16)), "neutralised": None})
        stops.append({"driver_number": d, "lap_number": 15, "lane_s": 25.0})
    res = estimate_pit_loss(pd.DataFrame(laps), pd.DataFrame(stops))
    assert res["pit_loss_s"] == pytest.approx(22.0)
    assert res["stops_used"] == 3


def test_pit_loss_ignores_safety_car_stops():
    laps = [{"driver_number": 1, "lap_number": n, "lap_time_s": 90.0, "is_clean": 1, "neutralised": None} for n in range(2, 30)]
    laps[13]["neutralised"] = "SC"  # lap 15
    stops = pd.DataFrame([{"driver_number": 1, "lap_number": 15, "lane_s": None}])
    res = estimate_pit_loss(pd.DataFrame(laps), stops)
    assert res["method"] == "default assumption"
