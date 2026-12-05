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
    print(f"Exported {len(list(OUT.glob('*.csv')))} CSV files for {len(RACES)} races to {OUT}")


if __name__ == "__main__":
    main()
