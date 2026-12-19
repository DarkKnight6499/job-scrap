"""Actuary titles stay out unless they name ALM, investment or quantitative work (2026-12-18)."""
import json
from pathlib import Path

import job_scout

F = json.loads((Path(__file__).resolve().parent / "data" / "config.json").read_text(encoding="utf-8"))["filters"]


def _ok(title):
    return job_scout.matches({"title": title, "location": "New York, NY"}, F)


def test_alm_and_quant_actuary_roles_pass():
    assert _ok("Investment Actuary – Asset Liability & Portfolio Management")
    assert _ok("VP, Actuarial Valuation and Quantitative Analysis")
    assert _ok("Actuary, ALM")


def test_plain_actuary_roles_still_drop():
    assert not _ok("Actuarial Analyst")
    assert not _ok("Pricing Actuary")
    assert not _ok("Life Actuarial Associate, Valuation")
