import json
from pathlib import Path

HERE = Path(__file__).parent
ADDED = {
    "Timberland Bancorp": {"ats": "paycom", "portal": "d667d73d82a4105e2119112c8746b035"},
    "Teacher Retirement System of Texas": {"ats": "csod", "corp": "trs", "site": 5},
    "First Mid Bank & Trust": {"ats": "paycor", "client_id": "8a7882675026210e015048c2cef709a2"},
}


def test_resolved_boards_in_config():
    cfg = {c["name"]: c for c in json.loads((HERE / "data" / "config.json").read_text(encoding="utf-8"))["companies"]}
    for name, fields in ADDED.items():
        assert {k: v for k, v in cfg[name].items() if k != "name"} == fields


def test_resolved_boards_off_not_covered():
    names = {c["name"] for c in json.loads((HERE / "data" / "unsupported.json").read_text(encoding="utf-8"))["companies"]}
    assert not names & set(ADDED)
    assert "Ohio Housing Finance Agency" in names  # its link goes to the whole State of Ohio board
