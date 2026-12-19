"""A filter change recalls each board once: a board read cleanly is recorded even when another board fails, so later
runs do not recall (and re-describe) the same roles every hour."""
import argparse
import json

import job_scout as js


def _setup(tmp_path, monkeypatch, fail_y=True):
    job = dict(id="1", title="Treasury Analyst", location="New York, NY", url="u1")
    (tmp_path / "config.json").write_text(json.dumps(dict(notify={}, filters=dict(title_include=["treasury"]), keywords=[],
                                                         companies=[dict(name="X", ats="fake"), dict(name="Y", ats="bad")])))
    (tmp_path / "state.json").write_text(json.dumps({"X": ["1"], "Y": ["9"]}))  # seen earlier, never queued
    (tmp_path / "filters_sig.json").write_text(json.dumps(dict(sig="old")))
    monkeypatch.setattr(js, "HOME", tmp_path)
    monkeypatch.setitem(js.FETCH, "fake", lambda c: ([job], True))

    def bad(c):
        if fail_y:
            raise RuntimeError("HTTP Error 504: Gateway Time-out")
        return [], True
    monkeypatch.setitem(js.FETCH, "bad", bad)
    monkeypatch.setattr(js, "_reverify_recent_posted", lambda q, c: None)
    # Workday refresh candidates left over by earlier tests would otherwise be fetched from the real site by run()
    monkeypatch.setattr(js, "_refresh_candidates", [])
    monkeypatch.setattr(js, "_apply_refreshed_dates", lambda *a: None)
    monkeypatch.setattr(js, "describe", lambda c, j: ("", "", ""))
    monkeypatch.setattr(js, "notify", lambda *a: True)
    monkeypatch.setattr(js.time, "sleep", lambda s: None)


def _recalls(capsys):
    return capsys.readouterr().out.count("[recall] X:")


def _run():
    js.run(argparse.Namespace(from_fetched=None, dry_run=False, check=False))


def test_a_clean_board_is_recalled_once_even_while_another_board_fails(tmp_path, monkeypatch, capsys):
    _setup(tmp_path, monkeypatch)
    _run()
    sig = json.loads((tmp_path / "filters_sig.json").read_text())
    want = js._filters_signature(dict(title_include=["treasury"]))
    assert sig["sig"] == "old" and sig["boards"] == {"X": want}  # Y failed, so the global sig stays
    assert _recalls(capsys) == 1
    queue = json.loads((tmp_path / "queue.json").read_text())
    assert queue[0]["origin"] == "recall"
    (tmp_path / "queue.json").write_text(json.dumps([]))  # even if the recalled row were lost, X is not recalled again
    _run()
    assert _recalls(capsys) == 0


def test_the_global_signature_is_set_once_every_board_is_done(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    _run()
    _setup(tmp_path, monkeypatch, fail_y=False)
    (tmp_path / "filters_sig.json").write_text(json.dumps(dict(sig="old", boards={"X": js._filters_signature(dict(title_include=["treasury"]))})))
    _run()
    assert json.loads((tmp_path / "filters_sig.json").read_text())["sig"] == js._filters_signature(dict(title_include=["treasury"]))


def test_a_new_filter_change_recalls_every_board_again(tmp_path, monkeypatch, capsys):
    _setup(tmp_path, monkeypatch)
    (tmp_path / "filters_sig.json").write_text(json.dumps(dict(sig="old", boards={"X": "an-older-signature"})))
    _run()
    assert _recalls(capsys) == 1
