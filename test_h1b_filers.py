"""Rows at employers with certified H-1B filings for finance titles get an "H-1B filer" tag, and the
"H-1B filers only" chip keeps just those rows and postings that say they sponsor."""
import json
import re
from types import SimpleNamespace

import job_scout as js
import lca_sponsors as L


def test_finance_title_ignores_naics_and_drops_tech_titles():
    assert L.finance_title("Vice President, Market Risk Coverage Lead", "13-2054.00")
    assert L.finance_title("Associate", "13-2051.00")  # by SOC code
    assert not L.finance_title("Software Engineer III", "15-1252.00")
    assert not L.finance_title("Cyber Risk Analyst", "13-2054.00")


def test_filer_index_sums_entity_variants():
    idx = L.FilerIndex({"capitaloneservices": [1714, 94], "capitalonenationalassociation": [985, 12],
                        "huntington": [204, 24], "jpmorgan": [6907, 1443], "acme": [3, 0]})
    assert idx.counts("Capital One") == (2699, 106)
    assert idx.counts("Huntington Bancshares") == (204, 24)  # the filer's name is a prefix of the queue's
    assert idx.counts("JPMorgan Chase") == (6907, 1443)
    assert idx.counts("Acme") == (3, 0)
    assert idx.counts("Nobody Corp") is None


def test_brand_aliases_join_queue_and_lca_names():
    for queue_name, lca_name in [("Moody's", "Moody's Analytics, Inc."), ("EY", "Ernst & Young U.S. LLP"),
                                 ("JLL", "Jones Lang LaSalle Americas, Inc."), ("Lowe's", "Lowe's Companies, Inc."),
                                 ("Rutgers University", "Rutgers, The State University of New Jersey")]:
        assert L.core(queue_name) == L.core(lca_name), queue_name


def test_filers_command_counts_certified_h1b_only(tmp_path):
    src = tmp_path / "LCA_Disclosure_Data_FY2026_Q3.csv"
    head = "CASE_NUMBER,CASE_STATUS,DECISION_DATE,VISA_CLASS,JOB_TITLE,SOC_CODE,EMPLOYER_NAME,NAICS_CODE\n"
    lines = ["1,Certified,2025-11-14,H-1B,Market Risk Analyst,13-2054.00,Acme Capital LLC,551112",
             "2,Certified,2026-01-02,H-1B,Software Engineer,15-1252.00,Acme Capital LLC,551112",
             "2,Certified,2026-01-02,H-1B,Software Engineer,15-1252.00,Acme Capital LLC,551112",  # same case twice
             "3,Denied,2026-01-03,H-1B,Market Risk Analyst,13-2054.00,Acme Capital LLC,551112",
             "4,Certified,2026-02-03,E-3 Australian,Market Risk Analyst,13-2054.00,Acme Capital LLC,551112",
             "5,Certified,2026-03-04,H-1B,Nurse,29-1141.00,Small Clinic Inc,6221"]
    src.write_text(head + "\n".join(lines) + "\n", encoding="utf-8")
    out = tmp_path / "filers.json"
    L.filers(SimpleNamespace(files=[str(src)], out=str(out)))
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["employers"] == {"acme": [2, 1]}  # Small Clinic: no finance title and under the total floor
    assert data["window"] == ["2025-11", "2026-03"]


def row(i, **kw):
    e = dict(id=f"X:{i}", company="Acme Capital", role=f"Risk Analyst {i}", location="New York, NY", link=f"https://example.com/{i}",
             source="job-scout", state="new", first_seen="2026-12-01", posted="2026-12-01", kw_hits=[],
             sponsorship_status="Unclear", sponsorship_evidence="", closed_on=None)
    e.update(kw)
    return e


def _page(tmp_path, monkeypatch, rows, compact=True):
    monkeypatch.setattr(js, "HOME", tmp_path)
    (tmp_path / "h1b_filers.json").write_text(json.dumps(
        {"window": ["2024-07", "2026-06"], "employers": {"acme": [120, 30], "tech": [500, 0]}}), encoding="utf-8")
    out = tmp_path / "index.html"
    js.write_queue_html(rows, str(out), compact=compact)
    return out.read_text(encoding="utf-8")


def test_tag_and_row_flag(tmp_path, monkeypatch):
    rows = [row(0), row(1, company="Tech Inc"), row(2, sponsorship_status="OPT Only"),
            row(3, company="Nobody LLC", sponsorship_status="Allowed"), row(4, company="Nobody LLC")]
    text = _page(tmp_path, monkeypatch, rows)
    m = re.search(r'<script type="application/json" id="rowData">(.*?)</script>', text, re.S)
    data = json.loads(m.group(1).replace("<\\/", "</"))
    k = data["keys"]
    got = {r[k["jid"]]: r.get(k["h1b"]) for r in data["sections"]["new"]}
    # Acme filed finance titles; Tech only others; the No H1B posting wins; a posting that says it sponsors counts
    assert got == {"X:0": 1, "X:1": None, "X:2": None, "X:3": 1, "X:4": None}
    assert text.count("H-1B filer<") == 1 and "30 certified H-1B filings" in text and "2024-07 to 2026-06" in text
    assert '<input type="checkbox" id="h1bBtn"> H-1B filers only' in text and "jobScoutH1bOnly" in text


def test_full_markup_tags_without_the_chip(tmp_path, monkeypatch):
    text = _page(tmp_path, monkeypatch, [row(0)], compact=False)
    assert 'class="h1bbadge"' in text and 'id="h1bBtn"' not in text


def test_missing_filer_file_tags_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(js, "HOME", tmp_path)
    out = tmp_path / "index.html"
    js.write_queue_html([row(0)], str(out), compact=True)
    assert 'class="h1bbadge"' not in out.read_text(encoding="utf-8")
