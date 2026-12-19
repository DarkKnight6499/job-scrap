"""Boards that have returned no posting for a week are listed with their age, and boards never seeded are named."""
from datetime import datetime, timezone

import health

NOW = datetime(2026, 12, 19, 13, tzinfo=timezone.utc)


def test_long_empty_boards_are_listed_longest_first():
    fetched = {name: {"jobs": [], "complete": True, "err": None} for name in ("Spotify", "Coursera", "NewlyEmpty", "Never")}
    fetched["Good"] = {"jobs": [{"id": "1", "title": "Treasury Analyst"}], "complete": True, "err": None}
    freshness = {"Spotify": {"n": 0, "changed": "2026-12-01"}, "Coursera": {"n": 0, "changed": "2026-12-10"},
                 "NewlyEmpty": {"n": 0, "changed": "2026-12-17"}, "Good": {"n": 1, "changed": "2026-11-01"}}
    state = {"Spotify": "x", "Coursera": "x", "NewlyEmpty": "x", "Good": "x"}
    out = health.build_summary([], state, fetched, now=NOW, companies=list(fetched), freshness=freshness)
    assert out["companies"]["empty_days"] == ["Spotify (18 days)", "Coursera (9 days)"]
    assert out["counts"]["empty_for_days"] == 2
    assert out["companies"]["never_seeded"] == ["Never"]
    text = health.render_markdown(out)
    assert "No postings for 7 days or more" in text and "Spotify" in text and "Never returned a posting" in text


def test_no_freshness_file_lists_nothing():
    fetched = {"Spotify": {"jobs": [], "complete": True, "err": None}}
    out = health.build_summary([], {"Spotify": "x"}, fetched, now=NOW, companies=["Spotify"])
    assert out["companies"]["empty_days"] == []
