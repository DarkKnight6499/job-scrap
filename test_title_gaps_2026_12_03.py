"""Credit-risk, product-control and derivatives titles that the title list dropped. Each title below is one the
scraper had already fetched (Workday paths in data/state.json) and then hid because no title_include term matched."""
import json
import pathlib

import pytest

import job_scout

FILTERS = json.loads((pathlib.Path(__file__).parent / "data" / "config.json").read_text())["filters"]


@pytest.mark.parametrize("title", [
    "Product Control Analyst",
    "AVP Product Controller FIF",
    "Senior Lead Financial Engineer",
    "Director Financial Engineering",
    "Analyst Interest Rate Strategy",
    "Hedge Accounting Analyst",
    "Commercial Credit Officer",
    "Senior VP Senior Credit Approval Group Corporate Credit",
    "Credit Review Officer VP",
    "Senior Analyst Loan Review",
    "Manager Credit Modeler Group Wholesale Banking",
    "Director Credit Policy Governance",
    "Credit Strategy Analyst III",
])
def test_target_title_now_passes(title):
    assert job_scout.matches({"title": title, "location": "New York, NY"}, FILTERS)


@pytest.mark.parametrize("title", [
    "Software Engineer Professional Financial Engineering",  # still excluded by "software"
    "Loan Officer",                                           # still excluded
])
def test_excludes_still_win(title):
    assert not job_scout.matches({"title": title, "location": "New York, NY"}, FILTERS)
