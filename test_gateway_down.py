"""A vendor family that was down last run starts the next run's shards half tripped, so its boards stop retrying."""
import json
import urllib.error

import pytest

import job_scout as js

CFG = [dict(name=f"J{i}", ats="jibe") for i in range(4)] + [dict(name=f"I{i}", ats="icims") for i in range(4)]


def _shards(tmp_path, rows):
    d = tmp_path / "shards"
    d.mkdir()
    (d / "shard_0.json").write_text(json.dumps(rows))
    return d


def test_a_family_mostly_failing_on_gateway_errors_is_recorded_and_cleared_when_it_answers(tmp_path):
    gw = dict(jobs=None, complete=None, err="HTTP Error 504: Gateway Time-out", secs=550)
    ok = dict(jobs=[], complete=True, err=None, secs=3)
    path = tmp_path / "gateway_down.json"
    d = _shards(tmp_path, {"J0": gw, "J1": gw, "J2": dict(gw, err="HTTP Error 504: gateway errors on 2 of this vendor's boards, skipped for this run"),
                           "J3": gw, "I0": gw, "I1": ok, "I2": ok, "I3": ok})
    (d / "workday_local.json").write_text(json.dumps({"I1": ok}))  # laptop rows never count
    down = js.update_gateway_down(d, CFG, path, today="2026-12-19")
    assert down == {"jibe": dict(since="2026-12-19", failed=4, of=4)}
    (d / "shard_0.json").write_text(json.dumps({"J0": gw, "J1": gw, "J2": gw, "J3": dict(gw, secs=None)}))
    assert js.update_gateway_down(d, CFG, path, today="2026-12-20")["jibe"]["since"] == "2026-12-19"  # first day kept
    (d / "shard_0.json").write_text(json.dumps({"J0": ok, "J1": ok, "J2": gw, "J3": ok}))
    assert js.update_gateway_down(d, CFG, path, today="2026-12-21") == {} and json.loads(path.read_text()) == {}


def test_too_few_boards_never_mark_a_family_down(tmp_path):
    d = _shards(tmp_path, {"J0": dict(jobs=None, complete=None, err="HTTP Error 502: Bad Gateway", secs=60),
                           "J1": dict(jobs=None, complete=None, err=js.ROTATION_SKIP_ERROR, secs=None)})
    assert js.update_gateway_down(d, CFG, tmp_path / "g.json") == {}


def test_a_seeded_family_gets_no_retries_and_one_real_failure_skips_the_rest(tmp_path, monkeypatch):
    (tmp_path / "g.json").write_text(json.dumps({"jibe": {"since": "2026-12-19"}, "workday": {}}))
    assert js.seed_gateway_down(tmp_path / "g.json") == ["jibe"]
    calls = []

    def urlopen(req, timeout=None):
        calls.append(req.full_url)
        raise urllib.error.HTTPError(req.full_url, 504, "Gateway Time-out", {}, None)
    monkeypatch.setattr(js.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(js.time, "sleep", lambda s: None)
    js._FETCH_CTX.ats = "jibe"
    try:
        with pytest.raises(urllib.error.HTTPError):
            js.http("https://careers.one.example/api/jobs?page=1")
        assert len(calls) == 1  # no retries
        with pytest.raises(urllib.error.HTTPError, match="also down last run"):
            js.http("https://careers.two.example/api/jobs?page=1")
        assert len(calls) == 1  # skipped without a request
    finally:
        js._FETCH_CTX.ats = None
