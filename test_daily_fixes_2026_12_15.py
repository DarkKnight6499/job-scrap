import json
from pathlib import Path

import job_scout

CFG = json.loads((Path(__file__).resolve().parent / "data" / "config.json").read_text(encoding="utf-8"))
F = CFG["filters"]


def ok(title):
    return job_scout.matches({"title": title, "location": "New York, NY"}, F)


def test_structurer_titles_match():
    assert ok("Structurer") and ok("Corporate Structurer")


def test_software_dropped_unless_quantitative_analyst():
    assert ok("Quantitative Analyst / Software Developer")
    assert not ok("Software Engineer")
    assert not ok("Quantitative Risk Software Engineer")


def test_first_merchants_reads_its_own_ukg_board():
    fm = next(c for c in CFG["companies"] if c["name"] == "First Merchants")
    assert fm["ats"] == "ukg" and "FIR1024FRME" in fm["board"]


def test_fintools_careers_page_watched():
    mit = next(c for c in CFG["companies"] if c["name"] == "Montgomery Investment Technology")
    assert mit["ats"] == "careers_page" and mit["pages"] == ["https://www.fintools.com/about/careers/"]
