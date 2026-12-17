"""jd_cache.py: a failed fetch is asked again only after RETRY_HOURS, unless the laptop loop has read the row."""
import json
import sys
import time

import pytest

import jd_cache as jc
import job_scout as js

ROWS = [dict(id=f"Acme:{i}", company="Acme", role="Risk Analyst", location="NY", link=f"https://x/{i}", state="new")
        for i in range(3)]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(jc, "OUT_DIR", tmp_path)
    monkeypatch.setattr(jc, "FAIL_FILE", tmp_path / "_failures.json")
    monkeypatch.setattr(jc, "shown_rows", lambda: ROWS)
    monkeypatch.setattr(jc, "_company_cfgs", lambda: {"Acme": {"name": "Acme", "ats": "workday"}})
    monkeypatch.setattr(js, "_local_detail", lambda eid: None)
    calls = []

    def fetch(e, c, cache):
        calls.append(e["id"])
        return "x" * 200 if e["id"] == "Acme:0" else ""
    monkeypatch.setattr(jc, "fetch_text", fetch)
    monkeypatch.setattr(sys, "argv", ["jd_cache.py", "--workers", "1"])
    return tmp_path, calls


def test_failures_are_remembered_and_skipped_next_hour(env):
    out, calls = env
    jc.main()
    assert sorted(calls) == ["Acme:0", "Acme:1", "Acme:2"]
    fails = json.loads((out / "_failures.json").read_text())
    assert set(fails) == {jc.jd_key("Acme:1"), jc.jd_key("Acme:2")}
    calls.clear()
    jc.main()
    assert calls == []  # cached row is skipped, failed rows wait a day


def test_failure_is_retried_after_a_day_and_cleared_on_success(env, monkeypatch):
    out, calls = env
    old = int(time.time()) - (jc.RETRY_HOURS + 1) * 3600
    (out / "_failures.json").write_text(json.dumps({jc.jd_key("Acme:0"): {"n": 2, "last": old},
                                                    jc.jd_key("Acme:1"): {"n": 1, "last": int(time.time())},
                                                    "gone": {"n": 1, "last": old}}))
    jc.main()
    assert sorted(calls) == ["Acme:0", "Acme:2"]
    fails = json.loads((out / "_failures.json").read_text())
    assert set(fails) == {jc.jd_key("Acme:1"), jc.jd_key("Acme:2")}  # success cleared, dropped row pruned


def test_laptop_read_skips_the_wait(env, monkeypatch):
    out, calls = env
    (out / "_failures.json").write_text(json.dumps({jc.jd_key("Acme:1"): {"n": 1, "last": int(time.time())}}))
    monkeypatch.setattr(js, "_local_detail", lambda eid: {"text": "t"} if eid == "Acme:1" else None)
    jc.main()
    assert "Acme:1" in calls


def test_bot_challenge_is_not_retried(monkeypatch):
    tries = []

    def refused(c, job):
        tries.append(1)
        raise RuntimeError(f"HTTP Error 403: Forbidden ({js.BOT_CHALLENGE})")
    monkeypatch.setattr(js, "describe", refused)
    monkeypatch.setattr(jc.time, "sleep", lambda s: None)
    assert jc.fetch_text(ROWS[0], {"name": "Acme", "ats": "workday"}, {}) == ""
    assert len(tries) == 1
