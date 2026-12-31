#!/usr/bin/env python3
"""Author: Yazad Madan. Match uncovered sponsors against every row the ats-scrapers lists hold or ever held.

ats_directory.py match reads one pinned commit; this reads a full local clone, so rows deleted from the lists count too,
and adds the sponsors in data/lca_candidates.json that sit in neither config.json nor unsupported.json.

    git clone --no-checkout https://github.com/kalil0321/ats-scrapers <clone>
    py -3 -X utf8 ats_history.py <clone> --out <file.json>
    py -3 -X utf8 ats_directory.py prove --candidates <file.json> > prove.log   # then report; an "empty" board can still be real

A name match is not proof: check the firm's own site, or the board's text and location, before add_board.py.
"""
import argparse
import csv
import json
import re
import subprocess
import sys
from pathlib import Path

import ats_directory as ad

# --- config ---
LISTS = "ats-companies"
LCA = ad.HERE / "data" / "lca_candidates.json"
OLD_COLUMNS = ["name", "slug", "url"]
# Early rows held only a link, so the board name is read from it
SLUG_IN_URL = {
    "smartrecruiters": r"smartrecruiters\.com/([^/?]+)", "greenhouse": r"greenhouse\.io/([^/?]+)", "lever": r"lever\.co/([^/?]+)",
    "ashby": r"ashbyhq\.com/([^/?]+)", "workable": r"apply\.workable\.com/([^/?]+)", "rippling": r"rippling\.com/([^/?]+)",
    "gem": r"gem\.com/([^/?]+)", "bamboohr": r"//([^./]+)\.bamboohr", "breezy": r"//([^./]+)\.breezy",
    "personio": r"//([^./]+)\.jobs\.personio", "pinpoint": r"//([^./]+)\.pinpointhq", "jazzhr": r"//([^./]+)\.applytojob",
    "teamtailor": r"//([^./]+)\.teamtailor",
}
# --- end config ---


def fill_slug(row):
    ats, slug, name, url, src = row
    if ats == "workday" and "/" not in slug:
        m = re.search(r"//([\w-]+)\.wd\d+\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([^/?]+)", url)
        slug = f"{m[1]}/{m[2]}" if m else slug
    elif not slug and ats in SLUG_IN_URL:
        m = re.search(SLUG_IN_URL[ats], url)
        slug = m[1] if m else ""
    return ats, slug, name, url, src


def dropped_rows(lines, live):
    """Deleted rows from `git log -p -U0` lines, newest first, skipping boards the lists still hold."""
    out, header, ats = {}, {}, ""
    for line in lines:
        line = line.rstrip("\r\n")
        if line.startswith("diff --git"):
            path = line.split(" b/")[-1]
            ats = Path(path).stem if path.endswith(".csv") else ""
            continue
        if not ats or not line.startswith("-") or line.startswith("--- "):
            continue
        cells = next(csv.reader([line[1:]]), [])
        if "url" in cells:
            header[ats] = cells
            continue
        d = dict(zip(header.get(ats, OLD_COLUMNS), cells))
        row = fill_slug((ats, (d.get("slug") or "").strip(), (d.get("name") or "").strip(), (d.get("url") or "").strip(), "stapply-dropped"))
        key = (ats, (row[1] or row[3]).lower())
        if key[1] and key not in live:
            out.setdefault(key, row)
    return list(out.values())


def uncovered(config, unsupported, lca):
    listed = [c["name"] for c in unsupported["companies"]]
    have = {ad.core(c["name"]) for c in config["companies"]} | {ad.core(n) for n in listed}
    return listed + [e["name"] for e in lca["employers"] if ad.core(e["name"]) not in have]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("clone")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    git = ["git", "-C", a.clone]

    def text(*args):
        return subprocess.run([*git, *args], capture_output=True, check=True).stdout.decode("utf-8", "replace")
    live = []
    for f in text("ls-tree", "--name-only", "HEAD", LISTS + "/").split():
        if f.endswith(".csv"):
            live += ad.parse_stapply(Path(f).stem, text("show", f"HEAD:{f}").lstrip("\ufeff"))
    log = subprocess.Popen([*git, "log", "-p", "-U0", "--no-renames", "--format=", "--", LISTS], stdout=subprocess.PIPE)
    gone = dropped_rows((x.decode("utf-8", "replace") for x in log.stdout), {(r[0], (r[1] or r[3]).lower()) for r in live})
    print(f"live rows {len(live)}, dropped rows {len(gone)}", flush=True)
    config = json.loads(ad.CONFIG.read_text(encoding="utf-8"))
    names = uncovered(config, json.loads(ad.UNSUPPORTED.read_text(encoding="utf-8")), json.loads(LCA.read_text(encoding="utf-8")))
    idx, covered = ad.build_index(live + gone), ad.covered_signatures(config)
    found = {n: c for n in names if (c := ad.match(n, idx, covered))}
    Path(a.out).write_text(json.dumps(found, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"employers {len(names)}, with a candidate {len(found)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
