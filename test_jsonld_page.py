"""jsonld_page: reads every JobPosting on a careers page, and follows matching job links on the same host."""
import json

import job_scout as js


def _ld(*postings):
    return "".join(f'<script type="application/ld+json">{json.dumps(p)}</script>' for p in postings)


def test_page_postings_and_followed_links(monkeypatch):
    listing = ("<html>" + _ld({"@context": "https://schema.org", "@graph": [
        {"@type": "JobPosting", "title": "Risk Analyst", "url": "https://x.example/jobs/risk-analyst-1", "identifier": {"value": "R1"},
         "datePosted": "2026-12-01", "jobLocation": {"address": {"addressLocality": "Jackson", "addressRegion": "MS"}}},
        {"@type": "Organization", "name": "X"}]})
        + '<a href="/jobs/treasury-analyst-22">T</a><a href="https://other.example/jobs/elsewhere-1">O</a><a href="/about">A</a></html>')
    detail = _ld({"@type": "JobPosting", "title": "Treasury Analyst", "identifier": "T22", "jobLocationType": "TELECOMMUTE"})
    pages = {"https://x.example/careers": listing, "https://x.example/jobs/treasury-analyst-22": detail}
    monkeypatch.setattr(js, "http", lambda url, **k: pages[url].encode())
    jobs, complete = js.jsonld_page({"pages": ["https://x.example/careers"], "follow": r"/jobs/[a-z0-9-]{6,}"})
    assert complete
    assert [(j["id"], j["title"], j["location"], j["posted"]) for j in jobs] == [
        ("R1", "Risk Analyst", "Jackson, MS", "2026-12-01"), ("T22", "Treasury Analyst", "Remote", "")]
    assert jobs[0]["url"] == "https://x.example/jobs/risk-analyst-1"


def test_follow_cap_marks_incomplete(monkeypatch):
    links = "".join(f'<a href="/jobs/job-number-{i}">j</a>' for i in range(js.JSONLD_FOLLOW_CAP + 5))
    monkeypatch.setattr(js, "http", lambda url, **k: (links if url.endswith("/careers") else _ld({"@type": "JobPosting", "title": url[-12:]})).encode())
    jobs, complete = js.jsonld_page({"pages": ["https://x.example/careers"], "follow": r"/jobs/"})
    assert not complete and len(jobs) == js.JSONLD_FOLLOW_CAP


def test_registered_and_validated():
    import validate_config as vc
    assert js.FETCH["jsonld_page"] is js.jsonld_page
    assert vc.REQUIRED_FIELDS["jsonld_page"] == ("pages",)
