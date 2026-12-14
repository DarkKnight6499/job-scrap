"""Stale rows (not seen live for a week, or posted over a year ago) and rows whose description was not read are tagged
on the hosted page, and the "Hide stale" chip, on by default, leaves the stale ones out."""
import json
import re

import job_scout as js


def row(i, **kw):
    e = dict(id=f"Acme:{i}", company="Acme", role=f"Risk Analyst {i}", location="New York, NY", link=f"https://example.com/{i}",
             source="job-scout", state="new", first_seen="2026-12-01", posted="2026-12-01", kw_hits=[],
             sponsorship_status="Allowed", sponsorship_evidence="", closed_on=None)
    e.update(kw)
    return e


def _page(tmp_path, rows, compact=True):
    out = tmp_path / "index.html"
    js.write_queue_html(rows, str(out), compact=compact)
    return out.read_text(encoding="utf-8")


def _data(text):
    m = re.search(r'<script type="application/json" id="rowData">(.*?)</script>', text, re.S)
    return json.loads(m.group(1).replace("<\\/", "</"))


def test_compact_rows_ship_last_seen_for_board_rows_only(tmp_path):
    rows = [row(0, last_seen_live="2026-12-02T10:00:00+00:00"),
            row(1, source="recruiter-feed", last_seen_live="2026-12-02T10:00:00+00:00"),
            row(2)]
    data = _data(_page(tmp_path, rows))
    key = data["keys"]["last_seen"]
    got = {r[data["keys"]["jid"]]: r.get(key) for r in data["sections"]["new"]}
    assert got == {"Acme:0": "2026-12-02", "Acme:1": None, "Acme:2": None}


def test_stale_chip_is_on_by_default_and_compact_only(tmp_path):
    text = _page(tmp_path, [row(0)])
    assert '<input type="checkbox" id="staleBtn" checked> Hide stale' in text
    assert "__STALE_UNSEEN__" not in text and "__STALE_POSTED__" not in text
    assert f"STALE_UNSEEN_DAYS = {js.STALE_UNSEEN_DAYS}, STALE_POSTED_DAYS = {js.STALE_POSTED_DAYS}" in text
    assert "jobScoutHideStale" in text
    assert 'id="staleBtn"' not in _page(tmp_path, [row(0)], compact=False)


def test_jd_not_read_tag_marks_failed_board_rows_only(tmp_path):
    rows = [row(0, description_status="failed"),
            row(1, description_status="failed", source="recruiter-feed"),  # feeds carry no description by design
            row(2, description_status="ok"),
            row(3, description_status="failed", closed_on="2026-12-10")]
    text = _page(tmp_path, rows, compact=False)
    tagged = [m for m in re.findall(r'Risk Analyst (\d)[^<]*<span class="nojd"', text)]
    assert tagged == ["0"]
