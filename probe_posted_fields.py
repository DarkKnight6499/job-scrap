#!/usr/bin/env python3
"""Read-only: looks for a real posting-date field on boards whose queue rows still carry an estimated ("~") or no
posted date, outside Workday (whose detail endpoint already gives startDate). For each such company it opens up to
two live posting pages and prints every date-looking value it finds: JSON-LD datePosted, <meta> date tags and JSON
keys named like posted/published/created/opened/released. Run it from a machine the boards answer (the laptop);
nothing is written.

  py -3 probe_posted_fields.py                 every company with estimated or undated rows
  py -3 probe_posted_fields.py "UBS" "Osaic"   only these companies
"""
import json
import re
import sys
from pathlib import Path

from job_scout import BROWSER_UA, http

REPO = Path(__file__).resolve().parent
DATE_RE = r"\d{4}-\d\d-\d\d(?:[T ][\d:.]+Z?[+-]?[\d:]*)?|\d{1,2}/\d{1,2}/\d{4}|[A-Z][a-z]{2,8} \d{1,2}, \d{4}|1[5-9]\d{11}"
KEY_RE = re.compile(r'"((?:date)?(?:posted|publish|first_?publish|creat|open|releas|start)\w{0,12})"\s*:\s*"?(' + DATE_RE + ')',
                    re.I)
META_RE = re.compile(r'<meta[^>]+(?:name|property|itemprop)="([^"]*(?:date|posted|publish)[^"]*)"[^>]+content="([^"]+)"', re.I)
LD_RE = re.compile(r'"datePosted"\s*:\s*"([^"]+)"')


def fields(page):
    out = [("json-ld datePosted", v) for v in LD_RE.findall(page)]
    out += [(f"meta {k}", v) for k, v in META_RE.findall(page)]
    out += [(f"json {k}", v) for k, v in KEY_RE.findall(page) if k.lower() != "dateposted"]
    seen, uniq = set(), []
    for f in out:
        if f not in seen:
            seen.add(f)
            uniq.append(f)
    return uniq


def targets(queue, cfg, only):
    ats = {c["name"]: c.get("ats") for c in cfg["companies"]}
    by = {}
    for e in queue:
        if e.get("closed_on") or e.get("state") not in ("new", "opt_only") or ats.get(e["company"]) in (None, "workday"):
            continue
        if e.get("posted_source") == "exact" and e.get("posted"):
            continue
        if only and e["company"] not in only:
            continue
        by.setdefault(e["company"], []).append(e)
    return by


def main(argv):
    queue = json.loads((REPO / "data" / "queue.json").read_text(encoding="utf-8"))
    cfg = json.loads((REPO / "data" / "config.json").read_text(encoding="utf-8"))
    ats = {c["name"]: c.get("ats") for c in cfg["companies"]}
    for name, rows in sorted(targets(queue, cfg, set(argv)).items()):
        print(f"\n== {name} ({ats[name]}): {len(rows)} rows estimated or undated")
        for e in rows[:2]:
            try:
                page = http(e["link"], raw=True, timeout=40, headers={"Accept": "text/html, */*", "User-Agent": BROWSER_UA}
                            ).decode("utf-8", "ignore")
            except Exception as exc:  # noqa: BLE001  report and move on
                print(f"   {e['link']}: fetch failed ({exc})")
                continue
            found = fields(page)
            print(f"   {e['link']} (stored {e.get('posted') or 'none'}, {e.get('posted_source') or 'no source'})")
            for k, v in found or [("", "no date-looking field on the page")]:
                print(f"      {k}: {v}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
