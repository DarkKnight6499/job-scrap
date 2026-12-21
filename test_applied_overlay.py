"""applied_overlay.py: queue ids from the n8n mail flow's applied.json mark rows applied, reposts included."""
import json

import applied_overlay


def _row(i, state="new", root=None):
    return {"id": i, "company": "Acme Bank", "role": "Analyst", "state": state, "lineage_root": root or i}


def test_marks_listed_rows_and_their_reposts():
    q = [_row("A:1"), _row("A:2", root="A:1"), _row("A:3", state="opt_only"), _row("A:4", state="dismissed")]
    assert applied_overlay.apply_applied(q, {"A:1", "A:4"}) == 3
    assert [e["state"] for e in q] == ["applied", "applied", "opt_only", "applied"]


def test_match_on_a_repost_id_reaches_the_original():
    q = [_row("A:1"), _row("A:2", root="A:1")]
    assert applied_overlay.apply_applied(q, {"A:2"}) == 2


def test_already_applied_and_unknown_ids_change_nothing():
    q = [_row("A:1", state="applied")]
    assert applied_overlay.apply_applied(q, {"A:1", "Nope:9"}) == 0
    assert applied_overlay.apply_applied(q, set()) == 0


def test_load_reads_env_path_dict_or_list_and_survives_bad_files(tmp_path, monkeypatch):
    f = tmp_path / "applied.json"
    f.write_text(json.dumps({"ids": ["A:1", " A:2 ", "", 5], "updated": "2026-12-21"}))
    monkeypatch.setenv(applied_overlay.ENV, str(f))
    assert applied_overlay.load_applied_ids() == {"A:1", "A:2"}
    f.write_text(json.dumps(["A:3"]))
    assert applied_overlay.load_applied_ids() == {"A:3"}
    f.write_text("{not json")
    assert applied_overlay.load_applied_ids() == set()
    monkeypatch.delenv(applied_overlay.ENV)
    assert applied_overlay.load_applied_ids(home=tmp_path / "missing") == set()
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "applied.json").write_text(json.dumps({"ids": ["A:9"]}))
    assert applied_overlay.load_applied_ids(home=tmp_path / "home") == {"A:9"}
