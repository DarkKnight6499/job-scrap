"""Boards added 2026-12-02 (coverage sweep) and the GARP option of cfa_candidates.py. Offline only."""
import json
import urllib.parse

import pytest

import cfa_candidates as cfa
import job_scout as js

CFG = json.load(open("data/config.json", encoding="utf-8"))
BY_NAME = {c["name"]: c for c in CFG["companies"]}
NEW = {
    "Webster Bank": dict(ats="workday", host="websteronline.wd12.myworkdayjobs.com", tenant="websteronline", site="WebsterExternalCareerSite"),
    "ORIX USA": dict(ats="workday", host="orix.wd5.myworkdayjobs.com", tenant="orix", site="External_ORIX"),
    "SimCorp (Axioma)": dict(ats="workday", host="simcorp.wd3.myworkdayjobs.com", tenant="simcorp", site="SimCorp_Jobs"),
    "BTIG": dict(ats="greenhouse", slug="btig27"),
    "Allspring Global Investments": dict(ats="icims", hosts=["careers-allspringglobal.icims.com", "international-careers-allspringglobal.icims.com"]),
}


@pytest.mark.parametrize("name", sorted(NEW))
def test_new_board_present_with_its_fields(name):
    entry = BY_NAME[name]
    for k, v in NEW[name].items():
        assert entry[k] == v
    assert entry["ats"] in js.FETCH


@pytest.mark.parametrize("title", [
    "Director, Asset Liability Modeling (ALM)",            # Webster
    "Director, Liquidity",                                  # Webster
    "Risk Analyst, Vice President & Associate",             # BTIG
    "Associate Director, Credit Risk Management",           # ORIX USA
    "Product Specialist - Risk and Performance",            # SimCorp
])
def test_roles_seen_on_the_new_boards_pass_the_filters(title):
    assert js.matches({"title": title, "location": "New York, NY"}, CFG["filters"])


def test_cfa_request_unchanged(monkeypatch):
    seen = {}
    monkeypatch.setattr(cfa.subprocess, "run", lambda cmd, **kw: seen.setdefault("cmd", cmd) and type("R", (), {"stdout": b""})())
    cfa.fetch("treasury", 1)
    url = seen["cmd"][2].split()[-1].strip("'")
    assert url.startswith("https://careers.cfainstitute.org/jobs/?")
    assert urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["site_id"] == ["24088"]


def test_garp_request_leaves_out_unknown_site_id(monkeypatch):
    seen = {}
    monkeypatch.setattr(cfa.subprocess, "run", lambda cmd, **kw: seen.setdefault("cmd", cmd) and type("R", (), {"stdout": b""})())
    cfa.fetch("market risk", 101, "garp")
    url = seen["cmd"][2].split()[-1].strip("'")
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert url.startswith("https://jobs.garp.org/jobs/?") and "site_id" not in q and q["str"] == ["101"]


def test_garp_links_point_at_garp():
    card = ('<div class="job-card" data-job-id="9"><div class="company-name">Acme</div>'
            '<button type="button" class="v3-job-select">Market Risk Analyst</button></div>')
    assert cfa.parse(card, "garp")[0]["link"] == "https://jobs.garp.org/jobs/view/9/"
