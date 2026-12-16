#!/usr/bin/env python3
"""One Hirebase job per Not covered employer, to learn which job board each one posts on. One unit per hit, none per miss.

    python hirebase_probe.py --max-hits 500
"""
import argparse
import json
import os
import time
import urllib.error
import urllib.request

API = "https://api.hirebase.org/v2/jobs/search"
PAUSE_SECONDS = 2.3  # free plan allows 30 requests a minute
OUT = "hirebase_probe.jsonl"


def one_job(key, name):
    body = {"company_name": name, "geo_locations": [{"country": "United States"}], "limit": 1, "page": 1,
            "exclude_job_board": ["linkedin"], "hide_recruiting_agencies": True}
    req = urllib.request.Request(API, data=json.dumps(body).encode(), method="POST",
                                 headers={"x-api-key": key, "Content-Type": "application/json", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=40) as r:
        res = json.loads(r.read())
    jobs = res.get("jobs") or []
    if not jobs:
        return {"name": name, "found": False}
    j = jobs[0]
    return {"name": name, "found": True, "matched": j.get("company_name"), "site": j.get("company_link"),
            "board": j.get("job_board"), "link": j.get("application_link") or j.get("job_board_link"),
            "title": j.get("job_title_raw") or j.get("job_title"), "posted": (j.get("date_posted") or "")[:10],
            "agency": j.get("recruiter_agency"), "total": res.get("total_count")}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--max-hits", type=int, required=True, help="stop after this many jobs returned (one credit each)")
    a = ap.parse_args()
    key = os.environ["HIREBASE_API_KEY"]
    names = [c["name"] for c in json.load(open("data/unsupported.json", encoding="utf-8"))["companies"]]
    skip = set(json.load(open("hirebase_probe_skip.json", encoding="utf-8")))
    names = [x for x in names if x not in skip]
    print(f"{len(names)} companies to ask", flush=True)
    hits = 0
    with open(OUT, "w", encoding="utf-8") as out:
        for n, name in enumerate(names, 1):
            row, stop = None, False
            for attempt in range(2):
                try:
                    row = one_job(key, name)
                    break
                except urllib.error.HTTPError as e:
                    billing = e.headers.get("X-Billing-Code", "")
                    row = {"name": name, "error": f"HTTP {e.code} {billing}".strip()}
                    if billing == "limit_exceeded" or e.code in (401, 403):
                        stop = True
                        break
                    if e.code != 429:
                        break
                    time.sleep(60)
                except (urllib.error.URLError, TimeoutError, ValueError) as e:
                    row = {"name": name, "error": type(e).__name__}
            hits += bool(row.get("found"))
            line = json.dumps(row, ensure_ascii=False)
            out.write(line + "\n")
            out.flush()
            print(f"PROBE {line}", flush=True)
            if stop:
                print("stopped: plan limit or key refused", flush=True)
                break
            if hits >= a.max_hits:
                print(f"stopped: credit cap {a.max_hits} reached after {n} companies", flush=True)
                break
            if n % 50 == 0:
                print(f"progress: {n}/{len(names)} asked, {hits} hits", flush=True)
            time.sleep(PAUSE_SECONDS)
    print(f"done: {hits} hits")


if __name__ == "__main__":
    main()
