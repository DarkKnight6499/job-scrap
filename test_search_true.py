"""Keyword-searched boards say `"search": true` and are queried with the global title list."""
import json
import pathlib

import job_scout as js

CFG = json.loads((pathlib.Path(__file__).parent / "data" / "config.json").read_text(encoding="utf-8"))


def test_no_board_carries_a_per_board_term_list():
    lists = [c["name"] for c in CFG["companies"] if isinstance(c.get("search"), list)]
    assert lists == []


def test_search_true_uses_the_global_title_list(monkeypatch):
    monkeypatch.setattr(js, "TITLE_TERMS", ["treasury", "market risk"])
    assert js._terms({"name": "X", "search": True}) == ["treasury", "market risk"]
    assert js._terms({"name": "X"}) == [""]


def test_search_true_loads_the_title_list_when_a_tool_skipped_startup(monkeypatch):
    monkeypatch.setattr(js, "TITLE_TERMS", [])
    monkeypatch.setattr(js, "HOME", pathlib.Path(__file__).parent / "data")
    assert js._terms({"name": "X", "search": True}) == list(dict.fromkeys(t for t in CFG["filters"]["title_include"] if t))
