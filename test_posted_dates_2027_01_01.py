"""Exact dates for more rows (Jan 1 2027). Paycom's list leaves postedOn blank, but each job page's JSON-LD states
datePosted; Boston University's SilkRoad pages show a "Posted Date" field. A retry that would hit a host this run
already saw challenged no longer spends the run's budget or the row's attempts, and rows still waiting on an exact
date keep a slower retry after the first five tries."""
from datetime import date, timedelta

import job_scout as js

BU_PAGE = ('<div id="ConfigurablePageDetail__TrackingCode"><h2>Tracking Code</h2> <div>26500829120909</div> </div> <br />'
           ' <div id="ConfigurablePageDetail__PostingDate"><h2>Posted Date</h2> <div>9/16/2026</div> </div>')
WD = dict(name="Acme", ats="workday", host="acme.wd5.myworkdayjobs.com", tenant="acme", site="Careers")


def _row(**kw):
    e = dict(id="Acme:/job/1", company="Acme", role="Treasury Analyst", location="NY", link="https://x/1", state="new",
             closed_on=None, posted="2026-12-20", posted_source="approx", first_seen="2026-12-20", description_status="ok",
             sponsorship_status="Unclear", sponsorship_evidence="", kw_hits=[])
    e.update(kw)
    return e


def test_silkroad_posted_date_field():
    assert js._silkroad_posted(BU_PAGE) == "2026-09-16"
    assert js._silkroad_posted("<div>Posted Date</div>") == ""
    assert js._silkroad_posted(BU_PAGE.replace("9/16/2026", "13/40/2026")) == ""


def test_silkroad_describe_reads_the_posted_date(monkeypatch):
    monkeypatch.setattr(js, "_public_job_detail", lambda url: (BU_PAGE, {}, "text"))
    got = js.describe(dict(name="Boston University", ats="silkroad", portal="bu/external"), dict(id="1", url="https://jobs.silkroad.com/BU/External/jobs/1"))
    assert got == ("text", "2026-09-16", "exact")


def test_paycom_describe_reads_the_job_pages_date(monkeypatch):
    page = '<script type="application/ld+json">{"@type":"JobPosting","datePosted":"2026-11-05","description":"x"}</script>'
    monkeypatch.setattr(js, "http", lambda *a, **k: page.encode())
    text, posted, src = js.describe(dict(name="DoubleLine", ats="paycom", portal="p"), dict(id="1", url="https://www.paycomonline.net/j/1", desc="Listed text"))
    assert (text, posted, src) == ("Listed text", "2026-11-05", "exact")


def test_paycom_and_silkroad_undated_rows_are_retried(monkeypatch):
    assert {"paycom", "silkroad"} <= js.DETAIL_DATED_ATS
    monkeypatch.setattr(js, "describe", lambda c, j: ("text", "2026-11-05", "exact"))
    e = _row(posted="", posted_source="", company="X", id="X:1")
    js._retry_enrichment([e], dict(companies=[dict(name="X", ats="paycom")]), [])
    assert e["posted"] == "2026-11-05" and e["posted_source"] == "exact"


def test_a_challenged_host_spends_no_budget_or_attempt(monkeypatch):
    calls = []
    monkeypatch.setattr(js.time, "sleep", lambda s: None)
    monkeypatch.setattr(js, "_workday_refresh_posted", lambda c, jid, site: calls.append(jid) or ("2026-12-19", "exact"))
    monkeypatch.setattr(js, "_CHALLENGED", {"acme.wd5.myworkdayjobs.com/acme": 429})
    other = dict(WD, name="Beta", host="beta.wd1.myworkdayjobs.com", tenant="beta")
    skipped = _row()
    done = _row(id="Beta:/job/2", company="Beta", first_seen="2026-12-19")
    js._retry_enrichment([skipped, done], dict(companies=[WD, other]), [])
    assert calls == ["/job/2"] and done["posted"] == "2026-12-19" and done["posted_source"] == "exact"
    assert "enrich_attempts" not in skipped and skipped["posted_source"] == "approx"


def test_a_mirrored_workday_row_is_not_skipped_on_a_challenge(monkeypatch):
    monkeypatch.setattr(js, "_CHALLENGED", {"acme.wd5.myworkdayjobs.com/acme": 429})
    c = dict(WD, mirror={"ats": "sitemap"})
    assert js._host_refused_this_run(_row(career_link="https://jobs.acme.com/1"), c) is False
    assert js._host_refused_this_run(_row(), c) is True


def test_rows_waiting_on_a_date_keep_a_slower_retry(monkeypatch):
    monkeypatch.setattr(js.time, "sleep", lambda s: None)
    calls = []
    monkeypatch.setattr(js, "_workday_refresh_posted", lambda c, jid, site: calls.append(jid) or ("", ""))
    monkeypatch.setattr(js, "_CHALLENGED", {})
    e = _row(enrich_attempts=js.ENRICH_MAX_ATTEMPTS)
    js._retry_enrichment([e], dict(companies=[WD]), [])
    assert calls == ["/job/1"] and e["enrich_attempts"] == js.ENRICH_MAX_ATTEMPTS + 1
    assert e["enrich_next"] == (date.today() + timedelta(days=js.ENRICH_SLOW_DAYS)).isoformat()
    spent = _row(enrich_attempts=js.ENRICH_DATE_MAX_ATTEMPTS)
    js._retry_enrichment([spent], dict(companies=[WD]), [])
    assert calls == ["/job/1"]


def test_a_row_with_its_date_still_stops_after_five_tries(monkeypatch):
    calls = []
    monkeypatch.setattr(js, "describe", lambda c, j: calls.append(1) or ("", "", ""))
    e = _row(posted="2026-12-01", posted_source="exact", description_status="failed", enrich_attempts=js.ENRICH_MAX_ATTEMPTS)
    js._retry_enrichment([e], dict(companies=[WD]), [])
    assert calls == []


def test_the_fifth_try_moves_the_next_one_out(monkeypatch):
    e = _row(enrich_attempts=js.ENRICH_MAX_ATTEMPTS - 2)
    js._count_enrich_attempt(e)
    assert e["enrich_next"] == (date.today() + timedelta(days=1)).isoformat()
    js._count_enrich_attempt(e)
    assert e["enrich_next"] == (date.today() + timedelta(days=js.ENRICH_SLOW_DAYS)).isoformat()
