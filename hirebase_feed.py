#!/usr/bin/env python3
"""Hirebase Jobs API as a daily lead feed (2026-12-16): risk, ALM, treasury and quant roles in the US that Hirebase
marks as visa sponsored, posted in the last week.

Hirebase (hirebase.org) indexes jobs from company career sites and ATS boards, including many employers on the Not
covered list. Its search API is POST https://api.hirebase.org/v2/jobs/search with the key in the x-api-key header.
Every job returned costs one unit of the plan's allowance; the free plan has 1,000 jobs a month and stops hard at the
limit. So one search a day, capped at DAILY_CAP jobs, and a month cap below the allowance kept in the state file.

The key comes from the HIREBASE_API_KEY environment variable (a GitHub secret in the workflow). With no key the run
prints one line and exits 0, so the workflow stays green until the account exists. The key is never printed or saved.

Output: data/hirebase_jobs.json, rows that pass the scout's title and location filters and are not in queue.json
(same company and title, or same link), each kept KEEP_DAYS after it was first read. The scout merges them into
queue.json (_merge_hirebase). Each row keeps Hirebase's visa flag and the sponsorship the scout's own classifier reads
from the job description, but not the description itself. Links are the employer's own apply pages.
data/hirebase_state.json: when it last read, and the units used this month.

    python hirebase_feed.py [--limit 30] [--days 7] [--dry-run]
    python hirebase_feed.py --show-query       # print the request body and exit (no key needed)
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import atomic_json
import identity_lib
import job_scout

# --- config ---
HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
CONFIG = DATA / "config.json"
QUEUE = DATA / "queue.json"
JOBS_OUT = DATA / "hirebase_jobs.json"
STATE = DATA / "hirebase_state.json"
API = "https://api.hirebase.org/v2/jobs/search"
KEY_ENV = "HIREBASE_API_KEY"
DAILY_CAP = 30          # jobs asked for per run; one unit each
DAYS = 7                # low daily volume; a job re-read on later days costs a unit again
MONTH_CAP = 950         # stop below the free plan's 1,000 jobs a month
KEEP_DAYS = 45
# Hirebase ORs these; quoted entries match the exact phrase, a leading "-" excludes.
TITLES = ['"market risk"', '"model risk"', '"model validation"', '"liquidity risk"', '"interest rate risk"',
          '"counterparty risk"', '"counterparty credit risk"', '"credit risk"', '"risk analyst"', '"risk manager"',
          '"quantitative risk"', '"quantitative analyst"', '"quant analyst"', '"asset liability"', '"ALM"',
          '"treasury"', '"capital planning"', '"stress testing"', '"balance sheet"', '"funds transfer pricing"',
          '"valuation"', '"derivatives"', '"fixed income"', '"risk modeling"',
          '"risk management"', '"risk analytics"', '"risk associate"', '"financial risk"', '"investment risk"',
          '"portfolio risk"', '"liquidity"', '"quantitative research"', '"quantitative researcher"',
          '"quantitative finance"', '"portfolio analyst"', '"structured finance"', '"capital markets"',
          "-intern", "-internship", "-sales", "-software engineer"]
# --- end config ---


def query(limit, days):
    """The search body: full-time US jobs posted in the last `days`, visa sponsored, newest first."""
    return {"job_titles": TITLES, "geo_locations": [{"country": "United States"}], "job_types": ["Full Time"],
            "visa": "true", "days_ago": days, "sort_by": "date_posted", "sort_order": "desc", "page": 1, "limit": limit}


def search(key, body, timeout=40):
    req = urllib.request.Request(API, data=json.dumps(body).encode(), method="POST",
                                 headers={"x-api-key": key, "Content-Type": "application/json",
                                          "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _place(job):
    locs = job.get("locations") or []
    if locs:
        loc = locs[0] or {}
        parts = [p for p in (loc.get("city"), loc.get("region")) if p]
        if loc.get("country") and loc.get("country") not in ("United States", "US", "USA"):
            parts.append(loc["country"])
        if parts:
            return ", ".join(parts)
    return job.get("location_raw") or job_scout.LOCATION_UNKNOWN


PERIODS = {"yearly": "year", "annual": "year", "annually": "year", "monthly": "month", "weekly": "week",
           "daily": "day", "hourly": "hour"}  # Hirebase sends adjectives


def _salary(job):
    s = job.get("salary_range") or {}
    lo, hi = s.get("min"), s.get("max")
    if not (lo or hi):
        return ""
    cur = "$" if (s.get("currency") or "USD") == "USD" else (s.get("currency") or "") + " "
    span = f"{cur}{int(lo):,}" + (f"-{cur}{int(hi):,}" if hi and hi != lo else "") if lo else f"up to {cur}{int(hi):,}"
    period = PERIODS.get(str(s.get("period") or "").lower(), s.get("period"))
    return f"{span} per {period}" if period else span


def to_row(job, today):
    """One feed row from a Hirebase job object."""
    title = (job.get("job_title_raw") or job.get("job_title") or "").strip()
    spons, evidence = job_scout.classify_sponsorship(job.get("description") or "", title)
    if spons == "Unclear" and job.get("visa_sponsored"):
        evidence = "Hirebase marks this job as visa sponsored (the description does not say)"  # their tag never sets the status
    return dict(id="hirebase-" + str(job.get("_id") or job.get("md5_hash") or ""), company=(job.get("company_name") or "").strip(),
                title=title, location=_place(job), link=job.get("application_link") or job.get("job_board_link") or "",
                posted=(job.get("date_posted") or "")[:10], salary=_salary(job),
                visa_sponsored=bool(job.get("visa_sponsored")), recruiter_agency=bool(job.get("recruiter_agency")),
                sponsorship_status=spons, sponsorship_evidence=evidence, job_board=job.get("job_board") or "",
                source="hirebase-api", first_seen=today)


def tracked(employers=None):
    """(employer and title keys, normalized links) already in queue.json; keys are job_scout.lead_key, so a role the
    queue holds under a config alias or with "Sr." for "Senior" counts as tracked."""
    employers = employers if employers is not None else job_scout.employer_index(
        json.loads(CONFIG.read_text(encoding="utf-8")))
    try:
        q = json.loads(QUEUE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set(), set()
    return ({job_scout.lead_key(e.get("company"), e.get("role"), employers) for e in q},
            {identity_lib.normalize_link(e.get("link")) for e in q if e.get("link")})


def passes(row, filters):
    loc = row["location"]
    return job_scout.matches(dict(title=row["title"], link=row["link"],
                                  location="United States" if loc == job_scout.LOCATION_UNKNOWN else loc), filters)


def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def units_left(state, month):
    used = state.get("units_used", 0) if state.get("month") == month else 0
    return used, max(0, MONTH_CAP - used)


def run(a):
    if a.show_query:
        print(json.dumps(query(a.limit, a.days), indent=2))
        return 0
    key = os.environ.get(KEY_ENV, "").strip()
    if not key:
        print(f"hirebase: no {KEY_ENV} set, skipping (add the key as a repository secret to turn the feed on)")
        return 0
    month = date.today().strftime("%Y-%m")
    state = load_state()
    used, left = units_left(state, month)
    limit = min(a.limit, left)
    if limit <= 0:
        print(f"hirebase: {used} jobs read this month, at the {MONTH_CAP} cap; skipping until next month")
        return 0
    try:
        res = search(key, query(limit, a.days))
    except urllib.error.HTTPError as e:
        billing = e.headers.get("X-Billing-Code", "") if e.headers else ""
        print(f"! hirebase: HTTP {e.code}{' (' + billing + ')' if billing else ''}", file=sys.stderr)
        return 1
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        print(f"! hirebase: {type(e).__name__}", file=sys.stderr)
        return 1
    jobs = res.get("jobs") or []
    today = date.today().isoformat()
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    filters = cfg.get("filters", {})
    employers = job_scout.employer_index(cfg)
    keys, links = tracked(employers)
    rows = [to_row(j, today) for j in jobs]
    ok = [r for r in rows if r["title"] and r["company"] and passes(r, filters)
          and job_scout.lead_key(r["company"], r["title"], employers) not in keys
          and identity_lib.normalize_link(r["link"]) not in links]
    print(f"hirebase: {len(jobs)} jobs returned of {res.get('total_count', '?')} matching; "
          f"{len(ok)} pass the title and location filters and are new; {used + len(jobs)} of {MONTH_CAP} used this month",
          flush=True)
    for r in ok:
        print(f"  {r['company']} | {r['title']} | {r['location']} | {r['posted'] or '-'} | {r['sponsorship_status']}")
    if a.dry_run:
        return 0
    cutoff = (date.today() - timedelta(days=KEEP_DAYS)).isoformat()
    old = json.loads(JOBS_OUT.read_text(encoding="utf-8")) if JOBS_OUT.exists() else []
    first = {r.get("id"): r.get("first_seen") for r in old}
    ok = [dict(r, first_seen=first.get(r["id"]) or r["first_seen"]) for r in ok]
    have = {r["id"] for r in ok}
    kept = [r for r in old if r.get("first_seen", "") >= cutoff and r.get("id") not in have] + ok
    atomic_json.write(str(JOBS_OUT), kept)
    atomic_json.write(str(STATE), dict(read_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), month=month,
                                       units_used=used + len(jobs)))
    print("wrote", JOBS_OUT.name, len(kept), "rows")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int, default=DAILY_CAP, help="jobs to ask for (each costs one unit)")
    ap.add_argument("--days", type=int, default=DAYS, help="posted in the last N days")
    ap.add_argument("--dry-run", action="store_true", help="read and print, write nothing")
    ap.add_argument("--show-query", action="store_true", help="print the request body and exit")
    return run(ap.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
