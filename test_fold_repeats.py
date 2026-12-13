"""Repeats (same employer, same title) show once on the hosted page with a +N similar tag; Show repeats lists them all."""
import json
import re

import job_scout as js


def row(i, role, location="Dallas, TX", **kw):
    e = dict(id=f"Acme:{i}", company="Acme", role=role, location=location, link=f"https://example.com/{i}",
             source="test", state="new", first_seen="2026-12-01", posted="2026-12-01", kw_hits=[],
             sponsorship_status="Unclear", sponsorship_evidence="", closed_on=None)
    e.update(kw)
    return e


def test_lead_prefers_the_metro_then_the_newest():
    rows = [row(1, "Valuation Analyst", posted="2026-12-10"), row(2, "Valuation  analyst ", "New York, NY"),
            row(3, "Valuation Analyst", "Chicago, IL", posted="2026-12-12"), row(4, "Credit Risk Analyst")]
    folds = js.fold_repeats(rows)
    assert folds["Acme:2"][0] == "lead" and len(folds["Acme:2"][1]) == 3
    assert folds["Acme:1"] == ("dup", rows[1]) and folds["Acme:3"][0] == "dup" and "Acme:4" not in folds
    no_metro = js.fold_repeats([rows[0], rows[2]])
    assert no_metro["Acme:3"][0] == "lead"


def test_other_employers_states_and_closed_rows_do_not_fold():
    rows = [row(1, "Treasury Analyst"), row(2, "Treasury Analyst", company="Beta"),
            row(3, "Treasury Analyst", state="applied"), row(4, "Treasury Analyst", closed_on="2026-12-02"),
            row(5, "Treasury Analyst", state="opt_only")]
    folds = js.fold_repeats(rows)
    assert set(folds) == {"Acme:1", "Acme:5"}


def test_compact_page_marks_repeats_and_ships_the_chip(tmp_path):
    rows = [row(1, "Valuation Analyst"), row(2, "Valuation Analyst", "New York, NY"), row(3, "Credit Risk Analyst")]
    out = tmp_path / "index.html"
    js.write_queue_html(rows, str(out), compact=True)
    text = out.read_text(encoding="utf-8")
    data = json.loads(re.search(r'id="rowData">(.*?)</script>', text, re.S).group(1).replace("<\\/", "</"))
    k = data["keys"]
    by_id = {r[k["jid"]]: r for r in data["sections"]["new"]}
    assert by_id["Acme:1"].get(k["dup"]) == 1 and not by_id["Acme:2"].get(k["dup"]) and not by_id["Acme:3"].get(k["dup"])
    assert "+1 similar" in by_id["Acme:2"][k["html"]] and "Dallas, TX" in by_id["Acme:2"][k["html"]]
    assert 'id="repeatsBtn"' in text and "jobScoutShowRepeats" in text
    js.write_queue_html(rows, str(out))  # full markup keeps every row, tags the extras, and has no chip
    legacy = out.read_text(encoding="utf-8")
    assert legacy.count('data-dup="1"') == 1 and 'id="repeatsBtn"' not in legacy
