"""True first-posted dates per source. Workday rows get the detail endpoint's exact startDate whenever the laptop has
read it: a laptop read is free, so the runner's request limits never hold it back, and the laptop also reads undated
rows of any age. Rippling, Pinpoint, Trakstar, YC, NEOGOV and NAS read the date their own job page states."""
import json
from unittest import mock

import job_scout as js
import workday_local as wl
from test_fetchers import fake_http

WD = dict(name="Acme", ats="workday", host="acme.wd1.myworkdayjobs.com", tenant="acme", site="Careers")


def _row(i, **kw):
    e = dict(id=f"Acme:/job/R{i}", company="Acme", role="Risk Analyst", location="NY", link=f"https://x/R{i}", state="new",
             closed_on=None, first_seen="2026-12-12", posted="", posted_source="", description_status="failed",
             sponsorship_status="Unclear", sponsorship_evidence="text", kw_hits=[])
    e.update(kw)
    return e


def _runner_refused(monkeypatch, local_ids):
    monkeypatch.setattr(js.time, "sleep", lambda s: None)
    calls = []

    def refused(url, *a, **k):
        calls.append(url)
        raise js.urllib.error.HTTPError(url, 403, "bot challenge", {}, None)
    monkeypatch.setattr(js, "http", refused)
    monkeypatch.setattr(js, "_local_detail", lambda eid: (
        {"text": "We sponsor visas.", "posted": "2026-10-02", "posted_source": "exact"} if eid in local_ids else None))
    return calls


def test_laptop_reads_apply_after_the_request_budget_is_spent(monkeypatch):
    monkeypatch.setattr(js, "ENRICH_RETRY_BUDGET", 3)
    monkeypatch.setattr(js, "APPROX_UPGRADE_BUDGET", 2)
    rows = [_row(i) for i in range(10)]  # all refused on the runner
    rows += [_row(f"L{i}", first_seen="2026-12-01") for i in range(4)]  # older, so reached after the budget is gone
    rows += [_row("A", first_seen="2026-11-01", posted="2026-11-20", posted_source="approx", description_status="ok")]
    calls = _runner_refused(monkeypatch, {"Acme:/job/RL0", "Acme:/job/RL1", "Acme:/job/RL2", "Acme:/job/RL3", "Acme:/job/RA"})
    js._retry_enrichment(rows, dict(companies=[WD]), [])
    assert len(calls) == 3  # the request budget still holds for the runner
    laptop = [r for r in rows if r["id"].startswith("Acme:/job/RL")] + [rows[-1]]
    assert all((r["posted"], r["posted_source"]) == ("2026-10-02", "exact") for r in laptop)
    assert all(r["description_status"] == "ok" for r in laptop)
    assert not any("enrich_attempts" in r for r in laptop)  # free reads use no attempt


def test_runner_rows_past_the_budget_are_left_for_tomorrow(monkeypatch):
    monkeypatch.setattr(js, "ENRICH_RETRY_BUDGET", 2)
    rows = [_row(i) for i in range(5)]
    calls = _runner_refused(monkeypatch, set())
    js._retry_enrichment(rows, dict(companies=[WD]), [])
    assert len(calls) == 2 and sum("enrich_attempts" in r for r in rows) == 2
    assert all(r["posted"] == "" for r in rows)  # a refused read never invents a date


def test_laptop_reads_undated_rows_of_any_age():
    rows = [_row("old", first_seen="2026-10-01", state="new", description_status="ok"),
            _row("olddated", first_seen="2026-10-01", posted="2026-09-28", posted_source="exact", description_status="ok")]
    got = wl.detail_targets("Acme", [], rows, {}, {})
    assert [j["id"] for j in got] == ["/job/Rold"]


# ---- sources whose job page states the posting date the list call lacks (checked live 2026-12-13)


def _ld(**kw):
    return '<script type="application/ld+json">' + json.dumps(dict({"@type": "JobPosting", "description": "<p>Page text</p>"}, **kw)) + "</script>"


def test_nas_page_date_is_exact_and_sitemap_lastmod_only_a_fallback():
    sitemap = '''<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://careers.osaic.com/search/jobdetails/analyst/a</loc><lastmod>2026-11-23</lastmod></url>
      <url><loc>https://careers.osaic.com/search/jobdetails/quant/b</loc><lastmod>2026-11-20</lastmod></url></urlset>'''
    page_a = _ld(title="Analyst", datePosted="11/5/2026") + '<script>var x = {"PostedDateJson": "11/5/2026"};</script>'
    with mock.patch.object(js, "http", fake_http({"jobs-site.xml": sitemap, "/analyst/a": page_a, "/quant/b": _ld(title="Quant")})):
        jobs, _ = js.nas_recruitment(dict(host="careers.osaic.com"))
    assert (jobs[0]["posted"], jobs[0]["posted_source"]) == ("2026-11-05", "exact")
    assert (jobs[1]["posted"], jobs[1]["posted_source"]) == ("2026-11-20", "approx")


def test_nas_posted_reads_month_first_dates_only():
    assert js._nas_posted('"PostedDateJson": "12/1/2026"') == "2026-12-01"
    assert js._nas_posted('"datePosted": "2026-10-30"') == "2026-10-30"
    assert js._nas_posted('"datePosted": "13/1/2026"') == ""  # not a month-first date: no guess
    assert js._nas_posted("<html>no date</html>") == ""


def test_pinpoint_trakstar_and_yc_take_the_page_date_and_keep_the_list_text():
    for ats in ("pinpoint", "trakstar", "yc"):
        with mock.patch.object(js, "http", fake_http({"https://board/job/1": _ld(datePosted="2026-09-23T21:44:59+01:00")})):
            assert js.describe(dict(ats=ats), dict(id="1", url="https://board/job/1", desc="List text")) == ("List text", "2026-09-23", "exact")
        with mock.patch.object(js, "http", fake_http({"https://board/job/1": _ld(datePosted="2026-02-18")})):  # queue rows carry no text
            assert js.describe(dict(ats=ats), dict(id="1", url="https://board/job/1")) == ("Page text", "2026-02-18", "exact")


def test_page_date_failure_keeps_the_list_text_and_leaves_the_date_blank():
    def refused(url, *a, **k):
        raise js.urllib.error.HTTPError(url, 429, "slow down", {}, None)
    with mock.patch.object(js, "http", refused):
        assert js.describe(dict(ats="pinpoint"), dict(id="1", url="https://board/job/1", desc="List text")) == ("List text", "", "")


def test_neogov_describe_reads_the_job_page():
    with mock.patch.object(js, "http", fake_http({"governmentjobs.com/careers/michigan/jobs/5540274": _ld(datePosted="2026-11-04")})):
        text, posted, source = js.describe(dict(ats="neogov", agency="michigan"),
                                           dict(id="5540274", url="https://www.governmentjobs.com/careers/michigan/jobs/5540274/pm"))
    assert (text, posted, source) == ("Page text", "2026-11-04", "exact")


def test_rippling_page_without_a_posting_gives_no_date():
    with mock.patch.object(js, "http", fake_http({"rippling.com/x/jobs/gone": "<html>board list only</html>"})):
        assert js.describe(dict(ats="rippling", slug="x"), dict(id="gone")) == ("", "", "")


def test_retry_dates_undated_page_sources_and_replaces_yc_and_nas_estimates(monkeypatch):
    companies = [dict(name="Gerald", ats="trakstar", slug="gerald"), dict(name="Totalis", ats="yc", slug="totalis"),
                 dict(name="Osaic", ats="nas_recruitment", host="careers.osaic.com")]
    rows = [dict(id="Gerald:1", company="Gerald", link="https://gerald/1", role="Risk Analyst", location="NY", state="new",
                 first_seen="2026-12-10", posted="", posted_source="", description_status="ok"),
            dict(id="Totalis:2", company="Totalis", link="https://yc/2", role="Quant Trader", location="NY", state="new",
                 first_seen="2026-09-01", posted="2026-08-22", posted_source="approx", description_status="ok"),
            dict(id="Osaic:3", company="Osaic", link="https://osaic/3", role="Quant Analyst", location="GA", state="new",
                 first_seen="2026-11-06", posted="2026-11-05", posted_source="approx", description_status="ok")]
    pages = {"https://gerald/1": _ld(datePosted="2026-12-10"), "https://yc/2": _ld(datePosted="2026-08-31T23:19:23Z"),
             "https://osaic/3": _ld(datePosted="11/5/2026")}
    monkeypatch.setattr(js, "_local_detail", lambda eid: None)
    with mock.patch.object(js, "http", fake_http(pages)):
        js._retry_enrichment(rows, dict(companies=companies), [])
    assert [(r["posted"], r["posted_source"]) for r in rows] == [("2026-12-10", "exact"), ("2026-08-31", "exact"), ("2026-11-05", "exact")]
    assert rows[1]["posted_estimate"] == "2026-08-22"  # the replaced estimate stays traceable


def test_greenhouse_update_date_is_never_taken_as_posted():
    with mock.patch.object(js, "http", fake_http({"boards-api.greenhouse.io": {"content": "<p>Text</p>", "updated_at": "2026-12-07T01:40:04-05:00"}})):
        assert js.describe(dict(ats="greenhouse", slug="g"), dict(id="1")) == ("Text", "", "")
