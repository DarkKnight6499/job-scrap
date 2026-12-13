#!/usr/bin/env python3
"""Find boards for the Not covered employers in large open ATS company directories on GitHub (2026-12-13).

discover_boards.py guesses slugs from a firm's name and no_board_probe.py reads two small directories (about 9,900
Greenhouse, Lever and Ashby boards). Small finance firms more often sit on payroll ATSs (Paylocity, ADP, Paycom, UKG,
BambooHR, Dayforce) whose board ids are GUIDs nobody can guess. Three MIT-licensed GitHub datasets list those ids next
to the employer's name, read off the boards themselves:

  stapply     github.com/kalil0321/ats-scrapers   ats-companies/*.csv (name, slug, url), about 70 ATSs, ~250k boards
  upstreamit  github.com/ElliotGbaum/upstreamit   data/slugs/{greenhouse,lever,ashby,workday}.txt (slugs only)
  rda         github.com/Riley-Dorrington/job-board-aggregator  data/*_companies.json (Paylocity with names, others slugs)

Each file is read at a pinned commit (SOURCES below), so a run is reproducible.

    python ats_directory.py match  [--out data/ats_directory_candidates.json]     # offline name match, no board calls
    python ats_directory.py prove  [--shard 3/12] > prove.log                      # run job_scout's fetcher on each candidate
    python ats_directory.py report prove*.log > ats_directory_report.txt           # proven boards, best first
    python ats_directory.py apply ats_directory_report.txt [--min name] [--dry-run]  # add proven boards, drop them from Not covered
    python ats_directory.py apply ats_directory_report.txt --only-file data/ats_directory_vetted.txt --from-report
        # the hand-checked list; --from-report trusts the GitHub live check (boards often refuse a laptop or sandbox)

Matching: a directory row is a candidate when its display name or its slug has the same core name as the employer
(lca_sponsors.core: legal suffixes and generic words dropped, bank brands mapped). The check column says how strong:
  name   the directory name equals the employer name once legal suffixes are dropped (Westamerica Bank = Westamerica Bank)
  core   only the core names match (DoubleLine Capital ~ DOUBLELINE GROUP LP); read the titles before adding
  slug   only the slug matches and the directory has no name (upstreamit, rda lists); read the titles before adding
prove keeps a candidate only when the scout's own fetcher returns at least one job, and prints its first titles and
places. apply adds only "name" rows by default; pass --min core to take core rows you have read.
Rows on ATSs the scout has no fetcher for (Paycom, HiringThing, Zoho Recruit, ClearCompany, Recruiterbox, CarePlug,
Recruitee, ...) are counted in the report as "needs adapter", so the next adapter can be picked by yield.
"""
import argparse
import csv
import io
import json
import re
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from lca_sponsors import core

# --- config ---
HERE = Path(__file__).resolve().parent
UNSUPPORTED = HERE / "data" / "unsupported.json"
CONFIG = HERE / "data" / "config.json"
CANDIDATES = HERE / "data" / "ats_directory_candidates.json"
RAW = "https://raw.githubusercontent.com/{repo}/{sha}/{path}"
SOURCES = {
    "stapply": {"repo": "kalil0321/ats-scrapers", "sha": "c295b58b3f6d9b4019342d025f57f955c2fc13cb", "license": "MIT"},
    "upstreamit": {"repo": "ElliotGbaum/upstreamit", "sha": "6bf214a260071cb30e391192797a6bda274eeb5d", "license": "MIT"},
    "rda": {"repo": "Riley-Dorrington/job-board-aggregator", "sha": "12d5cd4a114649ac38753f90e8f47b180eb5c9d9", "license": "MIT"},
}
# stapply ats-companies/<file>.csv read; the name is the directory's ATS name, mapped to a scout adapter by to_fields()
STAPPLY_FILES = ["greenhouse", "lever", "ashby", "smartrecruiters", "workable", "bamboohr", "breezy", "jazzhr", "rippling",
                 "pinpoint", "teamtailor", "gem", "personio", "workday", "icims", "paylocity", "ukg", "adp", "dayforce",
                 "oracle", "jobvite", "isolved_hire", "applicantpro", "cornerstone", "taleo", "jibe", "successfactors",
                 "peopleadmin", "talentbrew", "paycom", "hiringthing", "zoho_recruit", "clearcompany", "recruiterbox",
                 "careerplug", "recruitee", "applitrack", "hireology", "manatal", "catsone", "avature", "phenom",
                 "eightfold", "taleo_enterprise", "pageup"]
UPSTREAMIT_FILES = ["greenhouse", "lever", "ashby", "workday"]
RDA_SLUG_FILES = ["greenhouse", "lever", "icims", "bamboohr", "workday"]
MAX_PER_EMPLOYER = 6  # candidates proved per employer; name rows go first
MIN_CORE = 4  # core names shorter than this match too much ("abc")
MIN_SLUG_ONLY = 6  # slug-only rows need a longer key, since there is no name to compare
WORKERS = 10
SUFFIXES = {"inc", "llc", "lp", "llp", "ltd", "corp", "corporation", "co", "company", "group", "holdings", "the", "na",
            "plc", "us", "usa", "pc", "pllc", "l", "p", "limited", "incorporated"}
RANK = {"name": 0, "core": 1, "slug": 2}
# --- end config ---


def get(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "job-scout/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def raw_url(src, path):
    s = SOURCES[src]
    return RAW.format(repo=s["repo"], sha=s["sha"], path=path)


# --- directory rows: (ats, slug, name, url, source) ---

def parse_stapply(ats, text):
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        slug, url = (r.get("slug") or "").strip(), (r.get("url") or "").strip()
        name = (r.get("name") or r.get("company_name") or "").strip()
        if slug or url:
            out.append((ats, slug, name, url, "stapply"))
    return out


def parse_slug_list(ats, text, src):
    return [(ats, s.strip(), "", "", src) for s in text.splitlines() if s.strip()]


def parse_rda_paylocity(text):
    return [("paylocity", r["guid"], r.get("name") or "", "", "rda") for r in json.loads(text) if r.get("guid")]


def load_rows(fetch=get):
    rows = []
    for f in STAPPLY_FILES:
        try:
            rows += parse_stapply(f, fetch(raw_url("stapply", f"ats-companies/{f}.csv")))
        except Exception as exc:  # noqa: BLE001 - one missing file must not stop the rest
            print(f"# stapply {f}: {type(exc).__name__}", file=sys.stderr)
    for f in UPSTREAMIT_FILES:
        try:
            rows += parse_slug_list(f, fetch(raw_url("upstreamit", f"data/slugs/{f}.txt")), "upstreamit")
        except Exception as exc:  # noqa: BLE001
            print(f"# upstreamit {f}: {type(exc).__name__}", file=sys.stderr)
    try:
        rows += parse_rda_paylocity(fetch(raw_url("rda", "data/paylocity_companies_clean.json")))
        for f in RDA_SLUG_FILES:
            rows += [(f, s, "", "", "rda") for s in json.loads(fetch(raw_url("rda", f"data/{f}_companies.json"))) if isinstance(s, str)]
    except Exception as exc:  # noqa: BLE001
        print(f"# rda: {type(exc).__name__}", file=sys.stderr)
    print(f"# directory rows: {len(rows)}", file=sys.stderr)
    return rows


# --- directory row -> scout config fields ---

SLUG_ATS = {"greenhouse", "lever", "ashby", "smartrecruiters", "workable", "bamboohr", "breezy", "rippling", "pinpoint",
            "gem", "personio"}
NEEDS_ADAPTER = {"zoho_recruit", "clearcompany", "careerplug",
                 "applitrack", "hireology", "manatal", "catsone", "avature", "phenom", "eightfold", "taleo_enterprise", "pageup"}


def to_fields(ats, slug, url):
    """Scout config fields for one directory row, or None when the scout has no reader for it (see NEEDS_ADAPTER)."""
    host = urllib.parse.urlsplit(url).netloc.lower() if url.startswith("http") else ""
    if ats in SLUG_ATS and slug:
        return {"ats": ats, "slug": slug}
    if ats == "jazzhr" and slug:
        return {"ats": "jazzhr", "host": f"{slug}.applytojob.com"}
    if ats == "teamtailor" and slug:
        return {"ats": "teamtailor", "host": host or f"{slug}.teamtailor.com"}
    if ats == "workday":
        if "|" in slug:  # upstreamit / rda: tenant|wdN|site
            tenant, wd, site = (slug.split("|") + ["", ""])[:3]
            host = f"{tenant}.{wd}.myworkdayjobs.com"
        else:  # stapply: tenant/site with the host in the url
            tenant, _, site = slug.partition("/")
        if tenant and site and host.endswith("myworkdayjobs.com"):
            return {"ats": "workday", "host": host, "tenant": tenant, "site": site}
        return None
    if ats == "icims":
        h = host or (f"careers-{slug}.icims.com" if slug else "")
        return {"ats": "icims", "hosts": [h]} if h.endswith(".icims.com") else None
    if ats == "paylocity":
        m = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", slug or url, re.I)
        return {"ats": "paylocity", "board": f"https://recruiting.paylocity.com/Recruiting/Jobs/All/{m.group(0)}"} if m else None
    if ats == "ukg":
        board = (url or slug).rstrip("/")
        return {"ats": "ukg", "board": board} if "/JobBoard/" in board else None
    if ats == "adp":
        cid, _, cc = slug.partition("/")
        if re.fullmatch(r"[0-9a-f-]{36}", cid or ""):
            return {"ats": "adp_wfn", "cid": cid, **({"ccId": cc} if cc else {})}
        return None
    if ats == "dayforce":
        ns, _, board = slug.partition("/")
        return {"ats": "dayforce", "namespace": ns, "board": board} if ns and board else None
    if ats == "oracle":
        m = re.search(r"/sites/([A-Za-z0-9_]+)", url)
        return {"ats": "oracle", "host": host, "site": m.group(1)} if host and m else None
    if ats == "jobvite" and slug:
        return {"ats": "jobvite", "company": slug}
    if ats in ("isolved_hire", "applicantpro") and slug:
        return {"ats": "isolvedhire", "host": host or f"{slug}.{'isolvedhire' if ats == 'isolved_hire' else 'applicantpro'}.com"}
    if ats == "cornerstone":
        corp = re.sub(r"\.csod\.com.*", "", host) if host.endswith("csod.com") else slug
        return {"ats": "csod", "corp": corp} if corp and "/" not in corp else None
    if ats == "taleo":
        u = urllib.parse.urlsplit(url or slug)
        q = dict(urllib.parse.parse_qsl(u.query))
        path = u.path.strip("/").split("/")[0]
        if u.netloc.endswith("tbe.taleo.net") and q.get("org") and path:
            return {"ats": "taleo_cws", "host": u.netloc, "path": path, "org": q["org"], "cws": q.get("cws", "1")}
        return None
    if ats == "jibe" and (host or slug):
        return {"ats": "jibe", "host": host or slug, "job_path": "jobs"}
    if ats == "successfactors" and (host or slug):
        return {"ats": "successfactors", "host": host or f"{slug}.jobs2web.com", "locale": "en_US"}
    if ats == "peopleadmin" and (host or slug):
        return {"ats": "peopleadmin", "host": host or f"{slug}.peopleadmin.com"}
    if ats == "talentbrew" and (host or slug):
        return {"ats": "talentbrew", "host": host or slug}
    if ats == "paycom":
        m = re.search(r"/portal/([0-9a-f]{32})\b", url or "", re.I) or re.fullmatch(r"([0-9a-f]{32})", slug or "", re.I)
        return {"ats": "paycom", "portal": m.group(1).lower()} if m else None
    if ats == "recruitee":
        if host.endswith(".recruitee.com"):
            return {"ats": "recruitee", "slug": host.split(".")[0]}
        if host:  # careers site on the employer's own domain; the reader takes a dotted slug as the host
            return {"ats": "recruitee", "slug": host}
        return {"ats": "recruitee", "slug": slug} if slug and re.fullmatch(r"[a-z0-9-]+", slug) else None
    if ats == "hiringthing":
        h = host or (f"{slug}.hiringthing.com" if slug and re.fullmatch(r"[a-z0-9-]+", slug) else "")
        return {"ats": "hiringthing", "host": h} if h and not h.startswith("www.") else None
    if ats == "recruiterbox":  # Recruiterbox is Trakstar Hire now; the scout's trakstar reader uses the same client name
        label = host.split(".")[0] if host.endswith((".recruiterbox.com", ".hire.trakstar.com")) else slug
        return {"ats": "trakstar", "slug": label} if label and re.fullmatch(r"[a-z0-9-]+", label) else None
    return None


# --- matching ---

def plain(name):
    """Lower-case words without legal suffixes or punctuation: 'Westamerica Bank, N.A.' -> 'westamerica bank'."""
    low = re.sub(r"\(.*?\)", " ", (name or "").lower().replace("&", " and "))
    low = re.sub(r"\b((?:[a-z]\.){2,})", lambda m: m.group(1).replace(".", "") + " ", low)  # n.a., l.l.c. -> na, llc
    words = [w for w in re.findall(r"[a-z0-9]+", low) if w not in SUFFIXES]
    return " ".join(words)


def slug_key(ats, slug):
    if ats in ("paylocity", "ukg", "adp", "paycom", "hiringthing", "zoho_recruit", "taleo", "oracle", "dayforce"):
        return ""  # GUIDs, tenant codes or hosts: no name in them
    s = slug.lower().split("|")[0].split("/")[0]
    return re.sub(r"[^a-z0-9]", "", s)


def build_index(rows):
    idx = {}
    for r in rows:
        ats, slug, name, url, src = r
        if name:
            k = core(name)
            if len(k) >= MIN_CORE:
                idx.setdefault(("n", k), []).append(r)
        k = slug_key(ats, slug)
        if len(k) >= MIN_CORE:
            idx.setdefault(("s", k), []).append(r)
    return idx


def name_keys(name):
    """Keys a directory slug for this employer might carry: its core name and its words joined, suffixes dropped."""
    k = core(name)
    joined = plain(name).replace(" ", "")
    return [x for x in dict.fromkeys((k, joined)) if x]


def match(employer, idx, covered=frozenset()):
    """Candidates for one employer, strongest first: [{check, ats, fields, directory_name, source}]."""
    out, seen = [], set()
    k = core(employer)
    hits = []
    if len(k) >= MIN_CORE:
        hits += [(r, "name" if plain(r[2]) == plain(employer) else "core") for r in idx.get(("n", k), [])]
    for key in name_keys(employer):
        if len(key) >= MIN_SLUG_ONLY or (len(key) >= MIN_CORE and key == plain(employer).replace(" ", "")):
            for r in idx.get(("s", key), []):
                check = "name" if r[2] and plain(r[2]) == plain(employer) else ("core" if r[2] and core(r[2]) == k else "slug")
                hits.append((r, check))
    for r, check in sorted(hits, key=lambda h: RANK[h[1]]):
        fields = to_fields(r[0], r[1], r[3])
        sig = json.dumps(fields, sort_keys=True) if fields else f"{r[0]}|{r[1]}"
        if sig in seen or sig.lower() in covered:
            continue
        seen.add(sig)
        out.append({"check": check, "ats": r[0], "fields": fields, "directory_name": r[2], "source": r[4], "url": r[3]})
    return out


def covered_signatures(cfg):
    """Config fields already polled, so a directory row for a board the scout already reads is skipped."""
    sigs = set()
    for c in cfg["companies"]:
        f = {k: v for k, v in c.items() if k in ("ats", "slug", "host", "hosts", "tenant", "site", "board", "cid", "corp", "company", "namespace")}
        sigs.add(json.dumps(f, sort_keys=True).lower())  # Workday sites differ only in case (Jackson_Careers)
    return sigs


def cmd_match(a):
    rows = load_rows()
    idx = build_index(rows)
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    covered = covered_signatures(cfg)
    employers = [c["name"] for c in json.loads(UNSUPPORTED.read_text(encoding="utf-8"))["companies"]]
    found = {}
    for n in employers:
        cands = match(n, idx, covered)
        if cands:
            found[n] = cands
    Path(a.out).write_text(json.dumps(found, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    by = {}
    for v in found.values():
        best = v[0]
        key = best["check"] + (" (needs adapter)" if not any(c["fields"] for c in v) else "")
        by[key] = by.get(key, 0) + 1
    print(f"employers {len(employers)}, with a directory candidate {len(found)}: {json.dumps(by, sort_keys=True)}")
    return 0


# --- prove ---

def prove_one(name, cand, fetchers):
    f = cand["fields"]
    if not f:
        return {"status": "needs adapter", "jobs": None, "sample": []}
    if f["ats"] not in fetchers:
        return {"status": "needs adapter", "jobs": None, "sample": []}
    entry = {"name": name, **f}
    if f["ats"] in ("workday", "oracle"):
        entry["search"] = cand.get("search") or []
    try:
        jobs, _ = fetchers[f["ats"]](entry)
    except Exception as exc:  # noqa: BLE001 - a dead board is an answer, not a crash
        return {"status": f"fetch failed: {type(exc).__name__}", "jobs": 0, "sample": []}
    jobs = jobs or []
    sample = [f"{j.get('title', '')} @ {j.get('location', '')}"[:90] for j in jobs[:4]]
    return {"status": "proven" if jobs else "empty", "jobs": len(jobs), "sample": sample}


def cmd_prove(a):
    import job_scout  # here, so match/report/apply run without the scout's imports
    found = json.loads(Path(a.candidates).read_text(encoding="utf-8"))
    names = sorted(found)
    if a.shard:
        i, n = (int(x) for x in a.shard.split("/"))
        names = names[i::n]
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    tmpl = next((c.get("search") for c in cfg["companies"] if c.get("ats") == "workday" and c.get("search")), [])

    def one(name):
        res = []
        for cand in found[name][:MAX_PER_EMPLOYER]:
            cand = dict(cand, search=tmpl)
            r = prove_one(name, cand, job_scout.FETCH)
            res.append((cand, r))
            if r["status"] == "proven" and cand["check"] == "name":
                break  # a proven exact-name board settles the employer
        return name, res

    print(f"# employers {len(names)}", flush=True)
    with ThreadPoolExecutor(WORKERS) as ex:
        for name, res in ex.map(one, names):
            for cand, r in res:
                print("ROW\t" + json.dumps({"name": name, "check": cand["check"], "ats": cand["ats"], "fields": cand["fields"],
                                            "directory_name": cand["directory_name"], "source": cand["source"], **r},
                                           ensure_ascii=False), flush=True)
    return 0


def read_rows(paths):
    rows = []
    for p in paths:
        for ln in Path(p).read_text(encoding="utf-8", errors="ignore").splitlines():
            if ln.startswith("ROW\t"):
                rows.append(json.loads(ln[4:]))
    return rows


def best_per_employer(rows):
    """The strongest proven row per employer: exact name first, then most jobs."""
    best = {}
    for r in rows:
        if r["status"] != "proven":
            continue
        key = (RANK[r["check"]], -int(r["jobs"] or 0))
        if r["name"] not in best or key < best[r["name"]][0]:
            best[r["name"]] = (key, r)
    return [v[1] for v in sorted(best.values(), key=lambda x: (x[0], x[1]["name"]))]


def cmd_report(a):
    rows = read_rows(a.logs)
    best = best_per_employer(rows)
    need = {}
    for r in rows:
        if r["status"] == "needs adapter":
            need.setdefault(r["ats"], set()).add(r["name"])
    tally = {}
    for r in best:
        tally[r["check"]] = tally.get(r["check"], 0) + 1
    print(f"employers with a proven board: {len(best)} {json.dumps(tally, sort_keys=True)}; "
          f"needs adapter: {json.dumps({k: len(v) for k, v in sorted(need.items(), key=lambda x: -len(x[1]))})}")
    for r in best:
        print("BEST\t" + json.dumps(r, ensure_ascii=False))
    return 0


# --- apply ---

def cmd_apply(a):
    import add_board
    rows = [json.loads(ln[5:]) for ln in Path(a.report).read_text(encoding="utf-8").splitlines() if ln.startswith("BEST\t")]
    only = set(a.only or [])
    if a.only_file:
        only |= {ln.strip() for ln in Path(a.only_file).read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")}
    if only:
        keep = [r for r in rows if r["name"] in only]  # a hand-checked list overrides --min
    else:
        keep = [r for r in rows if RANK[r["check"]] <= RANK[a.min]]
    import job_scout
    unsupported_raw = open(UNSUPPORTED, encoding="utf-8", newline="").read()
    unsupported = json.loads(unsupported_raw)
    added, already = [], []
    polled = {}
    for c in json.loads(CONFIG.read_text(encoding="utf-8"))["companies"]:
        sig = {k: v for k, v in c.items() if k in ("ats", "slug", "host", "hosts", "tenant", "site", "board", "cid", "corp", "company", "namespace")}
        polled.setdefault(json.dumps(sig, sort_keys=True).lower(), c["name"])
        for h in c.get("hosts") or []:  # iCIMS boards list several hosts; one shared host is the same board
            polled.setdefault(f"icims|{h.lower()}", c["name"])
    for r in keep:
        f = dict(r["fields"])
        other = polled.get(json.dumps({k: v for k, v in f.items() if k != "search"}, sort_keys=True).lower()) or next(
            (polled[f"icims|{h.lower()}"] for h in f.get("hosts") or [] if f"icims|{h.lower()}" in polled), None)
        if other:  # same board, polled under another name: the employer is covered already
            print(f"COVERED {r['name']}: board already polled as {other}", flush=True)
            already.append(r["name"])
            continue
        ats = f.pop("ats")
        if ats in ("workday", "oracle"):
            tmpl = next(c for c in json.loads(CONFIG.read_text(encoding="utf-8"))["companies"] if c.get("ats") == "workday")
            f["search"] = tmpl["search"]
        # --from-report trusts the live check in the report (run on GitHub, where the boards answer);
        # without it, add_board fetches the board again here.
        fetch = (lambda _e, n=r["jobs"]: ([{}] * n, True)) if a.from_report else job_scout.FETCH[ats]
        ok, msg, _ = add_board.add_board(CONFIG, add_board.LOG_FILE, r["name"], ats, f, fetch,
                                         add_board.datetime.date.today().isoformat(),
                                         note=f"ats_directory.py: {r['source']} directory row '{r['directory_name']}' ({r['check']} match)",
                                         dry_run=a.dry_run)
        print(f"{'ADDED' if ok else 'SKIP '} {r['name']}: {msg}", flush=True)
        if ok:
            added.append(r["name"])
        elif msg.endswith("is already in config.json"):  # stale Not covered row: the scout polls it already
            already.append(r["name"])
    if (added or already) and not a.dry_run:
        gone = set(added) | set(already)
        unsupported["companies"] = [c for c in unsupported["companies"] if c["name"] not in gone]
        add_board.write_json(UNSUPPORTED, unsupported, unsupported_raw)
    print(f"added {len(added)}, already polled {len(already)}, of {len(keep)}; Not covered now {len(unsupported['companies'])}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("match")
    m.add_argument("--out", default=str(CANDIDATES))
    p = sub.add_parser("prove")
    p.add_argument("--candidates", default=str(CANDIDATES))
    p.add_argument("--shard")
    r = sub.add_parser("report")
    r.add_argument("logs", nargs="+")
    ap_ = sub.add_parser("apply")
    ap_.add_argument("report")
    ap_.add_argument("--min", choices=list(RANK), default="name", help="weakest check to add (default: exact name only)")
    ap_.add_argument("--only", nargs="*", help="only these employers")
    ap_.add_argument("--only-file", help="file with one employer name per line (# comments allowed)")
    ap_.add_argument("--from-report", action="store_true", help="trust the report's live check instead of fetching again")
    ap_.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    return {"match": cmd_match, "prove": cmd_prove, "report": cmd_report, "apply": cmd_apply}[a.cmd](a) or 0


if __name__ == "__main__":
    sys.exit(main())
