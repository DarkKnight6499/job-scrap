"""Future and non-ISO posted dates are healed, and rows of incomplete boards unseen for weeks are asked about."""
import urllib.error
from datetime import date

import job_scout as js


def test_future_and_text_dates_are_healed():
    future = dict(id="Deloitte:378273", posted="2027-02-23", posted_source="exact", first_seen="2026-12-10")
    text = dict(id="PenFed Credit Union:11685", posted="Nov 07, 20", posted_source="exact", first_seen="2026-11-08")
    fine = dict(id="X:1", posted="2026-12-18", posted_source="exact", first_seen="2026-12-18")
    assert js.heal_posted(future, "2026-12-19") == 1 and future["posted"] == "" and future["posted_source"] == ""
    assert future["posted_dropped"] == "2027-02-23"
    assert js.heal_posted(text, "2026-12-19") == 1 and text["posted"] == "2026-11-07"
    assert js.heal_posted(fine, "2026-12-19") == 0 and fine["posted"] == "2026-12-18"


def _row(i, seen):
    return dict(id=f"Amazon:{i}", company="Amazon", role="Treasury Analyst", link=f"https://www.amazon.jobs/en/jobs/{i}",
                last_seen_live=seen, first_seen="2026-10-01", state="new", closed_on=None, miss_count=0)


def test_incomplete_board_rows_unseen_for_weeks_are_asked_and_closed_only_on_404(monkeypatch):
    monkeypatch.setattr(js, "_liveness_started", [])
    gone, live, recent, broken = _row("1", "2026-11-20"), _row("2", "2026-11-25"), _row("3", "2026-12-15"), _row("4", "2026-11-01")

    def fake(url, **k):
        if url.endswith("/1"):
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        if url.endswith("/4"):
            raise urllib.error.HTTPError(url, 503, "Service Unavailable", {}, None)
        return b"<html>job</html>"
    monkeypatch.setattr(js, "http", fake)
    counts = {"closed": 0}
    js._probe_unseen({"name": "Amazon", "ats": "amazon"}, [gone, live, recent, broken], counts, now=date(2026, 12, 19))
    assert gone["closed_on"] == "2026-12-19" and gone["closed_reason"] == "removed" and counts["closed"] == 1
    assert live["closed_on"] is None and live["last_seen_live"] == "2026-12-19"
    assert recent["closed_on"] is None and recent["last_seen_live"] == "2026-12-15"  # not asked yet
    assert broken["closed_on"] is None  # an error is not proof


def test_update_liveness_probes_only_on_incomplete_boards_that_can_answer(monkeypatch):
    asked = []
    monkeypatch.setattr(js, "_probe_unseen", lambda c, missing, counts: asked.append(c["ats"]))
    row = _row("9", "2026-11-01")
    for ats in ("amazon", "greenhouse"):
        js._update_liveness("Amazon", [{"id": "other"}], False, [dict(row)], {"closed": 0, "reopened": 0}, {"name": "Amazon", "ats": ats})
    assert asked == ["amazon"]
