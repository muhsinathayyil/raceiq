"""Read helpers for the SQLite database built by the pipeline."""

import sqlite3
from functools import lru_cache

import pandas as pd

from raceiq.config import DB_PATH


def query(sql: str, params: tuple = (), db_path=DB_PATH) -> pd.DataFrame:
    with sqlite3.connect(db_path) as con:
        return pd.read_sql(sql, con, params=params)


@lru_cache(maxsize=1)
def races() -> pd.DataFrame:
    return query("SELECT * FROM races ORDER BY date")


def race(session_key: int) -> pd.Series:
    r = races()
    return r[r["session_key"] == session_key].iloc[0]


def drivers(session_key: int) -> pd.DataFrame:
    return query(
        """SELECT d.*, r.position, r.status, r.laps_completed, r.points
           FROM drivers d LEFT JOIN results r
             ON r.session_key = d.session_key AND r.driver_number = d.driver_number
           WHERE d.session_key = ?
           ORDER BY COALESCE(r.position, 99), d.driver_number""",
        (session_key,),
    )


def laps(session_key: int, driver_number: int | None = None) -> pd.DataFrame:
    sql = "SELECT * FROM laps WHERE session_key = ?"
    params: tuple = (session_key,)
    if driver_number is not None:
        sql += " AND driver_number = ?"
        params += (driver_number,)
    return query(sql + " ORDER BY driver_number, lap_number", params)


def stints(session_key: int, driver_number: int | None = None) -> pd.DataFrame:
    sql = "SELECT * FROM stints WHERE session_key = ?"
    params: tuple = (session_key,)
    if driver_number is not None:
        sql += " AND driver_number = ?"
        params += (driver_number,)
    return query(sql + " ORDER BY driver_number, stint_number", params)


def pit_stops(session_key: int, driver_number: int | None = None) -> pd.DataFrame:
    sql = "SELECT * FROM pit_stops WHERE session_key = ?"
    params: tuple = (session_key,)
    if driver_number is not None:
        sql += " AND driver_number = ?"
        params += (driver_number,)
    return query(sql + " ORDER BY lap_number", params)


def results(session_key: int) -> pd.DataFrame:
    return query(
        """SELECT r.*, d.acronym, d.full_name, d.team, d.team_colour
           FROM results r JOIN drivers d
             ON d.session_key = r.session_key AND d.driver_number = r.driver_number
           WHERE r.session_key = ? ORDER BY COALESCE(r.position, 99)""",
        (session_key,),
    )


def weather(session_key: int) -> pd.DataFrame:
    return query("SELECT * FROM weather WHERE session_key = ? ORDER BY date", (session_key,))


def neutralisations(session_key: int) -> pd.DataFrame:
    return query("SELECT * FROM neutralisations WHERE session_key = ? ORDER BY start", (session_key,))


def quality(session_key: int | None = None) -> pd.DataFrame:
    if session_key is None:
        return query("SELECT * FROM quality_checks")
    return query("SELECT * FROM quality_checks WHERE session_key = ?", (session_key,))
