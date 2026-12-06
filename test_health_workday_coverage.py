"""Laptop fills count in health, and Workday coverage is reported across hosted and laptop reads."""
from datetime import datetime, timezone
import gzip
import json

import health

NOW = datetime(2026, 12, 4, 22, tzinfo=timezone.utc)
OK = {"jobs": [{"id": "1", "title": "Market Risk"}], "complete": True, "err": None}
REFUSED = {"jobs": None, "complete": None, "err": "HTTP 429 Too Many Requests"}


def test_workday_board_read_recently_counts_as_covered_even_when_this_run_was_refused():
    previous = {"last_success": {"Laptop": "2026-12-04T19:30:00Z", "Old": "2026-12-01T22:21:36Z"}}
    fetched = {"Hosted": OK, "Laptop": REFUSED, "Old": REFUSED, "Never": REFUSED, "Greenhouse": OK}
    result = health.build_summary([], {}, fetched, now=NOW, previous=previous,
                                  companies=list(fetched), workday=["Hosted", "Laptop", "Old", "Never"],
                                  laptop_failures={"Never": "HTTP 429 on 9 of 15 requests, board dropped"})
    assert result["counts"]["workday_boards"] == 4
    assert result["counts"]["workday_complete_recently"] == 2
    assert result["companies"]["workday_not_recent"] == [
        "Never (never; laptop: HTTP 429 on 9 of 15 requests, board dropped)", "Old (72 h)"]
    assert "Workday boards with no complete read" in health.render_markdown(result)


def test_without_a_workday_list_the_count_is_unknown_not_zero():
    result = health.build_summary([], {}, {"A": OK}, now=NOW, companies=["A"])
    assert result["counts"]["workday_complete_recently"] is None
    assert result["companies"]["workday_not_recent"] == []


def _write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


def test_cli_reads_the_laptop_fill_file_and_the_snapshot_failures(tmp_path):
    shards = tmp_path / "shards"
    (shards / "shard-0").mkdir(parents=True)
    _write(shards / "shard-0" / "shard_0.json", {"Hosted": OK})
    _write(shards / "workday_local.json", {"Filled": dict(OK, secs=None)})  # merge_local_workday's output
    config = {"companies": [{"name": n, "ats": "workday"} for n in ("Hosted", "Filled", "Stuck")]}
    _write(tmp_path / "config.json", config)
    _write(tmp_path / "queue.json", [])
    _write(tmp_path / "state.json", {})
    snap = tmp_path / "snap.json.gz"
    snap.write_bytes(gzip.compress(json.dumps({"boards": {}, "failures": {"Stuck": {"err": "bot challenge", "at": "x"}}}).encode()))
    out = tmp_path / "health.json"
    assert health.main(["--shards", str(shards), "--config", str(tmp_path / "config.json"),
                        "--queue", str(tmp_path / "queue.json"), "--state", str(tmp_path / "state.json"),
                        "--output", str(out), "--local-snapshot", str(snap), "--summary", str(tmp_path / "s.md")]) == 0
    result = json.loads(out.read_text())
    assert result["companies"]["missing"] == ["Stuck"]  # the filled board is no longer reported missing
    assert result["counts"]["companies_fetched_ok"] == 2
    assert result["counts"]["workday_complete_recently"] == 2
    assert result["companies"]["workday_not_recent"] == ["Stuck (never; laptop: bot challenge)"]


def test_unreadable_snapshot_gives_no_reasons(tmp_path):
    bad = tmp_path / "bad.gz"
    bad.write_bytes(b"\x1f\x8bnot gzip")
    assert health._laptop_failures(bad) is None
    assert health._laptop_failures(tmp_path / "missing") is None
