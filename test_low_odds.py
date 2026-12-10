"""Companies listed in data/low_odds.json are tagged Low odds, sorted last, hideable and marked in alerts."""
import json
from argparse import Namespace

import job_scout as js

ROW = dict(id="1", company="Acme Bank", role="Treasury Analyst", link="https://example.com/1", location="New York, NY",
           state="new", kw_hits=[], sponsorship_status="Unclear", posted="2026-12-09", first_seen="2026-12-09")
LIST = {"companies": [{"name": "Acme Bank", "aliases": ["ACME Financial"], "rejections": 3, "note": "said no 3 times",
                       "added": "2026-12-10"}]}


def _home(tmp_path, monkeypatch, low_odds=LIST, queue=None):
    monkeypatch.setattr(js, "HOME", tmp_path)
    if low_odds is not None:
        (tmp_path / "low_odds.json").write_text(json.dumps(low_odds) if isinstance(low_odds, dict) else low_odds)
    if queue is not None:
        (tmp_path / "queue.json").write_text(json.dumps(queue))


def test_names_and_aliases_match_ignoring_case(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    t = js.load_low_odds()
    assert js.low_odds_entry("acme bank", t)["rejections"] == 3
    assert js.low_odds_entry(" ACME Financial ", t)
    assert js.low_odds_entry("Acme", t) is None and js.low_odds_entry(None, t) is None


def test_missing_or_broken_file_flags_nothing(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch, low_odds=None)
    assert js.load_low_odds() == {}
    _home(tmp_path, monkeypatch, low_odds="{not json")
    assert js.load_low_odds() == {}
    _home(tmp_path, monkeypatch, low_odds={"companies": [{"aliases": ["x"]}, "junk"]})
    assert js.load_low_odds() == {}


def test_page_tags_only_listed_companies(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch)
    other = dict(ROW, id="2", company="Other Bank")
    out = tmp_path / "q.html"
    js.write_queue_html([dict(ROW), other], str(out))
    page = out.read_text(encoding="utf-8")
    assert page.count('data-lowodds="1"') == 1 and page.count('class="lowodds"') == 1
    assert "Low odds: 3 past rejections (said no 3 times)" in page
    assert 'id="lowOddsBtn"' in page and "jobScoutHideLowOdds" in page


def test_low_odds_rows_sort_last(tmp_path, monkeypatch, capsys):
    newer_low = dict(ROW, id="1", posted="2026-12-10")
    older = dict(ROW, id="2", company="Other Bank", posted="2026-12-01")
    _home(tmp_path, monkeypatch, queue=[newer_low, older])
    js.cmd_queue(Namespace(all=False, days=None, json=True, html=None))
    assert [e["id"] for e in json.loads(capsys.readouterr().out)] == ["2", "1"]


def test_alert_line_says_low_odds(tmp_path, monkeypatch, capsys):
    _home(tmp_path, monkeypatch)
    js.notify({}, dict(ROW, link=ROW["link"]), dry=True)
    js.notify({}, dict(ROW, company="Other Bank"), dry=True)
    lines = [l for l in capsys.readouterr().out.splitlines() if l.startswith("[dry-run]")]
    assert lines[0].endswith("| low odds") and "low odds" not in lines[1]


def test_repo_list_is_valid_and_covers_queue_spellings():
    t = js.load_low_odds(js.REPO_DIR / "data" / "low_odds.json")
    for name in ("Wells Fargo", "DBRS Morningstar", "Associated Banc-Corp", "Freddie Mac", "T. Rowe Price",
                 "Blue Cross and Blue Shield of North Carolina"):
        assert js.low_odds_entry(name, t), name
    data = json.loads((js.REPO_DIR / "data" / "low_odds.json").read_text(encoding="utf-8"))
    assert all({"name", "aliases", "rejections", "note", "added"} <= set(c) for c in data["companies"])
