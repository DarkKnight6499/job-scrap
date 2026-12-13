#!/usr/bin/env python3
"""Websites for Not covered employers from the contact emails in DOL's H-1B LCA disclosure files (2026-12-13).

Each LCA filing names the employer's point-of-contact email (EMPLOYER_POC_EMAIL). The part after the @ is usually the
firm's own domain, which gives a website for the Not covered employers that have none on file. Generic mail providers
are skipped, and so is any domain shared by several different employers (an outside law firm, agent or payroll firm).

    python lca_email_domains.py --fy FY2026 FY2025           # downloads the files from dol.gov (refused on GitHub
                                                             # runners and cloud sessions: run it on a laptop)
    python lca_email_domains.py --files a.xlsx b.xlsx        # files already downloaded

If dol.gov refuses the address --fy builds, download the newest LCA disclosure files from the links on DOL's
performance data page (https://www.dol.gov/agencies/eta/foreign-labor/performance) in a browser and use --files.

Writes data/lca_employer_domains.json in find_websites.py's candidates shape ({"found": {name: {"url", ...}}}), so
"python find_websites.py resolve data/lca_employer_domains.json" (workflow lca-domains.yml) looks for a job board on each.
pip install python-calamine makes reading the 300 MB xlsx files about 10 times faster.
"""
import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import lca_sponsors as ls

# --- config ---
HERE = Path(__file__).resolve().parent
OUT = HERE / "data" / "lca_employer_domains.json"
UNSUPPORTED = HERE / "data" / "unsupported.json"
GENERIC = {"gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "ymail.com", "outlook.com", "hotmail.com", "live.com",
           "msn.com", "aol.com", "icloud.com", "me.com", "mac.com", "protonmail.com", "proton.me", "comcast.net", "att.net",
           "verizon.net", "qq.com", "163.com", "126.com", "rediffmail.com", "gmx.com", "mail.com", "zoho.com", "yandex.com"}
MAX_EMPLOYERS_PER_DOMAIN = 3  # a domain shared by more employers is a law firm, agent or payroll firm
# --- end config ---


def domain(email):
    m = re.search(r"@([a-z0-9.-]+\.[a-z]{2,})\s*$", str(email or "").strip().lower())
    if not m:
        return ""
    d = m.group(1)
    parts = d.split(".")
    if len(parts) > 2 and parts[-2] not in ("co", "com", "org", "net", "ac"):  # mail.acme.com -> acme.com
        d = ".".join(parts[-2:])
    return "" if d in GENERIC else d


def collect(files, wanted):
    """{core: Counter(domain)} over the filings of employers whose core name is wanted; also domain -> cores."""
    by_core, by_domain = defaultdict(Counter), defaultdict(set)
    for f in files:
        n = 0
        for r in ls.rows(f):
            n += 1
            email = r.get("EMPLOYER_POC_EMAIL") or next((v for k, v in r.items() if "POC_EMAIL" in k), "")
            d = domain(email)
            if not d or d in GENERIC:
                continue
            k = ls.core(str(r.get("EMPLOYER_NAME") or ""))
            by_domain[d].add(k)
            if k in wanted:
                by_core[k][d] += 1
        print(f"# {Path(f).name}: {n} filings", file=sys.stderr, flush=True)
    return by_core, by_domain


def build(files):
    names = [c["name"] for c in json.loads(UNSUPPORTED.read_text(encoding="utf-8"))["companies"] if not c.get("url")]
    wanted = defaultdict(list)
    for n in names:
        if ls.core(n):
            wanted[ls.core(n)].append(n)
    by_core, by_domain = collect(files, wanted)
    found, shared = {}, 0
    for k, counts in by_core.items():
        for d, filings in counts.most_common():
            if len(by_domain[d]) > MAX_EMPLOYERS_PER_DOMAIN:
                shared += 1
                continue
            for n in wanted[k]:
                found[n] = {"url": f"https://{d}/", "source": "lca_email", "registry_name": d, "how": f"{filings} filings"}
            break
    OUT.write_text(json.dumps({"found": dict(sorted(found.items()))}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"employers without a website {len(names)}: domain found {len(found)} (shared domains skipped {shared}); wrote {OUT}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--fy", nargs="+", help="fiscal years to download, e.g. FY2026 FY2025")
    g.add_argument("--files", nargs="+", help="LCA disclosure xlsx/csv files already downloaded")
    a = ap.parse_args(argv)
    files = a.files or [ls.download(fy)[0] for fy in a.fy]
    build(files)
    return 0


if __name__ == "__main__":
    sys.exit(main())
