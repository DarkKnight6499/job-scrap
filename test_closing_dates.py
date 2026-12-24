"""Closing dates from the employer's structured data, and no posting date in the future."""
from datetime import date, timedelta

import job_scout


def test_future_posted_date_is_blank():
    later = (date.today() + timedelta(days=60)).isoformat()
    assert job_scout.sane_posted(later) == ""
    assert job_scout.sane_posted(date.today().isoformat()) == date.today().isoformat()
    queue = [{"posted": later, "posted_source": "exact"}, {"posted": "2026-10-01", "posted_source": "exact"}]
    assert job_scout._drop_future_dates(queue) == 1
    assert queue[0] == {"posted": "", "posted_source": ""} and queue[1]["posted"] == "2026-10-01"


def test_neogov_describe_reads_closing_date(monkeypatch):
    page = ('<script type="application/ld+json">{"@type":"JobPosting","description":"d",'
            '"datePosted":"2026-11-24","validThrough" : "2026-12-22"}</script>')
    monkeypatch.setattr(job_scout, "http", lambda *a, **k: page.encode())
    job = {"id": "1", "url": "https://www.governmentjobs.com/careers/x/jobs/1/a"}
    assert job_scout.describe({"ats": "neogov", "name": "X"}, job)[1:] == ("2026-11-24", "exact")
    assert job["closes"] == "2026-12-22"


def test_greenhouse_list_carries_application_deadline(monkeypatch):
    monkeypatch.setattr(job_scout, "http", lambda *a, **k: {"jobs": [
        {"id": 1, "title": "A", "absolute_url": "u", "first_published": "2026-10-01T00:00:00-04:00",
         "application_deadline": "2026-10-30T23:59:00-04:00"}]})
    assert job_scout.greenhouse({"slug": "x"})[0][0]["closes"] == "2026-10-30"
