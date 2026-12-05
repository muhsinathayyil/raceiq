"""ETL pipeline: OpenF1 API -> cleaned tables -> SQLite.

Run it with:   python -m raceiq.pipeline

Extract:   pull sessions, drivers, laps, stints, pit stops, results, weather
           and race-control messages for each race in config.RACES.
Transform: give every lap its tyre compound and tyre age (from stints), flag
           pit in/out laps and Safety Car / VSC laps, and mark "clean" laps
           that are fair to use in the tyre model.
Load:      write each table to SQLite (replacing the previous run), then run
           the data-quality checks and store their results too.
"""

import sqlite3
import time

import numpy as np
import pandas as pd

from raceiq import openf1
from raceiq.config import DATA_DIR, DB_PATH, OUTLIER_FACTOR, RACES
from raceiq.quality import run_checks

# --------------------------------------------------------------------------
# Extract
# --------------------------------------------------------------------------


RAW_DIR = DATA_DIR / "raw"


def extract(session_key: int, refresh: bool = False) -> dict[str, pd.DataFrame]:
    """Download every raw table we need for one race.

    Raw responses are saved to data/raw/ (the "raw layer"), so re-running the
    transform never re-downloads, and we can always see exactly what the API
    returned. Pass refresh=True to download again.
    """
    raw = {}
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    for name, endpoint, extra in [
        ("session", "sessions", {}),
        ("drivers", "drivers", {}),
        ("laps", "laps", {}),
        ("stints", "stints", {}),
        ("pit", "pit", {}),
        ("results", "session_result", {}),
        ("weather", "weather", {}),
        ("race_control", "race_control", {}),
    ]:
        cached = RAW_DIR / f"{session_key}_{name}.json"
        if cached.exists() and not refresh:
            raw[name] = pd.read_json(cached, orient="records", dtype=False)
            continue
        raw[name] = openf1.fetch(endpoint, session_key=session_key, **extra)
        raw[name].to_json(cached, orient="records", date_format="iso")
        time.sleep(1.0)  # stay well under OpenF1's free rate limit
    return raw


# --------------------------------------------------------------------------
# Transform
# --------------------------------------------------------------------------


def _neutralised_windows(race_control: pd.DataFrame) -> list[tuple[pd.Timestamp, pd.Timestamp, str]]:
    """Time windows when the race was under Safety Car, VSC or red flag.

    Race control posts "DEPLOYED" when a neutralisation starts and "ENDING" /
    "IN THIS LAP" when it is about to end. We add a short margin at the end
    because the field needs about a lap to get back up to speed.
    """
    if race_control.empty:
        return []
    rc = race_control.copy()
    rc["date"] = pd.to_datetime(rc["date"], utc=True, format="ISO8601")
    rc = rc.sort_values("date")
    windows, start, kind = [], None, None
    for _, row in rc.iterrows():
        msg = str(row.get("message", "")).upper()
        is_red = row.get("category") == "Flag" and row.get("flag") == "RED"  # not "chequeRED"
        if start is None and "VIRTUAL SAFETY CAR DEPLOYED" in msg:
            start, kind = row["date"], "VSC"
        elif start is None and "SAFETY CAR DEPLOYED" in msg:
            start, kind = row["date"], "SC"
        elif is_red:
            if start is None:
                start = row["date"]
            kind = "RED"  # a red flag takes over an SC already running
        elif start is not None and (
            (kind in ("SC", "VSC") and ("ENDING" in msg or "IN THIS LAP" in msg))
            or (kind == "RED" and ("PIT EXIT OPEN" in msg or "RESUME" in msg))
        ):
            margin = pd.Timedelta(seconds=20 if kind == "VSC" else 100)
            windows.append((start, row["date"] + margin, kind))
            start, kind = None, None
    if start is not None:  # never closed: assume it lasted ~5 minutes
        windows.append((start, start + pd.Timedelta(minutes=5), kind))
    return windows


def transform(session_key: int, raw: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    s = raw["session"].iloc[0]

    # ---- drivers ----
    drivers = raw["drivers"][
        ["driver_number", "name_acronym", "full_name", "team_name", "team_colour"]
    ].drop_duplicates("driver_number")
    drivers = drivers.rename(columns={"name_acronym": "acronym", "team_name": "team"})
    drivers.insert(0, "session_key", session_key)

    # ---- results ----
    res = raw["results"].copy()
    res["status"] = np.select(
        [res["dsq"].fillna(False), res["dns"].fillna(False), res["dnf"].fillna(False)],
        ["DSQ", "DNS", "DNF"],
        default="Finished",
    )
    results = res[["driver_number", "position", "number_of_laps", "points", "status", "gap_to_leader", "duration"]]
    results = results.rename(columns={"number_of_laps": "laps_completed", "duration": "race_time_s"})
    results["gap_to_leader"] = results["gap_to_leader"].astype(str).replace({"None": None, "nan": None})
    results.insert(0, "session_key", session_key)

    # ---- stints ----
    st = raw["stints"].copy()
    st = st.dropna(subset=["lap_start", "lap_end"])
    # A stint can end before it starts (lap_end < lap_start) when tyres were
    # changed under a lap-1 red flag. Keep it: it still counts towards the
    # two-compound rule, it just covers no laps.
    st["compound"] = st["compound"].fillna("UNKNOWN").str.upper()
    st["laps"] = (st["lap_end"] - st["lap_start"] + 1).clip(lower=0)
    stints = st[["driver_number", "stint_number", "compound", "lap_start", "lap_end", "tyre_age_at_start", "laps"]].copy()
    stints.insert(0, "session_key", session_key)

    # ---- pit stops ----
    pit = raw["pit"].copy()
    if pit.empty:
        pit = pd.DataFrame(columns=["driver_number", "lap_number", "pit_duration", "stop_duration"])
    for col in ("stop_duration", "lane_duration", "pit_duration"):
        if col not in pit:
            pit[col] = np.nan
    pit["lane_s"] = pit["lane_duration"].fillna(pit["pit_duration"])
    pit_stops = pit[["driver_number", "lap_number", "lane_s", "stop_duration"]].rename(
        columns={"stop_duration": "stationary_s"}
    )
    pit_stops.insert(0, "session_key", session_key)

    # ---- laps ----
    lp = raw["laps"].copy()
    lp["lap_start"] = pd.to_datetime(lp["date_start"], utc=True, format="ISO8601")
    lp = lp.sort_values(["driver_number", "lap_number"])
    # When a lap ends: the next lap's start, else start + duration
    next_start = lp.groupby("driver_number")["lap_start"].shift(-1)
    lp["lap_end"] = next_start.fillna(lp["lap_start"] + pd.to_timedelta(lp["lap_duration"], unit="s"))

    # Tyre compound and age for every lap, from the stint it belongs to
    lp["compound"], lp["stint_number"], lp["tyre_age"] = None, np.nan, np.nan
    for _, stint in stints.iterrows():
        mask = (
            (lp["driver_number"] == stint["driver_number"])
            & (lp["lap_number"] >= stint["lap_start"])
            & (lp["lap_number"] <= stint["lap_end"])
        )
        lp.loc[mask, "compound"] = stint["compound"]
        lp.loc[mask, "stint_number"] = stint["stint_number"]
        lp.loc[mask, "tyre_age"] = stint["tyre_age_at_start"] + (lp.loc[mask, "lap_number"] - stint["lap_start"])

    # Pit in-laps: the lap a car enters the pits on (OpenF1 pit.lap_number)
    in_laps = set(zip(pit_stops["driver_number"], pit_stops["lap_number"]))
    lp["is_pit_in_lap"] = [(d, n) in in_laps for d, n in zip(lp["driver_number"], lp["lap_number"])]
    lp["is_pit_out_lap"] = lp["is_pit_out_lap"].fillna(False).astype(bool)

    # Safety Car / VSC / red flag: any lap overlapping a neutralised window
    lp["neutralised"] = None
    for start, end, kind in _neutralised_windows(raw["race_control"]):
        overlap = (lp["lap_start"] < end) & (lp["lap_end"] > start)
        lp.loc[overlap & lp["neutralised"].isna(), "neutralised"] = kind

    # Clean laps: representative racing laps for the tyre model
    candidate = (
        (lp["lap_number"] > 1)
        & ~lp["is_pit_in_lap"]
        & ~lp["is_pit_out_lap"]
        & lp["neutralised"].isna()
        & lp["lap_duration"].notna()
        & lp["compound"].notna()
    )
    median_lap = lp[candidate].groupby("driver_number")["lap_duration"].median()
    limit = lp["driver_number"].map(median_lap) * OUTLIER_FACTOR
    lp["is_clean"] = candidate & (lp["lap_duration"] <= limit)

    laps = lp[[
        "driver_number", "lap_number", "lap_start", "lap_duration",
        "duration_sector_1", "duration_sector_2", "duration_sector_3", "st_speed",
        "compound", "stint_number", "tyre_age",
        "is_pit_in_lap", "is_pit_out_lap", "neutralised", "is_clean",
    ]].rename(columns={
        "duration_sector_1": "sector_1_s", "duration_sector_2": "sector_2_s",
        "duration_sector_3": "sector_3_s", "lap_duration": "lap_time_s",
        "st_speed": "speed_trap_kph",
    })
    laps["lap_start"] = laps["lap_start"].dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    laps.insert(0, "session_key", session_key)

    # ---- weather (one row per minute) ----
    w = raw["weather"].copy()
    weather = w[["date", "air_temperature", "track_temperature", "humidity", "rainfall", "wind_speed"]].rename(
        columns={"air_temperature": "air_temp_c", "track_temperature": "track_temp_c", "wind_speed": "wind_speed_ms"}
    )
    weather.insert(0, "session_key", session_key)

    # ---- neutralisations (for charts and the agent) ----
    neutral = pd.DataFrame(
        [(session_key, a.isoformat(), b.isoformat(), k) for a, b, k in _neutralised_windows(raw["race_control"])],
        columns=["session_key", "start", "end", "kind"],
    )
    # the leader's lap number at the start of each window, for display
    def leader_lap_at(ts):
        started = lp[lp["lap_start"] <= pd.Timestamp(ts)]
        return int(started["lap_number"].max()) if not started.empty else 1

    neutral["lap"] = [leader_lap_at(t) for t in neutral["start"]] if not neutral.empty else []

    # ---- race ----
    total_laps = int(results["laps_completed"].max())
    races = pd.DataFrame([{
        "session_key": session_key,
        "meeting_key": int(s["meeting_key"]),
        "year": int(s["year"]),
        "name": RACES.get(session_key, s["country_name"]),
        "country": s["country_name"],
        "location": s["location"],
        "circuit": s["circuit_short_name"],
        "date": str(s["date_start"])[:10],
        "total_laps": total_laps,
    }])

    return {
        "races": races, "drivers": drivers, "results": results, "laps": laps,
        "stints": stints, "pit_stops": pit_stops, "weather": weather,
        "neutralisations": neutral,
    }


# --------------------------------------------------------------------------
# Load
# --------------------------------------------------------------------------


def load(tables: list[dict[str, pd.DataFrame]], db_path=DB_PATH) -> None:
    """Combine every race's tables and write them to SQLite."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as con:
        for name in tables[0]:
            df = pd.concat([t[name] for t in tables], ignore_index=True)
            df.to_sql(name, con, if_exists="replace", index=False)
        con.executescript("""
            CREATE INDEX IF NOT EXISTS ix_laps ON laps(session_key, driver_number, lap_number);
            CREATE INDEX IF NOT EXISTS ix_stints ON stints(session_key, driver_number);
        """)


def run(db_path=DB_PATH) -> None:
    tables = []
    for key, name in RACES.items():
        print(f"Extracting {name} ({key})...")
        tables.append(transform(key, extract(key)))
    load(tables, db_path)
    report = run_checks(db_path)
    failed = report[report["status"] == "FAIL"]
    print(report.to_string(index=False))
    print(f"\nLoaded {len(tables)} races into {db_path}. Quality checks failed: {len(failed)}")


if __name__ == "__main__":
    run()
