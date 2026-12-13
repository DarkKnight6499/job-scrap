"""The hosted page ships rows as JSON and renders only matching rows near the viewport; filters and saved state still work."""
import json
import re
from argparse import Namespace

import pytest

import job_scout as js

__author__ = "Priyanshu Kundu"

ROW_COUNT = 400  # more than one render chunk


def row(i, **kw):
    e = dict(id=f"Acme:{i}", company="Acme", role=f"Risk Analyst {i}", location="Chicago, IL", link=f"https://example.com/{i}",
             source="test", state="new", first_seen="2026-11-01", posted="2026-11-01", kw_hits=["python"],
             sponsorship_status="Allowed", sponsorship_evidence="", closed_on=None)
    e.update(kw)
    return e


def rows():
    out = [row(i) for i in range(ROW_COUNT)]
    out[1].update(role="Treasury Analyst", location="New York, NY")
    out[2].update(role="Credit Risk Associate", location="Albany, NY; Jersey City, NJ", company="JPMorgan Chase")
    out[3].update(role="Quant Developer \"Python\" & <C++>", company="EY", kw_hits=[])
    out[4].update(state="auto_blocked", sponsorship_status="Blocked")
    return out


def _data(text):
    m = re.search(r'<script type="application/json" id="rowData">(.*?)</script>', text, re.S)
    return json.loads(m.group(1).replace("<\\/", "</"))


def test_compact_page_keeps_rows_out_of_the_markup(tmp_path):
    out = tmp_path / "index.html"
    js.write_queue_html(rows(), str(out), compact=True)
    text = out.read_text(encoding="utf-8")
    assert '<tbody data-sec="new"></tbody>' in text and "<tr class=" not in text.split('id="rowData"')[0]
    data = _data(text)
    keys = data["keys"]
    assert len(data["sections"]["new"]) == ROW_COUNT - 1 and len(data["sections"]["auto_blocked"]) == 1
    assert data["sections"]["auto_blocked"][0][keys["spons"]] == 1
    # the default stays full markup for callers that read rows from the HTML (the Resume dedup page)
    js.write_queue_html(rows(), str(out))
    legacy = out.read_text(encoding="utf-8")
    assert legacy.count("<tr class=") == ROW_COUNT and 'id="rowData"' not in legacy


def test_cmd_queue_writes_the_compact_page(tmp_path, monkeypatch):
    monkeypatch.setattr(js, "HOME", tmp_path)
    (tmp_path / "queue.json").write_text(json.dumps(rows()), encoding="utf-8")
    out = tmp_path / "page.html"
    js.cmd_queue(Namespace(all=True, days=None, json=False, html=str(out), closed_json=None, filtered_json=None))
    assert 'id="rowData"' in out.read_text(encoding="utf-8")


def test_compact_page_filters_and_restores_saved_state(tmp_path):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    out = tmp_path / "index.html"
    js.write_queue_html(rows(), str(out), compact=True)
    count = "document.getElementById('filterCount').textContent"
    shown = "Array.from(document.querySelectorAll('#q tbody tr')).map(tr => tr.cells[2].textContent)"
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto(out.as_uri())
        assert page.evaluate("document.querySelectorAll('#q tbody tr').length") == 150
        page.click("#q + .lazy-more button.lazy-btn")
        assert page.evaluate("document.querySelectorAll('#q tbody tr').length") == 300
        page.fill("#filterBox", "treasury, credit risk")  # comma = OR
        page.press("#filterBox", "Enter")
        assert sorted(page.evaluate(shown)) == ["Credit Risk Associate", "Treasury Analyst"]
        page.fill("#filterBox", "credit associate")  # space = AND
        page.press("#filterBox", "Enter")
        assert page.evaluate(shown) == ["Credit Risk Associate"]
        page.fill("#filterBox", 'company:ey "<c++>"')
        page.wait_for_timeout(400)  # live search after the debounce
        assert page.evaluate(shown) == ['Quant Developer "Python" & <C++>'] and page.evaluate(count) == f"showing 1 of {ROW_COUNT}"
        page.fill("#filterBox", "")
        page.press("#filterBox", "Enter")
        page.locator("#metroOnlyBox").check()
        assert sorted(page.evaluate(shown)) == ["Credit Risk Associate", "Treasury Analyst"]
        page.locator("#fbToggles label.chip", has_text="Hide JPMorgan Chase").locator("input").check()
        assert page.evaluate(shown) == ["Treasury Analyst"] and page.evaluate("document.querySelector('h2').textContent") == "New (1)"
        page.reload()  # saved under the old storage keys and restored
        assert page.evaluate("[localStorage.getItem('jobScoutMetroOnly'), localStorage.getItem('jobScoutHideCompany')]") == ["1", "1"]
        assert page.evaluate(shown) == ["Treasury Analyst"]
        page.click("#expReset")
        assert page.evaluate("document.querySelector('h2').textContent") == f"New ({ROW_COUNT - 1})"
        browser.close()
