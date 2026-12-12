"""Offline checks for lca_sponsors.py (2026-12-12): names, title filter, NYC metro test, tracked-name match and a tiny build."""
import datetime
import json

import pytest

import lca_sponsors as L


def test_display_name_strips_legal_suffixes():
    assert L.display_name("NUMERAXIAL LLC") == "Numeraxial"
    assert L.display_name("TWO SIGMA INVESTMENTS, LP") == "Two Sigma Investments"
    assert L.display_name("Acme Capital Management, L.L.C.") == "Acme Capital Management"


@pytest.mark.parametrize("title,soc,naics,ok", [
    ("Quantitative Analyst", "15-2041.00", "523920", True),
    ("Financial Analyst", "13-2051", "522110", True),       # broad title at a NAICS 52 employer
    ("Financial Analyst", "13-2051", "541511", False),      # broad title at an IT firm
    ("Market Risk Associate", "13-2054", "541511", True),   # strong title at a fintech/consulting NAICS
    ("Cyber Risk Analyst", "13-2054", "522110", False),
    ("Software Engineer, Trading", "15-1252", "523110", False),
    ("Quant Researcher", "15-2041", "622110", False),       # hospital: not finance
])
def test_title_match(title, soc, naics, ok):
    assert L.title_match(title, soc, naics) is ok


def test_nyc_metro():
    assert L.in_nyc("NY", "New York County", "New York")
    assert L.in_nyc("NJ", "", "Harrison")
    assert L.in_nyc("CT", "Fairfield", "Stamford")
    assert not L.in_nyc("NY", "Albany", "Albany")
    assert not L.in_nyc("IL", "Cook", "Chicago")


def test_covered_uses_prefix_of_six_letters():
    keys = {"janestreet", "citi"}
    assert L.covered("janestreetgroup", keys)
    assert not L.covered("citizensbank", keys)  # 'citi' is too short to match on prefix


def test_annual_wage():
    assert L.annual("40", "Hour") == 83200
    assert L.annual("$120,000.00", "Year") == 120000
    assert L.annual("x", "Year") is None


def test_build_ranks_nyc_first_and_marks_tracked(tmp_path, monkeypatch):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["CASE_NUMBER", "CASE_STATUS", "DECISION_DATE", "VISA_CLASS", "JOB_TITLE", "SOC_CODE", "EMPLOYER_NAME",
               "TRADE_NAME_DBA", "NAICS_CODE", "WORKSITE_CITY", "WORKSITE_COUNTY", "WORKSITE_STATE",
               "WAGE_RATE_OF_PAY_FROM", "WAGE_UNIT_OF_PAY", "PW_WAGE_LEVEL"])
    d = datetime.datetime(2026, 6, 1)
    for row in [("I-1", "Certified", d, "H-1B", "Risk Analyst", "13-2054", "ACME RISK LLC", "", 523920, "Chicago", "Cook", "IL", 90000, "Year", "II"),
                ("I-2", "Certified", d, "H-1B", "Quantitative Analyst", "15-2041", "SMALL QUANT LLC", "", 523920, "New York", "New York", "NY", 95000, "Year", "II"),
                ("I-3", "Certified", d, "H-1B", "Market Risk Associate", "13-2054", "JANE STREET GROUP, LLC", "", 523110, "New York", "New York", "NY", 200000, "Year", "III"),
                ("I-4", "Withdrawn", d, "H-1B", "Quant", "13-2054", "WITHDRAWN CAPITAL LP", "", 523920, "New York", "New York", "NY", 1, "Year", "I")]:
        ws.append(row)
    src = tmp_path / "LCA_Disclosure_Data_FY2026_Q4.xlsx"
    wb.save(src)
    monkeypatch.setattr(L, "OUT", tmp_path / "out.json")
    L.build(type("A", (), {"files": [str(src)], "fy": [], "perm": None})())
    emp = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))["employers"]
    by = {e["name"]: e for e in emp}
    assert set(by) == {"Jane Street Group", "Small Quant", "Acme Risk"}  # the withdrawn case is dropped
    assert emp[-1]["name"] == "Acme Risk" and emp[-1]["region"] == "us"  # NYC metro ranks first
    assert by["Jane Street Group"]["status"] == "tracked" and "rank" not in by["Jane Street Group"]
    assert by["Small Quant"]["status"] == "new" and by["Small Quant"]["rank"] == 1


def test_names_shards_cover_every_new_employer(tmp_path, monkeypatch, capsys):
    emp = [{"name": f"Firm {i}", "status": "new", "region": "nyc" if i < 5 else "us"} for i in range(23)]
    emp.append({"name": "Tracked", "status": "tracked", "region": "nyc"})
    out = tmp_path / "c.json"
    out.write_text(json.dumps({"employers": emp}), encoding="utf-8")
    monkeypatch.setattr(L, "OUT", out)
    got = []
    for i in range(4):
        L.names(type("A", (), {"region": "all", "limit": 0, "offset": 0, "shard": f"{i}/4"})())
        got += capsys.readouterr().out.split("\n")
    assert sorted(x for x in got if x) == sorted(e["name"] for e in emp if e["status"] == "new")
