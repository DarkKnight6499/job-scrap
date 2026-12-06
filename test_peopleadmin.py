"""Offline shape test for the PeopleAdmin Atom feed."""
from unittest import mock

import job_scout as js

FEED = (b'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom" xmlns:pa="jobs.x.edu">'
        b'<entry><published>2026-11-10T09:02:51-05:00</published><link href="https://jobs.x.edu/postings/11"/>'
        b'<title>Senior Financial Analyst &amp; Lead</title><content>&lt;div&gt;Budget work&lt;/div&gt;</content>'
        b'<pa:city>New Brunswick</pa:city><pa:state>NJ</pa:state></entry>'
        b'<entry><link href="https://jobs.x.edu/postings/12"/><title>Treasury Analyst</title></entry></feed>')


def test_peopleadmin_rows_location_fallback_and_text():
    with mock.patch.object(js, "http", return_value=FEED):
        jobs, complete = js.peopleadmin({"host": "jobs.x.edu", "location": "New Jersey"})
    assert complete and [j["id"] for j in jobs] == ["11", "12"]
    assert jobs[0]["location"] == "New Brunswick, NJ" and jobs[0]["posted"] == "2026-11-10"
    assert jobs[0]["title"] == "Senior Financial Analyst & Lead" and jobs[0]["desc"] == "Budget work"
    assert jobs[1]["location"] == "New Jersey"
