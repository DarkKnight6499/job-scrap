"""data/state.json compaction: old raw-id lists migrate to packed hashes on load, and no seen job comes back."""
import argparse
import json
from datetime import date

import pytest

import job_scout as js
import seen_state as ss

__author__ = "Priyanshu Kundu"

HASHED = "X"
RAW = "Wells Fargo"  # in career_req_map.REQ_FORMATS, so its paths stay readable
OLD_IDS = ["/job/New-York-NY/Treasury-Analyst_R-1", "/job/Charlotte-NC/Risk-Analyst_R-2", "12345"]


@pytest.fixture(autouse=True)
def fixed_date(monkeypatch):
    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 12)
    monkeypatch.setattr(js, "date", FixedDate)


def test_old_lists_migrate_to_packed_hashes_with_every_id_still_seen():
    old = {HASHED: OLD_IDS, RAW: OLD_IDS}
    new = ss.migrate(old)
    assert ss.is_packed(new[HASHED]) and len(new[HASHED]) == len(ss.HASH_TAG) + ss.HASH_CHARS * len(OLD_IDS)
    assert new[RAW] == sorted(OLD_IDS)  # career_req_map still gets raw paths for its employers
    for name in old:
        seen = ss.SeenIds(new[name])
        assert all(i in seen for i in OLD_IDS)
        assert "/job/New-York-NY/Treasury-Analyst_R-3" not in seen
    assert "/job/New-York-NY/Treasury-Analyst_R-1" not in ss.SeenIds(new[HASHED]).raw  # the id itself is gone


def test_migration_is_idempotent_and_keeps_json_keys():
    once = ss.migrate({HASHED: OLD_IDS, RAW: OLD_IDS, "Empty": []})
    assert ss.migrate(once) == once
    assert ss.migrate(json.loads(json.dumps(once))) == once
    assert set(once) == {HASHED, RAW, "Empty"}  # health.py reads company names from the keys


def test_int_and_string_forms_of_one_id_are_one_job():
    assert 12345 in ss.SeenIds(ss.migrate({HASHED: ["12345"]})[HASHED])
    assert "12345" in ss.SeenIds([12345])


def test_encode_adds_ids_without_changing_the_loaded_set():
    seen = ss.SeenIds(ss.migrate({HASHED: ["a"]})[HASHED])
    stored = ss.SeenIds(seen.encode(HASHED, ["b"]))
    assert "a" in stored and "b" in stored and "b" not in seen


def test_corrupt_or_bare_string_values_fail_loudly():
    with pytest.raises(ValueError):
        ss.SeenIds(ss.HASH_TAG + "abc")
    with pytest.raises(ValueError):
        ss.SeenIds("not-a-list")


def _job(id_):
    return dict(id=id_, title="Treasury Analyst", location="New York, NY", url=f"https://example.com{id_}",
                posted="2026-12-01")


def _run(tmp_path, monkeypatch, jobs):
    monkeypatch.setattr(js, "HOME", tmp_path)
    monkeypatch.setattr(js, "fetch_all", lambda companies: ({c["name"]: (jobs, True, None) for c in companies}, {}))
    monkeypatch.setattr(js, "describe", lambda company, job: ("", "", ""))
    monkeypatch.setattr(js, "_reverify_recent_posted", lambda queue, config: None)
    sent = []
    monkeypatch.setattr(js, "notify", lambda config, entry, dry: sent.append(entry) or True)
    js.run(argparse.Namespace(from_fetched=None, dry_run=False, check=False))
    return sent, json.loads((tmp_path / "queue.json").read_text(encoding="utf-8"))


def test_no_requeue_or_alert_after_migration(tmp_path, monkeypatch):
    companies = [dict(name=HASHED, ats="fake"), dict(name=RAW, ats="fake")]
    (tmp_path / "config.json").write_text(json.dumps(dict(companies=companies, filters={}, keywords=[], notify={})))
    (tmp_path / "queue.json").write_text("[]")
    (tmp_path / "state.json").write_text(json.dumps({HASHED: OLD_IDS, RAW: OLD_IDS}))  # the old format
    jobs = [_job(i) for i in OLD_IDS]

    sent, queue = _run(tmp_path, monkeypatch, jobs)
    assert not sent and not queue, "a job seen before the migration must not be queued or alerted"
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert ss.is_packed(state[HASHED]) and state[RAW] == sorted(OLD_IDS)

    sent, queue = _run(tmp_path, monkeypatch, jobs)  # second run reads the packed form
    assert not sent and not queue
    assert json.loads((tmp_path / "state.json").read_text(encoding="utf-8")) == state

    new_id = "/job/New-York-NY/Treasury-Analyst_R-9"
    sent, queue = _run(tmp_path, monkeypatch, jobs + [_job(new_id)])
    assert sorted(e["id"] for e in queue) == sorted(f"{n}:{new_id}" for n in (HASHED, RAW))
    assert len(sent) == 2
    sent, queue = _run(tmp_path, monkeypatch, jobs + [_job(new_id)])
    assert not sent and len(queue) == 2  # once seen in the packed form, it stays seen
