"""Workday requests are paced per runner, and a 429 pauses every thread on the Workday gate (run 46935348505:
475 of 477 Workday boards hit the shard budget or failed on 429 while each thread backed off on its own)."""
import io
import threading
import time
import urllib.error

import pytest

import job_scout as js


@pytest.fixture(autouse=True)
def _no_leftover_challenge():
    js.clear_challenged()  # a bot-challenged host is remembered for the whole process, across test files
    yield
    js.clear_challenged()


def test_gate_starts_at_most_the_configured_rate():
    gate = js._RateGate(20)  # one start every 0.05s
    t0 = time.monotonic()
    for _ in range(5):
        gate.wait()
    assert time.monotonic() - t0 >= 0.19  # 4 intervals after the first start


def test_gate_paces_threads_together():
    gate = js._RateGate(20)
    starts = []
    lock = threading.Lock()

    def go():
        gate.wait()
        with lock:
            starts.append(time.monotonic())

    threads = [threading.Thread(target=go) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    starts.sort()
    assert starts[-1] - starts[0] >= 0.24  # 6 threads, 5 intervals, not one burst


def test_pause_holds_back_later_requests():
    gate = js._RateGate(0)  # no pacing, only the pause
    gate.pause(0.2)
    t0 = time.monotonic()
    gate.wait()
    assert time.monotonic() - t0 >= 0.19


def test_only_workday_urls_use_the_gate():
    assert js._gate_for("https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/Careers/jobs") is js._WORKDAY_GATE
    assert js._gate_for("https://boards-api.greenhouse.io/v1/boards/acme/jobs") is None


def test_config_sets_the_rate_and_missing_key_keeps_the_default():
    try:
        js._load_rate_limits({"workday_requests_per_second": 4})
        assert abs(js._WORKDAY_GATE.interval - 0.25) < 1e-9
        js._load_rate_limits({})
        assert abs(js._WORKDAY_GATE.interval - 1 / js.WORKDAY_REQUESTS_PER_SECOND) < 1e-9
    finally:
        js._load_rate_limits({})


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_a_workday_429_pauses_the_shared_gate(monkeypatch):
    gate = js._RateGate(0)
    paused = []
    real_pause = gate.pause
    monkeypatch.setattr(gate, "pause", lambda s: (paused.append(s), real_pause(s)))
    monkeypatch.setattr(js, "_WORKDAY_GATE", gate)
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        if len(calls) == 1:
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {"Retry-After": "0"}, None)
        return _Resp(b'{"total": 0, "jobPostings": []}')

    monkeypatch.setattr(js.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(js.random, "random", lambda: 0.0)
    d = js.http("https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/Careers/jobs", data={"limit": 20})
    assert d == {"total": 0, "jobPostings": []}
    assert paused == [0.0] and len(calls) == 2


def test_a_non_workday_429_does_not_touch_the_gate(monkeypatch):
    gate = js._RateGate(0)
    monkeypatch.setattr(gate, "pause", lambda s: (_ for _ in ()).throw(AssertionError("gate paused")))
    monkeypatch.setattr(js, "_WORKDAY_GATE", gate)
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {"Retry-After": "0"}, None)
        return _Resp(b"{}")

    monkeypatch.setattr(js.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(js.random, "random", lambda: 0.0)
    assert js.http("https://boards-api.greenhouse.io/v1/boards/acme/jobs") == {}

import pytest  # noqa: E402


@pytest.mark.parametrize("real, told, requests_at_most, complete", [
    (66, 66, 6, True),     # a mid-sized board once cost 99 pages whatever its size
    (60, 60, 6, True),
    (200, 66, 12, False),  # the total understates the board: never call that listing whole
])
def test_a_whole_board_read_stops_just_past_its_total(monkeypatch, real, told, requests_at_most, complete):
    asked = []

    def fake(url, data=None, **k):
        asked.append(data["offset"])
        rows = [{"externalPath": f"/job/x/R{i}", "title": "Analyst", "locationsText": "New York"}
                for i in range(data["offset"], min(data["offset"] + data["limit"], real))]
        return {"total": told if data["offset"] == 0 else 0, "jobPostings": rows}
    monkeypatch.setattr(js, "http", fake)
    out = js.workday({"name": "Acme", "ats": "workday", "host": "acme.wd1.myworkdayjobs.com", "tenant": "acme",
                      "site": "Careers", "search": ["treasury", "risk"]})
    jobs, whole = out if isinstance(out, tuple) else (out, getattr(out, "complete", None))
    assert len(asked) <= requests_at_most and whole is complete
    assert len(jobs) == (real if complete else len(jobs))
