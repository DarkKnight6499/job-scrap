"""Exclude rules that keep quant, treasury and stress-testing variants (Dec 28 daily-check suggestions)."""
import json
from pathlib import Path

import job_scout

F = json.loads((Path(__file__).resolve().parent / "data" / "config.json").read_text(encoding="utf-8"))["filters"]


def _ok(title):
    return job_scout.matches({"title": title, "location": "New York, NY"}, F)


def test_finance_variants_pass():
    for t in ("Data Operations Model Analyst", "Tech Lead, Quantitative Modeling", "Product Management - Stress Testing, VP",
              "CCAR Product Management Associate", "Treasury Project Management, Associate",
              "Fund Operations Analyst - Capital Management", "Investment Officer"):
        assert _ok(t), t


def test_plain_variants_still_drop():
    for t in ("Data Operations Analyst", "Product Management Analyst", "Project Management Analyst", "Fund Operations Associate"):
        assert not _ok(t), t
