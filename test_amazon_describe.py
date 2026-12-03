"""Queued Amazon rows carry no description, so describe() looks the job up on search.json by its id."""
import job_scout as js

ROW = {"id_icims": "10604830", "title": "Senior Treasury Dealer", "description": "<p>Run FX and money market execution.</p>",
       "basic_qualifications": "- 5+ years of treasury experience", "preferred_qualifications": "- CFA"}


def test_amazon_describe_finds_the_job_by_id(monkeypatch):
    calls = []
    monkeypatch.setattr(js, "http", lambda url, **kw: calls.append(url) or {"jobs": [dict(ROW, id_icims="999"), ROW]})
    text, posted, source = js.describe({"name": "Amazon", "ats": "amazon"}, {"id": "10604830", "url": "https://www.amazon.jobs/en/jobs/10604830"})
    assert "money market execution" in text and "5+ years of treasury" in text and "CFA" in text
    assert (posted, source) == ("", "") and "base_query=10604830" in calls[0]


def test_amazon_describe_returns_empty_when_the_id_is_gone(monkeypatch):
    monkeypatch.setattr(js, "http", lambda url, **kw: {"jobs": [dict(ROW, id_icims="999")]})
    assert js.describe({"name": "Amazon", "ats": "amazon"}, {"id": "10604830"})[0] == ""
