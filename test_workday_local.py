"""The laptop loop fills Workday boards the hosted run could not read, each laptop read once."""
import json
import subprocess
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


def test_a_mostly_refused_board_is_dropped():
    g = wl.BoardGuard()
    for _ in range(wl.REFUSED_MIN):
        g.request()
        g.refusal()
    try:
        g.request()
    except wl.Refused:
        pass
    else:
        raise AssertionError("not dropped")
    assert g.dropped


def test_a_healthy_board_with_a_few_refusals_is_kept():
    g = wl.BoardGuard()
    for i in range(100):
        g.request()
        if i % 5 == 0:
            g.refusal()
    assert not g.dropped


def test_rest_only_after_two_refused_boards_in_a_row():
    g = wl.BoardGuard()
    err = "HTTP Error 429: Too Many Requests"
    assert not g.finish(err) and not g.finish(None) and not g.finish(err)
    assert g.finish(err) and not g.finish(err)


def test_laptop_only_run_marks_every_board_unread_then_fills_the_read_ones(tmp_path):
    names = [{"name": "WdA"}, {"name": "Gh"}]
    js.write_skip_shards(tmp_path / "shards", names)
    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps({"boards": {"WdA": _row("2026-12-03T20:30:00Z")}}))
    js.merge_local_workday(snap, tmp_path / "shards", tmp_path / "u.json", now=NOW)
    merged = js.load_fetched(tmp_path / "shards", names)
    assert merged["WdA"][2] is None and merged["Gh"][2] == js.ROTATION_SKIP_ERROR


def test_merge_is_requested_only_when_no_run_is_active(monkeypatch):
    calls = []
    status = ["in_progress"]

    def run(cmd, **kw):
        calls.append(cmd[1:3])
        return type("R", (), {"stdout": json.dumps([{"status": status[0]}])})()
    monkeypatch.setattr(wl.subprocess, "run", run)
    assert wl.request_merge() is False and calls == [["run", "list"]]
    status[0] = "completed"
    assert wl.request_merge() is True and calls[-1] == ["workflow", "run"]


def test_published_snapshot_keeps_its_exact_file_name(tmp_path, monkeypatch):
    remote, repo = tmp_path / "remote.git", tmp_path / "repo"
    for args in (["init", "-q", "--bare", str(remote)], ["init", "-q", str(repo)],
                 ["-C", str(repo), "remote", "add", "origin", str(remote)],
                 ["-C", str(repo), "config", "user.name", "t"], ["-C", str(repo), "config", "user.email", "t@example.com"]):
        subprocess.run(["git", *args], check=True)
    snapshot = tmp_path / "snap.gz"
    snapshot.write_bytes(b"data")
    monkeypatch.setattr(wl, "REPO", repo)
    monkeypatch.setattr(wl, "SNAPSHOT", snapshot)
    wl.publish()
    names = subprocess.run(["git", "-C", str(remote), "ls-tree", "--name-only", "-z", wl.BRANCH],
                           check=True, capture_output=True).stdout
    assert names == wl.FILE.encode() + b"\0"


def _detail_snapshot(tmp_path, monkeypatch):
    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps({"boards": {"Citi": {"details": {"/job/1": {
        "text": "Treasury role", "posted": "2026-12-02", "posted_source": "exact", "location": "New York; Tampa"}}}}}))
    monkeypatch.setenv("JOB_SCOUT_WORKDAY_SNAPSHOT", str(snap))
    monkeypatch.setattr(js, "_LOCAL_DETAILS", (None, {}))
    monkeypatch.setattr(js, "http", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no request expected")))
    return {"name": "Citi", "ats": "workday", "host": "h", "tenant": "t", "site": "s"}


def test_describe_uses_the_laptop_description(tmp_path, monkeypatch):
    c = _detail_snapshot(tmp_path, monkeypatch)
    job = {"id": "/job/1", "location": "2 Locations (New York)"}
    assert js.describe(c, job) == ("Treasury role", "2026-12-02", "exact") and job["location"] == "New York; Tampa"


def test_laptop_description_repairs_a_failed_row_past_its_retry_limit(tmp_path, monkeypatch):
    c = _detail_snapshot(tmp_path, monkeypatch)
    row = {"id": "Citi:/job/1", "company": "Citi", "role": "Treasury Analyst", "location": "New York", "link": "u",
           "state": "new", "description_status": "failed", "enrich_attempts": js.ENRICH_MAX_ATTEMPTS, "posted": ""}
    js._retry_enrichment([row], {"companies": [c]}, {})
    assert row["description_status"] == "ok" and row["posted"] == "2026-12-02"


def test_detail_targets_take_new_matches_then_failed_then_recent_rows():
    def row(i, **k):
        return {"id": f"Citi:{i}", "company": "Citi", "state": "new", "first_seen": "2026-12-02", **k}
    rows = [row("recent"), row("old", first_seen="2026-11-01", posted="2026-10-30", posted_source="exact"), row("failed", first_seen="2026-11-01", description_status="failed"),
            row("sent"), row("closed", closed_on="2026-12-02"), row("applied", state="applied"), row("have")]
    got = wl.detail_targets("Citi", [{"id": "fresh"}], rows, {"have": {}}, {"Citi:sent": "x"})
    assert [j["id"] for j in got] == ["fresh", "failed", "recent"]


def test_failed_rows_fill_the_detail_cap_before_backfill_rows(monkeypatch):
    monkeypatch.setattr(wl, "DETAIL_MAX", 3)

    def row(i, day, **k):
        return {"id": f"Citi:{i}", "company": "Citi", "state": "new", "first_seen": f"2026-12-{day:02d}", **k}
    rows = [row(f"recent{d}", d) for d in range(5, 13)] + [row("failedA", 3, description_status="failed"),
                                                           row("failedB", 9, description_status="failed")]
    got = wl.detail_targets("Citi", [], rows, {}, {})
    assert [j["id"] for j in got] == ["failedB", "failedA", "recent12"]


def test_detail_reads_count_failures_and_empty_reads():
    class Js:
        def describe(self, c, job):
            if job["id"] == "a":
                raise RuntimeError("HTTP 429 challenge")
            return ("" if job["id"] == "b" else "text", "", "")
    tally = {}
    got = wl.read_details(Js(), {}, [{"id": "a"}, {"id": "b"}, {"id": "c"}], wl.BoardGuard(), tally)
    assert list(got) == ["c"] and tally["failed"] == 1 and tally["empty"] == 1
    assert wl.describe_misses(tally) == " (1 failed, 1 empty, first: RuntimeError: HTTP 429 challenge)"
    assert wl.describe_misses({"failed": 0, "empty": 0}) == ""


def test_detail_reads_stop_once_the_board_is_dropped():
    guard, calls = wl.BoardGuard(), []

    class Js:
        def describe(self, c, job):
            calls.append(job["id"])
            guard.dropped = True
            raise wl.Refused("429")
    assert wl.read_details(Js(), {}, [{"id": "a"}, {"id": "b"}], guard) == {} and calls == ["a"]


def test_unread_unmirrored_boards_are_read_first():
    ordered = [{"name": n} for n in ("Fresh", "Mirrored", "Unread", "Citi", "FreshMirrored")]
    got = wl.pass_order(ordered, {"Fresh", "FreshMirrored", "Citi"}, {"Mirrored", "FreshMirrored"}, {"Citi"})
    assert [c["name"] for c in got] == ["Citi", "Unread", "Mirrored", "Fresh", "FreshMirrored"]


def test_the_rest_starts_short_grows_while_refusals_return_and_resets_after_a_good_run(monkeypatch):
    monkeypatch.setattr(wl, "RESTS", (600, 1200, 1800))
    g = wl.BoardGuard()
    assert [g.rest_seconds() for _ in range(4)] == [600, 1200, 1800, 1800]
    for _ in range(wl.GOOD_RUN):
        g.finish(None)
    assert g.rest_seconds() == 600 and g.since == wl.GOOD_RUN and g.good == 0


def test_a_pinned_board_tried_recently_does_not_lead_and_its_refusal_starts_no_rest():
    ordered = [{"name": n} for n in ("PNC", "Citi", "Other")]
    got = wl.pass_order(ordered, set(), set(), {"PNC", "Citi"}, {"PNC"})
    assert [c["name"] for c in got] == ["Citi", "Other", "PNC"]
    g = wl.BoardGuard()
    assert not g.finish("HTTP 429", True) and not g.finish("HTTP 429", True)
    assert not g.finish("HTTP 429") and not g.finish("HTTP 429", True) and g.finish("HTTP 429")


def test_a_seed_moves_the_start_point_inside_each_group_only():
    ordered = [{"name": f"u{i}"} for i in range(6)] + [{"name": f"m{i}"} for i in range(4)]
    mirrored = {f"m{i}" for i in range(4)}
    runs = [[c["name"] for c in wl.pass_order(ordered, set(), mirrored, set(), seed=s)] for s in range(20)]
    for names in runs:
        assert sorted(names[:6]) == [f"u{i}" for i in range(6)] and sorted(names[6:]) == sorted(mirrored)
        assert "".join(names[:6]) in "".join(f"u{i}" for i in range(6)) * 2  # rotated, not shuffled
    assert len({names[0] for names in runs}) > 1


def test_a_board_is_reused_only_when_total_and_first_page_match_a_recent_whole_read():
    class Js:
        total = 40

        def http(self, url, data=None):
            return {"total": self.total, "jobPostings": [{"externalPath": "/job/a"}]}
    c = {"host": "h", "tenant": "t", "site": "S"}
    mark = wl.first_pages(Js(), c)
    entry = {"mark": mark, "full_at": wl.stamp()}
    assert wl.unchanged(entry, mark) and not wl.unchanged(None, mark) and not wl.unchanged(entry, None)
    assert not wl.unchanged(dict(entry, full_at="2020-01-01T00:00:00Z"), mark)
    changed = Js()
    changed.total = 41
    assert not wl.unchanged(entry, wl.first_pages(changed, c))
    changed.total = 2000  # the cap: no way to tell
    assert wl.first_pages(changed, c) is None


def test_workday_job_api_requests_name_a_language_and_others_do_not(monkeypatch):
    import io
    import urllib.request

    import job_scout as js
    seen = {}
    monkeypatch.setattr(js._WORKDAY_GATE, "wait", lambda: None)

    def fake(req, timeout=None):
        seen[req.full_url] = (req.get_header("Accept-language"), req.get_header("User-agent"))
        return io.BytesIO(b"{}")
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    js.http("https://a.wd1.myworkdayjobs.com/wday/cxs/a/S/jobs", data={})
    js.http("https://example.com/jobs")
    assert [v for v in seen.values()] == [("en-US", "job-scout/1.0"), (None, "job-scout/1.0")]


def test_a_daily_board_read_today_is_left_out_and_a_stale_or_unread_one_is_not():
    now = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
    queue = [{"name": n} for n in ("Accenture", "Walmart", "Target", "Small Co")]
    read_ok = {"Accenture": "2026-12-12T01:00:00Z", "Walmart": "2026-12-11T01:00:00Z", "Small Co": "2026-12-12T11:00:00Z"}
    assert [c["name"] for c in wl.drop_read_today(queue, read_ok, now)] == ["Walmart", "Target", "Small Co"]
    assert not set(wl.DAILY_BOARDS) & {"Citi", "PNC"}


def test_a_mirrored_board_waits_at_the_back_only_while_its_workday_read_is_recent():
    now = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
    read_ok = {"Fresh": "2026-12-12T01:00:00Z", "Stale": "2026-12-10T01:00:00Z"}
    assert wl.recently_checked({"Fresh", "Stale", "Never"}, read_ok, now) == {"Fresh"}


def test_a_career_site_that_misses_matching_postings_is_reported(monkeypatch):
    monkeypatch.setattr(js, "matches", lambda j, f: j["title"] == "Treasury Analyst")
    wd = [{"id": str(i), "title": "Treasury Analyst"} for i in range(5)] + [{"id": "9", "title": "Driver"}]
    fill = {"Bad": {"jobs": wd}, "Good": {"jobs": wd}}
    mirrored = {"Bad": {"jobs": wd[:1]}, "Good": {"jobs": wd[:4]}}
    got = js.mirror_gaps(fill, mirrored, {})
    assert len(got) == 1 and "Bad" in got[0] and "4 of 5" in got[0]


def ago(hours):
    return wl.stamp(NOW - timedelta(hours=hours))


def health_file(**k):
    return {"generated_at": ago(1), "last_success": {"Read": ago(2), "Old": ago(20), "Never": None, "Mirror": ago(1)},
            "last_fetch_ok": {"Empty": ago(2), "Partial": ago(2)},
            "companies": {"zero_results": ["Empty", "Partial"], "incomplete": ["Partial"]}, **k}


def test_boards_github_read_in_full_are_covered_and_a_mirrored_one_needs_its_own_read():
    assert wl.covered_boards(health_file(), {"Mirror"}, {}, now=NOW) == {"Read", "Empty"}
    assert wl.covered_boards(health_file(), {"Mirror"}, {"Mirror": ago(3)}, now=NOW) == {"Read", "Empty", "Mirror"}


def test_an_old_or_missing_health_file_covers_nothing():
    assert wl.covered_boards(health_file(generated_at=ago(5)), {"Mirror"}, {}, now=NOW) == set()
    assert wl.covered_boards({}, set(), {}, now=NOW) == set()


def test_due_boards_leave_out_covered_pinned_and_just_tried_ones():
    queue = [{"name": n} for n in ("Read", "Citi", "Tried", "Old")]
    got = wl.due_boards(queue, {"Read"}, {"Tried": ago(1), "Old": ago(9)}, {"Citi"}, now=NOW)
    assert [c["name"] for c in got] == ["Old"]


def test_a_covered_board_is_still_visited_for_missing_descriptions_twice_a_day_at_most():
    rows = [{"id": f"{n}:1", "company": n, "state": "new", "first_seen": "2026-12-02", "description_status": s, "posted": "2026-12-02",
             "posted_source": "exact"} for n, s in (("Fails", "failed"), ("Done", "ok"))]
    queue = [{"name": "Fails"}, {"name": "Done"}]

    def names(times, sent=()):
        return [c["name"] for c in wl.description_boards(queue, {"Fails", "Done"}, times, set(), rows, {}, dict.fromkeys(sent, "x"), now=NOW)]
    assert names({}) == ["Fails"] and names({"Fails": ago(3)}) == [] and names({"Fails": ago(13)}) == ["Fails"]
    assert names({}, ["Fails:1"]) == []


def test_a_finished_description_is_not_read_again():
    def row(i, **k):
        return {"id": f"Citi:{i}", "company": "Citi", "state": "new", "first_seen": "2026-12-05", "posted": "2026-12-04", "posted_source": "exact", **k}
    rows = [row("done", description_status="ok"), row("estimate", description_status="ok", posted_source="approx"),
            row("undated", description_status="ok", posted=""), row("unread")]
    assert {j["id"] for j in wl.detail_targets("Citi", [], rows, {}, {})} == {"estimate", "undated", "unread"}


def test_descriptions_without_a_listing_reach_the_run_and_never_count_as_a_listing(tmp_path, monkeypatch):
    boards = {"Read": dict(jobs=[{"id": "9"}], complete=True, err=None, read_at=ago(2), details={"9": {"text": "a"}})}
    wl.add_details(boards, "Read", {"8": {"text": "b"}}, now=NOW)
    wl.add_details(boards, "Fails", {"1": {"text": "c"}}, now=NOW)
    assert boards["Read"]["read_at"] == ago(2) and set(boards["Read"]["details"]) == {"8", "9"}
    monkeypatch.setattr(wl, "SNAPSHOT", tmp_path / "snap.gz")
    wl.write_snapshot(boards)
    shards = tmp_path / "shards"
    js.write_skip_shards(shards, [{"name": "Fails"}, {"name": "Read"}])
    js.merge_local_workday(tmp_path / "snap.gz", shards, tmp_path / "used.json", now=NOW)
    assert set(json.loads((shards / "workday_local.json").read_text(encoding="utf-8"))) == {"Read"}
    monkeypatch.setenv("JOB_SCOUT_WORKDAY_SNAPSHOT", str(tmp_path / "snap.gz"))
    assert js._local_detail("Fails:1") == {"text": "c"}


def test_a_short_pass_waits_out_the_minimum(monkeypatch, tmp_path):
    monkeypatch.setattr(wl, "STOP", tmp_path / "stop")
    now, slept = [30.0], []

    def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds
    wl.wait_out(0.0, clock=lambda: now[0], sleep=sleep)
    assert now[0] >= wl.PASS_MIN_SECONDS and wl.wait_out(-700.0, clock=lambda: now[0], sleep=sleep) is None and sum(slept) == 570


def _failing_git(monkeypatch, tmp_path, failures):
    calls, waits = [], []

    def git(*args, inp=None):
        calls.append(args[0])
        if args[0] == "fetch" and calls.count("fetch") <= failures:
            raise subprocess.CalledProcessError(1, "git", stderr=b"error: cannot lock ref")
        return ""
    monkeypatch.setattr(wl, "git", git)
    monkeypatch.setattr(wl, "STOP", tmp_path / "stop")
    monkeypatch.setattr(wl.time, "sleep", waits.append)
    return calls, waits


def test_update_retries_when_another_pull_holds_the_lock(monkeypatch, tmp_path):
    calls, waits = _failing_git(monkeypatch, tmp_path, 2)
    assert wl.update_code() is True
    assert calls == ["fetch", "fetch", "fetch", "checkout"] and len(waits) == 2


def test_update_gives_up_after_its_tries_and_keeps_current_code(monkeypatch, tmp_path):
    calls, waits = _failing_git(monkeypatch, tmp_path, 99)
    assert wl.update_code() is False
    assert calls == ["fetch"] * wl.UPDATE_TRIES and len(waits) == wl.UPDATE_TRIES - 1


def test_update_does_not_wait_once_asked_to_stop(monkeypatch, tmp_path):
    calls, waits = _failing_git(monkeypatch, tmp_path, 99)
    (tmp_path / "stop").touch()
    assert wl.update_code() is False
    assert calls == ["fetch"] and not waits
