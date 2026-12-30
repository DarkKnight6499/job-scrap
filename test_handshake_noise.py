"""Handshake leads with broad titles and no finance keywords are hidden and recorded; real finance leads are kept."""
import json
from pathlib import Path

import pytest

import filter_audit
import handshake_feed as hf
import job_scout as js

F = json.loads((Path(__file__).parent / "data" / "config.json").read_text(encoding="utf-8"))["filters"]


def row(title, hits=(), status="ok"):
    return dict(title=title, kw_hits=list(hits), description_status=status)


@pytest.mark.parametrize("r, hidden", [
    (row("Lead Relocation Associate"), True), (row("Lead Relocation Associate", ["capital"]), True),
    (row("Lead Relocation Associate", ["capital", "sql"]), False), (row("Lead Relocation Associate", status="failed"), False),
    (row("M&A Associate"), False), (row("Sr Associate, Finance"), False), (row("Senior Budget Analyst"), False),
    (row("Fleet Analyst"), True), (row("Fleet Analyst", ["sql"]), False), (row("Treasury Analyst"), False),
    (row("Market Risk Associate"), False)])
def test_noise_rule(r, hidden):
    assert bool(js.handshake_noise(r, F)) is hidden


def test_no_rule_in_config_hides_nothing():
    assert js.handshake_noise(row("Lead Relocation Associate"), {"title_include": ["associate"]}) is None


def lead(n, title, **kw):
    return dict(dict(id=str(n), company=f"Co {n}", title=title, location="New York, NY", link=f"https://x/{n}", posted="",
                     kw_hits=[], description_status="ok"), **kw)


def test_hidden_leads_are_recorded_once_and_stay_out(tmp_path, monkeypatch):
    monkeypatch.setattr(js, "HOME", tmp_path)
    (tmp_path / "handshake_jobs.json").write_text(json.dumps([
        lead(1, "Lead Relocation Associate"), lead(2, "Tasting Room Associate"), lead(3, "Treasury Analyst")]))
    queue, counts = [], {}
    js._merge_handshake(queue, {"companies": [], "filters": F}, counts)
    assert [e["id"] for e in queue] == ["handshake:3"] and counts["handshake_noise"] == 2
    path = tmp_path / js.HANDSHAKE_FILTERED
    saved = json.loads(path.read_text())
    assert {r["id"]: r["rule"] for r in saved} == {"handshake:1": "only associate, 0 finance keywords",
                                                   "handshake:2": "exclude: tasting room"}
    saved[0]["hidden_on"] = first = js.date.today().replace(day=1).isoformat()
    path.write_text(json.dumps(saved))
    js._merge_handshake(queue, {"companies": [], "filters": F}, counts)
    again = json.loads(path.read_text())
    assert len(again) == 2 and again[0]["hidden_on"] == first


def test_feed_keeps_a_watched_row_for_the_record_but_not_other_excluded_rows():
    def go(title):
        return hf.classify(dict(company="Co", title=title, location="New York, NY", link="https://x/1"), {}, set(), F)
    assert go("Tasting Room Associate")["watched"] and not go("Tasting Room Associate")["passes_filters"]
    assert not go("Leasing Associate").get("watched")
    assert hf.candidates([dict(company="Co", watched=True)]) == []


def test_report_lists_watched_rows_and_flags_finance_titles():
    boards = {"companies": {"Bank": {"n": 1, "rows": [["1", "Custody Biologist", "NY", "https://b/1", "title_exclude", "biologist"]]}}}
    hs = [dict(id="handshake:1", company="Co", title="Valuation Associate", location="NY", link="https://x/1",
               rule="only associate, 0 finance keywords", hidden_on="2026-12-30")]
    text = filter_audit.render_watch(filter_audit.watched_rows(boards, hs, ["biologist"]))
    assert "2 hidden, 1 worth a look" in text and "exclude: biologist: 1" in text and text.count("Valuation Associate") == 2
