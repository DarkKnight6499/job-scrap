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
    # second sweep
    "Daiwa Capital Markets America": dict(ats="adp_wfn", cid="d72c1443-0fed-4e79-b4e8-0ba4b95f5a7a"),
    "Houlihan Lokey (Campus)": dict(ats="workday", host="hl.wd1.myworkdayjobs.com", tenant="hl", site="Campus"),
    "Tudor Investment Corporation": dict(ats="greenhouse", slug="tudorgroup"),
    "Old Mission Capital": dict(ats="greenhouse", slug="oldmissioncapital"),
    "Arcesium": dict(ats="greenhouse", slug="arcesiumllc"),
    "Mutual of America": dict(ats="ukg", board="https://recruiting.ultipro.com/MUT1001/JobBoard/ee0bb4fa-f90b-d9e4-8bc7-2d84bf523bea"),
    "Capula Investment Management": dict(ats="workable", slug="capula-investment-management-ltd"),
    "AXA (incl. AXA XL)": dict(ats="jibe", host="careers.axa.com", job_path="careers-home/jobs", params={"country": "United States"}),
    "Allianz": dict(ats="phenom", host="careers.allianz.com", ref_num="AISAIPGB", page_id="page1", url_country="global"),
    "Partners Group": dict(ats="successfactors", host="jobs.partnersgroup.com", locale="en_US"),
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
    "Market Risk Associate",                                # Capula
    "Quantitative Researcher (Fixed Income)",               # Old Mission
    "Vice President, Financial Planning & Analysis",        # Mutual of America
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


def test_jibe_params_reach_every_list_call(monkeypatch):
    calls = []

    def fake(url, **kw):
        calls.append(url)
        return {"jobs": [{"data": {"req_id": "7", "slug": "7", "title": "Risk Analyst", "full_location": "Stamford, CT",
                                   "posted_date": "2026-11-30T10:00:00+0000"}}]}
    monkeypatch.setattr(js, "http", fake)
    jobs, complete = js.jibe(BY_NAME["AXA (incl. AXA XL)"])
    q = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0]).query)
    assert complete and q["country"] == ["United States"] and q["page"] == ["1"]
    assert jobs[0]["url"] == "https://careers.axa.com/careers-home/jobs/7" and jobs[0]["posted"] == "2026-11-30"


def test_jibe_without_params_keeps_the_old_url(monkeypatch):
    calls = []
    monkeypatch.setattr(js, "http", lambda url, **kw: calls.append(url) or {"jobs": []})
    js.jibe({"host": "careers.principal.com", "job_path": "us/jobs"})
    assert calls == ["https://careers.principal.com/api/jobs?page=1&limit=100"]


def test_allianz_job_links_use_the_global_path(monkeypatch):
    class Op:
        def open(self, req, timeout=None):
            body = req.data
            rows = [] if body is None else [{"jobSeqNo": "AISAIPGB74410ENGLOBAL", "title": "Market Risk Analyst",
                                              "location": "New York, NY", "postedDate": "2026-11-30T00:00:00.000+0000"}]
            return type("R", (), {"read": lambda self: json.dumps({"refineSearch": {"data": {"jobs": rows}}}).encode()})()
    monkeypatch.setattr(js.urllib.request, "build_opener", lambda *a: Op())
    jobs, complete = js.phenom(BY_NAME["Allianz"])
    assert complete and jobs[0]["url"] == "https://careers.allianz.com/global/en/job/AISAIPGB74410ENGLOBAL/Market-Risk-Analyst"
