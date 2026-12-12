#!/usr/bin/env python3
"""Measure cheap ways to find boards for the H-1B sponsors on the Not covered list (2026-12-12).

The ~2,135 sponsors lca_sponsors.py put on data/unsupported.json went through discover_boards.py once: a careers page
scan on guessed domains (name.com, name.io ...) and slug guesses on the Greenhouse, Lever, Ashby, SmartRecruiters,
Workable, BambooHR and Breezy APIs. Two gaps are cheap to close, and each command here reports what it finds without
changing config:

  directory  Board slugs that do not follow the firm's name. Public ATS directories map company names to slugs:
             LastRound AI's ATS Company Directory (CC BY 4.0, about 9,900 Greenhouse, Lever and Ashby boards, Aug 2026)
             and the companies.json of github.com/ConorsCode/open-jobs-data (MIT). A sponsor whose core name equals a
             directory company's core name is checked on the vendor's public API for live jobs.
  slugs      ATSs discover_boards.py does not guess: Rippling, Pinpoint, Recruitee, Teamtailor, JazzHR and CareerPuck
             (job_scout.py has fetchers for all but Recruitee). Two slug guesses per name, live jobs required.

Each hit prints one line, "HIT | sponsor | ats | slug | jobs N | check", where check is "name match" when the board
names the same firm bar legal suffixes (the directory row or the Greenhouse board name), else "verify": matching on core
names drops words like Capital and Partners, so "Arena Capital" can meet "Arena Partners", and a guessed slug can be
another firm's.

    python no_board_probe.py directory [--csv lastround.csv] [--shard 0/1] > directory.log
    python no_board_probe.py slugs [--shard 3/12] > slugs.log
    python no_board_probe.py summary directory.log slugs.log
    python no_board_probe.py verify no_board_report.txt > no_board_verified.txt

verify reads each hit's postings with their text and looks for the firm's own name: "confirmed" when the full name
(legal suffixes dropped) appears, "likely" when its first two words do, "no" otherwise. Only confirmed and likely rows
are worth adding; a "no" is usually a different firm whose name shares a core word.
"""
import argparse
import csv
import io
import json
import re
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from lca_sponsors import core

# --- config ---
HERE = Path(__file__).resolve().parent
UNSUPPORTED = HERE / "data" / "unsupported.json"
SPONSOR_PREFIX = "H-1B LCA sponsor"
LASTROUND_CSV = ("https://datahub.io/lastroundai-hiring-data/lastroundai-hiring-data/_r/-/ats-directory/"
                 "lastroundai-ats-company-directory-2026-08.csv")
OPEN_JOBS_COMPANIES = "https://raw.githubusercontent.com/ConorsCode/open-jobs-data/main/companies.json"
DIRECTORY_API = {  # vendor public list APIs, the same calls discover_boards.py uses
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{s}/jobs",
    "lever": "https://api.lever.co/v0/postings/{s}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{s}",
    "smartrecruiters": "https://api.smartrecruiters.com/v1/companies/{s}/postings",
    "workable": "https://apply.workable.com/api/v1/widget/accounts/{s}",
}
EXTRA_API = {
    "rippling": "https://ats.rippling.com/api/v2/board/{s}/jobs?page=0&pageSize=100",
    "pinpoint": "https://{s}.pinpointhq.com/postings.json",
    "recruitee": "https://{s}.recruitee.com/api/offers/",
    "teamtailor": "https://{s}.teamtailor.com/jobs.rss",
    "jazzhr": "https://{s}.applytojob.com/apply",
    "careerpuck": "https://api.careerpuck.com/v1/public/job-boards/{s}",
}
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
TIMEOUT_S = 12
WORKERS = 8
SUFFIXES = {"inc", "llc", "lp", "llp", "ltd", "corp", "corporation", "co", "company", "group", "holdings", "the", "na", "plc", "us", "usa"}
# --- end config ---


def get(url):
    try:
        return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=TIMEOUT_S).read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError, OSError):
        return ""


def sponsors(shard=None):
    rows = json.loads(UNSUPPORTED.read_text(encoding="utf-8")).get("companies", [])
    names = sorted(r["name"] for r in rows if str(r.get("reason", "")).startswith(SPONSOR_PREFIX))
    if shard:
        i, n = (int(x) for x in shard.split("/"))
        names = names[i::n]
    return names


def count(ats, body):
    """Live postings in one vendor reply; 0 for an empty board, an error page or a wrong slug."""
    if not body:
        return 0
    if ats == "teamtailor":
        return body.count("<item>") if "<rss" in body[:500] else 0
    if ats == "jazzhr":
        return len(set(re.findall(r"/apply/([A-Za-z0-9]{6,})/", body)))
    try:
        d = json.loads(body)
    except ValueError:
        return 0
    if isinstance(d, list):
        return len(d)
    if not isinstance(d, dict):
        return 0
    for key in ("jobs", "items", "offers", "data", "content"):
        if isinstance(d.get(key), list):
            return len(d[key])
    return int(d.get("totalFound") or d.get("totalItems") or 0)


def greenhouse_name(slug):
    try:
        return json.loads(get(f"https://boards-api.greenhouse.io/v1/boards/{slug}")).get("name", "")
    except ValueError:
        return ""


# --- directory ---

def load_directory(csv_source=None):
    """(ats, slug, company) rows from both directories, for the ATSs job_scout.py can read."""
    rows = []
    text = Path(csv_source).read_text(encoding="utf-8", errors="ignore") if csv_source and Path(csv_source).exists() else get(csv_source or LASTROUND_CSV)
    for r in csv.DictReader(io.StringIO(text)):
        ats, slug = (r.get("ats_vendor") or "").strip().lower(), (r.get("board_slug") or "").strip()
        if ats in DIRECTORY_API and slug:
            rows.append((ats, slug, (r.get("company_name") or "").strip()))
    try:
        for c in json.loads(get(OPEN_JOBS_COMPANIES) or "[]"):
            ats, slug = str(c.get("platform", "")).lower(), c.get("slug")
            if ats in DIRECTORY_API and isinstance(slug, str) and slug:
                rows.append((ats, slug, c.get("name") or c.get("company") or ""))
    except (ValueError, AttributeError):
        pass
    print(f"# directory rows: {len(rows)}", file=sys.stderr)
    return rows


def directory_index(rows):
    """core name -> [(ats, slug, company)], keyed on the company name and on the slug itself."""
    idx = {}
    for ats, slug, company in rows:
        for key in {core(company), core(slug.replace("-", " "))} - {""}:
            if len(key) >= 4:
                idx.setdefault(key, []).append((ats, slug, company))
    return idx


def directory_hits(names, idx, fetch=get):
    for name in names:
        for ats, slug, company in dict.fromkeys(idx.get(core(name), [])):
            n = count(ats, fetch(DIRECTORY_API[ats].format(s=slug)))
            if n:
                same = bool(company) and slug_guesses(company)[:1] == slug_guesses(name)[:1]  # same name bar legal suffixes
                yield dict(name=name, ats=ats, slug=slug, jobs=n, via=f"directory ({company})", check="name match" if same else "verify")
                break


# --- slugs ---

def slug_guesses(name):
    low = re.sub(r"\(.*?\)", " ", name.lower().replace("&", " and "))
    ws = [w for w in re.findall(r"[a-z0-9]+", low) if w not in SUFFIXES] or re.findall(r"[a-z0-9]+", low)
    return list(dict.fromkeys(s for s in ("".join(ws), "-".join(ws)) if len(s) >= 4))


def slug_hit(name, fetch=get):
    for s in slug_guesses(name):
        for ats, url in EXTRA_API.items():
            n = count(ats, fetch(url.format(s=s)))
            if n:
                return dict(name=name, ats=ats, slug=s, jobs=n, via="slug guess", check="verify")
    return None


TEXT_API = {  # list calls that carry each posting's text, so the employer's own name can be looked for
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{s}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{s}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{s}?includeCompensation=true",
    "smartrecruiters": "https://api.smartrecruiters.com/v1/companies/{s}/postings",
    "workable": "https://apply.workable.com/api/v1/widget/accounts/{s}?details=true",
    "rippling": "https://ats.rippling.com/{s}/jobs",
    "pinpoint": "https://{s}.pinpointhq.com/postings.json",
    "recruitee": "https://{s}.recruitee.com/api/offers/",
    "teamtailor": "https://{s}.teamtailor.com/jobs.rss",
    "jazzhr": "https://{s}.applytojob.com/apply",
    "careerpuck": "https://api.careerpuck.com/v1/public/job-boards/{s}",
}


def name_phrases(name):
    """(full name, first two words) in lower case, legal suffixes and parentheses dropped."""
    low = re.sub(r"\(.*?\)", " ", name.lower().replace("&", " and "))
    ws = [w for w in re.findall(r"[a-z0-9]+", low) if w not in SUFFIXES] or re.findall(r"[a-z0-9]+", low)
    return " ".join(ws), " ".join(ws[:2])


def name_verdict(name, body):
    text = " ".join(re.findall(r"[a-z0-9]+", (body or "").lower().replace("&amp;", " and ").replace("&", " and ")))
    full, short = name_phrases(name)
    if f" {full} " in f" {text} ":
        return "confirmed"
    if len(short.split()) == 2 and f" {short} " in f" {text} ":
        return "likely"
    return "no"


def cmd_verify(a, fetch=get):
    rows = [[p.strip() for p in ln.split("|")] for ln in Path(a.report).read_text(encoding="utf-8").splitlines()[1:] if ln.count("|") >= 4]
    tally = {}
    out = []
    for parts in rows:
        name, ats, slug = parts[0], parts[1], parts[2]
        v = name_verdict(name, fetch(TEXT_API[ats].format(s=slug))) if ats in TEXT_API else "no"
        tally[v] = tally.get(v, 0) + 1
        out.append((v, " | ".join(parts)))
    print(f"verified: {json.dumps(tally, sort_keys=True)}")
    for v, ln in sorted(out, key=lambda x: ({"confirmed": 0, "likely": 1}.get(x[0], 2), x[1])):
        print(f"{v.upper():9} | {ln}")


def line(h):
    return f"HIT | {h['name']} | {h['ats']} | {h['slug']} | jobs {h['jobs']} | {h['check']} | {h['via']}"


def cmd_directory(a):
    names = sponsors(a.shard)
    idx = directory_index(load_directory(a.csv))
    matched = [n for n in names if core(n) in idx]
    print(f"# sponsors {len(names)}, name matches in the directories {len(matched)}", flush=True)
    for h in directory_hits(matched, idx):
        if h["ats"] == "greenhouse" and h["check"] != "name match":
            board = greenhouse_name(h["slug"])
            h["check"] = "name match" if board and slug_guesses(board)[:1] == slug_guesses(h["name"])[:1] else "verify"
        print(line(h), flush=True)


def cmd_slugs(a):
    names = sponsors(a.shard)
    print(f"# sponsors {len(names)}", flush=True)
    with ThreadPoolExecutor(WORKERS) as ex:
        for h in ex.map(slug_hit, names):
            if h:
                print(line(h), flush=True)


def cmd_summary(a):
    hits, by_ats = {}, {}
    for path in a.logs:
        for ln in Path(path).read_text(encoding="utf-8", errors="ignore").splitlines():
            if ln.startswith("HIT | "):
                parts = [p.strip() for p in ln.split("|")]
                hits.setdefault(parts[1], parts)
                by_ats[parts[2]] = by_ats.get(parts[2], 0) + 1
    print(f"sponsors with a board found: {len(hits)}; by ATS: {json.dumps(by_ats, sort_keys=True)}")
    for parts in sorted(hits.values()):
        print(" | ".join(parts[1:]))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("directory")
    d.add_argument("--csv", help="LastRound directory CSV (path or URL); default downloads it")
    d.add_argument("--shard")
    s = sub.add_parser("slugs")
    s.add_argument("--shard")
    m = sub.add_parser("summary")
    m.add_argument("logs", nargs="+")
    v = sub.add_parser("verify")
    v.add_argument("report")
    a = ap.parse_args(argv)
    return {"directory": cmd_directory, "slugs": cmd_slugs, "summary": cmd_summary, "verify": cmd_verify}[a.cmd](a) or 0


if __name__ == "__main__":
    sys.exit(main())
