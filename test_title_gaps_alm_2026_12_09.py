"""ALM titles spelled "Asset & Liability" matched no title_include term, so search-based boards never queried them
and whole-board reads dropped them (Gmail job alert, 2026-12-09: "Asset & Liability Management Analyst - USA")."""
import json
import pathlib

import pytest

import job_scout
import keyword_matching

FILTERS = json.loads((pathlib.Path(__file__).parent / "data" / "config.json").read_text())["filters"]


@pytest.mark.parametrize("title", [
    "Asset & Liability Management Analyst - USA",
    "Asset & Liability Committee Analyst",
    "Asset and Liability Management Associate",
    "Asset and Liability Analyst",
])
def test_title_now_passes(title):
    assert job_scout.matches({"title": title, "location": "New York, NY"}, FILTERS)


@pytest.mark.parametrize("text", ["Asset & Liability Management", "asset and liability management"])
def test_spelled_out_forms_match_alm(text):
    assert keyword_matching.contains_term(text, "ALM")


def test_unrelated_liability_title_still_fails():
    assert not job_scout.matches({"title": "Product Liability Paralegal", "location": "New York, NY"}, FILTERS)
