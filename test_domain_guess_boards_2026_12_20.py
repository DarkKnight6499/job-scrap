import json
from pathlib import Path

HERE = Path(__file__).parent
ADDED = {
    "TransGlobal Insurance Agency": ("isolvedhire", "host", "transglobalus.isolvedhire.com"),
    "LifeSci Capital": ("lever", "slug", "lifescipartners"),
    "Daiwa Corporate Advisory": ("workable", "slug", "dcadvisory"),
    "Primary Venture Management": ("ashby", "slug", "primary"),
    "Orion Resource Partners": ("bamboohr", "slug", "orionrp"),
    "Meridian Bank": ("bamboohr", "slug", "meridianbanker"),
    "Greenoaks Capital Partners": ("trakstar", "slug", "greenoaks"),
}


def _load(name):
    return json.loads((HERE / "data" / name).read_text(encoding="utf-8"))


def test_website_stem_boards_polled():
    cfg = {c["name"]: c for c in _load("config.json")["companies"]}
    for name, (ats, key, val) in ADDED.items():
        assert cfg[name]["ats"] == ats and cfg[name][key] == val


def test_website_stem_boards_off_not_covered():
    assert not {c["name"] for c in _load("unsupported.json")["companies"]} & set(ADDED)
