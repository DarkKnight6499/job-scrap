import json
from pathlib import Path

CFG = json.loads((Path(__file__).resolve().parent / "data" / "config.json").read_text(encoding="utf-8"))


def entry(name):
    return next(c for c in CFG["companies"] if c["name"] == name)


def test_performance_trust_reads_its_paylocity_board():
    c = entry("Performance Trust Capital Partners")
    assert c["ats"] == "paylocity" and "ce0fec70-68dc-4649-bf49-6ff58bb58dc4" in c["board"]


def test_treliant_reads_both_icims_portals():
    assert entry("Treliant")["hosts"] == ["careers-treliant.icims.com", "capitalmarkets-treliant.icims.com"]


def test_happen_bank_is_lendingclubs_new_name():
    merged = json.loads((Path(__file__).resolve().parent / "data" / "merged_employers.json").read_text(encoding="utf-8"))
    assert merged["employers"]["Happen Bank"]["parent"] == "LendingClub"
    assert entry("LendingClub")["tenant"] == "happen"
