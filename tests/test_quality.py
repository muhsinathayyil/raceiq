"""The loaded database must pass every hard data-quality check."""

import pytest

from raceiq import db
from raceiq.config import DB_PATH

pytestmark = pytest.mark.skipif(not DB_PATH.exists(), reason="run the pipeline first")


def test_no_failed_quality_checks():
    q = db.quality()
    assert not q.empty
    assert (q["status"] != "FAIL").all(), q[q["status"] == "FAIL"].to_string()


def test_every_race_has_laps_and_results():
    for k in db.races()["session_key"]:
        assert len(db.laps(k)) > 500
        assert db.results(k)["position"].notna().sum() >= 10


def test_abu_dhabi_matches_known_facts():
    # 2024 Abu Dhabi GP: 58 laps, Norris won, Norris stopped once on lap 26
    k = 9662
    assert int(db.race(k)["total_laps"]) == 58
    res = db.results(k)
    assert res.iloc[0]["acronym"] == "NOR"
    assert db.pit_stops(k, 4)["lap_number"].tolist() == [26]
