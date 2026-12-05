import json

import job_scout as j

FILTERS = json.load(open("data/config.json", encoding="utf-8"))["filters"]


def _ok(title):
    return j.matches({"title": title, "location": "New York, NY"}, FILTERS)


def test_spring_and_off_cycle_internships_in_target_areas_pass():
    assert _ok("Treasury Intern - Spring 2027")
    assert _ok("Risk Intern, 2027 Spring")
    assert _ok("Treasury Co-op Spring 27")
    assert _ok("Market Risk Intern - Spring Semester 2027")
    assert _ok("Spring Internship 2027 - Credit Risk")
    assert _ok("Internal Audit Intern - Spring & Summer 2027")
    assert _ok("Governance, Risk, & Compliance Intern - Winter 2026/2027")
    assert _ok("2027 Institutional Equity Quantitative Finance Off-Cycle Internship - Derivatives (New York)")
    assert _ok("Valuation Intern (Spring)")


def test_spring_internships_outside_target_areas_drop():
    assert not _ok("Finance Intern, Spring 2027")
    assert not _ok("Spring 2027 Analyst Intern")
    assert not _ok("Engineering Co-op Spring 2027")
    assert not _ok("Operations Internship, Spring 2027")


def test_other_internships_still_excluded():
    assert not _ok("Treasury Intern - Summer 2027")
    assert not _ok("Finance Intern, Fall 2026")
    assert not _ok("Market Risk Intern - Spring 2026")


def test_spring_2027_still_hits_other_excludes():
    assert not _ok("Marketing Intern Spring 2027")


def test_spring_graduate_roles_are_not_internships():
    assert not j.is_off_cycle_internship("Associate Portfolio Executive - Starting Spring/Summer 2027")
    assert not _ok("Associate Portfolio Executive - Starting Spring/Summer 2027")


def test_filter_reason_mirrors_matches():
    assert j.title_filter_reason({"title": "Treasury Intern - Spring 2027"}, FILTERS) is None
    assert j.title_filter_reason({"title": "Treasury Intern - Summer 2027"}, FILTERS) == ("title_exclude", "intern")
    assert j.title_filter_reason({"title": "Finance Intern, Spring 2027"}, FILTERS) is None


def test_risk_and_finance_co_ops_with_no_summer_or_fall_term_pass():
    # Titles from filtered.json on 2026-12-05 (FHLB Des Moines, Bain Capital, Insulet).
    assert _ok("Model Risk Co-Op")
    assert _ok("Risk Analytics Co-Op")
    assert _ok("Capital Markets Co-Op")
    assert _ok("Risk Management Co-op")
    assert _ok("Co-op, Financial Planning & Analysis: January- June 2027 (Hybrid)")
    assert _ok("Credit Risk Intern January - May 2027")
    assert _ok("Treasury Co-op, Jan-Jun 2027")


def test_co_ops_and_month_ranges_that_are_summer_fall_stale_or_one_school_drop():
    assert not _ok("Treasury Co-op Summer 2027")
    assert not _ok("Market Risk Co-op Fall 2026")
    assert not _ok("Market Risk Co-op 2026")
    assert not _ok("Credit Risk Intern June-August 2027")
    assert not _ok("Risk Intern, September - December 2027")
    assert not _ok("Risk and Controls Co-op with Drexel University")
    assert not _ok("Engineering Co-op")


def test_month_range_alone_is_not_an_internship():
    assert not j.is_off_cycle_internship("Market Risk Analyst, January - June 2027 contract")


def test_off_cycle_roles_need_more_than_a_generic_area_word():
    assert not _ok("Assembly Associate Co-op")
    assert not _ok("2027 Co-op: Capital Projects")
    assert not _ok("2027 Co-op Data Analytics & Digital Tools (IOPS)")
    assert not _ok("Desktop Engineering Associate Intern - Full-time Internship (Jan - June 2027)")
    assert _ok("Capital Markets Co-Op")
    assert _ok("Intern, Internal Audit (2027 February to May)")
