"""The laptop loop fills Workday boards the hosted run could not read, each laptop read once."""
import json
from datetime import datetime, timedelta, timezone

import health
import job_scout as js
import workday_local as wl

NOW = datetime(2026, 12, 3, 21, tzinfo=timezone.utc)


def _row(stamp, jobs=("1",)):
    return {"jobs": [{"id": i, "title": "Treasury Analyst"} for i in jobs], "complete": True, "err": None, "read_at": stamp}


def _setup(tmp_path, boards):
    d = tmp_path / "shards"
    d.mkdir()
    (d / "shard_0.json").write_text(json.dumps({
        "Refused": {"jobs": None, "complete": None, "err": "HTTP Error 429: Too Many Requests", "secs": 9.0},
        "OffTurn": {"jobs": None, "complete": None, "err": js.ROTATION_SKIP_ERROR, "secs": None},
        "ReadHere": {"jobs": [{"id": "new"}], "complete": True, "err": None, "secs": 1.0}}))
    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps({"generated_at": "2026-12-03T20:50:00Z", "boards": boards}))
    return d, snap


def test_fills_unread_boards_keeps_own_reads_and_uses_each_read_once(tmp_path):
    d, snap = _setup(tmp_path, {n: _row("2026-12-03T20:30:00Z") for n in ("Refused", "OffTurn", "ReadHere")})
    marker = tmp_path / "used.json"
    assert "3 new reads, 2 used" in js.merge_local_workday(snap, d, marker, now=NOW)
    merged = js.load_fetched(d, [{"name": n} for n in ("Refused", "OffTurn", "ReadHere")])
    assert merged["Refused"][2] is None and merged["OffTurn"][2] is None
    assert merged["ReadHere"][0] == [{"id": "new"}]
    assert health.merge_shards([(p.name, json.loads(p.read_text())) for p in d.glob("*.json")])[1] == []
    assert all(r["secs"] is None for r in json.loads((d / "workday_local.json").read_text()).values())
    assert "0 new reads, 0 used" in js.merge_local_workday(snap, d, marker, now=NOW)


def test_a_later_read_of_the_same_board_is_used_again(tmp_path):
    d, snap = _setup(tmp_path, {"Refused": _row("2026-12-03T20:30:00Z")})
    marker = tmp_path / "used.json"
    marker.write_text(json.dumps({"Refused": "2026-12-03T19:00:00Z"}))
    assert "1 new reads" in js.merge_local_workday(snap, d, marker, now=NOW)


def test_stale_and_missing_snapshots_change_nothing(tmp_path):
    d, snap = _setup(tmp_path, {"Refused": _row("2026-12-03T10:00:00Z")})
    assert "0 new reads" in js.merge_local_workday(snap, d, tmp_path / "u.json", now=NOW)
    assert js.merge_local_workday(tmp_path / "none.json", d, tmp_path / "u.json") == "no local Workday snapshot"
    assert not (d / "workday_local.json").exists()


def test_gzipped_snapshot_round_trips_into_the_merge(tmp_path, monkeypatch):
    d, _ = _setup(tmp_path, {})
    monkeypatch.setattr(wl, "SNAPSHOT", tmp_path / wl.FILE)
    wl.write_snapshot({"Refused": _row(wl.stamp(NOW))})
    assert list(wl.read_snapshot()) == ["Refused"]
    assert "1 used" in js.merge_local_workday(wl.SNAPSHOT, d, tmp_path / "u.json", now=NOW)


def test_snapshot_drops_old_reads():
    boards = {"A": _row("2026-12-03T20:00:00Z"), "B": _row("2026-12-03T13:00:00Z")}
    assert list(wl.prune(boards, now=NOW)) == ["A"]


def test_pinned_boards_come_back_every_few_hours():
    queue = [{"name": "Tiny"}, {"name": "Citi"}]
    pinned = [{"name": "Citi"}]
    assert wl.next_board(queue, pinned, {}, now=NOW)["name"] == "Citi" and [c["name"] for c in queue] == ["Tiny"]
    fresh = {"Citi": wl.stamp(NOW)}
    assert wl.next_board(queue, pinned, fresh, now=NOW)["name"] == "Tiny"
    assert wl.next_board(queue, pinned, fresh, now=NOW + timedelta(hours=wl.PINNED_EVERY_HOURS + 1))["name"] == "Citi"
