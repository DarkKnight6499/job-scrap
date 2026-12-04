"""A bot challenge is never retried and its host is skipped; the laptop loop retries refused boards later; health lists
boards unread for days."""
import io
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

import health
import job_scout as js
import workday_local as wl

NOW = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
URL = "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/Careers/jobs"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    js.clear_challenged()
    monkeypatch.setattr(js, "_WORKDAY_GATE", js._RateGate(0))
    yield
    js.clear_challenged()


def _challenge(monkeypatch):
    calls = []

    def fake(req, timeout=None):
        calls.append(req.full_url)
        if "acme" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {"cf-mitigated": "challenge"}, None)
        return io.BytesIO(b"{}")
    monkeypatch.setattr(js.urllib.request, "urlopen", fake)
    return calls


def test_a_challenge_is_not_retried_and_the_host_is_skipped(monkeypatch):
    calls = _challenge(monkeypatch)
    for _ in range(2):
        with pytest.raises(urllib.error.HTTPError) as e:
            js.http(URL, data={})
        assert e.value.code == 429 and js.BOT_CHALLENGE in str(e.value)
    assert len(calls) == 1
    js.clear_challenged()
    with pytest.raises(urllib.error.HTTPError):
        js.http(URL, data={})
    assert len(calls) == 2


def test_another_tenant_on_a_shared_host_is_still_asked(monkeypatch):
    calls = _challenge(monkeypatch)
    with pytest.raises(urllib.error.HTTPError):
        js.http("https://wd5.myworkdaysite.com/wday/cxs/acme/Careers/jobs")
    assert js.http("https://wd5.myworkdaysite.com/wday/cxs/other/Careers/jobs") == {}
    assert len(calls) == 2


def test_a_challenge_counts_as_a_refusal_on_the_workday_gate(monkeypatch):
    _challenge(monkeypatch)
    paused = []
    monkeypatch.setattr(js._WORKDAY_GATE, "pause", paused.append)
    with pytest.raises(urllib.error.HTTPError):
        js.http(URL)
    assert paused == [0]


def test_a_refused_board_comes_back_with_growing_waits():
    retries, tries, c = {}, {}, {"name": "RBC"}
    waits = []
    for _ in range(len(wl.RETRY_AFTER_HOURS) + 1):
        waits.append(wl.schedule_retry(retries, tries, c, "HTTP 429 on 15 of 17 requests", set(), now=NOW))
    assert waits == [*wl.RETRY_AFTER_HOURS, None]


def test_other_errors_and_pinned_boards_are_not_queued():
    retries = {}
    assert wl.schedule_retry(retries, {}, {"name": "A"}, "HTTP Error 404: Not Found", set()) is None
    assert wl.schedule_retry(retries, {}, {"name": "Citi"}, "HTTP Error 429", {"Citi"}) is None
    assert retries == {}


def test_a_due_retry_goes_before_the_queue_and_only_when_due():
    queue, retries = [{"name": "Next"}], {}
    wl.schedule_retry(retries, {}, {"name": "RBC"}, "429", set(), now=NOW)
    assert wl.next_board(queue, [], {}, now=NOW, retries=retries)["name"] == "Next"
    later = NOW + timedelta(hours=wl.RETRY_AFTER_HOURS[0], minutes=1)
    assert wl.next_board([{"name": "X"}], [], {}, now=later, retries=retries)["name"] == "RBC" and retries == {}


def test_health_lists_boards_unread_for_days_longest_first():
    stamps = {"Old": "2026-11-25T00:00:00Z", "Stale": "2026-12-01T00:00:00Z", "Fresh": "2026-12-04T00:00:00Z"}
    s = health.build_summary([], {}, {}, now=NOW, companies=list(stamps), previous={"last_fetch_ok": stamps})
    assert s["companies"]["unread_days"] == ["Old (9 days)", "Stale (3 days)"] and s["counts"]["unread_for_days"] == 2
    assert "Not read for 3 days or more, longest first" in health.render_markdown(s)
