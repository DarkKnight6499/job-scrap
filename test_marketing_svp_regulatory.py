"""Quant marketing model validation and SVP regulatory roles pass; HSBC searches PPNR titles (2026-12-24)."""
import json
from pathlib import Path

import job_scout

CFG = json.loads((Path(__file__).resolve().parent / "data" / "config.json").read_text(encoding="utf-8"))
F = CFG["filters"]


def _ok(title, f=F):
    return job_scout.matches({"title": title, "location": "New York, NY"}, f)


def test_quant_marketing_model_validation_passes():
    assert _ok("Quantitative Model Validation Analyst - Marketing")


def test_plain_marketing_roles_still_drop():
    assert not _ok("Marketing Analyst")
    assert not _ok("Marketing Operations Associate")


def test_svp_regulatory_passes_and_plain_svp_drops():
    assert _ok("SVP, Financial Regulatory Rules Interpretation Sr. Technical Lead Analyst")
    assert not _ok("SVP, Marketing Operations")


def test_hsbc_searches_ppnr():
    hsbc = next(c for c in CFG["companies"] if c["name"] == "HSBC")
    assert "ppnr" in hsbc["title_also"]
    assert any(c["name"] == "Atlas" and c["ats"] == "ashby" and c["slug"] == "atlas" for c in CFG["companies"])
