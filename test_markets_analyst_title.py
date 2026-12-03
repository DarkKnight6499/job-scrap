"""Citi's "Markets Analyst - C13" (New York) never reached the queue: no title_include term matched it, and a
company's own `search` list is not used (search-based fetchers query the global title_include list)."""
import json
import pathlib

import job_scout

CFG = json.loads((pathlib.Path(__file__).parent / "data" / "config.json").read_text())


def test_markets_analyst_is_a_global_title_term():
    assert "markets analyst" in CFG["filters"]["title_include"]


def test_citi_markets_analyst_passes_the_filters():
    job = {"title": "Markets Analyst - C13", "location": "New York, New York, United States"}
    assert job_scout.matches(job, CFG["filters"])
