"""Credit-underwriting, corporate-credit and model-validator titles that no title_include term matched. Search-based
boards query the title list, so these were never searched for either. Titles below are ones seen on tracked boards
(Workday paths in data/state.json) or in LinkedIn job alerts."""
import json
import pathlib

import pytest

import job_scout

FILTERS = json.loads((pathlib.Path(__file__).parent / "data" / "config.json").read_text())["filters"]


@pytest.mark.parametrize("title", [
    "Model Validator - Assistant Vice President",
    "Model Validator Senior Specialist",
    "Financial Model Engineer Vice President",
    "Corporate Credit Analysis Greater China Coverage Vice President",
    "Credit Underwriter II Senior Credit UW",
    "Analyst Wholesale Credit Sanctioning LevFin",
    "Director Credit Management",
])
def test_title_now_passes(title):
    assert job_scout.matches({"title": title, "location": "New York, NY"}, FILTERS)


def test_credit_management_intern_still_excluded():
    assert not job_scout.matches({"title": "Credit Management Intern", "location": "New York, NY"}, FILTERS)
