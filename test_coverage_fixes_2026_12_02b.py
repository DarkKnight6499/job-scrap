"""Marshall Wace's graduate and North America intern boards, title search for the two largest Workday boards,
and a log line when a Greenhouse board comes back empty."""
import json
from pathlib import Path

import job_scout as js

CFG = json.loads((Path(__file__).parent / "data" / "config.json").read_text(encoding="utf-8"))
BY_NAME = {c["name"]: c for c in CFG["companies"]}


def test_marshall_wace_extra_boards_are_configured():
    assert BY_NAME["Marshall Wace Graduate Programmes"] == {
        "name": "Marshall Wace Graduate Programmes", "ats": "greenhouse", "slug": "mw-tech-grad"}
    assert BY_NAME["Marshall Wace North America Internships"] == {
        "name": "Marshall Wace North America Internships", "ats": "greenhouse", "slug": "mwnaintern"}


def test_largest_workday_boards_use_title_search_not_whole_reads():
    # Lowe's (about 21,000 postings) and Accenture (about 13,000) cost over 1,700 page requests an hour read whole.
    for name in ("Lowe's", "Accenture"):
        assert BY_NAME[name]["ats"] == "workday"
        assert BY_NAME[name]["board_read_max"] == 2000


def test_empty_greenhouse_board_logs_the_api_total(monkeypatch, capsys):
    monkeypatch.setattr(js, "http", lambda url, **kw: {"jobs": [], "meta": {"total": 6}})
    jobs, complete = js.greenhouse({"name": "Trumid", "ats": "greenhouse", "slug": "trumid"})
    assert jobs == [] and complete is True
    assert "Trumid (greenhouse trumid): 0 jobs returned, API total 6" in capsys.readouterr().err


def test_nonempty_greenhouse_board_logs_nothing(monkeypatch, capsys):
    row = {"id": 1, "title": "Market Risk Analyst", "location": {"name": "New York"},
           "absolute_url": "https://job-boards.greenhouse.io/x/jobs/1", "first_published": "2026-12-01T00:00:00Z"}
    monkeypatch.setattr(js, "http", lambda url, **kw: {"jobs": [row], "meta": {"total": 1}})
    jobs, _ = js.greenhouse({"name": "X", "ats": "greenhouse", "slug": "x"})
    assert [j["title"] for j in jobs] == ["Market Risk Analyst"]
    assert capsys.readouterr().err == ""
