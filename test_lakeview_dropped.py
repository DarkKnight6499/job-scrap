"""Lakeview Loan Servicing's page sits on Bayview's Jibe site, which the Bayview board already reads."""
import json
import pathlib

CFG = pathlib.Path(__file__).parent / "data" / "config.json"


def test_lakeview_is_read_through_bayview_only():
    by_name = {c["name"]: c for c in json.loads(CFG.read_text())["companies"]}
    assert "Lakeview Loan Servicing" not in by_name
    assert by_name["Bayview"]["ats"] == "jibe" and by_name["Bayview"]["host"] == "careers.bayview.com"
