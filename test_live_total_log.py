"""Live-vs-fetched count logging: board_freshness stores the live total next to the fetched count."""
import json

import job_scout as js


def test_freshness_records_live_total(tmp_path):
    path = tmp_path / "bf.json"
    js.update_board_freshness({"Ares": ([{"id": "a"}, {"id": "b"}], True, None), "X": ([{"id": "c"}], True, None)},
                              path=path, live={"Ares": 3})
    rec = json.loads(path.read_text())
    assert rec["Ares"]["n"] == 2 and rec["Ares"]["live"] == 3
    assert "live" not in rec["X"]


def test_load_live_reads_shard_rows(tmp_path):
    (tmp_path / "s0.json").write_text(json.dumps({"Ares": {"jobs": [], "live": 226}, "Y": {"jobs": []}}))
    assert js.load_live(tmp_path) == {"Ares": 226}


def test_workday_logs_live_total_for_small_whole_board():
    from unittest import mock
    from test_big_board_read import _board, _co
    js.LIVE_TOTALS.clear()
    with mock.patch.object(js, "http", _board(226, "real")), mock.patch.object(js, "TITLE_TERMS", []):
        jobs, complete = js.workday(_co())
    assert len(jobs) == 226 and complete and js.LIVE_TOTALS["Big"] == 226
