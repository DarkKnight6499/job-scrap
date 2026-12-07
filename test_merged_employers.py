"""data/merged_employers.json: every merged, renamed or duplicate employer points at a parent that is polled or
still listed, and none of them sits on the 'Not covered' list under its own name."""
import json
from pathlib import Path

import update_unsupported as uu

DATA = Path(__file__).resolve().parent / "data"


def _load(name):
    return json.load(open(DATA / name, encoding="utf-8"))


def test_parents_are_polled_or_listed():
    polled = {c["name"] for c in _load("config.json")["companies"]}
    listed = {c["name"] for c in _load("unsupported.json")["companies"]}
    for name, e in _load("merged_employers.json")["employers"].items():
        assert e.get("why"), name
        assert e["parent"] is None or e["parent"] in polled | listed, (name, e["parent"])


def test_merged_names_are_not_on_the_unsupported_list():
    listed = {uu.norm(c["name"]) for c in _load("unsupported.json")["companies"]}
    assert not listed & uu.merged_names(DATA / "merged_employers.json")


def test_covered_names_include_merged_without_the_laptop_alias_file(monkeypatch, tmp_path):
    monkeypatch.setattr(uu, "ALIASES", tmp_path / "missing.json")
    assert uu.norm("Veritex Community Bank") in uu.covered_names()
