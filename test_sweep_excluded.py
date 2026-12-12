"""Offline test for sweep_excluded.py on a temporary queue."""
import json

import sweep_excluded as sw

__author__ = "Priyanshu Kundu"

FILTERS = {"title_include": ["risk"], "title_exclude": ["temporary", "intern"], "intern_keep_terms": ["payment risk"],
           "title_exclude_unless": [{"terms": ["engineer"], "unless": ["credit"]}],
           "locations_include": ["new york"]}


def _row(rid, role, state="new", source="job-scout"):
    return {"id": rid, sw.ROLE_COLUMN: role, sw.STATE_COLUMN: state, sw.SOURCE_COLUMN: source, "location": "London"}


def test_dry_run_then_apply(tmp_path, monkeypatch, capsys):
    queue_path, config_path = tmp_path / "queue.json", tmp_path / "config.json"
    rows = [_row("drop_new", "Temporary Risk Associate"),
            _row("drop_opt", "Risk Engineer", state="opt_only"),
            _row("keep_unless", "Credit Risk Engineer"),
            _row("keep_match", "Risk Analyst"),
            _row("keep_intern", "Payment Risk Intern"),
            _row("keep_no_include", "Temporary Teller"),
            _row("keep_acted", "Temporary Risk Associate", state="applied"),
            _row("keep_blocked", "Temporary Risk Associate", state="auto_blocked"),
            _row("keep_lead", "Temporary Risk Associate", source="handshake-public")]
    queue_path.write_text(json.dumps(rows), encoding="utf-8")
    config_path.write_text(json.dumps({"filters": FILTERS}), encoding="utf-8")
    monkeypatch.setattr(sw, "QUEUE_PATH", queue_path)
    monkeypatch.setattr(sw, "CONFIG_PATH", config_path)
    before = queue_path.read_bytes()

    sw.main([])
    assert "2 of 9 rows" in capsys.readouterr().out
    assert queue_path.read_bytes() == before

    sw.main(["--apply"])
    kept = [e["id"] for e in json.loads(queue_path.read_text(encoding="utf-8"))]
    assert kept == [r["id"] for r in rows if r["id"].startswith("keep_")]
