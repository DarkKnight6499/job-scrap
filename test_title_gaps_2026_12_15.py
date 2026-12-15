import json
from pathlib import Path

import job_scout

F = json.loads((Path(__file__).resolve().parent / "data" / "config.json").read_text(encoding="utf-8"))["filters"]


def ok(title):
    return job_scout.matches({"title": title, "location": "New York, NY"}, F)


def test_alm_and_treasury_titles_match():
    for t in ["Assistant Treasurer", "IRR Modeler", "NII Modeling Lead", "FTP Officer", "Deposit Modeling Lead"]:
        assert ok(t), t


def test_valuation_control_titles_match():
    for t in ["Independent Price Verification Lead", "IPV Officer", "Mark-to-Market Lead"]:
        assert ok(t), t


def test_pension_ldi_titles_match():
    assert ok("LDI Strategist") and ok("Liability Driven Investment Strategist")


def test_short_terms_stay_whole_words():
    assert not ok("Nursing Intern")  # "nii"/"irr" never match inside other words
    assert not ok("Irrigation Technician")
