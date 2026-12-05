"""Small client for the public OpenF1 REST API (https://openf1.org).

Historical data is free and needs no API key. Every call returns a list of
JSON records, which we turn into a pandas DataFrame.
"""

import time

import pandas as pd
import requests

from raceiq.config import OPENF1_BASE

_session = requests.Session()
_session.headers["User-Agent"] = "raceiq-lite/1.0"


def fetch(endpoint: str, retries: int = 6, **filters) -> pd.DataFrame:
    """GET /v1/<endpoint>?<filters> and return the records as a DataFrame.

    Retries with back-off on rate limits (HTTP 429) and server errors,
    honouring the server's Retry-After header when it sends one.
    """
    url = f"{OPENF1_BASE}/{endpoint}"
    for attempt in range(retries):
        resp = _session.get(url, params=filters, timeout=60)
        if resp.status_code == 429 or resp.status_code >= 500:
            wait = resp.headers.get("Retry-After")
            time.sleep(float(wait) if wait and wait.isdigit() else 2 ** (attempt + 1))
            continue
        if resp.status_code == 404:  # OpenF1 answers "no results" with 404
            return pd.DataFrame()
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, list):  # e.g. {"detail": "No results found."}
            return pd.DataFrame()
        return pd.DataFrame(payload)
    resp.raise_for_status()
    return pd.DataFrame()
