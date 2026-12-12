"""The "securities services" exclude spares risk, exposure management and collateral titles (2026-12-12), so
JPMorgan's counterparty exposure role passes while plain securities services roles still drop."""
import json

import job_scout as j

FILTERS = json.load(open("data/config.json", encoding="utf-8"))["filters"]


def _ok(title, location="New York, NY, United States"):
    return j.matches({"title": title, "location": location}, FILTERS)


def test_exposure_management_role_passes():
    job = {"title": "Securities Services - Exposure Management - Associate", "location": "New York, NY, United States"}
    assert _ok(job["title"])
    assert j.title_filter_reason(job, FILTERS) is None


def test_plain_securities_services_roles_still_drop():
    for t in ("Securities Services - Private Equity Fund Administration - Vice President",
              "Securities Services - Portfolio and Program Management – Vice President",
              "Associate Director, Securities Services Sales"):
        assert not _ok(t), t


def test_securities_services_operations_still_drop_even_with_risk():
    assert not _ok("Securities Services Operations Analyst - Risk")
