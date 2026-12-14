#!/usr/bin/env python3
"""Find small finance employers that already sponsor H-1B for quant, risk and treasury roles, from DOL LCA data (2026-12-12).

Source: the Department of Labor OFLC LCA disclosure files (H-1B, H-1B1, E-3). Each fiscal year's Q4 file covers the whole
year (Oct 1 to Sep 30), so two files cover two years. Rows are kept when the case is Certified, the visa is H-1B, the
employer is a finance firm (NAICS 52, or a fintech or consulting NAICS with a strong quant or risk title) and the job title
or SOC code matches the target roles. Employers are grouped by name and ranked: NYC metro first, then the rest of the US.
Employers are matched to job-scrap's companies on a core name (legal suffixes and generic words such as Securities,
Capital Markets or Americas removed, bank brands mapped: Citigroup Global Markets -> Citi). Size is the group's total
certified H-1B LCAs across all titles: boutique up to 50, mid up to 300, large above. PERM filings are counted when given.

    python lca_sponsors.py build --files lca_raw/LCA_*.csv.gz [--perm lca_raw/PERM_*.csv.gz]   # xlsx, csv or csv.gz
    python lca_sponsors.py build [--fy FY2026 FY2025] [--max-total 300]      # same, downloading the files from dol.gov
    python lca_sponsors.py names [--region all] [--shard 3/10] > names.txt   # ranked new employers for discover_boards.py
    python lca_sponsors.py verify discover.log                                # fetch each discovered board, print titles to check the match
    python lca_sponsors.py filers --files lca_raw/LCA_*.csv.gz               # every employer's H-1B counts -> data/h1b_filers.json

Run "build" where the files are: dol.gov refuses GitHub runners and this repo's cloud sessions (403). The Dec 2026 run used the
selected-column extracts on branch raw-lca (lca_raw/: LCA FY2024 Q4, FY2025 Q1 to Q4, FY2026 Q3; PERM FY2025 Q4), which have
no worksite county, trade name or wage level, so NYC metro is matched on city name. Files: https://www.dol.gov/agencies/eta/foreign-labor/performance
(LCA Programs, Disclosure Data). Committing data/lca_candidates.json to an lca-* branch starts .github/workflows/lca-sponsors.yml,
which runs "names", discover_boards.py and "verify" on a runner and commits the reports back to the branch.
"""
import argparse
import bisect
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
FILERS = HERE / "data" / "h1b_filers.json"
FILER_MIN_TOTAL = 10  # an employer with no finance-title filing is kept only from this many certified H-1B LCAs
FILER_PREFIX_MIN = 6  # entity variants ('capitaloneservices') join a name ('capitalone') when the shorter has this many letters
CACHE = HERE / "lca_cache"  # downloaded xlsx files; gitignored
URL = "https://www.dol.gov/sites/dolgov/files/ETA/oflc/pdfs/LCA_Disclosure_Data_{fy}_{q}.xlsx"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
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
                   r"portfolio|capital markets|fixed income|securiti[sz]ation|risk|research associate)", re.I)
DROP_TITLE = re.compile(r"\b(cyber|information security|it risk|technology risk|security|compliance officer|nurse|"
                        r"software engineer|developer|devops|sales|marketing|recruit\w*|teacher|professor|physician|"
                        r"insurance agent|claims|underwrit\w*|tax|audit\w*|accountant|bookkeep\w*|"
                        r"supply chain|procurement|actuar\w*|investment banking|m&a|mergers|data scien\w*|data analyst|data engineer\w*|"
                        r"ux|quantum|(?<!financial )engineer\w*|hr|human resources|payment risk|fraud)\b", re.I)
SKIP_NAICS = ("524114", "5613", "6215", "6221")  # health insurers, staffing, labs, hospitals: their 'risk' and 'quant' roles are not finance
NON_FIN_MIN_SHARE = 0.25  # a non-NAICS-52 employer needs this share of its LCAs in matching titles (keeps quant tech, drops Google)
ENTRY = re.compile(r"\b(analyst|associate|junior|graduate|new grad|entry|summer|campus|program)\b", re.I)
TITLE_JUNK = re.compile(r"\s*[-–]?\s*\b[a-z]{6}\d{5,}-\d+\b", re.I)  # 'Risk Analyst - Kbgfjg402250-1': requisition codes
BOUTIQUE_MAX, MID_MAX = 50, 300
# Brand variants that legal names hide; both LCA and config names pass through this (first match wins)
BRANDS = [(re.compile(p, re.I), b) for p, b in [
    (r"\bsumitomo mitsui trust\b", "smtb"), (r"\bsumitomo mitsui\b|\bsmbc\b", "smbc"),
    (r"\bciti(group|bank|corp)?\b", "citi"), (r"\bubs\b", "ubs"), (r"\broyal bank of canada\b|\brbc\b", "rbc"),
    (r"\bmitsubishi ufj\b|\bmufg\b", "mufg"), (r"\bmizuho\b", "mizuho"), (r"\bnomura\b", "nomura"),
    (r"\bbank of nova scotia\b|\bscotia(bank| capital)?\b", "scotiabank"), (r"\btoronto[- ]dominion\b|\btd (securities|bank)\b", "td"),
    (r"\bcanadian imperial\b|\bcibc\b", "cibc"), (r"\bbank of montreal\b|\bbmo\b", "bmo"),
    (r"\bdeutsche bank\b|\bdb usa\b", "deutschebank"), (r"\bsociete generale\b|\bsg americas\b", "societegenerale"),
    (r"\bsantander\b", "santander"), (r"\bhsbc\b", "hsbc"), (r"\bbarclays\b", "barclays"), (r"\bbnp paribas\b", "bnpparibas"),
    (r"\bcredit agricole\b", "creditagricole"), (r"\bnatixis\b", "natixis"), (r"\bing (bank|financial|capital)\b", "ing"),
    (r"\bj\.? ?p\.? ?morgan\b|\bjpmorgan\b", "jpmorgan"), (r"\bgoldman,? sachs\b", "goldmansachs"), (r"\bmorgan stanley\b", "morganstanley"),
    (r"\bbank of america\b|\bmerrill lynch\b|\bbofa\b", "bankofamerica"), (r"\bwells fargo\b", "wellsfargo"),
    (r"\bbank of new york\b|\bbny\b|\bpershing\b", "bny"), (r"\balliance ?bernstein\b|\bbernstein institutional\b|\bsanford c\.? bernstein\b", "alliancebernstein"),
    (r"\bpacific investment management\b|\bpimco\b", "pimco"), (r"\bkohlberg kravis\b|\bkkr\b", "kkr"),
    (r"\binsurance services office\b|\bverisk\b", "verisk"), (r"\bfmr\b|\bfidelity investments\b", "fidelity"),
    (r"\bstate street\b", "statestreet"), (r"\bnorthern trust\b", "northerntrust"), (r"\bmacquarie\b", "macquarie"),
    (r"\bjefferies\b", "jefferies"), (r"\bmpg operations\b|\bmillennium management\b", "millennium"),
    (r"\bcubist\b|\bpoint72\b", "point72"), (r"\bjump (operations|trading)\b", "jumptrading"),
    (r"\bchicago mercantile\b|\bcme group\b", "cme"), (r"\bsocial finance\b|\bsofi\b", "sofi"),
    (r"\bs ?(&|and) ?p\b|\bstandard and poor", "spglobal"), (r"\bpwp\b|\bperella weinberg\b", "pwp"),
    (r"\batlas (sp|securitized)\b", "atlassp"), (r"\bbelvedere\b", "belvedere"), (r"\bpgim\b|\bprudential\b", "prudential"),
    (r"\bmarsh\b|\bmercer\b", "marsh"), (r"\bnew york life\b", "newyorklife"), (r"\bvirtu financial\b", "virtu"),
    (r"\bu\.? ?s\.? bank\b|\bus bancorp\b", "usbank"), (r"\bdiscover (financial|bank)\b|\bdfs corporate\b", "discover"), (r"\bblackrock\b", "blackrock"), (r"\bcarlyle\b", "carlyle"),
    (r"\bfreddie mac\b|\bfederal home loan mortgage\b", "freddiemac"), (r"\bfannie mae\b|\bfederal national mortgage\b", "fanniemae"),
    (r"\bdtcc\b|\bdepository trust\b", "dtcc"), (r"\bmassmutual\b|\bmassachusetts mutual\b", "massmutual"),
    (r"\bimc (trading|americas)\b", "imc"), (r"\blondon stock exchange\b|\blseg\b|\brefinitiv\b", "lseg"),
    (r"\bintercontinental exchange\b|\bnyse\b", "ice"), (r"\bvisa\b|\bcybersource\b", "visa"),
    (r"^(the )?capital group\b", "capitalgroup"), (r"\bgeico\b|\bgovernment employees? insurance\b", "geico"),
    (r"\busaa\b|\bunited services automobile\b", "usaa"), (r"\brga\b|\breinsurance group of america\b", "rga"),
    (r"\bchubb\b|\bace american insurance\b", "chubb"), (r"\bair worldwide\b", "verisk"), (r"^ramp( business)?\b", "ramp"),
    (r"\brocket (mortgage|companies)\b", "rocket"), (r"\bpennymac\b|\bprivate national mortgage\b", "pennymac"),
    (r"\bcigna\b", "cigna"), (r"\bicapital\b|\binstitutional capital network\b", "icapital"),
    (r"\bwestfield insurance\b|\bohio farmers insurance\b", "westfield"),
    (r"\b(federal home loan bank|fhl ?bank|fhlb)( of)? atlanta\b", "fhlbatlanta"),
    (r"\b(federal home loan bank|fhl ?bank|fhlb)( of)? boston\b", "fhlbboston"),
    (r"\b(federal home loan bank|fhl ?bank|fhlb)( of)? chicago\b", "fhlbchicago"),
    (r"\b(federal home loan bank|fhl ?bank|fhlb)( of)? cincinnati\b", "fhlbcincinnati"),
    (r"\b(federal home loan bank|fhl ?bank|fhlb)( of)? dallas\b", "fhlbdallas"),
    (r"\b(federal home loan bank|fhl ?bank|fhlb)( of)? des moines\b", "fhlbdesmoines"),
    (r"\b(federal home loan bank|fhl ?bank|fhlb)( of)? indianapolis\b", "fhlbindianapolis"),
    (r"\b(federal home loan bank|fhl ?bank|fhlb)( of)? new york\b", "fhlbnewyork"),
    (r"\b(federal home loan bank|fhl ?bank|fhlb)( of)? pittsburgh\b", "fhlbpittsburgh"),
    (r"\b(federal home loan bank|fhl ?bank|fhlb)( of)? san francisco\b", "fhlbsanfrancisco"),
    (r"\b(federal home loan bank|fhl ?bank|fhlb)( of)? topeka\b", "fhlbtopeka"),
    (r"\btiaa\b|\bteachers insurance and annuity\b", "tiaa"), (r"\bmgic\b|\bmortgage guaranty insurance\b", "mgic"),
    (r"^gmo\b|\bgrantham,? mayo\b", "gmo"), (r"^capital research\b", "capitalgroup"),
    (r"\brabobank\b", "rabobank"), (r"\bbbva\b|\bbanco bilbao\b", "bbva"), (r"^ethos( technologies)?\b", "ethos"),
    (r"^kroll\b(?! bond)", "kroll"), (r"^aon\b", "aon"), (r"^drw\b", "drw"), (r"\btowers watson\b", "wtw"),
    (r"^cbiz\b", "cbiz"), (r"^scor\b", "scor"), (r"\bdbrs\b", "dbrs"), (r"\bdandelion payments\b", "dandelion"),
    (r"^voya\b", "voya"), (r"\bfranklin (templeton|distributors|mutual advisers|advisers|resources)\b", "franklintempleton"),
    (r"\btoyota motor (credit|north america)\b|\btoyota financial\b", "toyotafinancial"), (r"\bu\.? ?s\.? ?bancorp\b", "usbank"),
    (r"^aig\b|\bamerican international group\b", "aig"), (r"^arch (capital|us mi|insurance|reinsurance|mortgage)\b", "arch"),
    (r"^bread financial\b", "bread"), (r"^aegon\b", "aegon"), (r"^dws\b", "dws"), (r"^ares\b", "ares"), (r"^bunge\b", "bunge"),
    (r"\bberkley insurance\b|\bw\.? ?r\.? berkley\b", "berkley"), (r"^erie (indemnity|insurance)\b", "erie"),
    (r"^hippo (insurance|employee services|enterprises)\b", "hippo"), (r"^tpg\b", "tpg"), (r"\boriental bank\b|\bofg bancorp\b", "ofg"),
    (r"\bernst\s+(and\s+)?young\b|^ey\b", "ey"), (r"\bjones lang lasalle\b|^jll\b", "jll"), (r"^lowe'?s\b", "lowes"),
    (r"\bmoody'?s\b", "moodys"), (r"\brutgers\b", "rutgers"), (r"\bmerck sharp\b|^merck( and co)?\b", "merck"),
    (r"\bcredit suisse\b", "ubs"), (r"\bice (clear|ngx|futures|data|mortgage)\b", "ice"), (r"\bnasdaq\b|^adenza\b", "nasdaq"),
]]
GENERIC = set("""llc lp llp inc incorporated corp corporation co company ltd limited na n a plc pllc pc gp the of and usa u s us
america americas american group holdings holding services service securities global markets capital management partners
investments investment advisors advisers advisory financial finance bank banking trust asset assets fund funds operations
international national association branch employer campus llc l operating opco operations resources insurance
north""".split())
WEAK = {"first", "new", "national", "united", "american", "global", "pacific", "atlantic", "capital", "bank", "city", "one"}
TARGET_SOC = ("13-2051", "13-2054", "13-2099", "15-2041", "15-2031", "13-2041", "11-3031")
FIN_TECH_NAICS = ("5112", "5132", "5182", "5191", "5415", "5416")  # software, data, consulting: strong titles only
# --- end config ---

SUFFIX = re.compile(r"[\s,.]+(l\.?l\.?c\.?|l\.?p\.?|l\.?l\.?p\.?|inc\.?|incorporated|corp\.?|corporation|co\.?|company|ltd\.?|"
                    r"limited|n\.?a\.?|plc|pllc|p\.?c\.?|gp|usa|us|america|\(usa\))$", re.I)


def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def core(name):
    """Matching key: brand if one is named, else the name without legal suffixes and generic words."""
    low = re.sub(r"\(.*?\)", " ", (name or "").lower().replace("&", " and "))
    low = re.sub(r"\b(new york|ny|us|u\.s\.) (branch|agency)\b", " ", low)
    for pat, brand in BRANDS:
        if pat.search(low):
            return brand
    toks = re.findall(r"[a-z0-9]+", low)
    kept = [t for t in toks if t not in GENERIC]
    if not kept or (len(kept) == 1 and (kept[0] in WEAK or len(kept[0]) < 3)):
        kept = [t for t in toks if t not in {"llc", "lp", "llp", "inc", "corp", "co", "ltd", "the", "pc", "pllc", "l", "na"}]
    return "".join(kept)


def clean(v):
    """Excel-escaped CSV cells ('=\"561510\"') and stray spaces."""
    v = "" if v is None else str(v).strip()
    return v[2:-1] if v.startswith('="') and v.endswith('"') else v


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
    if naics.startswith(SKIP_NAICS):
        return False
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
    """Yield dict rows from xlsx, csv or csv.gz. python-calamine is ~10x faster than openpyxl on the 300 MB xlsx files."""
    path = Path(path)
    if path.name.endswith((".csv", ".csv.gz")):
        import csv
        import gzip
        with (gzip.open(path, "rt", encoding="utf-8", errors="replace", newline="") if path.suffix == ".gz"
              else open(path, encoding="utf-8", errors="replace", newline="")) as f:
            for r in csv.DictReader(f):
                yield {str(k or "").strip().upper(): clean(v) for k, v in r.items()}
        return
    try:
        from python_calamine import CalamineWorkbook
        it = iter(CalamineWorkbook.from_path(str(path)).get_sheet_by_index(0).to_python())
    except ImportError:
        import openpyxl
        it = openpyxl.load_workbook(path, read_only=True).worksheets[0].iter_rows(values_only=True)
    head = [str(h or "").strip().upper() for h in next(it)]
    for r in it:
        yield {k: (clean(v) if isinstance(v, str) else v) for k, v in zip(head, r)}


def tracked_names():
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    names = [c["name"] for c in cfg["companies"]] + [a for c in cfg["companies"] for a in c.get("aliases", [])]
    uns = json.loads(UNSUPPORTED.read_text(encoding="utf-8")).get("companies", [])
    merged = json.loads(MERGED.read_text(encoding="utf-8")).get("employers", {}) if MERGED.exists() else {}
    return ({core(n) for n in names if core(n)}, {core(c["name"]) for c in uns if c.get("name")}, {core(n) for n in merged})


def covered(key, keys):
    """Same core name, or one core a prefix of the other ('janestreet' vs 'janestreetgroup'), at least 6 letters."""
    if key in keys:
        return True
    return any(len(k) >= 6 and len(key) >= 6 and (key.startswith(k) or k.startswith(key)) for k in keys)


def size_label(n):
    return "boutique" if n <= BOUTIQUE_MAX else "mid" if n <= MID_MAX else "large"


def perm_counts(paths):
    """PERM (green card) filings per core name: all certified, and those for target titles."""
    tot, hit = collections.Counter(), collections.Counter()
    for p in paths or []:
        for r in rows(p):
            if not str(r.get("CASE_STATUS", "")).lower().startswith("certified"):
                continue
            k = core(r.get("EMP_BUSINESS_NAME") or r.get("EMPLOYER_NAME"))
            tot[k] += 1
            if title_match(r.get("JOB_TITLE"), r.get("PWD_SOC_CODE"), r.get("EMP_NAICS") or r.get("NAICS_CODE")):
                hit[k] += 1
    return tot, hit


def build(a):
    total = collections.Counter()  # all certified H-1B LCAs per core name, any title: the size proxy
    match = collections.defaultdict(list)
    seen = set()
    sources = []
    picks = [file_label(f, i) for i, f in enumerate(a.files)] if a.files else [(*download(fy), fy) for fy in a.fy]
    picks.sort(key=lambda x: (x[2], x[1]), reverse=True)  # newest file first, so a case seen twice keeps its newest row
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
            key = core(r.get("EMPLOYER_NAME"))
            total[key] += 1
            title = TITLE_JUNK.sub("", str(r.get("JOB_TITLE") or "")).strip()
            if title_match(title, r.get("SOC_CODE"), r.get("NAICS_CODE")):
                d = r.get("DECISION_DATE")
                match[key].append({
                    "legal": str(r.get("EMPLOYER_NAME") or "").strip(), "dba": str(r.get("TRADE_NAME_DBA") or "").strip(),
                    "naics": str(r.get("NAICS_CODE") or "").split(".")[0], "title": title,
                    "city": str(r.get("WORKSITE_CITY") or "").strip().title(), "state": str(r.get("WORKSITE_STATE") or "").strip(),
                    "nyc": in_nyc(r.get("WORKSITE_STATE"), r.get("WORKSITE_COUNTY"), r.get("WORKSITE_CITY")),
                    "date": d.date().isoformat() if hasattr(d, "date") else str(d or "")[:10], "fy": fy,
                    "wage": annual(r.get("WAGE_RATE_OF_PAY_FROM"), r.get("WAGE_UNIT_OF_PAY")),
                    "level": str(r.get("PW_WAGE_LEVEL") or "").strip(),
                })
        sources.append({"file": path.name, "fiscal_year": fy, "quarter_file": q, "certified_h1b": n})
        print(f"{path.name}: {n} certified H-1B rows", file=sys.stderr)
    perm_tot, perm_hit = perm_counts(a.perm)
    cfg_keys, uns_keys, merged_keys = tracked_names()
    out = []
    for key, ms in match.items():
        fin = sum(1 for m in ms if m["naics"].startswith("52"))
        if not fin and len(ms) < NON_FIN_MIN_SHARE * total[key]:
            continue
        legal = collections.Counter(m["legal"] for m in ms).most_common(1)[0][0]
        dba = collections.Counter(m["dba"] for m in ms if m["dba"]).most_common(1)
        nyc = [m for m in ms if m["nyc"]]
        wages = [m["wage"] for m in ms if m["wage"]]
        status = "tracked" if covered(key, cfg_keys | merged_keys) else "not_covered_list" if covered(key, uns_keys) else "new"
        e = {
            "name": display_name(legal), "legal_name": legal, "dba": dba[0][0] if dba else "", "core": key,
            "region": "nyc" if nyc else "us", "status": status, "size": size_label(total[key]),
            "naics": collections.Counter(m["naics"] for m in ms).most_common(1)[0][0],
            "total_lcas": total[key], "matching_lcas": len(ms), "nyc_matching_lcas": len(nyc),
            "fy_latest_matching": sum(1 for m in ms if m["fy"] == a.fy[0]),
            "latest_decision": max(m["date"] for m in ms),
            "perm_total": perm_tot.get(key, 0), "perm_matching": perm_hit.get(key, 0),
            "titles": [t for t, _ in collections.Counter(m["title"].title() for m in (nyc or ms)).most_common(5)],
            "worksites": [f"{c}, {s}" for (c, s), _ in collections.Counter((m["city"], m["state"]) for m in (nyc or ms)).most_common(3)],
            "median_wage": round(statistics.median(wages)) if wages else None,
            "wage_levels": dict(collections.Counter(m["level"] for m in ms if m["level"]).most_common()),
        }
        if status == "tracked":  # which legal entities file for the group: a campus program or subsidiary may post elsewhere
            ents = collections.defaultdict(list)
            for m in ms:
                ents[m["legal"]].append(m)
            e["entities"] = [{"legal_name": k, "matching_lcas": len(v),
                              "entry_level": sum(1 for m in v if ENTRY.search(m["title"]) or m["level"] in ("I", "Level I")),
                              "titles": [t for t, _ in collections.Counter(m["title"].title() for m in v).most_common(4)]}
                             for k, v in sorted(ents.items(), key=lambda kv: -len(kv[1]))]
        out.append(e)
    out.sort(key=lambda e: e["latest_decision"], reverse=True)  # ties below go to the most recent filer
    out.sort(key=lambda e: (e["region"] != "nyc", -e["nyc_matching_lcas"], -e["fy_latest_matching"], -e["matching_lcas"]))
    for i, e in enumerate(x for x in out if x["status"] == "new"):
        e["rank"] = i + 1
    OUT.write_text(json.dumps({
        "note": "Employers with certified H-1B LCAs for quant, risk, treasury and related finance titles (lca_sponsors.py). "
                "status: tracked = job-scrap polls the group, not_covered_list = on the Not covered list, new = neither. "
                f"size: group's certified H-1B LCAs, any title: boutique <= {BOUTIQUE_MAX}, mid <= {MID_MAX}, large above.",
        "generated": datetime.date.today().isoformat(), "sources": sources,
        "perm_sources": [Path(p).name for p in a.perm or []],
        "employers": out}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    c = collections.Counter((e["region"], e["status"], e["size"]) for e in out)
    print(f"wrote {OUT.name}: {len(out)} employers {dict(sorted(c.items()))}", file=sys.stderr)


def finance_title(title, soc):
    """A finance, risk or quant title for any employer: the employer's NAICS is ignored here, so holding companies
    (JPMorgan Chase files as 551112) and consultancies count. Same title rules as build() otherwise."""
    t = TITLE_JUNK.sub("", str(title or "")).strip()
    if DROP_TITLE.search(t):
        return False
    return bool(STRONG.search(t) or BROAD.search(t) or str(soc or "").startswith(TARGET_SOC))


def filers(a):
    """Every employer's certified H-1B LCAs, all titles and finance titles, by core name: data/h1b_filers.json.
    The queue page tags rows at employers with finance-title filings. Unlike build(), no NAICS filter."""
    total, fin, seen, sources, dates = collections.Counter(), collections.Counter(), set(), [], []
    picks = sorted((file_label(f, i) for i, f in enumerate(a.files)), key=lambda x: (x[2], x[1]), reverse=True)
    for path, q, fy in picks:
        n = 0
        for r in rows(path):
            case = r.get("CASE_NUMBER")
            if not case or case in seen:
                continue
            seen.add(case)
            if str(r.get("CASE_STATUS", "")).strip().lower() != "certified" or str(r.get("VISA_CLASS", "")).strip() != "H-1B":
                continue
            key = core(r.get("EMPLOYER_NAME"))
            if not key:
                continue
            n += 1
            total[key] += 1
            fin[key] += finance_title(r.get("JOB_TITLE"), r.get("SOC_CODE"))
            d = r.get("DECISION_DATE")
            dates.append(d.date().isoformat() if hasattr(d, "date") else str(d or "")[:10])
        sources.append({"file": path.name, "fiscal_year": fy, "quarter_file": q, "certified_h1b": n})
        print(f"{path.name}: {n} certified H-1B rows", file=sys.stderr)
    dates = sorted(d for d in dates if re.match(r"\d{4}-\d\d-\d\d$", d))
    out = {
        "note": "Certified H-1B LCAs per employer core name (lca_sponsors.core), from DOL OFLC disclosure data: "
                "[all titles, finance/risk/quant titles]. Kept when a finance title was filed or the total reaches "
                f"{FILER_MIN_TOTAL}. Built by: python lca_sponsors.py filers --files LCA_*.csv.gz",
        "generated": datetime.date.today().isoformat(),
        "window": [dates[0][:7], dates[-1][:7]] if dates else [],
        "sources": sources,
        "employers": {k: [total[k], fin[k]] for k in sorted(total) if fin[k] or total[k] >= FILER_MIN_TOTAL},
    }
    Path(a.out).write_text(json.dumps(out, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"{len(out['employers'])} employers, window {out['window']} -> {a.out}", file=sys.stderr)


class FilerIndex:
    """Looks up a company name in data/h1b_filers.json. A name matches its own core and the entity variants that
    extend it or that it extends ('Capital One' -> capitaloneservices + capitalonenationalassociation), summed."""

    def __init__(self, employers):
        self.emp = employers or {}
        self.keys = sorted(self.emp)
        self.memo = {}

    @classmethod
    def load(cls, path=None):
        try:
            data = json.loads(Path(path or FILERS).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls({}), {}
        return cls(data.get("employers") if isinstance(data, dict) else {}), data if isinstance(data, dict) else {}

    def counts(self, name):
        """(all-title LCAs, finance-title LCAs), or None when no filing is on record."""
        if name in self.memo:
            return self.memo[name]
        k = core(name)
        hits = set()
        if k:
            if k in self.emp:
                hits.add(k)
            if len(k) >= FILER_PREFIX_MIN:
                hits.update(k[:i] for i in range(FILER_PREFIX_MIN, len(k)) if k[:i] in self.emp)
                i = bisect.bisect_left(self.keys, k)
                while i < len(self.keys) and self.keys[i].startswith(k):
                    hits.add(self.keys[i])
                    i += 1
        got = (sum(self.emp[h][0] for h in hits), sum(self.emp[h][1] for h in hits)) if hits else None
        self.memo[name] = got
        return got


def names(a):
    data = json.loads(OUT.read_text(encoding="utf-8"))
    sel = [e for e in data["employers"] if e["status"] == "new" and (a.region == "all" or e["region"] == a.region)]
    sel = sel[a.offset:a.offset + a.limit] if a.limit else sel[a.offset:]
    if a.shard:  # every n-th name, so each runner job gets a share of the NYC firms at the top of the ranking
        i, n = (int(x) for x in a.shard.split("/"))
        sel = sel[i::n]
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
    b.add_argument("--perm", nargs="*", help="PERM disclosure files (csv, csv.gz or xlsx) for green card counts")
    n = sub.add_parser("names")
    n.add_argument("--region", choices=["nyc", "us", "all"], default="all")
    n.add_argument("--limit", type=int, default=0)
    n.add_argument("--offset", type=int, default=0)
    n.add_argument("--shard", help="i/n: keep names at positions i, i+n, i+2n ... (0-based)")
    v = sub.add_parser("verify")
    v.add_argument("log")
    f = sub.add_parser("filers", help="all employers' certified H-1B LCAs by core name -> data/h1b_filers.json")
    f.add_argument("--files", nargs="+", required=True, help="LCA disclosure files (csv, csv.gz or xlsx)")
    f.add_argument("--out", default=str(FILERS))
    a = ap.parse_args()
    {"build": build, "names": names, "verify": verify, "filers": filers}[a.cmd](a)


if __name__ == "__main__":
    main()
