"""Offline tests for the Recruitee, HiringThing and Paycom readers (2026-12-13). Shapes follow the MIT-licensed
kalil0321/ats-scrapers readers; the live check runs on GitHub."""
import json

import pytest

import job_scout as js


def test_recruitee_reads_offers_and_custom_domains(monkeypatch):
    calls = []
    offers = {"offers": [
        {"id": 1, "slug": "risk-analyst", "title": " Risk Analyst ", "careers_url": "https://junto.recruitee.com/o/risk-analyst",
         "location": "New York, NY, United States", "description": "<p>VaR</p>", "requirements": "<p>CFA</p>",
         "published_at": "2026-12-01 10:00:00 UTC"},
        {"id": 2, "slug": "quant", "title": "Quant", "city": "Austin", "state_code": "TX", "country": "United States", "remote": True},
        {"id": None, "title": "no id"}]}
    monkeypatch.setattr(js, "http", lambda url, **kw: calls.append(url) or offers)
    jobs, complete = js.FETCH["recruitee"]({"name": "Junto", "ats": "recruitee", "slug": "junto"})
    assert complete and calls == ["https://junto.recruitee.com/api/offers"]
    assert [j["title"] for j in jobs] == ["Risk Analyst", "Quant"]
    assert jobs[0]["posted"] == "2026-12-01" and "VaR" in jobs[0]["desc"] and "CFA" in jobs[0]["desc"]
    assert jobs[1]["location"] == "Austin, TX, United States | Remote"
    assert jobs[1]["url"] == "https://junto.recruitee.com/o/quant"
    js.FETCH["recruitee"]({"slug": "careers.acme.com"})
    assert calls[-1] == "https://careers.acme.com/api/offers"


BOARD = """<html><head><title>Halo Career Opportunities</title></head><body>
<div data-react-class="HiringThing.Components.JobFiltersContainer" data-react-props="{}"></div>
<div class="job-container" data-job-id="101"><a href="/job/101/credit-risk-analyst"><h2>Credit Risk &amp; Analytics Analyst</h2></a>
<p class="job-location">Chicago, IL</p></div>
<div class="job-container" data-job-id="102"><a href="/job/102/teller"><h2>Teller</h2></a><p class="job-location">Remote</p></div>
<div class="job-container" data-job-id="103"><a href="/job/999/mismatch"><h2>Mismatched link</h2></a></div>
</body></html>"""


def test_hiringthing_reads_cards_from_the_board_page(monkeypatch):
    seen = []
    monkeypatch.setattr(js, "http", lambda url, **kw: seen.append((url, kw.get("raw"))) or BOARD.encode())
    jobs, complete = js.FETCH["hiringthing"]({"host": "halo-llc.hiringthing.com"})
    assert complete and seen == [("https://halo-llc.hiringthing.com/", True)]
    assert [(j["id"], j["title"], j["location"]) for j in jobs] == [
        ("101", "Credit Risk & Analytics Analyst", "Chicago, IL"), ("102", "Teller", "Remote")]
    assert jobs[0]["url"] == "https://halo-llc.hiringthing.com/job/101/credit-risk-analyst"


def test_hiringthing_refuses_a_page_that_is_not_a_board(monkeypatch):
    monkeypatch.setattr(js, "http", lambda url, **kw: b"<html>Welcome to PrismHR</html>")
    with pytest.raises(ValueError):
        js.FETCH["hiringthing"]({"host": "x.prismhr-hire.com"})


def _paycom_page(service="https://ats-portal.paycomonline.net"):
    cfg = {"sessionJWT": "jwt-token", "libConfig": json.dumps({"atsPortalMantleServiceUrl": service, "locale": "en-US"})}
    return f"<script>var configsFromHost = {json.dumps(cfg)};\n var Mountable = 1;</script>".encode()


def test_paycom_handshake_and_paging(monkeypatch):
    posts = []

    def http(url, data=None, headers=None, raw=False, **kw):
        if raw:
            return _paycom_page()
        posts.append((url, data["skip"], headers["Authorization"], headers["Portal-Host-Referrer"]))
        rows = [{"jobId": 100 + i + data["skip"], "jobTitle": f"Analyst {i + data['skip']}", "locations": "Los Angeles, CA",
                 "postedOn": "2026-12-10T00:00:00"} for i in range(100 if data["skip"] == 0 else 3)]
        return {"jobPostingPreviewsCount": 103, "jobPostingPreviews": rows}

    monkeypatch.setattr(js, "http", http)
    jobs, complete = js.FETCH["paycom"]({"portal": "38cbf00ec5a30dd0f5859fc6251bfd31"})
    assert complete and len(jobs) == 103
    assert [p[1] for p in posts] == [0, 100]
    assert posts[0][0] == "https://ats-portal.paycomonline.net/api/ats/job-posting-previews/search"
    assert posts[0][2] == "jwt-token" and posts[0][3].endswith("/portal/38cbf00ec5a30dd0f5859fc6251bfd31/career-page")
    assert jobs[0]["url"] == "https://www.paycomonline.net/v4/ats/web.php/portal/38cbf00ec5a30dd0f5859fc6251bfd31/jobs/100"
    assert jobs[0]["posted"] == "2026-12-10"


def test_paycom_sends_the_token_only_to_paycom(monkeypatch):
    monkeypatch.setattr(js, "http", lambda url, data=None, headers=None, raw=False, **kw: _paycom_page("https://evil.example.com"))
    with pytest.raises(ValueError):
        js.FETCH["paycom"]({"portal": "a" * 32})


def test_paycom_retired_portal_is_empty(monkeypatch):
    monkeypatch.setattr(js, "http", lambda url, **kw: b"<h1>Job board does not exist</h1>")
    assert js.FETCH["paycom"]({"portal": "a" * 32}) == ([], True)


def test_hiringthing_job_page_gives_text_and_date(monkeypatch):
    page = ('<script type="application/ld+json">{"@type": "JobPosting", "title": "Teller", "datePosted": "2026-12-09",'
            ' "description": "<p>Count cash</p>"}</script>')
    monkeypatch.setattr(js, "http", lambda url, **kw: page.encode())
    text, posted, source = js.describe({"ats": "hiringthing", "host": "h.hiringthing.com"},
                                       {"id": "1", "url": "https://h.hiringthing.com/job/1/teller", "desc": ""})
    assert posted == "2026-12-09" and source == "exact" and "Count cash" in text
    assert "hiringthing" in js.DETAIL_DATED_ATS
