#!/usr/bin/env python3
"""Find small finance employers that already sponsor H-1B for quant, risk and treasury roles, from DOL LCA data (2026-12-12).

Source: the Department of Labor OFLC LCA disclosure files (H-1B, H-1B1, E-3). Each fiscal year's Q4 file covers the whole
year (Oct 1 to Sep 30), so two files cover two years. Rows are kept when the case is Certified, the visa is H-1B, the
employer is a finance firm (NAICS 52, or a fintech or consulting NAICS with a strong quant or risk title) and the job title
or SOC code matches the target roles. Employers are grouped by name and ranked: NYC metro first, then the rest of the US.
"Boutique" is approximated by the employer's total LCA count across all titles (big filers are dropped).

    python lca_sponsors.py build --files FY2026_Q4.xlsx FY2025_Q4.xlsx        # newest first; writes data/lca_candidates.json
    python lca_sponsors.py build [--fy FY2026 FY2025] [--max-total 300]      # same, downloading the files from dol.gov
    python lca_sponsors.py names --region nyc --limit 150 > names.txt         # untracked, ranked employer names for discover_boards.py
    python lca_sponsors.py verify discover.log                                # fetch each discovered board, print titles to check the match

Run "build" on the laptop: dol.gov refuses GitHub runners (403). Files: https://www.dol.gov/agencies/eta/foreign-labor/performance
(LCA Programs, Disclosure Data). Committing data/lca_candidates.json to an lca-* branch starts .github/workflows/lca-sponsors.yml,
which runs "names", discover_boards.py and "verify" on a runner and commits the reports back to the branch.
"""
import argparse
import collections
import datetime
import json
import re
import statistics
import sys
import urllib.request
from pathlib import Path

# --- config ---
HERE = Path(__file__).resolve().parent
CONFIG = HERE / "data" / "config.json"
UNSUPPORTED = HERE / "data" / "unsupported.json"
MERGED = HERE / "data" / "merged_employers.json"
OUT = HERE / "data" / "lca_candidates.json"
CACHE = HERE / "lca_cache"  # downloaded xlsx files; gitignored
URL = "https://www.dol.gov/sites/dolgov/files/ETA/oflc/pdfs/LCA_Disclosure_Data_{fy}_{q}.xlsx"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
MAX_TOTAL_LCAS = 300  # employers with more LCAs than this (all titles, all years read) are not boutiques
MIN_MATCHING = 1
# NYC metro by worksite county (state, county); counties are written in many ways, so match on the first word too
NYC_COUNTIES = {
    "NY": {"NEW YORK", "KINGS", "QUEENS", "BRONX", "RICHMOND", "WESTCHESTER", "NASSAU", "SUFFOLK", "ROCKLAND"},
    "NJ": {"HUDSON", "ESSEX", "BERGEN", "UNION", "MIDDLESEX", "MORRIS", "PASSAIC", "SOMERSET", "MERCER", "MONMOUTH"},
    "CT": {"FAIRFIELD"},
}
NYC_CITIES = {"NEW YORK", "NEW YORK CITY", "NYC", "MANHATTAN", "BROOKLYN", "QUEENS", "BRONX", "STATEN ISLAND", "FLUSHING",
              "LONG ISLAND CITY", "JERSEY CITY", "HOBOKEN", "NEWARK", "HARRISON", "WEEHAWKEN", "STAMFORD", "GREENWICH",
              "WHITE PLAINS", "PURCHASE", "RYE", "PRINCETON", "IRVINGTON", "RAHWAY", "ISELIN", "EDISON", "PARSIPPANY",
              "MORRISTOWN", "SHORT HILLS", "SUMMIT", "FLORHAM PARK", "BASKING RIDGE", "WARREN", "NORWALK", "WESTPORT",
              "DARIEN", "NEW CANAAN", "GARDEN CITY", "MINEOLA", "MELVILLE", "JERICHO", "PARAMUS", "FORT LEE"}
# Titles: strong terms qualify any finance-adjacent employer; broad terms need a NAICS 52 employer
STRONG = re.compile(r"\b(quant\w*|market risk|credit risk|counterparty|model risk|model validation|risk model\w*|"
                    r"risk (?:analyst|associate|manager|management|quant\w*|strateg\w*)|alm|asset[- ]liability|"
                    r"treasury|liquidity|funds? transfer pricing|ftp|derivativ\w*|valuation|structur(?:ing|er)|"
                    r"pricing (?:quant|model\w*|analyst)|interest rate risk|stress test\w*|xva|cva|var\b|"
                    r"portfolio (?:analyst|manager|risk|construction)|risk analytics|financial engineer\w*|"
                    r"strats?\b|trader|trading|investment (?:analyst|associate|research))", re.I)
BROAD = re.compile(r"\b(financial analyst|fp&a|fp ?& ?a|financial planning|research analyst|credit analyst|"
                   r"investment|portfolio|capital markets|fixed income|securiti[sz]ation|risk|actuar\w*|"
                   r"data scientist|research (?:associate|scientist))", re.I)
DROP_TITLE = re.compile(r"\b(cyber|information security|it risk|technology risk|security|compliance officer|nurse|"
                        r"software engineer|developer|devops|sales|marketing|recruit\w*|teacher|professor|physician|"
                        r"insurance agent|claims|underwrit\w*|tax|audit\w*|accountant|bookkeep\w*|"
                        r"supply chain|procurement)\b", re.I)
TARGET_SOC = ("13-2051", "13-2054", "13-2099", "15-2041", "15-2031", "13-2041", "11-3031")
FIN_TECH_NAICS = ("5112", "5132", "5182", "5191", "5415", "5416")  # software, data, consulting: strong titles only
# --- end config ---

SUFFIX = re.compile(r"[\s,.]+(l\.?l\.?c\.?|l\.?p\.?|l\.?l\.?p\.?|inc\.?|incorporated|corp\.?|corporation|co\.?|company|ltd\.?|"
                    r"limited|n\.?a\.?|plc|pllc|p\.?c\.?|gp|usa|us|america|\(usa\))$", re.I)


def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def display_name(legal, dba=""):
    n = (dba or legal or "").strip().strip('"')
    while True:
        m = SUFFIX.sub("", n).strip(" ,.")
        if m == n:
            break
        n = m
    if n.isupper() or n.islower():
        n = " ".join(w if (len(w) <= 3 and w.isupper() and not w.isalpha()) else w.capitalize() for w in n.split())
    return n


def annual(wage, unit):
    try:
        w = float(str(wage).replace("$", "").replace(",", ""))
    except ValueError:
        return None
    mult = {"year": 1, "hour": 2080, "week": 52, "bi-weekly": 26, "month": 12}.get(str(unit or "").strip().lower())
    return round(w * mult) if mult and w > 0 else None


def in_nyc(state, county, city):
    state, county, city = (str(x or "").strip().upper() for x in (state, county, city))
    county = county.replace(" COUNTY", "")
    if county in NYC_COUNTIES.get(state, ()):
        return True
    return state in ("NY", "NJ", "CT") and city in NYC_CITIES


def title_match(title, soc, naics):
    t = title or ""
    if DROP_TITLE.search(t):
        return False
    naics = str(naics or "")
    if naics.startswith("52"):
        return bool(STRONG.search(t) or BROAD.search(t) or str(soc or "").startswith(TARGET_SOC))
    if naics.startswith(FIN_TECH_NAICS):
        return bool(STRONG.search(t))
    return False


def download(fy):
    """Newest quarter file of the fiscal year that exists (Q4 covers the whole year)."""
    CACHE.mkdir(exist_ok=True)
    for q in ("Q4", "Q3", "Q2", "Q1"):
        p = CACHE / f"LCA_Disclosure_Data_{fy}_{q}.xlsx"
        if p.exists() and p.stat().st_size > 1_000_000:
            return p, q
        url = URL.format(fy=fy, q=q)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=600) as r, open(p, "wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
        except Exception as exc:  # noqa: BLE001
            print(f"{fy} {q}: {exc}", file=sys.stderr)
            p.unlink(missing_ok=True)
            continue
        print(f"downloaded {url} ({p.stat().st_size >> 20} MB)", file=sys.stderr)
        return p, q
    raise SystemExit(f"no LCA file found for {fy}")


def file_label(f, i):
    """(path, quarter, fiscal year) from a name like LCA_Disclosure_Data_FY2026_Q4.xlsx."""
    p = Path(f)
    fy, q = re.search(r"FY\d{4}", p.name), re.search(r"Q\d", p.name)
    return p, q.group(0) if q else "", fy.group(0) if fy else f"file{i + 1}"


def rows(path):
    """Yield dict rows. python-calamine is ~10x faster than openpyxl on these 300 MB files."""
    try:
        from python_calamine import CalamineWorkbook
        it = iter(CalamineWorkbook.from_path(str(path)).get_sheet_by_index(0).to_python())
    except ImportError:
        import openpyxl
        it = openpyxl.load_workbook(path, read_only=True).worksheets[0].iter_rows(values_only=True)
    head = [str(h or "").strip().upper() for h in next(it)]
    for r in it:
        yield dict(zip(head, r))


def tracked_names():
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    names = [c["name"] for c in cfg["companies"]] + [a for c in cfg["companies"] for a in c.get("aliases", [])]
    uns = json.loads(UNSUPPORTED.read_text(encoding="utf-8")).get("companies", [])
    merged = json.loads(MERGED.read_text(encoding="utf-8")).get("employers", {}) if MERGED.exists() else {}
    return ({norm(n) for n in names if norm(n)}, {norm(c["name"]) for c in uns if c.get("name")}, {norm(n) for n in merged})


def covered(key, keys):
    """Exact name, or one name a prefix of the other ('janestreet' vs 'janestreetgroup'), at least 6 letters."""
    if key in keys:
        return True
    return any(len(k) >= 6 and len(key) >= 6 and (key.startswith(k) or k.startswith(key)) for k in keys)


def build(a):
    total = collections.Counter()  # all certified H-1B LCAs per employer, any title: the size proxy
    match = collections.defaultdict(list)
    seen = set()
    sources = []
    picks = [file_label(f, i) for i, f in enumerate(a.files)] if a.files else [(*download(fy), fy) for fy in a.fy]
    a.fy = [fy for _, _, fy in picks]
    for path, q, fy in picks:
        n = 0
        for r in rows(path):
            case = r.get("CASE_NUMBER")
            if not case or case in seen:
                continue
            seen.add(case)
            if str(r.get("CASE_STATUS", "")).strip().lower() != "certified" or str(r.get("VISA_CLASS", "")).strip() != "H-1B":
                continue
            n += 1
            key = norm(display_name(r.get("EMPLOYER_NAME")))
            total[key] += 1
            if title_match(r.get("JOB_TITLE"), r.get("SOC_CODE"), r.get("NAICS_CODE")):
                d = r.get("DECISION_DATE")
                match[key].append({
                    "legal": str(r.get("EMPLOYER_NAME") or "").strip(), "dba": str(r.get("TRADE_NAME_DBA") or "").strip(),
                    "naics": str(r.get("NAICS_CODE") or "").split(".")[0], "title": str(r.get("JOB_TITLE") or "").strip(),
                    "city": str(r.get("WORKSITE_CITY") or "").strip().title(), "state": str(r.get("WORKSITE_STATE") or "").strip(),
                    "nyc": in_nyc(r.get("WORKSITE_STATE"), r.get("WORKSITE_COUNTY"), r.get("WORKSITE_CITY")),
                    "date": d.date().isoformat() if hasattr(d, "date") else str(d or "")[:10], "fy": fy,
                    "wage": annual(r.get("WAGE_RATE_OF_PAY_FROM"), r.get("WAGE_UNIT_OF_PAY")),
                    "level": str(r.get("PW_WAGE_LEVEL") or "").strip(),
                })
        sources.append({"file": path.name, "fiscal_year": fy, "quarter_file": q, "certified_h1b": n})
        print(f"{path.name}: {n} certified H-1B rows", file=sys.stderr)
    cfg_keys, uns_keys, merged_keys = tracked_names()
    out = []
    for key, ms in match.items():
        if len(ms) < MIN_MATCHING:
            continue
        legal = collections.Counter(m["legal"] for m in ms).most_common(1)[0][0]
        dba = collections.Counter(m["dba"] for m in ms if m["dba"]).most_common(1)
        nyc = [m for m in ms if m["nyc"]]
        wages = [m["wage"] for m in ms if m["wage"]]
        status = ("tracked" if covered(key, cfg_keys | merged_keys) else "not_covered_list" if covered(key, uns_keys)
                  else "large" if total[key] > a.max_total else "new")
        out.append({
            "name": display_name(legal), "legal_name": legal, "dba": dba[0][0] if dba else "",
            "region": "nyc" if nyc else "us", "status": status,
            "naics": collections.Counter(m["naics"] for m in ms).most_common(1)[0][0],
            "total_lcas": total[key], "matching_lcas": len(ms), "nyc_matching_lcas": len(nyc),
            "fy_latest_matching": sum(1 for m in ms if m["fy"] == a.fy[0]),
            "latest_decision": max(m["date"] for m in ms),
            "titles": [t for t, _ in collections.Counter(m["title"].title() for m in (nyc or ms)).most_common(5)],
            "worksites": [f"{c}, {s}" for (c, s), _ in collections.Counter((m["city"], m["state"]) for m in (nyc or ms)).most_common(3)],
            "median_wage": round(statistics.median(wages)) if wages else None,
            "wage_levels": dict(collections.Counter(m["level"] for m in ms if m["level"]).most_common()),
        })
    out.sort(key=lambda e: e["latest_decision"], reverse=True)  # ties below go to the most recent filer
    out.sort(key=lambda e: (e["region"] != "nyc", -e["nyc_matching_lcas"], -e["fy_latest_matching"], -e["matching_lcas"]))
    for i, e in enumerate(x for x in out if x["status"] == "new"):
        e["rank"] = i + 1
    OUT.write_text(json.dumps({
        "note": "Employers with certified H-1B LCAs for quant, risk, treasury and related finance titles (lca_sponsors.py). "
                "status: new = not polled and not on the Not covered list; large = more than max_total LCAs, not a boutique.",
        "generated": datetime.date.today().isoformat(), "sources": sources, "max_total": a.max_total,
        "employers": out}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    c = collections.Counter((e["region"], e["status"]) for e in out)
    print(f"wrote {OUT.name}: {len(out)} employers {dict(c)}", file=sys.stderr)


def names(a):
    data = json.loads(OUT.read_text(encoding="utf-8"))
    sel = [e for e in data["employers"] if e["status"] == "new" and (a.region == "all" or e["region"] == a.region)]
    sel = sel[a.offset:a.offset + a.limit] if a.limit else sel[a.offset:]
    for e in sel:
        print(e["name"])


def verify(a):
    """Read discover_boards.py lines 'Name: ats slug | jobs N | ...' and print what each board holds."""
    sys.path.insert(0, str(HERE))
    import job_scout
    import discover_boards
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    for line in Path(a.log).read_text(encoding="utf-8").splitlines():
        m = re.match(r"(.+?): (\w+) (\S+) \| jobs (\S+) \| (.+?) \| via (.+)$", line)
        if not m:
            continue
        name, ats, loc = m.group(1), m.group(2), m.group(3)
        if ats == "workday":
            host, site = loc.split("/", 1)
            r = {"name": name, "ats": ats, "host": host, "tenant": host.split(".")[0], "site": site}
        elif ats in discover_boards.KEY_FIELD:
            r = {"name": name, "ats": ats, "key": loc, "host": loc}
        else:
            r = {"name": name, "ats": ats, "slug": loc}
        entry = discover_boards.config_entry(r, cfg)
        try:
            jobs, _ = job_scout.FETCH[ats](entry)
        except Exception as exc:  # noqa: BLE001
            print(f"VERIFY {name} | {json.dumps(entry)} | fetch failed: {exc}", flush=True)
            continue
        sample = "; ".join(f"{j.get('title', '')} [{j.get('location', '')}]" for j in jobs[:8])
        print(f"VERIFY {name} | {json.dumps(entry)} | {len(jobs)} jobs | {sample}", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--fy", nargs="+", default=["FY2026", "FY2025"], help="newest first; a case seen twice keeps the newest")
    b.add_argument("--files", nargs="+", help="local LCA xlsx files, newest first (instead of downloading)")
    b.add_argument("--max-total", type=int, default=MAX_TOTAL_LCAS)
    n = sub.add_parser("names")
    n.add_argument("--region", choices=["nyc", "us", "all"], default="nyc")
    n.add_argument("--limit", type=int, default=0)
    n.add_argument("--offset", type=int, default=0)
    v = sub.add_parser("verify")
    v.add_argument("log")
    a = ap.parse_args()
    {"build": build, "names": names, "verify": verify}[a.cmd](a)


if __name__ == "__main__":
    main()
