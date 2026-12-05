"""Data-quality checks run after every pipeline load.

Each check returns PASS, WARN or FAIL with a short explanation, and the
results are stored in the `quality_checks` table so the app can show them.
The idea is the same as controls in a regulated data pipeline: you prove the
data is complete and consistent before anyone makes a decision with it.
"""

import sqlite3
from datetime import datetime, timezone

import pandas as pd

from raceiq.config import DB_PATH


def _check(rows, race, name, ok, detail, warn_only=False):
    status = "PASS" if ok else ("WARN" if warn_only else "FAIL")
    rows.append({"session_key": race, "check": name, "status": status, "detail": detail})


def run_checks(db_path=DB_PATH) -> pd.DataFrame:
    with sqlite3.connect(db_path) as con:
        races = pd.read_sql("SELECT * FROM races", con)
        laps = pd.read_sql("SELECT * FROM laps", con)
        stints = pd.read_sql("SELECT * FROM stints", con)
        results = pd.read_sql("SELECT * FROM results", con)
        drivers = pd.read_sql("SELECT * FROM drivers", con)

    rows = []
    for _, race in races.iterrows():
        k = race["session_key"]
        L = laps[laps["session_key"] == k]
        S = stints[stints["session_key"] == k]
        R = results[results["session_key"] == k]
        D = drivers[drivers["session_key"] == k]

        # 1. Uniqueness: one row per driver per lap
        dupes = int(L.duplicated(["driver_number", "lap_number"]).sum())
        _check(rows, k, "unique driver-lap rows", dupes == 0, f"{dupes} duplicate rows")

        # 2. Completeness: lap rows match the official laps completed
        per_driver = L.groupby("driver_number")["lap_number"].max()
        official = R.set_index("driver_number")["laps_completed"]
        mismatch = [int(d) for d in official.index
                    if official[d] > 0 and per_driver.get(d, 0) != official[d]]
        _check(rows, k, "lap count matches official result", not mismatch,
               f"mismatched drivers: {mismatch}" if mismatch else "all drivers match", warn_only=True)

        # 3. Validity: lap times in a plausible range
        bad = L[(L["lap_time_s"] < 55) | (L["lap_time_s"] > 400)]
        _check(rows, k, "lap times plausible (55-400 s)", bad.empty, f"{len(bad)} implausible laps", warn_only=True)

        # 4. Missing values: share of laps without a time
        missing = L["lap_time_s"].isna().mean()
        _check(rows, k, "missing lap times under 5%", missing < 0.05, f"{missing:.1%} missing", warn_only=True)

        # 5. Coverage: every lap has a tyre compound from the stints table
        no_tyre = int(L["compound"].isna().sum())
        _check(rows, k, "every lap has a tyre compound", no_tyre == 0, f"{no_tyre} laps without compound", warn_only=True)

        # 6. Consistency: stints don't overlap for the same driver
        overlaps = 0
        for _, g in S.sort_values("lap_start").groupby("driver_number"):
            overlaps += int((g["lap_start"].values[1:] <= g["lap_end"].values[:-1]).sum())
        _check(rows, k, "stints do not overlap", overlaps == 0, f"{overlaps} overlapping stints")

        # 7. Referential integrity: every driver in laps exists in drivers
        orphans = set(L["driver_number"]) - set(D["driver_number"])
        _check(rows, k, "laps reference known drivers", not orphans, f"unknown: {sorted(orphans)}" if orphans else "ok")

        # 8. Enough clean laps to model tyres
        clean = int(L["is_clean"].sum())
        _check(rows, k, "enough clean laps for tyre model", clean >= 200, f"{clean} clean laps", warn_only=True)

    report = pd.DataFrame(rows)
    report["run_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    with sqlite3.connect(db_path) as con:
        report.to_sql("quality_checks", con, if_exists="replace", index=False)
    return report
