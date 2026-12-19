"""Campus full-time roles labelled by a Summer/Fall start window are kept (2026-12-19)."""
import json

import job_scout as js

CFG = json.loads((js.REPO_DIR / "data" / "config.json").read_text(encoding="utf-8"))
js._load_title_terms(CFG)
F = CFG["filters"]


def _ok(title):
    return js.matches(dict(title=title, location="New York, NY"), F)


def test_summer_fall_start_labels_are_kept():
    assert _ok("Audit & Assurance – Analyst – Risk Technology Analytics – Summer/Fall 2027, Winter 2028")
    assert _ok("Audit & Assurance – Assistant – Valuation Analytics – Summer/Fall 2027")
    assert _ok("Advisory Associate, Financial Risk Management | Summer / Fall 2027")


def test_internships_and_past_years_stay_excluded():
    assert not _ok("Advisory Intern, Financial Risk Management | Summer 2027")
    assert not _ok("Audit Intern | Summer/Fall 2027")
    assert not _ok("Risk Analytics Associate | Summer/Fall 2026")


def test_the_area_filter_still_applies():
    assert not _ok("Nurse Practitioner | Summer/Fall 2027")


def test_filter_reason_agrees():
    assert js.title_filter_reason(dict(title="Valuation Analytics Associate | Summer/Fall 2027"), F) is None
    assert js.title_filter_reason(dict(title="Valuation Analytics Intern | Summer 2027"), F) is not None
