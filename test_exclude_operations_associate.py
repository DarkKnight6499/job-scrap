"""Author: Priyanshu Kundu. Bare "Operations Associate" titles are filtered; finance operations roles survive."""
import json
from pathlib import Path

import pytest

import job_scout

FILTERS = json.loads((Path(__file__).resolve().parent / "data" / "config.json").read_text(encoding="utf-8"))["filters"]


def _matches(title):
    return job_scout.matches({"title": title, "location": "New York, NY"}, FILTERS)


@pytest.mark.parametrize("title", ["Operations Associate", "Operations Associate, Allston, #1178", "Claims Operations Associate"])
def test_off_target_operations_associate_is_filtered(title):
    assert not _matches(title)


@pytest.mark.parametrize("title", ["Treasury Operations Associate", "Cash Operations Associate", "Collateral Management Operations Associate", "Trading and Operations Associate"])
def test_finance_operations_associate_survives(title):
    assert _matches(title)
