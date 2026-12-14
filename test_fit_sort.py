"""Best-fit sort on the hosted page: target risk/treasury roles in the NY metro rank above the rest of the queue."""
import json
import re
from datetime import date

import job_scout as js

TODAY = date(2026, 12, 13)


def row(**kw):
    e = dict(id="Acme:1", company="Acme", role="Analyst", location="Chicago, IL", link="https://example.com/1",
             source="test", state="new", first_seen="2026-12-10", posted="2026-12-10", kw_hits=[],
             sponsorship_status="Unclear", sponsorship_evidence="", closed_on=None, experience=None)
    e.update(kw)
    return e


def score(**kw):
    return js.fit_score(row(**kw), today=TODAY)


def test_target_titles_in_the_metro_rank_first():
    core_nyc = score(role="Market Risk Associate", location="New York, NY")
    core_elsewhere = score(role="Market Risk Associate", location="Dallas, TX")
    near_nyc = score(role="Risk Analyst", location="Jersey City, NJ")
    off_nyc = score(role="Marketing Associate", location="New York, NY")
    assert core_nyc > core_elsewhere > off_nyc and core_nyc > near_nyc > off_nyc


def test_each_target_family_counts_as_core():
    base = score(role="Store Associate")
    for title in ["Counterparty Credit Risk Analyst", "XVA Desk Quant", "Model Validation AVP", "Valuation Control Analyst",
                  "Treasury ALM Associate", "Funds Transfer Pricing Associate", "Liquidity Risk Manager",
                  "Stress Testing Associate", "Credit Risk Analyst", "Quantitative Analyst", "IRRBB Analyst"]:
        assert score(role=title) >= base + 30, title


def test_experience_sponsorship_age_and_seniority_adjust_the_score():
    assert score(experience=3) > score(experience=8) > score(experience=12)
    assert score(sponsorship_status="Allowed") > score() > score(sponsorship_status="OPT Only")
    assert score(posted="2026-12-12") > score(posted="2026-11-20") > score(posted="2026-06-01")
    assert score(role="Market Risk Analyst") > score(role="Market Risk Summer Analyst Intern")
    assert score(role="Treasury Analyst") > score(role="Director, Treasury")


def test_upstate_ny_is_not_the_metro():
    assert score(location="Albany, NY") < score(location="New York, NY")
    assert score(location="Albany, NY; Jersey City, NJ") == score(location="New York, NY")


def test_low_odds_companies_sink():
    table = {"acme": {"name": "Acme"}}  # load_low_odds() shape
    assert js.fit_score(row(), table, today=TODAY) < js.fit_score(row(), {}, today=TODAY)


def test_score_stays_in_range():
    assert 1 <= score(role="Director Software Engineer Intern", experience=20, posted="2024-01-01",
                      sponsorship_status="OPT Only") <= 100
    assert score(role="Market Risk Associate", location="New York, NY", experience=2, sponsorship_status="Allowed") <= 100


def test_compact_page_ships_fit_and_a_sort_control(tmp_path):
    rows = [row(id="Acme:1", role="Marketing Associate"), row(id="Acme:2", role="Market Risk Associate", location="New York, NY")]
    out = tmp_path / "index.html"
    js.write_queue_html(rows, str(out), compact=True)
    text = out.read_text(encoding="utf-8")
    assert '<select id="sortBy"' in text and '<option value="fit" selected>Best fit</option>' in text
    data = json.loads(re.search(r'id="rowData">(.*?)</script>', text, re.S).group(1).replace("<\\/", "</"))
    by_id = {r[data["keys"]["jid"]]: r for r in data["sections"]["new"]}
    assert by_id["Acme:2"][data["keys"]["fit"]] > by_id["Acme:1"][data["keys"]["fit"]]
    assert "byFitDesc" in text and "jobScoutSort" in text
    js.write_queue_html(rows, str(out))  # the full-markup page has no sort control
    assert 'id="sortBy"' not in out.read_text(encoding="utf-8")
