"""Offline tests for the PageUp, Zoho Recruit and ClearCompany readers and the guessed-board pass in
ats_directory.py (2026-12-13). Shapes follow the MIT-licensed kalil0321/ats-scrapers readers; the live check runs
on GitHub."""
import html
import json

import pytest

import ats_directory as ad
import job_scout as js

FEED = """<?xml version="1.0"?><rss version="2.0" xmlns:pu="http://pageuppeople.com/"><channel>
<item><title>Treasury Analyst</title><link>https://careers.pageuppeople.com/823/cw/en-us/job/512345/treasury-analyst</link>
<pubDate>Tue, 08 Dec 2026 15:00:00 GMT</pubDate><description>short</description>
<pu:location>United States|Nebraska|Omaha,United States|Remote</pu:location><pu:description>&lt;p&gt;ALM and liquidity&lt;/p&gt;</pu:description></item>
<item><title>No link</title><link>https://example.com/</link></item>
</channel></rss>"""


def test_pageup_reads_the_rss_feed(monkeypatch):
    calls = []
    monkeypatch.setattr(js, "http", lambda url, **kw: calls.append(url) or FEED.encode())
    jobs, complete = js.FETCH["pageup"]({"path": "823/cw/en-us"})
    assert complete and calls == ["https://careers.pageuppeople.com/823/cw/en-us/latest_jobs.rss"]
    assert len(jobs) == 1
    j = jobs[0]
    assert (j["id"], j["title"], j["posted"]) == ("512345", "Treasury Analyst", "2026-12-08")
    assert j["location"] == "Omaha, Nebraska, United States; Remote, United States"
    assert "ALM and liquidity" in j["desc"]
    with pytest.raises(ValueError):
        js.FETCH["pageup"]({"path": "../evil"})


def _zoho_page(rows):
    return f'<html><input type="hidden" id="jobs" value="{html.escape(json.dumps(rows))}"></html>'.encode()


def test_zoho_recruit_reads_the_hidden_job_list(monkeypatch):
    rows = [{"id": "77", "Posting_Title": "Freight Derivatives Broker", "City": "London", "Country": "United Kingdom",
             "Date_Opened": "2026-12-01", "Job_Description": "<p>FFA</p>", "Publish": True},
            {"id": "78", "Job_Opening_Name": "Risk Analyst", "City": "New York", "State": "NY", "Remote_Job": True},
            {"id": "79", "Posting_Title": "Hidden", "Publish": False}]
    calls = []
    monkeypatch.setattr(js, "http", lambda url, **kw: calls.append(url) or _zoho_page(rows))
    jobs, complete = js.FETCH["zoho_recruit"]({"host": "fis.zohorecruit.eu"})
    assert complete and calls == ["https://fis.zohorecruit.eu/jobs/Careers"]
    assert [(j["id"], j["location"], j["posted"]) for j in jobs] == [
        ("77", "London, United Kingdom", "2026-12-01"), ("78", "New York, NY | Remote", "")]
    assert jobs[0]["url"] == "https://fis.zohorecruit.eu/jobs/Careers/77" and jobs[0]["desc"] == "FFA"


def test_zoho_recruit_missing_page_and_full_page(monkeypatch):
    monkeypatch.setattr(js, "http", lambda url, **kw: b"<title>Page does not exist</title>")
    assert js.FETCH["zoho_recruit"]({"host": "gone.zohorecruit.com"}) == ([], True)
    monkeypatch.setattr(js, "http", lambda url, **kw: _zoho_page([{"id": str(i), "Posting_Title": "x"} for i in range(750)]))
    jobs, complete = js.FETCH["zoho_recruit"]({"host": "big.zohorecruit.com"})
    assert len(jobs) == 750 and not complete


def test_clearcompany_pages_the_widget_api(monkeypatch):
    sid = "41faeaee-3ddd-83bd-84dc-37aa557a1e29"
    page0 = {"results": [{"id": f"a{i}", "positionTitle": f"Role {i}", "locations": [{"city": "Fort Worth", "subdivision": "TX"}],
                          "postedDate": "2026-11-12T00:00:00", "description": "<p>credit</p>"} for i in range(100)], "totalCount": 101}
    page1 = {"results": [{"id": "z", "positionTitle": "Last", "location": "Remote", "locations": [{"isRemote": True}]}], "totalCount": 101}
    calls = []

    def fake(url, **kw):
        calls.append(url)
        if "apply.clearcompany.com" in url:
            return f'<script src="x/career-site.js" data-site-id="{sid.upper()}"></script>'.encode()
        return page0 if "pageIndex=0" in url else page1
    monkeypatch.setattr(js, "http", fake)
    jobs, complete = js.FETCH["clearcompany"]({"site": "fifsg"})
    assert complete and len(jobs) == 101 and len(calls) == 3
    assert calls[1].startswith(f"https://careers-api.clearcompany.com/v1/{sid}?pageIndex=0")
    assert jobs[0]["location"] == "Fort Worth, TX" and jobs[0]["posted"] == "2026-11-12"
    assert jobs[0]["url"] == "https://apply.clearcompany.com/fifsg?jobId=a0"
    assert jobs[-1]["location"] == "Remote"


def test_clearcompany_without_site_id_fails(monkeypatch):
    monkeypatch.setattr(js, "http", lambda url, **kw: b"<html>nothing</html>")
    with pytest.raises(ValueError):
        js.FETCH["clearcompany"]({"site": "x"})


def test_to_fields_for_the_new_systems():
    assert ad.to_fields("pageup", "", "https://careers.pageuppeople.com/823/cw/en-us") == {"ats": "pageup", "path": "823/cw/en-us"}
    assert ad.to_fields("zoho_recruit", "", "https://freightinvestorservices.zohorecruit.eu/jobs/Careers") == {
        "ats": "zoho_recruit", "host": "freightinvestorservices.zohorecruit.eu"}
    assert ad.to_fields("zoho_recruit", "", "https://acme.zohorecruit.com/jobs/Jobs-Portal")["portal"] == "Jobs-Portal"
    assert ad.to_fields("clearcompany", "", "https://apply.clearcompany.com/fifsg") == {"ats": "clearcompany", "site": "fifsg"}
    assert ad.to_fields("taleo_enterprise", "", "https://munichre.taleo.net/careersection/ex1/jobsearch.ftl") == {
        "ats": "taleo", "host": "munichre.taleo.net", "section": "ex1"}
    assert ad.to_fields("eightfold", "", "https://jhu.eightfold.ai/careers") == {"ats": "eightfold", "host": "jhu.eightfold.ai"}


def test_complete_fields_reads_portal_and_domain():
    pages = {"https://munichre.taleo.net/careersection/ex1/jobsearch.ftl": 'href="jobsearch.ftl?lang=en&portal=8100120292"',
             "https://jhu.eightfold.ai/careers": '<script>window.cfg = {"domain": "jhu.edu", "x": 1}</script>'}
    get = pages.__getitem__
    assert ad.complete_fields({"ats": "taleo", "host": "munichre.taleo.net", "section": "ex1"}, get)["portal"] == "8100120292"
    assert ad.complete_fields({"ats": "eightfold", "host": "jhu.eightfold.ai"}, get)["domain"] == "jhu.edu"
    assert ad.complete_fields({"ats": "lever", "slug": "x"}, get) == {"ats": "lever", "slug": "x"}
    assert ad.complete_fields({"ats": "taleo", "host": "a.taleo.net", "section": "s"}, lambda u: "no portal") is None


def test_guess_slugs_and_board_title():
    assert ad.guess_slugs("Merchants Bonding Company") == ["merchantsbonding", "merchants-bonding", "merchantsbondingcompany"]
    assert ad.guess_slugs("Apex") == []  # "apex" is too short to guess
    page = '<html><head><title> Careers at\n Leader Bank </title><meta property="og:site_name" content="Leader Bank"></head></html>'
    assert ad.board_title({"ats": "recruitee", "slug": "leaderbank"}, lambda u: page) == "Careers at Leader Bank | Leader Bank"
    assert ad.board_title({"ats": "icims", "hosts": ["careers-x.icims.com"]}, lambda u: u) == ""


def test_prove_one_records_board_title_only_for_guesses():
    cand = {"check": "guess", "fields": {"ats": "pinpoint", "slug": "acme"}}
    fetch = {"pinpoint": lambda e: ([{"title": "Analyst", "location": "NYC"}], True)}
    r = ad.prove_one("Acme", cand, fetch, get_text=lambda u: "<title>Acme Careers</title>")
    assert r["status"] == "proven" and r["board_title"] == "Acme Careers"
    r = ad.prove_one("Acme", dict(cand, check="name"), fetch, get_text=lambda u: "<title>x</title>")
    assert "board_title" not in r
