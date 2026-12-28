"""Boards added or moved on Dec 28: APS, Municipal Credit Union, BNP Paribas US page, Mutual of Omaha on Workday."""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
CFG = json.loads((HERE / "data" / "config.json").read_text(encoding="utf-8"))
UNSUP = json.loads((HERE / "data" / "unsupported.json").read_text(encoding="utf-8"))
BY = {c["name"]: c for c in CFG["companies"]}


def test_new_boards_present():
    assert BY["Arizona Public Service"]["ats"] == "successfactors"
    assert BY["Municipal Credit Union"]["ats"] == "adp_wfn"
    assert BY["BNP Paribas"]["ats"] == "careers_page"


def test_mutual_of_omaha_reads_workday():
    m = BY["Mutual of Omaha"]
    assert m["ats"] == "workday" and m["host"] == "mutualofomaha.wd108.myworkdayjobs.com" and m["site"] == "External"


def test_not_covered_list_updated():
    names = {u["name"] for u in UNSUP["companies"]}
    assert "Norinchukin Bank" in names and "BNP Paribas" not in names
