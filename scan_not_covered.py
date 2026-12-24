#!/usr/bin/env python3
"""Sweep the Not covered employers' websites for job boards, and record why each one still cannot be read.

resolve_hidden_ats.py finds boards; this adds embed-script addresses it misses, names job systems the scout has no
reader for, keeps one JSON line per employer (a rerun skips the finished ones) and ranks by H-1B filings.

    python scan_not_covered.py scan --out scan.jsonl [--names "A" "B"] [--workers 24]
    python scan_not_covered.py report scan.jsonl [--top 40]     # why each employer is not covered, best first

A board found here is a lead, not proof: check it belongs to the employer, then add it with add_board.py.
"""
import argparse
import json
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import resolve_hidden_ats as rh

# --- config ---
HERE = Path(__file__).resolve().parent
UNSUPPORTED = HERE / "data" / "unsupported.json"
CONFIG = HERE / "data" / "config.json"
LCA = HERE / "data" / "lca_candidates.json"
MAX_PROVE = 4
# Script and API addresses that name a board the link patterns in resolve_hidden_ats do not match: ats -> (pattern, field)
EMBEDS = {
    "greenhouse": (r"greenhouse\.io/(?:embed/job_board/js\?for=|v1/boards/)([A-Za-z0-9_-]+)", "slug"),
    "lever": (r"api\.lever\.co/v0/postings/([A-Za-z0-9_-]+)", "slug"),
    "ashby": (r"api\.ashbyhq\.com/posting-api/job-board/([A-Za-z0-9_.-]+)", "slug"),
    "smartrecruiters": (r"api\.smartrecruiters\.com/v1/companies/([A-Za-z0-9_-]+)", "slug"),
    "workable": (r"(?:www\.workable\.com/api/accounts|apply\.workable\.com/api/v\d/accounts)/([a-z0-9_-]+)", "slug"),
    "bamboohr": (r"([a-z0-9-]+)\.bamboohr\.com/js/embed", "slug"),
    "gem": (r"jobs\.gem\.com/([a-z0-9-]+)", "slug"),
    "hibob": (r"([a-z0-9-]+)\.careers\.hibob\.com", "slug"),
    "kula": (r"careers\.kula\.ai/([a-z0-9-]+)", "slug"),
    "personio": (r"([a-z0-9-]+)\.jobs\.personio\.(?:de|com)", "slug"),
    "trakstar": (r"([a-z0-9-]+)\.hire\.trakstar\.com", "slug"),
    "careerpuck": (r"app\.careerpuck\.com/job-board/([a-z0-9-]+)", "slug"),
    "clearcompany": (r"apply\.clearcompany\.com/(?!js\b)([A-Za-z0-9_-]+)", "site"),
    "zoho_recruit": (r"([a-z0-9-]+\.zohorecruit\.(?:com|eu|in))", "host"),
    "comeet": (r"(https://www\.comeet\.com/jobs/[A-Za-z0-9_-]+/[0-9A-Fa-f.]+)", "host"),
}
NOT_SLUGS = {"www", "app", "api", "static", "assets", "cdn", "careers", "jobs", "embed", "js", "v1", "info", "help", "blog"}
# Job systems the scout has no reader for: name -> the address that gives it away
NO_READER = {
    "gusto": r"jobs\.gusto\.com/", "trinet": r"app\.trinethire\.com/", "polymer": r"jobs\.polymer\.co/",
    "careerplug": r"[a-z0-9-]+\.careerplug\.com", "hireology": r"careers\.hireology\.com/", "catsone": r"[a-z0-9-]+\.catsone\.com",
    "manatal": r"careers-page\.com/", "freshteam": r"[a-z0-9-]+\.freshteam\.com", "loxo": r"app\.loxo\.co/",
    "crelate": r"jobs\.crelate\.com/", "bullhorn": r"bullhornstaffing\.com|bullhorn-oscp", "join": r"join\.com/companies/",
    "dover": r"app\.dover\.(?:com|io)/", "applytopeople": r"applicantpool\.com", "hirebridge": r"recruit\.hirebridge\.com",
    "wellfound": r"wellfound\.com/company/", "wpjobopenings": r"wp-job-openings", "paycor_newton": r"newton\.newtonsoftware\.com",
    "greenhouse_hidden": r"grnhse_app", "linkedin_only": r"linkedin\.com/(?:company/[^/\"'\s]+/)?jobs",
    "efinancialcareers": r"efinancialcareers\.com/(?:jobs|company)",
}
# --- end config ---


def embed_boards(page):
    out = []
    for ats, (pat, field) in EMBEDS.items():
        for key in dict.fromkeys(re.findall(pat, page)):
            if key.split(".")[0].lower() in NOT_SLUGS:
                continue
            out.append({"ats": ats, field: key})
    return out


def vendors(page):
    return sorted(n for n, pat in NO_READER.items() if re.search(pat, page, re.I))


def candidates(entry, fetch_page=rh.get, lookup=rh.cname):
    """(boards [(fields, evidence)], vendors, pages read) for one employer."""
    pages = []

    def fetch(url):
        final, page = fetch_page(url)
        pages.append((final, page))
        return final, page

    boards = rh.resolve(entry, fetch_page=fetch, lookup=lookup)
    seen = {json.dumps(f, sort_keys=True).lower() for f, _ in boards}
    for url, page in pages:
        for f in embed_boards(page):
            k = json.dumps(f, sort_keys=True).lower()
            if k not in seen:
                seen.add(k)
                boards.append((f, f"embed on {url}"))
    text = "\n".join(p for _, p in pages)
    return boards, vendors(text), [(u, len(p)) for u, p in pages]


def polled_as(fields, polled):
    keys = {k: str(v).lower() for k, v in fields.items() if k not in ("ats", "locale", "manual", "job_path")}
    return next((c["name"] for c in polled if c.get("ats") == fields["ats"] and keys
                 and all(str(c.get(k)).lower() == v for k, v in keys.items())), None)


def check(name, fields, fetchers):
    if fields.get("manual") or fields["ats"] not in fetchers:
        return {"jobs": None, "error": fields.get("manual") or "no fetcher"}
    entry = {"name": name, **fields}
    if fields["ats"] in ("workday", "oracle"):
        entry["search"] = []
    try:
        jobs, _ = fetchers[fields["ats"]](entry)
    except Exception as exc:  # noqa: BLE001
        return {"jobs": 0, "error": type(exc).__name__}
    return {"jobs": len(jobs), "sample": [f"{j.get('title', '')} @ {j.get('location', '')}"[:100] for j in jobs[:6]]}


def scan_one(entry, kind, fetchers, polled):
    boards, found, pages = candidates(entry)
    res = []
    for fields, why in boards[:MAX_PROVE]:
        res.append({"fields": fields, "evidence": why, "dup": polled_as(fields, polled), **check(entry["name"], fields, fetchers)})
    return {"name": entry["name"], "url": entry["url"], "kind": kind, "boards": res, "vendors": found,
            "read": any(n for _, n in pages)}


def why_not(row):
    """One bucket per employer."""
    with_jobs = sum(bool(b.get("jobs")) for b in row["boards"])
    if with_jobs > 1:
        return "portfolio job board (several firms)"
    if with_jobs:
        return "board found with jobs"
    if any(b.get("jobs") == 0 for b in row["boards"]):
        return "known ATS, board empty or refused"
    if row["boards"]:
        return "known ATS, fields or reader missing"
    if row["vendors"]:
        return "no reader: " + row["vendors"][0]
    if not row.get("read"):
        return "site unreadable (blocked or down)"
    return "custom page" if row.get("kind") == "careers" else "no careers page found"


def filings():
    return {e["name"]: (e.get("matching_lcas", 0), e.get("total_lcas", 0))
            for e in json.loads(LCA.read_text(encoding="utf-8"))["employers"]}


def read_scan(path):
    p = Path(path)
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()] if p.exists() else []


def cmd_scan(a):
    import job_scout
    real = job_scout.http
    job_scout.http = lambda url, data=None, headers=None, timeout=20, raw=False, opener=None: real(
        url, data=data, headers=headers, timeout=min(timeout, 20), raw=raw, opener=opener)
    companies = json.loads(UNSUPPORTED.read_text(encoding="utf-8"))["companies"]
    links = json.loads(rh.LINKS.read_text(encoding="utf-8")).get("links", {})
    rank = filings()
    rows = sorted(rh.with_links(companies, True), key=lambda c: rank.get(c["name"], (0, 0)), reverse=True)
    done = {r["name"] for r in read_scan(a.out)}
    rows = [c for c in rows if c["name"] not in done and (not a.names or c["name"] in a.names)]
    polled = json.loads(CONFIG.read_text(encoding="utf-8"))["companies"]
    print(f"# to scan {len(rows)}, done {len(done)}", flush=True)
    with ThreadPoolExecutor(a.workers) as ex, open(a.out, "a", encoding="utf-8") as out:
        futures = {ex.submit(scan_one, c, links.get(c["name"], {}).get("kind", "careers"), job_scout.FETCH, polled): c["name"]
                   for c in rows}
        for n, fut in enumerate(as_completed(futures), 1):
            try:
                row = fut.result()
            except Exception as exc:  # noqa: BLE001  one bad site must not stop the sweep
                row = {"name": futures[fut], "url": "", "kind": "", "boards": [], "vendors": [], "read": False,
                       "error": type(exc).__name__}
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
            for b in row["boards"]:
                if b.get("jobs"):
                    print(f"FOUND {row['name']}: {json.dumps(b['fields'])} jobs={b['jobs']} dup={b['dup']} {b.get('sample', [])[:2]}",
                          flush=True)
            if n % 50 == 0:
                print(f"# {n}/{len(rows)}", flush=True)
    print("SCAN_DONE", flush=True)
    return 0


def cmd_report(a):
    rank = filings()
    rows = read_scan(a.log)
    for reason, n in Counter(why_not(r) for r in rows).most_common():
        print(f"{n:5}  {reason}")
    for r in sorted(rows, key=lambda r: rank.get(r["name"], (0, 0)), reverse=True)[:a.top]:
        print(f"{rank.get(r['name'], (0, 0))[0]:4}  {r['name']}: {why_not(r)}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan")
    s.add_argument("--out", required=True)
    s.add_argument("--names", nargs="*")
    s.add_argument("--workers", type=int, default=24)
    r = sub.add_parser("report")
    r.add_argument("log")
    r.add_argument("--top", type=int, default=40)
    a = ap.parse_args(argv)
    return {"scan": cmd_scan, "report": cmd_report}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
