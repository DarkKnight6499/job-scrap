"""The laptop loop also reads iCIMS, Jibe and Rippling boards, which refuse the runner, and the run uses those reads."""
import json
from datetime import datetime, timedelta, timezone

import job_scout as js
import workday_local as wl

NOW = datetime(2026, 12, 19, 14, tzinfo=timezone.utc)


def test_extra_boards_come_after_pinned_and_before_the_pass():
    pinned = [{"name": "Citi", "ats": "workday"}]
    extra = [{"name": "Stifel", "ats": "icims"}, {"name": "Aon", "ats": "jibe"}]
    queue = [{"name": "Tiny", "ats": "workday"}]
    recent = wl.stamp(NOW - timedelta(hours=1))
    assert wl.next_board(queue, pinned, {"Citi": recent}, now=NOW, extra=extra)["name"] == "Aon"  # never read: name order
    times = {"Citi": recent, "Aon": recent, "Stifel": wl.stamp(NOW - timedelta(hours=wl.EXTRA_EVERY_HOURS + 1))}
    assert wl.next_board(queue, pinned, times, now=NOW, extra=extra)["name"] == "Stifel"
    times["Stifel"] = recent
    assert wl.next_board(queue, pinned, times, now=NOW, extra=extra)["name"] == "Tiny"
    assert wl.next_board([{"name": "X"}], pinned, {}, now=NOW, extra=extra)["name"] == "Citi"  # pinned still lead


def test_extra_boards_are_read_within_the_snapshot_keep_window():
    assert wl.EXTRA_EVERY_HOURS < wl.KEEP_HOURS == js.LOCAL_WORKDAY_MAX_AGE_HOURS
    assert set(js.LOCAL_EXTRA_ATS) == {"icims", "jibe", "rippling"}


def test_run_fills_an_icims_board_the_runner_could_not_read(tmp_path):
    d = tmp_path / "shards"
    d.mkdir()
    (d / "shard_0.json").write_text(json.dumps({"Stifel": {"jobs": None, "complete": None, "secs": 40.0,
                                                           "err": "HTTP Error 504: Gateway Time-out"}}))
    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps({"boards": {"Stifel": {"jobs": [{"id": "77", "title": "Market Risk Analyst"}],
                                                      "complete": True, "err": None, "read_at": "2026-12-19T13:30:00Z"}}}))
    assert "1 used" in js.merge_local_workday(snap, d, tmp_path / "u.json", now=NOW)
    jobs, complete, err = js.load_fetched(d, [{"name": "Stifel"}])["Stifel"]
    assert err is None and complete and jobs[0]["id"] == "77"


def test_describe_uses_the_laptop_read_before_asking_the_host(tmp_path, monkeypatch):
    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps({"boards": {"Stifel": {"jobs": [], "complete": True, "err": None, "read_at": "x",
                                                      "details": {"77": {"text": "Model risk role", "posted": "2026-12-18",
                                                                         "posted_source": "exact"}}}}}))
    monkeypatch.setenv("JOB_SCOUT_WORKDAY_SNAPSHOT", str(snap))
    monkeypatch.setattr(js, "http", lambda *a, **k: (_ for _ in ()).throw(AssertionError("asked the host")))
    c = {"name": "Stifel", "ats": "icims", "hosts": ["careers-stifel.icims.com"]}
    assert js.describe(c, {"id": "77", "url": "https://careers-stifel.icims.com/jobs/77/x/job"}) == ("Model risk role", "2026-12-18", "exact")
