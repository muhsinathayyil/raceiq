"""Tests for the agent's grounding check, tools and offline mode (no API key needed)."""

import pytest

from raceiq import agent, tools
from raceiq.config import DB_PATH

needs_db = pytest.mark.skipif(not DB_PATH.exists(), reason="run the pipeline first")


def test_grounding_flags_invented_numbers():
    tool_results = [{"pit_loss_s": 24.1, "best_lap": 23}]
    assert agent.ungrounded_numbers("Box on lap 23, pit loss 24.1 s.", tool_results) == []
    assert agent.ungrounded_numbers("Box on lap 31, pit loss 24.1 s.", tool_results) == ["31"]


def test_grounding_accepts_rounding_and_ignores_small_counts():
    tool_results = [{"avg": 88.5173}]
    assert agent.ungrounded_numbers("About 88.5 s, with 2 stops in 2024.", tool_results) == []


@needs_db
def test_resolvers():
    k = tools.resolve_race("Yas Marina")
    assert tools.resolve_race("abu dhabi") == k
    assert tools.resolve_driver(k, "Norris") == 4
    assert tools.resolve_driver(k, "NOR") == 4
    with pytest.raises(ValueError):
        tools.resolve_race("Narnia")


@needs_db
def test_tool_errors_are_returned_not_raised():
    assert "error" in tools.call_tool("pit_window", {"race": "Narnia", "driver": "x", "lap": 1})


@needs_db
def test_offline_pit_question_is_grounded():
    r = agent.ask("When should Norris pit?", {"race": "Abu Dhabi", "lap": 15}, force_offline=True)
    assert r.mode == "offline"
    assert r.tool_calls[0]["tool"] == "pit_window"
    assert r.grounded


@needs_db
def test_offline_rules_question_cites_article():
    r = agent.ask("Is it mandatory to use two different dry compounds?", force_offline=True)
    assert r.tool_calls[0]["tool"] == "search_rules"
    assert r.rules_cited and r.rules_cited[0].startswith("30.5")
