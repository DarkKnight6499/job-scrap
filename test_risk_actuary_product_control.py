"""Market and model risk actuary roles and SVP product control roles pass; Happen Bank is LendingClub (2026-12-22)."""
import json
from pathlib import Path

import job_scout

CFG = json.loads((Path(__file__).resolve().parent / "data" / "config.json").read_text(encoding="utf-8"))
F = CFG["filters"]


def _ok(title):
    return job_scout.matches({"title": title, "location": "New York, NY"}, F)


def test_risk_actuary_roles_pass():
    assert _ok("Market Risk Actuary")
    assert _ok("Senior Actuary, Model Risk")


def test_svp_product_control_passes():
    assert _ok("SVP, Product Control Sr. Lead Analyst")
    assert _ok("Senior Vice President, Product Control")


def test_plain_actuary_and_svp_roles_still_drop():
    assert not _ok("Pricing Actuary")
    assert not _ok("SVP, Marketing Operations")


def test_happen_bank_is_tracked_as_lendingclub():
    lc = next(c for c in CFG["companies"] if c["name"] == "LendingClub")
    assert lc["host"] == "happen.wd1.myworkdayjobs.com" and "Happen Bank" in lc["aliases"]
