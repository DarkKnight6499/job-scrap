"""Moves Not covered employers onto job_scout's careers_page reader when their careers page can be read.

    python careers_watch.py probe --shard 0/8     # WATCH lines: what the reader sees on each careers page (needs the web)
    python careers_watch.py apply probe-*.log     # add the readable ones to config.json, drop them from unsupported.json

A careers page counts as readable when the reader finds at least one entry titled like a role (analyst, associate,
manager and so on) on it, or the page says plainly that nothing is open ("no current openings"). A venture firm's
job board that lists its portfolio companies' roles never counts. Pages that show neither are usually filled in by scripts or
hand off to a job system, so those employers stay on the Not covered list. data/careers_watch_skip.json names
employers to leave alone (a wrong website on file, a portfolio job board), with why. Careers pages come from
data/not_covered_links.json (careers_links.py).
"""
import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import job_scout

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
WORKERS = 8
ROLE = job_scout._CP_ROLE
# Role-like link text that is really a menu entry ("Internship opportunities") or an aggregator's count ("Analyst jobs
# 694,057 open jobs")
GENERIC_TITLE = re.compile(r"opportunit|open jobs|\bjobs\b.*\d|^(current )?internships?( program)?$|^(summer )?internship program$|"
                           r"academy$|^explore\b|^join\b|^our\b", re.I)
# Venture firms' job boards that list their portfolio companies' roles, not the firm's own
PORTFOLIO = re.compile(r"getro\.com|consider\.com|powered by (getro|consider)|portfolio compan(y|ies) (jobs|careers)|"
                       r"jobs at (our )?portfolio", re.I)


# Sites whose terms forbid scripted reading, or that are other people's job listings, never become a careers page
NO_READ_HOSTS = re.compile(r"(^|\.)(linkedin\.com|efinancialcareers\.[a-z.]+|harringtonstarr\.com|indeed\.com|"
                           r"glassdoor\.[a-z.]+|ziprecruiter\.com)$", re.I)


def location(lca_row):
    sites = (lca_row or {}).get("worksites") or []
    return sites[0] if sites else ""


def probe_one(name, url, loc, filters):
    """What the reader sees on one careers page."""
    raw = ""
    try:
        raw = job_scout.http(url, raw=True, timeout=40, headers={"User-Agent": job_scout.BROWSER_UA,
                                                                 "Accept": "text/html"}).decode("utf-8", "ignore")
    except Exception as e:
        return {"name": name, "url": url, "ok": False, "error": str(e)[:120]}
    jobs, complete = job_scout.careers_page({"pages": [url], "location": loc})
    linked = [j for j in jobs if j["url"] != url]
    text = re.sub(r"<[^>]+>", " ", raw)
    host = re.sub(r"^www\.", "", url.split("/")[2].lower())
    off_host = sorted({h for h in re.findall(r'href=["\']https?://([^/"\']+)', raw)
                       if job_scout._CP_JOB_HREF.search(h) or re.search(r"recruit|talent|hire|apply|ats", h)} - {host, "www." + host})
    return {"name": name, "url": url, "ok": True, "complete": complete, "rows": len(jobs), "linked": len(linked),
            "matching": [j["title"] for j in jobs if job_scout.matches(j, filters)][:8],
            "roles": len([j for j in jobs if role_like(j["title"])]),
            "empty_note": bool(job_scout.CAREERS_PAGE_EMPTY.search(text)), "location": loc,
            "portfolio": bool(PORTFOLIO.search(raw) or PORTFOLIO.search(url)), "off_host": off_host[:5],
            "sample": [j["title"] for j in jobs if role_like(j["title"])][:5]}


def role_like(title):
    return bool(ROLE.search(title)) and not GENERIC_TITLE.search(title)


def readable(row):
    """The page lists at least one role, or says plainly that nothing is open; never a portfolio job board."""
    roles = [t for t in row.get("sample", []) if role_like(t)]
    host = (row.get("url") or "").split("/")[2].lower() if "//" in (row.get("url") or "") else ""
    if NO_READ_HOSTS.search(host):
        return False
    return bool(row.get("ok") and not row.get("portfolio") and (roles or row.get("empty_note")))


def cmd_probe(a):
    cfg = json.loads((DATA / "config.json").read_text(encoding="utf-8"))
    job_scout._load_title_terms(cfg)
    filters = cfg.get("filters", {})
    links = json.loads((DATA / "not_covered_links.json").read_text(encoding="utf-8"))["links"]
    uns = {c["name"] for c in json.loads((DATA / "unsupported.json").read_text(encoding="utf-8"))["companies"]}
    lca = {e["name"]: e for e in json.loads((DATA / "lca_candidates.json").read_text(encoding="utf-8"))["employers"]}
    names = sorted(n for n, v in links.items() if v["kind"] == "careers" and n in uns)
    if a.shard:
        i, n = (int(x) for x in a.shard.split("/"))
        names = names[i::n]
    print(f"# employers {len(names)}", flush=True)

    def one(name):
        try:
            return probe_one(name, links[name]["url"], location(lca.get(name)), filters)
        except Exception as e:  # one bad page must not stop the shard
            return {"name": name, "url": links[name]["url"], "ok": False, "error": str(e)[:120]}

    with ThreadPoolExecutor(WORKERS) as ex:
        for row in ex.map(one, names):
            print("WATCH\t" + json.dumps(row, ensure_ascii=False), flush=True)
    return 0


def cmd_apply(a):
    import add_board
    rows = {}
    for path in a.logs:
        for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split("WATCH\t", 1)
            if len(parts) == 2:
                row = json.loads(parts[1])
                rows[row["name"]] = row
    skip = json.loads((DATA / "careers_watch_skip.json").read_text(encoding="utf-8")).get("skip", {})
    keep = {n: r for n, r in rows.items() if readable(r) and n not in skip}
    # Two employers on one careers page would be one board polled twice: keep the first by name
    seen_pages = set()
    for n in sorted(keep):
        if keep[n]["url"] in seen_pages:
            del keep[n]
        else:
            seen_pages.add(keep[n]["url"])
    cfg_path, uns_path = DATA / "config.json", DATA / "unsupported.json"
    cfg_raw = cfg_path.read_text(encoding="utf-8")
    cfg = json.loads(cfg_raw)
    have = {c["name"] for c in cfg["companies"]}
    added = []
    for name in sorted(keep):
        if name in have:
            continue
        entry = {"name": name, "ats": "careers_page", "pages": [keep[name]["url"]]}
        if keep[name].get("location"):
            entry["location"] = keep[name]["location"]
        cfg["companies"].append(entry)
        added.append(name)
    add_board.write_json(cfg_path, cfg, cfg_raw)
    uns_raw = uns_path.read_text(encoding="utf-8")
    uns = json.loads(uns_raw)
    uns["companies"] = [c for c in uns["companies"] if c["name"] not in set(added)]
    add_board.write_json(uns_path, uns, uns_raw)
    print(f"probed {len(rows)}, readable {len(keep)}, added {len(added)}", file=sys.stderr)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("probe")
    s.add_argument("--shard")
    s = sub.add_parser("apply")
    s.add_argument("logs", nargs="+")
    a = p.parse_args(argv)
    return {"probe": cmd_probe, "apply": cmd_apply}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
