"""Export the race database as a star schema of CSV files for Power BI.

Run:  python -m powerbi.export

Star schema = one or more FACT tables (events you measure: laps, stints,
pit stops, results) surrounded by DIMENSION tables (things you slice by:
race, driver, compound). Power BI works best with this shape.
"""

from pathlib import Path

from raceiq import db
from raceiq.config import RACES

OUT = Path(__file__).parent / "data"

COMPOUNDS = [("SOFT", 1, "#E8002D"), ("MEDIUM", 2, "#FFC017"), ("HARD", 3, "#E6E6E6"),
             ("INTERMEDIATE", 4, "#43B02A"), ("WET", 5, "#0067AD"), ("UNKNOWN", 6, "#888888")]


def main() -> None:
    OUT.mkdir(exist_ok=True)

    races = db.races().rename(columns={"session_key": "race_id"})
    races[["race_id", "name", "country", "circuit", "date", "total_laps"]].to_csv(OUT / "dim_race.csv", index=False)

    drivers = db.query("SELECT * FROM drivers")
    # One row per driver (keyed by 3-letter code); team as of their last race
    latest = drivers.sort_values("session_key").groupby("acronym").tail(1)
    dim_driver = latest[["acronym", "full_name", "team", "team_colour"]].rename(columns={"acronym": "driver_key"})
    dim_driver["full_name"] = dim_driver["full_name"].str.title()
    dim_driver["team_colour"] = "#" + dim_driver["team_colour"].fillna("888888")
    dim_driver.to_csv(OUT / "dim_driver.csv", index=False)

    import pandas as pd
    pd.DataFrame(COMPOUNDS, columns=["compound", "sort_order", "colour"]).to_csv(OUT / "dim_compound.csv", index=False)

    key = drivers[["session_key", "driver_number", "acronym", "team"]].rename(
        columns={"session_key": "race_id", "acronym": "driver_key", "team": "team_at_race"})

    def facts(table: str, cols: list[str]) -> pd.DataFrame:
        df = db.query(f"SELECT * FROM {table}").rename(columns={"session_key": "race_id"})
        df = df.merge(key, on=["race_id", "driver_number"], how="left")
        return df[["race_id", "driver_key", "team_at_race"] + cols]

    facts("laps", ["lap_number", "lap_time_s", "sector_1_s", "sector_2_s", "sector_3_s", "speed_trap_kph",
                   "compound", "stint_number", "tyre_age", "is_pit_in_lap", "is_pit_out_lap", "neutralised", "is_clean"]
          ).to_csv(OUT / "fact_laps.csv", index=False)
    facts("stints", ["stint_number", "compound", "lap_start", "lap_end", "laps", "tyre_age_at_start"]
          ).to_csv(OUT / "fact_stints.csv", index=False)
    facts("pit_stops", ["lap_number", "lane_s", "stationary_s"]).to_csv(OUT / "fact_pit_stops.csv", index=False)
    facts("results", ["position", "laps_completed", "points", "status", "gap_to_leader", "race_time_s"]
          ).to_csv(OUT / "fact_results.csv", index=False)
    strategy_check(key).to_csv(OUT / "fact_strategy_check.csv", index=False)
    print(f"Exported {len(list(OUT.glob('*.csv')))} CSV files for {len(RACES)} races to {OUT}")


DECISION_LAPS_BEFORE = 10  # we "stand on the pit wall" this many laps before the real stop


def strategy_check(key):
    """Model recommendation vs what the team really did, one row per real pit stop.

    For each stop we go back DECISION_LAPS_BEFORE laps (but not before the
    stint started), run the pit-window model from there, and compare its best
    lap and window with the lap the driver actually stopped. Stops under a
    Safety Car / VSC or in the first two laps (usually damage) are labelled,
    because teams take those for reasons the model doesn't see.
    """
    import pandas as pd

    from raceiq.analytics import pit_window_for_race

    rows = []
    for race_id in RACES:
        laps = db.laps(race_id)
        for driver_number in sorted(int(x) for x in db.pit_stops(race_id)["driver_number"].unique()):
            stops = db.pit_stops(race_id, driver_number).sort_values("lap_number")
            stints = db.stints(race_id, driver_number)
            dl = laps[laps["driver_number"] == driver_number].set_index("lap_number")
            for n, stop_lap in enumerate(stops["lap_number"].astype(int), start=1):
                stint = stints[(stints["lap_start"] <= stop_lap) & (stints["lap_end"] >= stop_lap)]
                start = int(stint["lap_start"].iloc[0]) if not stint.empty else 1
                decision = max(start + 1, stop_lap - DECISION_LAPS_BEFORE)
                if decision >= stop_lap:
                    decision = stop_lap
                neutral = dl["neutralised"].get(stop_lap) if stop_lap in dl.index else None
                if stop_lap <= 2:
                    conditions = "Early (lap 1-2)"
                elif isinstance(neutral, str) and neutral:
                    conditions = neutral
                else:
                    conditions = "Green flag"
                nxt = stints[stints["lap_start"] > stop_lap].sort_values("lap_start")
                row = {"race_id": race_id, "driver_number": int(driver_number), "stop_number": n,
                       "actual_stop_lap": stop_lap, "decision_lap": decision, "conditions": conditions,
                       "actual_new_compound": nxt["compound"].iloc[0] if not nxt.empty else None}
                try:
                    pw = pit_window_for_race(race_id, int(driver_number), decision)
                except (ValueError, IndexError):  # no lap or tyre data at the decision lap
                    continue
                best = pw["options"][0] if pw["options"] else None
                stay_out = (not pw["must_stop"] and best is not None and pw["no_stop_time_s"] is not None
                            and pw["no_stop_time_s"] <= best["total_time_s"])
                row.update({"compound_before": pw["current_compound"], "tyre_age_at_decision": pw["tyre_age"]})
                if best is None or stay_out:
                    row.update({"model_says": "Stay out", "model_best_lap": None, "window_start": None,
                                "window_end": None, "model_compound": None, "laps_vs_model": None, "in_window": 0})
                else:
                    row.update({"model_says": "Pit", "model_best_lap": best["best_lap"],
                                "window_start": best["window_start"], "window_end": best["window_end"],
                                "model_compound": best["compound"],
                                "laps_vs_model": stop_lap - best["best_lap"],
                                "in_window": int(best["window_start"] <= stop_lap <= best["window_end"])})
                rows.append(row)
    df = pd.DataFrame(rows).merge(key, on=["race_id", "driver_number"], how="left")
    cols = ["race_id", "driver_key", "team_at_race", "stop_number", "conditions", "decision_lap",
            "compound_before", "tyre_age_at_decision", "actual_stop_lap", "actual_new_compound", "model_says",
            "model_best_lap", "window_start", "window_end", "model_compound", "laps_vs_model", "in_window"]
    for c in ("model_best_lap", "window_start", "window_end", "laps_vs_model"):
        df[c] = df[c].astype("Int64")
    return df[cols]


if __name__ == "__main__":
    main()
