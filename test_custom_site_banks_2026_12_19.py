"""Boards found 2026-12-19 for Not covered firms with their own careers pages: FirstBank (Cornerstone site 3), Needham
(tal.net vacancy 3) and Cape Cod 5 (UKG). Each read jobs from GitHub's runners that day."""
import json
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"


def _load(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def test_boards_are_polled_and_off_not_covered():
    cfg = {c["name"]: c for c in _load("config.json")["companies"]}
    listed = {c["name"] for c in _load("unsupported.json")["companies"]}
    assert cfg["First BanCorp"] == {"name": "First BanCorp", "ats": "csod", "corp": "firstbankpr", "site": 3}
    assert cfg["Needham & Company"]["host"] == "needhamandco.tal.net" and cfg["Needham & Company"]["vacancies"] == [3]
    assert cfg["Cape Cod 5"]["board"].startswith("https://recruiting.ultipro.com/CAP1015CCFC/JobBoard/")
    assert not {"First BanCorp", "Needham & Company", "Cape Cod 5", "FirstBank Puerto Rico"} & listed
    assert _load("merged_employers.json")["employers"]["FirstBank Puerto Rico"]["parent"] == "First BanCorp"
