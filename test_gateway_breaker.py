"""A vendor whose front end keeps answering gateway errors (iCIMS from 2026-12-17) is skipped for the rest of the run
instead of spending every board's retries and the shard's time budget."""
import io
import urllib.error

import pytest

import job_scout as js


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    js.clear_challenged()
    monkeypatch.setattr(js.time, "sleep", lambda s: None)
    yield
    js.clear_challenged()
    js._FETCH_CTX.ats = None


def _gateway(monkeypatch, bad=lambda url: "icims.com" in url):
    calls = []

    def fake(req, timeout=None):
        calls.append(req.full_url)
        if bad(req.full_url):
            raise urllib.error.HTTPError(req.full_url, 504, "Gateway Time-out", {}, None)
        return io.BytesIO(b"{}")
    monkeypatch.setattr(js.urllib.request, "urlopen", fake)
    return calls


def test_first_board_retries_then_the_family_stops_retrying_and_then_is_skipped(monkeypatch):
    calls = _gateway(monkeypatch)
    with pytest.raises(urllib.error.HTTPError):
        js.http("https://careers-a.icims.com/jobs/search?pr=0", raw=True)
    assert len(calls) == js.RETRY_429_MAX + 1
    with pytest.raises(urllib.error.HTTPError):
        js.http("https://careers-b.icims.com/jobs/search?pr=0", raw=True)
    assert len(calls) == js.RETRY_429_MAX + 2  # no retries once one board has failed
    with pytest.raises(urllib.error.HTTPError) as e:
        js.http("https://careers-c.icims.com/jobs/search?pr=0", raw=True)
    assert len(calls) == js.RETRY_429_MAX + 2  # not asked at all
    assert e.value.code == 504 and "skipped for this run" in str(e.value)


def test_other_hosts_are_untouched(monkeypatch):
    calls = _gateway(monkeypatch)
    for h in ("a", "b"):
        with pytest.raises(urllib.error.HTTPError):
            js.http(f"https://careers-{h}.icims.com/jobs/search", raw=True)
    assert js.http("https://boards-api.greenhouse.io/v1/boards/x/jobs") == {}


def test_a_lone_504_off_the_families_keeps_its_retries(monkeypatch):
    calls = _gateway(monkeypatch, bad=lambda url: "example.com" in url)
    for _ in range(3):
        with pytest.raises(urllib.error.HTTPError):
            js.http("https://jobs.example.com/api/jobs")
    assert len(calls) == 3 * (js.RETRY_429_MAX + 1)


def test_jibe_boards_are_one_family_through_the_fetch_context(monkeypatch):
    calls = _gateway(monkeypatch, bad=lambda url: "/api/jobs" in url)
    def _fetch(c):
        try:
            jobs, complete = js.jibe(c)
            return c["name"], jobs, complete, None
        except Exception as e:  # noqa: BLE001
            return c["name"], None, None, str(e)
    monkeypatch.setattr(js, "fetch_company", _fetch)
    results = [js._timed_fetch(dict(name=n, ats="jibe", host=f"jobs.{n}.com")) for n in ("aon", "ajg", "cnst")]
    assert all(r[3] for r in results)
    assert "skipped for this run" in results[2][3]
    assert len(calls) == js.RETRY_429_MAX + 2
    assert js._FETCH_CTX.ats is None


def test_clear_challenged_resets_the_breaker(monkeypatch):
    _gateway(monkeypatch)
    for h in ("a", "b"):
        with pytest.raises(urllib.error.HTTPError):
            js.http(f"https://careers-{h}.icims.com/jobs/search", raw=True)
    assert js._gateway_down("icims")
    js.clear_challenged()
    assert not js._gateway_down("icims")


def test_a_long_retry_after_fails_the_request_without_sleeping(monkeypatch):
    calls, slept = [], []

    def fake(req, timeout=None):
        calls.append(req.full_url)
        raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", {"Retry-After": "3600"}, None)
    monkeypatch.setattr(js.urllib.request, "urlopen", fake)
    monkeypatch.setattr(js.time, "sleep", slept.append)
    with pytest.raises(urllib.error.HTTPError):
        js.http("https://jobs.example.com/api/jobs")
    assert len(calls) == 1 and slept == []


def test_the_loop_keeps_icims_skipped_between_boards(monkeypatch):
    calls = _gateway(monkeypatch)
    for h in ("a", "b"):
        with pytest.raises(urllib.error.HTTPError):
            js.http(f"https://careers-{h}.icims.com/jobs/search", raw=True)
        js.clear_challenged(keep=("icims",))
    n = len(calls)
    with pytest.raises(urllib.error.HTTPError) as e:
        js.http("https://careers-c.icims.com/jobs/search", raw=True)
    assert len(calls) == n and "skipped for this run" in str(e.value)
