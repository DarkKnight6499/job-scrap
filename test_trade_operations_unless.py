import json

import job_scout as j

FILTERS = json.load(open("data/config.json", encoding="utf-8"))["filters"]


def _ok(title, location="New York, NY"):
    return j.matches({"title": title, "location": location}, FILTERS)


def test_derivatives_trade_operations_roles_pass():
    assert _ok("Senior Analyst, Derivatives Trade Operations | PGIM Investment Operations ( Hybrid/ Newark, NJ)",
               "Newark, NJ, USA")
    assert _ok("Vice President - Equity Derivative Trade Operations")


def test_other_trade_operations_roles_still_drop():
    assert not _ok("Trade Operations Associate", "Boston, MA")
    assert not _ok("Associate, Alternative Credit Trade Operations", "Chicago, IL")
    assert not _ok("Pre & Post Trade Operations - Residential Mortgage Warehouse Lending Associate/VP")


def test_filter_reason_names_the_unless_rule():
    job = {"title": "Trade Operations Associate", "location": "Boston, MA"}
    assert j.title_filter_reason(job, FILTERS) is not None
    job = {"title": "Vice President - Equity Derivative Trade Operations", "location": "New York, NY"}
    assert j.title_filter_reason(job, FILTERS) is None
