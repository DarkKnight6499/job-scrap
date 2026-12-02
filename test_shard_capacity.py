"""Shard capacity fix (2026-12-02): two fetch pools, least-recently-read queue order, no timing for cut-off boards,
20 shards in the workflow, and health's failed-by-cause counts. Offline only."""
from datetime import datetime, timezone
import re
import threading
import time

import health
import job_scout as js


def _co(name, ats="greenhouse"):
    return {"name": name, "ats": ats}


def test_queue_puts_never_read_then_oldest_first():
    cos = [_co("Fresh"), _co("Old"), _co("Never"), _co("Older")]
    last = {"Fresh": "2026-12-02T17:00:00Z", "Old": "2026-12-02T10:00:00Z", "Older": "2026-12-01T09:00:00Z"}
    assert [c["name"] for c in js._fetch_order(cos, last)] == ["Never", "Older", "Old", "Fresh"]
    assert [c["name"] for c in js._fetch_order(cos)] == ["Fresh", "Old", "Never", "Older"]  # no history: order kept


def test_workday_boards_run_at_most_workday_workers_at_once(monkeypatch):
    running, peak, lock = {"wd": 0}, {"wd": 0}, threading.Lock()

    def fake(c):
        if c["ats"] == "workday":
            with lock:
                running["wd"] += 1
                peak["wd"] = max(peak["wd"], running["wd"])
            time.sleep(0.02)
            with lock:
                running["wd"] -= 1
        return c["name"], [], True, None, 0.02
    monkeypatch.setattr(js, "_timed_fetch", fake)
    cos = [_co(f"W{i}", "workday") for i in range(12)] + [_co(f"G{i}") for i in range(12)]
    fetched, secs = js.fetch_all(cos, budget=10)
    assert len(fetched) == 24 and all(v == ([], True, None) for v in fetched.values())
    assert peak["wd"] <= js.WORKDAY_WORKERS


def test_boards_cut_off_get_the_budget_error_and_no_timing(monkeypatch):
    def fake(c):
        if c["name"] == "Slow":
            time.sleep(1.0)
        return c["name"], [], True, None, 0.0
    monkeypatch.setattr(js, "_timed_fetch", fake)
    fetched, secs = js.fetch_all([_co("Slow"), _co("Quick")], budget=0.3)
    assert fetched["Slow"] == (None, None, "fetch exceeded the 0.3s shard budget after running most of it")
    assert secs["Slow"] is None and fetched["Quick"] == ([], True, None)
    assert health._failure_cause(fetched["Slow"][2]) == "shard_budget"


def test_cut_off_boards_do_not_change_stored_times(tmp_path):
    (tmp_path / "shards").mkdir()
    (tmp_path / "shards" / "shard_0.json").write_text('{"A": {"secs": null}, "B": {"secs": 10}}', encoding="utf-8")
    times = tmp_path / "times.json"
    times.write_text('{"A": 50, "B": 30}', encoding="utf-8")
    js.update_fetch_times(tmp_path / "shards", times)
    import json
    assert json.loads(times.read_text(encoding="utf-8")) == {"A": 50, "B": 20.0}


def test_workflow_matrix_matches_the_shard_count():
    wf = open(".github/workflows/scout.yml", encoding="utf-8").read()
    shards = re.search(r"shard: \[([\d, ]+)\]", wf).group(1).split(",")
    total = int(re.search(r"--fetch-shard \$\{\{ matrix\.shard \}\}/(\d+)", wf).group(1))
    assert [int(x) for x in shards] == list(range(total)) and total == 20


def test_health_counts_failures_by_cause():
    fetched = {
        "Cut": {"jobs": None, "complete": None, "err": "fetch exceeded the 720s shard budget"},
        "Limited": {"jobs": None, "complete": None, "err": "HTTP Error 429: Too Many Requests"},
        "Broken": {"jobs": None, "complete": None, "err": "HTTP Error 404: Not Found"},
        "Fine": {"jobs": [], "complete": True, "err": None},
    }
    out = health.build_summary([], {}, fetched, now=datetime(2026, 12, 2, 18, tzinfo=timezone.utc),
                               companies=list(fetched))
    c = out["counts"]
    assert (c["failed_fetches"], c["failed_shard_budget"], c["failed_rate_limited"], c["failed_other"]) == (3, 1, 1, 1)
    md = health.render_markdown(out)
    assert "| Failed: cut off by the shard time budget | 1 |" in md and "| Failed: rate limited (HTTP 429) | 1 |" in md


def test_slow_boards_go_to_the_back():
    cos = [_co("Slow"), _co("Never"), _co("Old")]
    last = {"Old": "2026-12-02T10:00:00Z"}
    assert [c["name"] for c in js._fetch_order(cos, last, ["Slow"])] == ["Never", "Old", "Slow"]


def test_only_a_board_that_ran_most_of_the_budget_is_marked_slow(monkeypatch):
    def fake(c):
        time.sleep(1.0)
        return c["name"], [], True, None, 1.0
    monkeypatch.setattr(js, "_timed_fetch", fake)
    monkeypatch.setattr(js, "FETCH_WORKERS", 1)
    fetched, _ = js.fetch_all([_co("Hog"), _co("Queued")], budget=0.4)
    assert fetched["Hog"][2].endswith("after running most of it")
    assert fetched["Queued"][2] == "fetch exceeded the 0.4s shard budget"
    assert health._failure_cause(fetched["Hog"][2]) == "shard_budget"


def test_health_keeps_a_slow_board_until_it_fetches():
    now = datetime(2026, 12, 2, 20, tzinfo=timezone.utc)
    rows = {
        "NewSlow": {"jobs": None, "complete": None, "err": "fetch exceeded the 720s shard budget after running most of it"},
        "StillSlow": {"jobs": None, "complete": None, "err": "fetch exceeded the 720s shard budget"},
        "Recovered": {"jobs": [], "complete": True, "err": None},
    }
    out = health.build_summary([], {}, rows, now=now, companies=list(rows),
                               previous={"slow_boards": ["StillSlow", "Recovered", "Removed"]})
    assert out["slow_boards"] == ["NewSlow", "StillSlow"]

