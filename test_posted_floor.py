"""Workday rows listed only as "Posted 30+ Days Ago" read as old, not as new on the day they were found."""
from datetime import date

import job_scout


def test_thirty_plus_is_a_bound_not_a_date():
    assert job_scout._workday_floor("Posted 30+ Days Ago") and not job_scout._workday_floor("Posted 3 Days Ago")
    row = {"posted": "", "first_seen": "2026-12-12", "posted_floor_on": "2026-12-12"}
    assert job_scout.floor_date(row) == "2026-11-11"
    assert job_scout.posted_label(row) == "30+ days ago"
    assert job_scout.floor_date(dict(row, posted="2026-10-01")) == ""
    assert job_scout.posted_label({"posted": "", "first_seen": date.today().isoformat()}).startswith("seen ")


def test_listing_marks_the_queued_row():
    queue = [{"company": "Acme", "id": "Acme:/j1", "posted": "", "first_seen": "2026-12-12"}]
    job_scout._update_liveness("Acme", [{"id": "/j1", "posted": "", "posted_floor": True}], True, queue, {}, {"ats": "workday"})
    assert queue[0]["posted_floor_on"] == date.today().isoformat() and queue[0]["posted"] == ""
