"""Author: Priyanshu Kundu. Offline tests for the Gem, HiBob and USAJOBS fetchers and RSS pubDate reading; all HTTP is mocked."""
from unittest import mock

import pytest

import job_scout as js
import validate_config as vc

# --- config ---
GEM_SLUG = "acme"
HIBOB_SLUG = "acmefin"
USAJOBS_ORG = "FD"


@pytest.fixture(autouse=True)
def no_live_http():
    with mock.patch.object(js, "http", side_effect=AssertionError("HTTP must be mocked")):
        yield


def _gem_post(jid, title, **extra):
    row = dict(id=jid, title=title, absolute_url=f"https://jobs.gem.com/{GEM_SLUG}/{jid}", content="<p>Build <b>models</b></p>",
               content_plain="Build models", first_published_at="2026-11-02T10:00:00Z", created_at="2026-10-30T10:00:00Z",
               location={"name": "New York, United States"}, location_type="in_office",
               offices=[{"location": {"name": "New York, United States"}}, {"location": {"name": "Chicago, United States"}}])
    row.update(extra)
    return row


def test_gem_parses_rows_dates_and_dedupes():
    rows = [_gem_post("a1", " Credit Analyst "), _gem_post("a1", "Credit Analyst"),
            _gem_post("b2", "Risk Analyst", location_type="remote", first_published_at=None)]
    with mock.patch.object(js, "http", return_value=rows) as h:
        jobs, complete = js.gem(dict(slug=GEM_SLUG))
    assert h.call_args.args[0] == f"https://api.gem.com/job_board/v0/{GEM_SLUG}/job_posts"
    assert complete and [j["id"] for j in jobs] == ["a1", "b2"]
    assert jobs[0]["title"] == "Credit Analyst" and jobs[0]["posted"] == "2026-11-02"
    assert jobs[0]["location"] == "New York, United States | Chicago, United States" and jobs[0]["desc"] == "Build models"
    assert jobs[1]["posted"] == "2026-10-30" and jobs[1]["location"].endswith("| Remote")


def test_gem_non_list_answer_is_empty():
    with mock.patch.object(js, "http", return_value={"message": "Forbidden"}):
        assert js.gem(dict(slug=GEM_SLUG)) == ([], True)


def test_gem_describe_reads_the_posting_route():
    with mock.patch.object(js, "http", return_value=_gem_post("a1", "Credit Analyst")) as h:
        text, posted, src = js.describe(dict(ats="gem", slug=GEM_SLUG, name="Acme"), dict(id="a1"))
    assert h.call_args.args[0].endswith("/job_posts/a1") and text == "Build models" and (posted, src) == ("", "")


def _hibob_ad(jid, title, **extra):
    row = dict(id=jid, title=title, site="NY", country="United States", description="<p>About us</p>",
               responsibilities="<ul><li>Model credit</li></ul>", requirements="CFA preferred", benefits="",
               publishedAt="2026-11-16T17:03:35.802041Z", workspaceTypeId="hybrid",
               postingLocations=[{"city": "New York", "region": "NY", "country": "United States", "name": "NY"}],
               payTransparencySalaryCurrency="USD", payTransparencyMinSalary=120000, payTransparencyMaxSalary=150000,
               payTransparencySalaryPayPeriod="year")
    row.update(extra)
    return row


def test_hibob_sends_company_header_and_parses_ads():
    d = {"jobAdDetails": [_hibob_ad("u1", "Credit Analyst"), _hibob_ad("u1", "dup"),
                          _hibob_ad("u2", "Partnerships Manager", site="Remote NY", postingLocations=[],
                                    payTransparencyMinSalary=None, payTransparencyMaxSalary=None)]}
    with mock.patch.object(js, "http", return_value=d) as h:
        jobs, complete = js.hibob(dict(slug=HIBOB_SLUG))
    assert h.call_args.args[0] == f"https://{HIBOB_SLUG}.careers.hibob.com/api/job-ad"
    assert h.call_args.kwargs["headers"] == {"companyIdentifier": HIBOB_SLUG}
    assert complete and [j["id"] for j in jobs] == ["u1", "u2"]
    assert jobs[0]["location"] == "New York, NY, United States" and jobs[0]["posted"] == "2026-11-16"
    assert "Model credit" in jobs[0]["desc"] and "Compensation: USD" in jobs[0]["desc"]
    assert jobs[0]["url"] == f"https://{HIBOB_SLUG}.careers.hibob.com/jobs/u1"
    assert jobs[1]["location"] == "Remote NY, United States | Remote" and "Compensation" not in jobs[1]["desc"]


def test_hibob_describe_picks_the_ad_from_the_list():
    d = {"jobAdDetails": [_hibob_ad("u1", "Credit Analyst"), _hibob_ad("u2", "Other", requirements="Other text")]}
    with mock.patch.object(js, "http", return_value=d):
        text, _, _ = js.describe(dict(ats="hibob", slug=HIBOB_SLUG, name="Acme"), dict(id="u2"))
    assert "Other text" in text and "CFA preferred" not in text


def _usajobs_item(jid, title):
    return {"MatchedObjectId": jid, "MatchedObjectDescriptor": {
        "PositionID": f"P-{jid}", "PositionTitle": title, "PositionURI": f"https://www.usajobs.gov:443/GetJob/ViewDetails/{jid}",
        "PositionLocationDisplay": "Washington, District of Columbia", "PublicationStartDate": "2026-12-01T00:00:00.0000",
        "QualificationSummary": "Specialized experience in bank examination.",
        "UserArea": {"Details": {"JobSummary": "Join the FDIC.", "MajorDuties": ["Review capital", "Assess liquidity"]}}}}


def test_usajobs_without_credentials_raises_and_sends_nothing(monkeypatch):
    monkeypatch.delenv(js.USAJOBS_KEY_ENV, raising=False)
    monkeypatch.setenv(js.USAJOBS_EMAIL_ENV, "someone@example.com")
    with pytest.raises(RuntimeError):
        js.usajobs(dict(organization=USAJOBS_ORG))


def test_usajobs_pages_until_the_stated_total(monkeypatch):
    monkeypatch.setenv(js.USAJOBS_KEY_ENV, "k")
    monkeypatch.setenv(js.USAJOBS_EMAIL_ENV, "someone@example.com")
    pages = [{"SearchResult": {"SearchResultCountAll": 3, "SearchResultItems": [_usajobs_item("1", "Financial Analyst"), _usajobs_item("2", "Bank Examiner")]}},
             {"SearchResult": {"SearchResultCountAll": 3, "SearchResultItems": [_usajobs_item("3", "Economist")]}}]
    with mock.patch.object(js, "http", side_effect=pages) as h:
        jobs, complete = js.usajobs(dict(organization=USAJOBS_ORG, keyword="risk"))
    first = h.call_args_list[0]
    assert "Organization=FD" in first.args[0] and "Keyword=risk" in first.args[0] and "Page=1" in first.args[0]
    assert first.kwargs["headers"]["Authorization-Key"] == "k" and first.kwargs["headers"]["User-Agent"] == "someone@example.com"
    assert "Page=2" in h.call_args_list[1].args[0]
    assert complete and [j["id"] for j in jobs] == ["1", "2", "3"]
    assert jobs[0]["posted"] == "2026-12-01" and "Assess liquidity" in jobs[0]["desc"] and "bank examination" in jobs[0]["desc"]


def test_usajobs_page_cap_marks_incomplete(monkeypatch):
    monkeypatch.setenv(js.USAJOBS_KEY_ENV, "k")
    monkeypatch.setenv(js.USAJOBS_EMAIL_ENV, "someone@example.com")
    page = {"SearchResult": {"SearchResultCountAll": 99, "SearchResultItems": [_usajobs_item("1", "Financial Analyst")]}}
    with mock.patch.object(js, "http", return_value=page):
        assert js.usajobs(dict(organization=USAJOBS_ORG, max_pages=1))[1] is False


RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>Jobs</title>
<pubDate>Sat, 12 Dec 2026 16:36:38 EST</pubDate><lastBuildDate>Sat, 12 Dec 2026 16:36:38 EST</lastBuildDate>
<item><title>Pricing Analyst - Radnor, PA</title><link>http://portal.brightmove.com/jb.do?reqGK=1</link><guid>g1</guid>
<description>Text one</description><pubDate>Thu, 22 Oct 2026 00:00:00 EDT</pubDate></item>
<item><title>Stamped Role</title><link>http://portal.brightmove.com/jb.do?reqGK=2</link><guid>g2</guid>
<description>Text two</description><pubDate>Sat, 12 Dec 2026 16:36:38 EST</pubDate></item>
<item><title>Bad Date</title><link>http://portal.brightmove.com/jb.do?reqGK=3</link><guid>g3</guid><pubDate>soon</pubDate></item>
</channel></rss>"""


def test_rss_pubdate_is_read_only_when_asked_and_never_from_the_build_stamp():
    with mock.patch.object(js, "http", return_value=RSS):
        dated, complete = js.sitemap(dict(sitemap="https://x/JobRSS.do", rss_posted=True))
        plain, _ = js.sitemap(dict(sitemap="https://x/JobRSS.do"))
    assert complete and [j["posted"] for j in dated] == ["2026-10-22", "", ""]
    assert [j["posted"] for j in plain] == ["", "", ""] and dated[0]["desc"] == "Text one"


def test_new_ats_are_registered_with_required_fields():
    assert (js.FETCH["gem"], js.FETCH["hibob"], js.FETCH["usajobs"]) == (js.gem, js.hibob, js.usajobs)
    assert vc.REQUIRED_FIELDS["gem"] == ("slug",) and vc.REQUIRED_FIELDS["hibob"] == ("slug",)
    assert vc.REQUIRED_FIELDS["usajobs"] == ("organization",)


def test_paycor_and_usajobs_boards_are_keyed_by_their_own_id():
    assert vc.endpoints(dict(ats="paycor", client_id="a")) != vc.endpoints(dict(ats="paycor", client_id="b"))
    assert vc.endpoints(dict(ats="usajobs", organization="FD")) != vc.endpoints(dict(ats="usajobs", organization="SE"))
