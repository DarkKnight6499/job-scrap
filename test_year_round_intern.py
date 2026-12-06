import json

import job_scout as j

FILTERS = json.load(open("data/config.json", encoding="utf-8"))["filters"]


def _ok(title, location="New York, NY"):
    return j.matches({"title": title, "location": location}, FILTERS)


def test_year_round_internships_count_as_off_cycle():
    assert j.is_off_cycle_internship("Quantitative Data & AI Analytics Intern - Year Round")
    assert j.is_off_cycle_internship("Third-Party Risk & Analytics Intern (Year-Round)")
    assert j.is_off_cycle_internship("Year-Round Private Wealth Portfolio Management Internship")
    assert j.is_off_cycle_internship("Yearround Risk Intern")
    assert not j.is_off_cycle_internship("Risk Analyst - Year Round")  # no intern word
    assert not j.is_off_cycle_internship("Market Risk Intern - Year Round 2026")  # past year


def test_year_round_internships_in_target_areas_pass():
    assert _ok("Quantitative Data & AI Analytics Intern - Year Round", "New York - 300 Vesey Street")
    assert _ok("Third-Party Risk & Analytics Intern (Year-Round)")


def test_year_round_internships_outside_target_areas_drop():
    assert not _ok("Software Engineering Intern (Year-Round)")
    assert not _ok("Marketing Intern - Year Round")


def test_summer_internships_still_drop():
    assert not _ok("Data & Analytics Intern - Summer 2027")
    assert not _ok("Quantitative Analytics Summer Intern 2027")
