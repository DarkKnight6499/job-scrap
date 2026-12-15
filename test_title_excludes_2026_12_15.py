import json
from pathlib import Path

import job_scout

F = json.loads((Path(__file__).resolve().parent / "data" / "config.json").read_text(encoding="utf-8"))["filters"]


def ok(title):
    return job_scout.matches({"title": title, "location": "New York, NY"}, F)


def test_zero_yield_titles_are_dropped():
    # None of ~70 actuarial, 48 coordinator or 40 doctoral titles ever scored 55 or more on their full JD (2026-12-15).
    for t in ["Senior Actuarial Analyst", "Portfolio Management Coordinator", "Pre-doctoral Researcher", "Relationship Management Officer"]:
        assert not ok(t), t


def test_finance_titles_still_pass():
    for t in ["Treasury Analyst", "Asset Liability Management Analyst", "Model Risk Analyst", "Collateral Operations Associate"]:
        assert ok(t), t
