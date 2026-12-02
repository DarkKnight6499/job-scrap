"""TalentBrew job pages (Intuit) carry no posted date, so describe() falls back to the site's gtm_firstindex meta
tag as an approximate date, keeps the search card's exact date where there is one, and undated TalentBrew rows are
retried by the enrichment pass like the other detail-dated ATSs."""
from datetime import date, timedelta

import job_scout as js

LD = ('<script type="application/ld+json">{"@type": "JobPosting", "title": "Staff Financial Risk Analyst", '
      '"description": "Own credit and market risk models."}</script>')
INTUIT = dict(name="Intuit", ats="talentbrew", host="jobs.intuit.com")
URL = "https://jobs.intuit.com/job/mountain-view/senior-credit-risk-analyst/27595/104018960224"


def page(meta=""):
    return ("<html><head>" + meta + '<meta name="site-page-timestamp" content="12/2/2026 6:07:47 AM">'
            + "</head><body>" + LD + "</body></html>").encode()


def run(monkeypatch, raw, **job):
    monkeypatch.setattr(js, "http", lambda url, **kw: raw)
    return js.describe(INTUIT, dict(id="104018960224", url=URL, title="Senior Credit Risk Analyst", **job))


def test_first_index_date_is_used_as_an_approximate_date(monkeypatch):
    text, posted, source = run(monkeypatch, page('<meta name="gtm_firstindex" content="12/1/2026">'))
    assert "credit and market risk" in text
    assert (posted, source) == ("2026-12-01", "approx")


def test_attribute_order_does_not_matter(monkeypatch):
    _, posted, _ = run(monkeypatch, page('<meta content="9/7/2026" property="gtm_firstindex"/>'))
    assert posted == "2026-09-07"


def test_json_ld_date_posted_wins_as_exact(monkeypatch):
    raw = page('<meta name="gtm_firstindex" content="12/1/2026">').replace(
        b'"JobPosting",', b'"JobPosting", "datePosted": "2026-11-20",')
    _, posted, source = run(monkeypatch, raw)
    assert (posted, source) == ("2026-11-20", "exact")


def test_search_card_date_is_kept(monkeypatch):
    _, posted, source = run(monkeypatch, page('<meta name="gtm_firstindex" content="12/1/2026">'), posted="2026-10-03")
    assert (posted, source) == ("", "")


def test_no_tag_or_a_future_or_bad_date_gives_nothing(monkeypatch):
    future = date.today() + timedelta(days=3)
    for meta in ("", f'<meta name="gtm_firstindex" content="{future.month}/{future.day}/{future.year}">',
                 '<meta name="gtm_firstindex" content="13/45/2026">'):
        assert run(monkeypatch, page(meta))[1:] == ("", "")


def test_render_timestamp_alone_is_not_a_date(monkeypatch):
    assert js._talentbrew_first_index(page().decode()) == ""


def test_undated_talentbrew_rows_are_retried_by_enrichment():
    assert "talentbrew" in js.DETAIL_DATED_ATS
