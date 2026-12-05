"""The agent's tools: plain Python functions plus a JSON schema for each.

The model never sees the database. It can only ask for one of these tools,
and every number in its answer has to come from what a tool returned.
"""

import json

import pandas as pd

from raceiq import analytics, db
from raceiq.rules import search_rules as _search_rules

# --------------------------------------------------------------------------
# Resolving what the user typed ("Abu Dhabi", "Norris", "NOR", "4")
# --------------------------------------------------------------------------


def resolve_race(race: str | int) -> int:
    races = db.races()
    s = str(race).strip().lower()
    if s.isdigit() and int(s) in set(races["session_key"]):
        return int(s)
    for _, r in races.iterrows():
        names = {str(r["name"]).lower(), str(r["country"]).lower(), str(r["location"]).lower(), str(r["circuit"]).lower()}
        if any(s in n or n in s for n in names if n):
            return int(r["session_key"])
    aliases = {"silverstone": "great britain", "uk": "great britain", "british": "great britain",
               "monza": "italy", "italian": "italy", "interlagos": "brazil", "sao paulo": "brazil",
               "yas": "abu dhabi", "sakhir": "bahrain"}
    for alias, name in aliases.items():
        if alias in s:
            return resolve_race(name)
    raise ValueError(f"Unknown race '{race}'. Available: {', '.join(races['name'])}")


def resolve_driver(session_key: int, driver: str | int) -> int:
    d = db.drivers(session_key)
    s = str(driver).strip().lower()
    if s.isdigit() and int(s) in set(d["driver_number"]):
        return int(s)
    for _, r in d.iterrows():
        full = str(r["full_name"]).lower()
        if s == str(r["acronym"]).lower() or s in full.split() or s == full:
            return int(r["driver_number"])
    for _, r in d.iterrows():
        if s in str(r["full_name"]).lower():
            return int(r["driver_number"])
    raise ValueError(f"Unknown driver '{driver}' in this race.")


def _driver_label(session_key: int, number: int) -> str:
    d = db.drivers(session_key)
    row = d[d["driver_number"] == number].iloc[0]
    return f"{row['full_name'].title()} ({row['acronym']}, #{number}, {row['team']})"


def _records(df: pd.DataFrame) -> list[dict]:
    return json.loads(df.to_json(orient="records"))


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------


def list_races() -> dict:
    r = db.races()
    return {"races": _records(r[["name", "circuit", "date", "total_laps"]])}


def race_summary(race: str) -> dict:
    k = resolve_race(race)
    info = db.race(k)
    res = db.results(k)
    podium = res[res["position"].notna()].head(3)
    neutral = db.neutralisations(k)
    w = db.weather(k)
    stops = db.stints(k).groupby("driver_number").size() - 1
    return {
        "race": info["name"], "circuit": info["circuit"], "date": info["date"], "total_laps": int(info["total_laps"]),
        "podium": [{"position": int(p["position"]), "driver": p["full_name"].title(), "team": p["team"],
                    "gap_to_leader": p["gap_to_leader"]} for _, p in podium.iterrows()],
        "retirements": res[res["status"] != "Finished"]["full_name"].str.title().tolist(),
        "neutralisations": [{"kind": n["kind"], "from_lap": int(n["lap"])} for _, n in neutral.iterrows()],
        "weather": {"air_temp_c_avg": round(float(w["air_temp_c"].mean()), 1),
                    "track_temp_c_avg": round(float(w["track_temp_c"].mean()), 1),
                    "rain_recorded": bool(w["rainfall"].fillna(0).max() > 0)},
        "pit_stops_per_driver": {str(k2): int(v) for k2, v in stops.value_counts().sort_index().items()},
    }


def driver_strategy(race: str, driver: str) -> dict:
    k = resolve_race(race)
    n = resolve_driver(k, driver)
    res = db.results(k)
    me = res[res["driver_number"] == n].iloc[0]
    stops = db.pit_stops(k, n)
    return {
        "race": db.race(k)["name"], "driver": _driver_label(k, n),
        "finish": {"position": None if pd.isna(me["position"]) else int(me["position"]), "status": me["status"],
                   "laps_completed": int(me["laps_completed"])},
        "stints": _records(analytics.stint_pace(k, n)),
        "pit_stops": [{"lap": int(s["lap_number"]),
                       "pit_lane_s": None if pd.isna(s["lane_s"]) else round(float(s["lane_s"]), 1)}
                      for _, s in stops.iterrows()],
    }


def tyre_degradation(race: str) -> dict:
    k = resolve_race(race)
    deg = analytics.degradation_for_race(k)
    return {
        "race": db.race(k)["name"],
        "compounds": _records(deg),
        "pit_loss": analytics.pit_loss_for_race(k),
        "note": "deg_s_per_lap = seconds slower per extra lap of tyre age (fuel-corrected, clean laps). "
                "Negative values mean track grip improved faster than the tyres wore.",
    }


def pit_window(race: str, driver: str, lap: int) -> dict:
    k = resolve_race(race)
    n = resolve_driver(k, driver)
    result = analytics.pit_window_for_race(k, n, int(lap))
    result.pop("_curves", None)
    result["driver"] = _driver_label(k, n)
    return result


def compare_drivers(race: str, driver_a: str, driver_b: str) -> dict:
    k = resolve_race(race)
    out = {"race": db.race(k)["name"], "drivers": []}
    for drv in (driver_a, driver_b):
        n = resolve_driver(k, drv)
        laps = db.laps(k, n)
        clean = laps[laps["is_clean"] == 1]
        res = db.results(k)
        me = res[res["driver_number"] == n].iloc[0]
        out["drivers"].append({
            "driver": _driver_label(k, n),
            "finish_position": None if pd.isna(me["position"]) else int(me["position"]),
            "avg_clean_lap_s": round(float(clean["lap_time_s"].mean()), 3) if not clean.empty else None,
            "best_lap_s": round(float(laps["lap_time_s"].min()), 3),
            "pit_stops": int(len(db.pit_stops(k, n))),
            "compounds": analytics.stint_pace(k, n)["compound"].tolist(),
        })
    a, b = out["drivers"]
    if a["avg_clean_lap_s"] and b["avg_clean_lap_s"]:
        out["avg_pace_gap_s"] = round(a["avg_clean_lap_s"] - b["avg_clean_lap_s"], 3)
    return out


def search_rules(query: str) -> dict:
    hits = _search_rules(query, k=3)
    return {"source": "FIA 2024 Formula 1 Sporting Regulations (Issue 7, 31 July 2024)",
            "results": [{"article": h["article"], "section": h["section"], "text": h["text"]} for h in hits]}


TOOLS = {
    "list_races": list_races,
    "race_summary": race_summary,
    "driver_strategy": driver_strategy,
    "tyre_degradation": tyre_degradation,
    "pit_window": pit_window,
    "compare_drivers": compare_drivers,
    "search_rules": search_rules,
}

_race = {"type": "string", "description": "Race name, e.g. 'Abu Dhabi', 'Monaco', 'Silverstone'"}
_driver = {"type": "string", "description": "Driver surname, 3-letter code or car number, e.g. 'Norris', 'NOR', '4'"}

TOOL_SCHEMAS = [
    {"type": "function", "function": {"name": "list_races", "description": "List the races available in the database.",
                                      "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "race_summary", "description": "Podium, retirements, Safety Car/VSC/red flag periods, weather and number of stops for a race.",
                                      "parameters": {"type": "object", "properties": {"race": _race}, "required": ["race"]}}},
    {"type": "function", "function": {"name": "driver_strategy", "description": "A driver's stints (tyre compound, laps, average clean-lap pace), pit stops and finishing result.",
                                      "parameters": {"type": "object", "properties": {"race": _race, "driver": _driver}, "required": ["race", "driver"]}}},
    {"type": "function", "function": {"name": "tyre_degradation", "description": "Tyre degradation per compound (seconds lost per lap of tyre age) and the estimated pit-stop time loss for a race.",
                                      "parameters": {"type": "object", "properties": {"race": _race}, "required": ["race"]}}},
    {"type": "function", "function": {"name": "pit_window", "description": "Recommended pit window for a driver as if on the pit wall at a given lap, with the tyre options, and the lap the driver actually stopped.",
                                      "parameters": {"type": "object", "properties": {"race": _race, "driver": _driver, "lap": {"type": "integer", "description": "Current lap number"}}, "required": ["race", "driver", "lap"]}}},
    {"type": "function", "function": {"name": "compare_drivers", "description": "Compare two drivers' race pace, best lap, stops and tyres in one race.",
                                      "parameters": {"type": "object", "properties": {"race": _race, "driver_a": _driver, "driver_b": _driver}, "required": ["race", "driver_a", "driver_b"]}}},
    {"type": "function", "function": {"name": "search_rules", "description": "Search the FIA 2024 F1 Sporting Regulations. Use for any question about what the rules allow or require. Returns article numbers to cite.",
                                      "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
]


def call_tool(name: str, args: dict) -> dict:
    if name not in TOOLS:
        return {"error": f"Unknown tool {name}"}
    try:
        return TOOLS[name](**args)
    except Exception as exc:  # the model gets the error and can try again
        return {"error": str(exc)}
