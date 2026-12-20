import json
from pathlib import Path

HERE = Path(__file__).parent
ADDED = {
    "NEPC": "ukg", "Annaly": "ukg", "American First Finance": "jobvite", "ReadyCap Commercial": "workday",
    "One William Street Capital Management": "greenhouse", "Commonfund": "adp_wfn",
    "Rubicon Carbon Management": "greenhouse", "Boston Trust Walden": "adp_wfn",
}


def _load(name):
    return json.loads((HERE / "data" / name).read_text(encoding="utf-8"))


def test_own_boards_polled():
    cfg = {c["name"]: c["ats"] for c in _load("config.json")["companies"]}
    for name, ats in ADDED.items():
        assert cfg.get(name) == ats


def test_own_boards_off_not_covered():
    names = [c["name"] for c in _load("unsupported.json")["companies"]]
    assert not set(names) & set(ADDED)
    assert "Mega Branch" in names  # megabankusa.com is a different bank's ADP board


def test_cf_private_equity_under_commonfund():
    assert _load("merged_employers.json")["employers"]["CF Private Equity"]["parent"] == "Commonfund"
    assert "CF Private Equity" not in {c["name"] for c in _load("unsupported.json")["companies"]}
