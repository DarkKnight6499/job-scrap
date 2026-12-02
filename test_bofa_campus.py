"""Offline shape test for the Bank of America campus fetcher."""
from unittest import mock

import job_scout as js

ROW = {"jobRequisitionId": "15338", "postingTitle": "2027 Debt Capital Markets Internship", "city": "New York", "state": "NY",
       "country": "United States", "postedDate": "12/01/2026", "jcrURL": "/en-us/students/job-detail/15338/x",
       "jobDescriptionExternal": "<p>Do <b>deals</b></p>"}


def test_bofa_campus_maps_rows_and_stops_at_total():
    sent = []

    def fake(url, **kw):
        sent.append(url)
        return {"jobsList": [ROW, dict(ROW), {"jobRequisitionId": "9", "postingTitle": ""}], "totalMatches": 3}
    with mock.patch.object(js, "http", fake):
        jobs, complete = js.bofa_campus({})
    assert complete and len(jobs) == 1 and len(sent) == 1
    j = jobs[0]
    assert j["id"] == "15338" and j["posted"] == "2026-12-01" and j["location"] == "New York, NY, United States"
    assert j["url"].endswith("/en-us/students/job-detail/15338/x") and "deals" in j["desc"]
