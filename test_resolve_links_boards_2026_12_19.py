import json
from pathlib import Path

HERE = Path(__file__).parent
ADDED = {
    "Meridiam Infrastructure North": {"ats": "recruitee", "slug": "meridiam"},
    "3i": {"ats": "workday", "host": "3i.wd103.myworkdayjobs.com", "tenant": "3i", "site": "Intern_Career"},
    "QIC US Investment Services": {"ats": "oracle", "host": "ejbe.fa.ap1.oraclecloud.com", "site": "CX_1"},
}


def _load(name):
    return json.loads((HERE / "data" / name).read_text(encoding="utf-8"))


def test_boards_from_saved_careers_pages():
    cfg = {c["name"]: c for c in _load("config.json")["companies"]}
    for name, fields in ADDED.items():
        assert {k: v for k, v in cfg[name].items() if k != "name"} == fields


def test_phh_counted_under_onity():
    assert _load("merged_employers.json")["employers"]["PHH Mortgage"]["parent"] == "Onity Group"
    names = {c["name"] for c in _load("unsupported.json")["companies"]}
    assert not names & (set(ADDED) | {"PHH Mortgage"})
