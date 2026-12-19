#!/usr/bin/env python3
"""Add one keyword to the search list every keyword-searched board uses: filters.title_include in data/config.json
(idempotent).

    py -3 -X utf8 add_search_term.py "spring 2027"
Why: Workday, Oracle and similar boards (`"search": true` in config) are queried with every title_include term, so a
term missing from that list is never fetched. title_include is also the title filter, so the term lets matching titles
through as well. Boards have no per-board lists: job_scout._terms() never read them, and they were removed 2026-12-19.
"""
import json
import sys
from pathlib import Path

# ---- config ----
CONFIG = Path(__file__).resolve().parent / "data" / "config.json"
# ---- end config ----


def main():
    term = sys.argv[1].lower()
    cfg = json.load(open(CONFIG, encoding="utf-8"))
    terms = cfg["filters"].setdefault("title_include", [])
    if term in [t.lower() for t in terms]:
        print("already in filters.title_include")
        return
    terms.append(term)
    json.dump(cfg, open(CONFIG, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    print(f"added to filters.title_include ({len(terms)} terms)")


if __name__ == "__main__":
    main()
