"""One identity for a role across feeds (job_scout.lead_key) and roles added by hand (data/manual_leads.json), 2026-12-19."""
import json
from datetime import date
from pathlib import Path

import job_scout as js

CFG = {"companies": [{"name": "JPMorgan Chase", "ats": "workday", "aliases": ["JP Morgan Chase"]}], "filters": {}}


def test_lead_title_folds_short_forms_and_req_numbers():
    assert js.lead_title("Sr. Market Risk Analyst") == js.lead_title("Senior Market Risk Analyst")
    assert js.lead_title("VP, Treasury & ALM") == js.lead_title("Vice President - Treasury and ALM")
    assert js.lead_title("Quant Analyst R249058-2") == js.lead_title("Quantitative Analyst")
    assert js.lead_title("Risk Analyst") != js.lead_title("Risk Manager")


def test_lead_key_maps_aliases_and_legal_suffixes():
    emp = js.employer_index(CFG)
    a = js.lead_key("JP Morgan Chase", "Sr. Quant Analyst", emp)
    b = js.lead_key("JPMorgan Chase", "Senior Quantitative Analyst", emp)
    c = js.lead_key("JPMorgan Chase & Co.", "Senior Quantitative Analyst", emp)
    assert a == b == c
    assert js.lead_key("Acme LLC", "Analyst", emp) == js.lead_key("Acme", "Analyst", emp)


def _lead(**k):
    row = {"id": "x1", "company": "BNP Paribas", "title": "Hedge Fund Associate", "location": "New York, NY",
           "link": "https://example.com/job/1", "posted": date.today().isoformat()}
    row.update(k)
    return row


def test_manual_lead_is_queued_once(tmp_path, monkeypatch):
    monkeypatch.setattr(js, "HOME", tmp_path)
    (tmp_path / "manual_leads.json").write_text(json.dumps({"leads": [_lead()]}), encoding="utf-8")
    queue, counts = [], {}
    js._merge_manual(queue, CFG, counts)
    assert counts["manual_added"] == 1 and queue[0]["source"] == js.MANUAL_SOURCE and queue[0]["state"] == "new"
    assert js._is_lead(queue[0])
    js._merge_manual(queue, CFG, counts)
    assert len(queue) == 1


def test_manual_lead_skips_a_role_the_queue_already_has(tmp_path, monkeypatch):
    monkeypatch.setattr(js, "HOME", tmp_path)
    (tmp_path / "manual_leads.json").write_text(json.dumps({"leads": [
        _lead(company="JP Morgan Chase", title="Sr. Quant Analyst", link="https://other/2")]}), encoding="utf-8")
    queue = [{"id": "JPMorgan Chase:9", "company": "JPMorgan Chase", "role": "Senior Quantitative Analyst",
              "link": "https://jpmc/9", "state": "dismissed"}]
    counts = {}
    js._merge_manual(queue, CFG, counts)
    assert counts["manual_added"] == 0 and len(queue) == 1


def test_manual_leads_file_rows_are_complete():
    d = json.loads((Path(__file__).resolve().parent / "data" / "manual_leads.json").read_text(encoding="utf-8"))
    for r in d["leads"]:
        assert all(r.get(k) for k in ("id", "company", "title", "location", "link", "posted")), r
        assert "?" not in r["link"] and "utm_" not in r["link"]
