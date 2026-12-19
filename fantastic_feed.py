#!/usr/bin/env python3
"""Fantastic.jobs career-site feed for the Not covered employers (2026-12-19).

Fantastic.jobs reads jobs off company career sites on about 60 applicant tracking systems. Its API takes an exact
organization name filter, so this feed asks only about the employers on data/unsupported.json, whose own boards the
scout cannot read. The API is GET https://data.fantastic.jobs/v1/active-ats with "Authorization: Bearer <key>"
(developer.fantastic.jobs/api/new-jobs); every job returned counts against the plan's monthly jobs.

To keep requests and jobs low, the Not covered names are split into BATCH-name groups and each run asks about the next
BATCHES_PER_RUN groups with a 7-day window, so every employer is asked about once a week. A run also stops at
MONTH_CAP jobs a month. The key comes from the FANTASTIC_JOBS_API_KEY environment variable (a GitHub secret in the
workflow); with no key the run prints one line and exits 0. The key is never printed or saved.

Output: data/fantastic_jobs.json, rows that pass the scout's title and location filters and are not in queue.json
(job_scout.lead_key, or the same link), each kept KEEP_DAYS after it was first read. The scout merges them
(job_scout._merge_fantastic). data/fantastic_state.json: when it last read, the next group, and jobs used this month.
Each run also prints which system each Not covered employer posts on, so its board can be added to config.json.

    python fantastic_feed.py [--batches 7] [--dry-run]
    python fantastic_feed.py --show-query       # print the first request and exit (no key needed)
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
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
UNSUPPORTED = DATA / "unsupported.json"
JOBS_OUT = DATA / "fantastic_jobs.json"
STATE = DATA / "fantastic_state.json"
API = "https://data.fantastic.jobs/v1/active-ats"
KEY_ENV = "FANTASTIC_JOBS_API_KEY"
TIME_FRAME = "7d"       # each group is asked about once a week, so a week's window misses nothing
BATCH = 40              # employer names per request (comma separated organization filter)
BATCHES_PER_RUN = 7     # about 49 groups for ~1,950 names: one pass a week at one run a day
LIMIT = 1000            # the API's most jobs per request
MONTH_CAP = 4500        # stop below the self-serve plan's 5,000 jobs a month
KEEP_DAYS = 45
LOCATION = "United States"
# --- end config ---


def employers():
    """Not covered names to ask about. The organization filter is an exact, comma-separated match, so a name that holds
    a comma cannot be sent; it is listed under 'skipped' instead."""
    names = [c["name"].strip() for c in json.loads(UNSUPPORTED.read_text(encoding="utf-8"))["companies"]]
    ok = sorted({n for n in names if n and "," not in n})
    return ok, sorted({n for n in names if "," in n})


def groups(names, size=BATCH):
    return [names[i:i + size] for i in range(0, len(names), size)]


def request_url(orgs, limit=LIMIT):
    q = {"time_frame": TIME_FRAME, "organization": ",".join(orgs), "location": LOCATION, "limit": limit}
    return API + "?" + urllib.parse.urlencode(q)


def fetch(key, url, timeout=60):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def to_row(job, today):
    """One feed row from a Fantastic.jobs job object."""
    title = (job.get("title") or "").strip()
    places = job.get("locations_normalized") or job.get("locations_derived") or []
    spons, evidence = job_scout.classify_sponsorship("", title)
    return dict(id="fantastic-" + str(job.get("id") or ""), company=(job.get("organization") or "").strip(), title=title,
                location=(places[0] if places else job_scout.LOCATION_UNKNOWN), link=job.get("url") or "",
                posted=(job.get("date_posted") or "")[:10], salary="", sponsorship_status=spons,
                sponsorship_evidence=evidence, ats=job.get("source") or "", first_seen=today)


def tracked(employers_idx):
    """(lead keys, normalized links) already in queue.json."""
    try:
        q = json.loads(QUEUE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set(), set()
    return ({job_scout.lead_key(e.get("company"), e.get("role"), employers_idx) for e in q},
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


def run(a):
    names, skipped = employers()
    parts = groups(names)
    state = load_state()
    start = state.get("next_group", 0) % max(1, len(parts))
    todo = [(start + i) % len(parts) for i in range(min(a.batches, len(parts)))] if parts else []
    if a.show_query:
        print(f"{len(names)} Not covered names in {len(parts)} groups of {BATCH}; {len(skipped)} hold a comma and are skipped")
        print(request_url(parts[todo[0]])[:600] if todo else "nothing to ask")
        return 0
    key = os.environ.get(KEY_ENV, "").strip()
    if not key:
        print(f"fantastic: no {KEY_ENV} set, skipping (add the key as a repository secret to turn the feed on)")
        return 0
    month = date.today().strftime("%Y-%m")
    used = state.get("jobs_used", 0) if state.get("month") == month else 0
    today = date.today().isoformat()
    jobs, asked = [], 0
    for g in todo:
        if used + len(jobs) >= MONTH_CAP:
            print(f"fantastic: {used + len(jobs)} jobs read this month, at the {MONTH_CAP} cap; stopping")
            break
        try:
            got = fetch(key, request_url(parts[g], min(LIMIT, MONTH_CAP - used - len(jobs))))
        except urllib.error.HTTPError as e:
            print(f"! fantastic: HTTP {e.code} on group {g}", file=sys.stderr)
            if e.code in (401, 402, 403, 429):
                break  # a bad key, an empty plan or a rate limit will not clear within this run
            continue
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            print(f"! fantastic: {type(e).__name__} on group {g}", file=sys.stderr)
            continue
        asked += 1
        jobs += got if isinstance(got, list) else (got.get("jobs") or got.get("data") or [])
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    idx = job_scout.employer_index(cfg)
    keys, links = tracked(idx)
    rows = list({r["id"]: r for r in (to_row(j, today) for j in jobs)}.values())  # one row per job across groups
    seen_on = {}
    for r in rows:
        seen_on.setdefault(r["company"], set()).add(r["ats"])
    ok = [r for r in rows if r["title"] and r["company"] and passes(r, cfg.get("filters", {}))
          and job_scout.lead_key(r["company"], r["title"], idx) not in keys
          and identity_lib.normalize_link(r["link"]) not in links]
    print(f"fantastic: asked about {asked} of {len(parts)} groups; {len(jobs)} jobs from {len(seen_on)} Not covered "
          f"employers; {len(ok)} pass the title and location filters and are new; {used + len(jobs)} of {MONTH_CAP} "
          f"used this month", flush=True)
    for company, systems in sorted(seen_on.items()):
        print(f"  board: {company} posts on {', '.join(sorted(s for s in systems if s)) or 'unknown'}")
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
                                       jobs_used=used + len(jobs), next_group=(start + asked) % max(1, len(parts))))
    print("wrote", JOBS_OUT.name, len(kept), "rows")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--batches", type=int, default=BATCHES_PER_RUN, help="employer groups to ask about this run")
    ap.add_argument("--dry-run", action="store_true", help="read and print, write nothing")
    ap.add_argument("--show-query", action="store_true", help="print the first request and exit")
    return run(ap.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
