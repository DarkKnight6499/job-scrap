#!/usr/bin/env python3
"""CFA Institute Job Board (careers.cfainstitute.org) as a lead source and an employer-discovery feed.

The board mixes many employers, and the scout keys every queue entry to one config company, so it is not a polled board.
Two outputs instead:
- data/cfa_jobs.json: every US row that passes the scout's title and location filters, for `find_postings.py collect` (source cfa-board).
- data/cfa_candidates.json: the rows at employers not yet in config or aliases, for `discover_boards.py --from-cfa`.

    py -3 cfa_candidates.py [--terms "treasury,liquidity risk"] [--dry-run]

Needs curl through Git bash: urllib and curl started directly from Python get a Cloudflare 403 on this host (verified 2026-11-25).
"""
import argparse
import html
import json
import re
import shlex
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import atomic_json
import job_scout
from linkedin_guest_search import CONFIG, board_companies, covered, known_keys, norm

# --- config ---
BASE = "https://careers.cfainstitute.org/jobs/"
SITE_ID = "24088"       # the board's own id, in every pagination link
LOCATION = "United States"
PAGE_MAX = 100          # results per request; 250 falls back to 25 (verified 2026-11-25)
MAX_PAGES = 3           # 300 results per term is far above what any of these terms return in the US
PAUSE_S = 1.5
CURL_TIMEOUT_S = 40
GIT_BASH = r"C:\Program Files\Git\bin\bash.exe"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"
TERMS = [
    "treasury", "liquidity risk", "asset liability", "interest rate risk", "market risk", "model risk", "model validation",
    "counterparty", "fixed income", "capital planning", "stress testing", "balance sheet", "regulatory reporting", "quantitative",
    "derivatives", "credit risk", "risk analyst", "financial analyst", "fp&a", "investor relations", "corporate development",
    "finance manager", "private credit",
]
US_MARKERS = ("united states", "usa")
OUT = Path(__file__).resolve().parent / "data" / "cfa_candidates.json"
JOBS_OUT = Path(__file__).resolve().parent / "data" / "cfa_jobs.json"
ALIASES = Path(r"D:\Code\Resume\_Reference\Company_Aliases.json")
# --- end config ---

CARD_SPLIT = 'class="job-card"'
COMPANY_RE = re.compile(r'class="company-name">(.*?)</div>', re.S)
TITLE_RE = re.compile(r'class="v3-job-select">(.*?)</button>', re.S)
LOCATION_RE = re.compile(r'meta-location">.*?</i>\s*(.*?)\s*</span>', re.S)
ID_RE = re.compile(r'data-job-id="(\d+)"')


def alias_groups():
    """Same-employer name groups; "Aon Corporation" must count as covered when config has "Aon"."""
    try:
        return [[norm(n) for n in g] for g in json.loads(ALIASES.read_text(encoding="utf-8"))["groups"]]
    except Exception as e:  # noqa: BLE001
        print("aliases not read:", e, file=sys.stderr)
        return []


def is_covered(company, boards, groups):
    if covered(company, boards):
        return True
    n = norm(company)
    return any(any(n == m or (len(m) > 4 and (n.startswith(m) or m.startswith(n))) for m in g) and any(m in boards for m in g) for g in groups)


def fetch(term, start):
    q = {"keywords": term, "location": LOCATION, "site_id": SITE_ID, "max": PAGE_MAX, "str": start, "vnet": 0, "long": 1}
    url = BASE + "?" + urllib.parse.urlencode(q)
    # curl started straight from Python gets Cloudflare 403 here while the same curl started through Git bash gets 200 (cause unknown, verified 2026-11-25)
    cmd = f"curl -s -L -m {CURL_TIMEOUT_S} -A {shlex.quote(UA)} {shlex.quote(url)}"
    # CREATE_NO_WINDOW: the parent is started detached, so each child console program would otherwise open a visible window
    out = subprocess.run([GIT_BASH, "-c", cmd], capture_output=True, timeout=CURL_TIMEOUT_S + 20,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return out.stdout.decode("utf-8", "ignore")


def parse(page):
    rows = []
    for card in page.split(CARD_SPLIT)[1:]:
        jid, co, ti, lo = ID_RE.search(card), COMPANY_RE.search(card), TITLE_RE.search(card), LOCATION_RE.search(card)
        if not (jid and co and ti):
            continue  # cards without a company (aggregator rows) cannot be matched to a board
        rows.append(dict(
            id=jid.group(1), company=html.unescape(co.group(1)).strip(), title=html.unescape(ti.group(1)).strip(),
            location=re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", lo.group(1)))).strip() if lo else "",
            link=f"https://careers.cfainstitute.org/jobs/view/{jid.group(1)}/"))
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--terms", help="comma-separated search terms instead of the default list")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    terms = [t.strip() for t in a.terms.split(",") if t.strip()] if a.terms else TERMS
    known, boards, groups = known_keys(), board_companies(), alias_groups()
    seen, found = set(), []
    for term in terms:
        before = len(found)
        for p in range(MAX_PAGES):
            page = fetch(term, p * PAGE_MAX + 1)
            rows = parse(page)
            for r in rows:
                if r["id"] in seen or not any(m in r["location"].lower() for m in US_MARKERS):
                    continue
                seen.add(r["id"])
                r["query"] = term
                r["tracked"] = (norm(r["company"]), norm(r["title"])) in known
                r["has_board"] = is_covered(r["company"], boards, groups)
                found.append(r)
            if len(rows) < PAGE_MAX:
                break
            time.sleep(PAUSE_S)
        print(f"{term}: {len(found) - before} new US rows", flush=True)
        time.sleep(PAUSE_S)
    fresh = [r for r in found if not r["tracked"] and not r["has_board"]]
    employers = sorted({r["company"] for r in fresh})
    filters = json.loads(CONFIG.read_text(encoding="utf-8")).get("filters", {})
    leads = [r for r in found if not r["tracked"] and job_scout.matches(dict(title=r["title"], location=r["location"], link=r["link"]), filters)]
    print(f"{len(found)} US rows, {sum(r['has_board'] for r in found)} at companies already in config, {len(fresh)} at {len(employers)} new employers; "
          f"{len(leads)} untracked rows pass the scout title and location filters")
    if not a.dry_run:
        atomic_json.write(OUT, fresh)
        atomic_json.write(JOBS_OUT, leads)
        print("wrote", OUT, "and", JOBS_OUT)
    for name in employers[:60]:
        print(" ", name, flush=True)


if __name__ == "__main__":
    sys.exit(main())
