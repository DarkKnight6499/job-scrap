"""fantastic_feed.py: the Fantastic.jobs career-site feed for the Not covered employers, and its merge (2026-12-19)."""
import json
import urllib.parse
from datetime import date

import fantastic_feed as ff
import job_scout as js

JOB = {"id": 123, "title": "Senior Market Risk Analyst", "organization": "Acme Capital", "url": "https://acme.example/jobs/1",
       "date_posted": "2026-12-18T10:00:00", "locations_normalized": ["New York, New York, United States"],
       "source": "greenhouse", "source_type": "ats"}


def test_request_asks_for_named_employers_in_the_us():
    url = ff.request_url(["Acme Capital", "Beta Partners"], limit=50)
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert url.startswith("https://data.fantastic.jobs/v1/active-ats?")
    assert q["organization"] == ["Acme Capital,Beta Partners"] and q["location"] == ["United States"]
    assert q["time_frame"] == ["7d"] and q["limit"] == ["50"]


def test_groups_cover_every_name_once():
    names = [f"Firm {i}" for i in range(95)]
    parts = ff.groups(names, 40)
    assert [len(p) for p in parts] == [40, 40, 15] and sum(parts, []) == names


def test_names_with_commas_are_skipped():
    ok, skipped = ff.employers()
    assert all("," not in n for n in ok) and all("," in n for n in skipped)


def test_to_row():
    r = ff.to_row(JOB, "2026-12-19")
    assert r["id"] == "fantastic-123" and r["company"] == "Acme Capital" and r["posted"] == "2026-12-18"
    assert r["location"].startswith("New York") and r["ats"] == "greenhouse"


def test_no_key_does_nothing(monkeypatch, capsys):
    monkeypatch.delenv(ff.KEY_ENV, raising=False)
    monkeypatch.setattr(ff, "fetch", lambda *a, **k: (_ for _ in ()).throw(AssertionError("called the API")))
    assert ff.main([]) == 0
    assert "no FANTASTIC_JOBS_API_KEY" in capsys.readouterr().out


def test_run_writes_new_rows_and_advances_the_group(monkeypatch, tmp_path):
    monkeypatch.setenv(ff.KEY_ENV, "k")
    monkeypatch.setattr(ff, "JOBS_OUT", tmp_path / "fantastic_jobs.json")
    monkeypatch.setattr(ff, "STATE", tmp_path / "fantastic_state.json")
    monkeypatch.setattr(ff, "QUEUE", tmp_path / "queue.json")
    (tmp_path / "queue.json").write_text("[]", encoding="utf-8")
    calls = []
    monkeypatch.setattr(ff, "fetch", lambda key, url, timeout=60: calls.append(url) or [JOB])
    assert ff.main(["--batches", "2"]) == 0
    rows = json.loads((tmp_path / "fantastic_jobs.json").read_text(encoding="utf-8"))
    state = json.loads((tmp_path / "fantastic_state.json").read_text(encoding="utf-8"))
    assert len(calls) == 2 and len(rows) == 1 and rows[0]["company"] == "Acme Capital"
    assert state["next_group"] == 2 and state["jobs_used"] == 2


def test_run_skips_a_role_already_queued(monkeypatch, tmp_path):
    monkeypatch.setenv(ff.KEY_ENV, "k")
    monkeypatch.setattr(ff, "JOBS_OUT", tmp_path / "fantastic_jobs.json")
    monkeypatch.setattr(ff, "STATE", tmp_path / "fantastic_state.json")
    monkeypatch.setattr(ff, "QUEUE", tmp_path / "queue.json")
    (tmp_path / "queue.json").write_text(json.dumps([{"company": "Acme Capital LLC", "role": "Sr. Market Risk Analyst",
                                                      "link": "x", "state": "applied"}]), encoding="utf-8")
    monkeypatch.setattr(ff, "fetch", lambda key, url, timeout=60: [JOB])
    assert ff.main(["--batches", "1"]) == 0
    assert json.loads((tmp_path / "fantastic_jobs.json").read_text(encoding="utf-8")) == []


def test_merge_fantastic_queues_a_lead(monkeypatch, tmp_path):
    monkeypatch.setattr(js, "HOME", tmp_path)
    row = ff.to_row(JOB, date.today().isoformat())
    row["posted"] = date.today().isoformat()
    (tmp_path / "fantastic_jobs.json").write_text(json.dumps([row]), encoding="utf-8")
    queue, counts = [], {}
    js._merge_fantastic(queue, {"companies": [], "filters": {}}, counts)
    assert counts["fantastic_added"] == 1 and queue[0]["source"] == js.FANTASTIC_SOURCE
    assert js._is_lead(queue[0]) and js.platform_of(queue[0], {}) == "Fantastic.jobs"
