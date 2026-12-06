"""A board Cloudflare challenges partway through is retried and rested on, and never replaces a recent complete read."""
import gzip
import json
from datetime import datetime, timezone

import workday_local as wl

NOW = datetime(2026, 12, 4, 22, tzinfo=timezone.utc)


def test_only_a_fresh_incomplete_read_with_a_challenge_is_cut_short():
    assert wl.cut_short(False, None, False, {"host": 429})
    assert not wl.cut_short(True, None, False, {"host": 429})  # a reused listing is incomplete on purpose
    assert not wl.cut_short(False, None, True, {"host": 429})
    assert not wl.cut_short(False, None, False, {})
    assert not wl.cut_short(False, "HTTP 429 on 9 of 15 requests, board dropped", None, {"host": 429})


def test_cut_short_counts_as_a_refusal_for_retries_and_rests():
    retries, tries = {}, {}
    assert wl.schedule_retry(retries, tries, {"name": "PNC Bank"}, wl.CUT_SHORT, set(), now=NOW) == 1
    g = wl.BoardGuard()
    assert not g.finish(wl.CUT_SHORT) and g.finish(wl.CUT_SHORT)


def test_a_recent_complete_read_survives_a_cut_short_one():
    old = {"jobs": [{"id": "1"}] * 3, "complete": True, "err": None, "read_at": "2026-12-04T19:00:00Z"}
    assert wl.keep_entry(old, [{"id": "1"}], True, now=NOW) is old
    assert wl.keep_entry(dict(old, read_at="2026-12-04T15:00:00Z"), [], True, now=NOW) is None  # past KEEP_HOURS
    assert wl.keep_entry(dict(old, complete=False), [], True, now=NOW) is None
    assert wl.keep_entry(old, [], False, now=NOW) is None  # a normal read always replaces
    assert wl.keep_entry(None, [], True, now=NOW) is None


def test_failures_are_kept_a_day_and_cleared_by_a_complete_read():
    failures = {"Old": {"err": "x", "at": "2026-12-03T20:00:00Z"}, "Bad": "not a dict"}
    wl.note_failure(failures, "Truist", wl.CUT_SHORT, now=NOW)
    assert set(failures) == {"Truist"} and failures["Truist"]["at"] == "2026-12-04T22:00:00Z"
    wl.note_failure(failures, "Truist", None, now=NOW)
    assert failures == {}


def test_snapshot_carries_failures_and_reads_them_back(tmp_path, monkeypatch):
    monkeypatch.setattr(wl, "SNAPSHOT", tmp_path / "snap.json.gz")
    wl.write_snapshot({"A": {"jobs": [], "complete": True, "err": None, "read_at": "x"}}, {"B": {"err": "e", "at": "y"}})
    body = json.loads(gzip.decompress((tmp_path / "snap.json.gz").read_bytes()))
    assert set(body) == {"generated_at", "boards", "failures"}
    assert wl.read_snapshot() == body["boards"] and wl.read_snapshot("failures") == {"B": {"err": "e", "at": "y"}}
