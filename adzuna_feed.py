#!/usr/bin/env python3
"""Adzuna job search as a lead feed for Not covered employers (2026-12-13).

About 2,200 employers in data/unsupported.json have no job board the scout can read. Adzuna's job search API
(developer.adzuna.com) gathers US job ads from many sites, so a few searches for the roles the scout looks for, kept
to ads whose employer is one of those Not covered firms, catches roles they post anywhere Adzuna sees.

Key: a free Adzuna developer key, read from the environment (ADZUNA_APP_ID, ADZUNA_APP_KEY; in GitHub, repository
secrets of the same names). With no key the feed prints a notice and writes nothing. The key never appears in logs.
Terms (developer.adzuna.com/docs/terms_of_service, read 2026-12-13): personal job search use is allowed with the free
key; each listing shown must say it came from Adzuna, so queued rows carry source "adzuna-api" and the Platform
"Adzuna", and their links are Adzuna's own redirect links. Free keys have small daily limits, so a run makes at most
MAX_CALLS requests.

Output: data/adzuna_jobs.json, rows whose employer core name (lca_sponsors.core) matches a Not covered employer, that
pass the scout's title and location filters and are not in queue.json; each kept KEEP_DAYS after it was first read.
The scout merges them into queue.json (_merge_recruiter with the Adzuna feed).

    ADZUNA_APP_ID=... ADZUNA_APP_KEY=... python adzuna_feed.py [--dry-run]
"""
import argparse
import json
import os
import sys
import time
import urllib.parse
from datetime import date, timedelta
from pathlib import Path

import atomic_json
import job_scout
from lca_sponsors import core

# --- config ---
HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
CONFIG = DATA / "config.json"
QUEUE = DATA / "queue.json"
UNSUPPORTED = DATA / "unsupported.json"
JOBS_OUT = DATA / "adzuna_jobs.json"
STATE = DATA / "adzuna_state.json"
API = "https://api.adzuna.com/v1/api/jobs/us/search/{page}"
QUERIES = ["risk analyst", "market risk", "credit risk", "quantitative analyst", "model validation", "treasury analyst",
           "asset liability", "valuation analyst", "derivatives", "financial analyst", "liquidity risk", "portfolio analyst"]
PAGES = 2                     # 50 ads a page, newest first
MAX_DAYS_OLD = 7
MAX_CALLS = 30                # per run; free keys allow a few hundred a day
PAUSE_S = 2.5                 # free keys allow about 25 requests a minute
KEEP_DAYS = 30
# --- end config ---


def search(app_id, app_key, query, page, fetch=None):
    q = urllib.parse.urlencode({"app_id": app_id, "app_key": app_key, "results_per_page": 50, "what_phrase": query,
                                "max_days_old": MAX_DAYS_OLD, "sort_by": "date", "content-type": "application/json"})
    url = API.format(page=page) + "?" + q
    if fetch:
        return fetch(url)
    return job_scout.http(url, timeout=30, headers={"Accept": "application/json"})


def to_row(ad, employer):
    loc = ((ad.get("location") or {}).get("display_name") or "").strip()
    return dict(id=f"adzuna-{ad.get('id')}", company=employer, adzuna_company=(ad.get("company") or {}).get("display_name", ""),
                title=" ".join(str(ad.get("title") or "").split()), location=loc or job_scout.LOCATION_UNKNOWN,
                link=ad.get("redirect_url") or "", posted=str(ad.get("created") or "")[:10], posted_exact=True,
                salary="", recruiter="Adzuna", source="adzuna-api")


def not_covered():
    """{core name: Not covered employer name}."""
    out = {}
    for c in json.loads(UNSUPPORTED.read_text(encoding="utf-8"))["companies"]:
        k = core(c["name"])
        if k and len(k) >= 4:
            out.setdefault(k, c["name"])
    return out


def tracked_keys():
    try:
        return {(core(e.get("company")), "".join(ch for ch in str(e.get("role", "")).lower() if ch.isalnum()))
                for e in json.loads(QUEUE.read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        return set()


def passes(row, filters):
    loc = row["location"]
    unknown = loc == job_scout.LOCATION_UNKNOWN
    return job_scout.matches(dict(title=row["title"], location="United States" if unknown else loc, link=row["link"]), filters)


def collect(app_id, app_key, wanted, fetch=None, sleep=time.sleep):
    """Rows for Not covered employers from the searches; (rows, ads read, calls made, failed calls)."""
    rows, seen, ads, calls, failed = {}, set(), 0, 0, 0
    for query in QUERIES:
        for page in range(1, PAGES + 1):
            if calls >= MAX_CALLS:
                return list(rows.values()), ads, calls, failed
            calls += 1
            try:
                data = search(app_id, app_key, query, page, fetch)
            except Exception as e:  # noqa: BLE001  never print the URL: it holds the key
                failed += 1
                print(f"! {query} page {page}: {type(e).__name__} {getattr(e, 'code', '')}", file=sys.stderr)
                break
            finally:
                sleep(PAUSE_S)
            results = data.get("results") or []
            for ad in results:
                ads += 1
                if ad.get("id") in seen:
                    continue
                seen.add(ad.get("id"))
                employer = wanted.get(core((ad.get("company") or {}).get("display_name", "")))
                if employer:
                    rows[ad["id"]] = to_row(ad, employer)
            if len(results) < 50:
                break
    return list(rows.values()), ads, calls, failed


def run(a):
    app_id, app_key = os.environ.get("ADZUNA_APP_ID", "").strip(), os.environ.get("ADZUNA_APP_KEY", "").strip()
    if not (app_id and app_key):
        print("adzuna: no ADZUNA_APP_ID / ADZUNA_APP_KEY set; nothing read")
        return 0
    filters = json.loads(CONFIG.read_text(encoding="utf-8")).get("filters", {})
    rows, ads, calls, failed = collect(app_id, app_key, not_covered())
    tracked = tracked_keys()
    today = date.today().isoformat()
    ok = [dict(r, first_seen=today) for r in rows if passes(r, filters)
          and (core(r["company"]), "".join(ch for ch in r["title"].lower() if ch.isalnum())) not in tracked]
    print(f"adzuna: {calls} searches, {ads} ads, {len(rows)} from Not covered employers, {len(ok)} pass the filters", flush=True)
    for r in sorted(ok, key=lambda r: r["posted"], reverse=True):
        print(f"  {r['company']} | {r['title']} | {r['location']} | {r['posted']}")
    if a.dry_run:
        return 1 if failed and failed == calls else 0
    cutoff = (date.today() - timedelta(days=KEEP_DAYS)).isoformat()
    old = json.loads(JOBS_OUT.read_text(encoding="utf-8")) if JOBS_OUT.exists() else []
    first = {r.get("id"): r.get("first_seen") for r in old}
    ok = [dict(r, first_seen=first.get(r["id"]) or r["first_seen"]) for r in ok]
    have = {r["id"] for r in ok}
    kept = [r for r in old if r.get("first_seen", "") >= cutoff and r.get("id") not in have] + ok
    atomic_json.write(str(JOBS_OUT), kept)
    atomic_json.write(str(STATE), dict(read_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
    print("wrote", JOBS_OUT.name, len(kept), "rows")
    return 1 if failed and failed == calls else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="read and print, write nothing")
    return run(ap.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
