import json

import job_scout as j

FILTERS = json.load(open("data/config.json", encoding="utf-8"))["filters"]


def _ok(title, location="New York, NY"):
    return j.matches({"title": title, "location": location}, FILTERS)


def test_internships_with_a_keep_term_pass():
    assert _ok("Internship - Equity Derivatives Quantitative Pricing - Corporate & Investment banking",
               "New York, United States")
    assert _ok("Risk Strategy Intern", "New York, NY (HQ)")
    assert _ok("Payment Risk Intern", "Hybrid - New York, NY")
    assert _ok("Intern, Valuation Services")
    assert _ok("2027 Finance (Treasury) Intern - NYC")
    assert _ok("Quant Credit Intern - PA (Hybrid) - December 2026", "Wynnewood, PA")


def test_summer_past_year_and_other_internships_still_drop():
    assert not _ok("Market Risk Intern - Summer 2027")
    assert not _ok("Credit Risk Intern June-August 2027")
    assert not _ok("2025 Risk Intern")
    assert not _ok("Market Risk Intern - Spring 2026")
    assert not _ok("Business Analyst Intern")
    assert not _ok("Internal Audit Intern")


def test_filter_reason_stays_in_step():
    for title in ("Payment Risk Intern", "Market Risk Intern - Summer 2027", "Business Analyst Intern",
                  "Internal Audit Intern - Spring 2027", "2025 Risk Intern"):
        job = {"title": title, "location": "New York, NY"}
        assert (j.title_filter_reason(job, FILTERS) is None) == j.matches(job, FILTERS)


def test_no_keep_terms_means_no_change():
    f = dict(FILTERS, intern_keep_terms=[])
    assert not j.matches({"title": "Payment Risk Intern", "location": "New York, NY"}, f)
