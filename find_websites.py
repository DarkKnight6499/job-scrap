#!/usr/bin/env python3
"""Find websites for Not covered employers that have none on file, from public registries, then look for a job board
on each site (2026-12-13).

About 2,000 of the Not covered employers in data/unsupported.json came from H-1B LCA data, which names the employer but
not its website, so no careers page could be read for them. Three public sources name a website:
  fdic      FDIC BankFind (api.fdic.gov): every insured bank with its name, holding company, state and WEBADDR.
  sec_ia    SEC's monthly list of registered and exempt reporting investment advisers (sec.gov), with the
            adviser's legal and business name, main office state and website.
  wikidata  Wikidata's "official website" (P856) for an item whose label has the employer's core name and whose
            description reads as a finance firm.
A registry row matches when its name has the same core name as the employer or one of its LCA legal entities
(lca_sponsors.core). When one core name fits several registry rows with different websites, the employer's LCA
worksite states pick one; if they cannot, the employer is left out ("ambiguous").

    python find_websites.py lookup [--out website_candidates.json]          # needs open internet: a GitHub runner
    python find_websites.py resolve website_candidates.json --shard 0/10   # careers page + job board per site
    python find_websites.py report resolve-*.log > website_report.txt

resolve reads each website's home page and its careers links, then uses resolve_hidden_ats.resolve (ATS links,
DNS CNAMEs, one click from the careers page) and proves each board with job_scout's own fetcher. Report only: boards
go into config.json with "ats_directory.py apply website_report.txt --from-report --only-file <checked names>".
Workflow: .github/workflows/find-websites.yml (start: change data/find_websites_trigger.txt on a claude/websites* branch).
"""
import argparse
import csv
import io
import json
import re
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from lca_sponsors import core

# --- config ---
HERE = Path(__file__).resolve().parent
UNSUPPORTED = HERE / "data" / "unsupported.json"
LCA = HERE / "data" / "lca_candidates.json"
UA = {"User-Agent": "job-scrap website lookup/1.0 (open-source job board scanner)"}
FDIC_API = "https://api.fdic.gov/banks/institutions?filters=ACTIVE:1&fields=NAME,NAMEHCR,WEBADDR,STALP&limit=10000&offset={off}&format=json"
SEC_IA_PAGE = "https://www.sec.gov/data-research/sec-markets-data/information-about-registered-investment-advisers-exempt-reporting-advisers"
WIKIDATA = "https://www.wikidata.org/w/api.php"
FINANCE_WORDS = re.compile(r"\b(bank|banking|financ\w*|invest\w*|asset|capital|fund|trading|insur\w*|credit|lend\w*|"
                           r"securities|broker\w*|wealth|hedge|private equity|venture|payments?|fintech|exchange|"
                           r"mortgage|trust|advis\w*|rating|actuar\w*)\b", re.I)
BAD_HOSTS = ("facebook.com", "linkedin.com", "twitter.com", "x.com", "instagram.com", "wikipedia.org", "youtube.com",
             "bloomberg.com", "sec.gov", "fdic.gov", "google.com")
CAREER_LINK = re.compile(r"career|jobs?\b|join[- ]?us|work[- ]with[- ]us|opportunit", re.I)
WORKERS = 6
BANK_WORDS = re.compile(r"\b(bank|banco|bancorp|banc|savings|ssb|fsb|n\.?a\.?|trust|credit union)\b", re.I)
# --- end config ---


def get(url, timeout=40, headers=None):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def site(url):
    """https://host/ of a registry website value, or '' for a missing, social or registry address."""
    u = (url or "").strip().split()[0] if (url or "").strip() else ""
    if not u:
        return ""
    if not re.match(r"https?://", u, re.I):
        u = "https://" + u.lstrip("/")
    host = urllib.parse.urlsplit(u).netloc.lower().split("@")[-1].split(":")[0]
    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", host) or any(host == b or host.endswith("." + b) for b in BAD_HOSTS):
        return ""
    return f"https://{host}/"


# --- registries ---

def fdic_rows(fetch=get):
    rows, off = [], 0
    while True:
        d = json.loads(fetch(FDIC_API.format(off=off)))
        batch = d.get("data") or []
        for b in batch:
            x = b.get("data") or b
            rows.append({"source": "fdic", "name": x.get("NAME") or "", "alt": x.get("NAMEHCR") or "",
                         "state": x.get("STALP") or "", "url": site(x.get("WEBADDR"))})
        off += len(batch)
        if not batch or off >= int((d.get("meta") or {}).get("total") or 0):
            return rows


def _sheet_rows(blob, name):
    """Rows of the first sheet of an xlsx (openpyxl) or a csv, as dicts."""
    if name.lower().endswith(".csv"):
        return list(csv.DictReader(io.StringIO(blob.decode("latin-1"))))
    import openpyxl  # installed by the workflow
    ws = openpyxl.load_workbook(io.BytesIO(blob), read_only=True).worksheets[0]
    it = ws.iter_rows(values_only=True)
    head = [str(h or "").strip() for h in next(it)]
    return [dict(zip(head, r)) for r in it]


def _col(head, *words):
    for h in head:
        if all(w in h.lower() for w in words):
            return h
    return None


def sec_ia_rows(fetch=get):
    page = fetch(SEC_IA_PAGE).decode("utf-8", "ignore")
    zips = re.findall(r'href="([^"]+\.zip)"', page)
    if not zips:
        raise ValueError("SEC adviser page lists no zip file")
    rows = []
    for z in zips[:2]:  # newest registered and exempt reporting files come first on the page
        url = urllib.parse.urljoin(SEC_IA_PAGE, z)
        zf = zipfile.ZipFile(io.BytesIO(fetch(url, timeout=120)))
        for n in zf.namelist():
            if not n.lower().endswith((".xlsx", ".csv")):
                continue
            data = _sheet_rows(zf.read(n), n)
            if not data:
                continue
            head = list(data[0])
            legal, biz = _col(head, "legal", "name"), _col(head, "primary", "business", "name") or _col(head, "business", "name")
            web, state = _col(head, "website"), _col(head, "main", "office", "state")
            if not web:
                print(f"# {n}: no website column in {head[:12]}", flush=True)
                continue
            for r in data:
                for nm in {str(r.get(legal) or ""), str(r.get(biz) or "")} - {""}:
                    rows.append({"source": "sec_ia", "name": nm, "alt": "", "state": str(r.get(state) or ""),
                                 "url": site(str(r.get(web) or ""))})
    return rows


def wikidata_lookup(names, fetch=get):
    """{employer: [row]} from Wikidata search plus the items' official website and description."""
    out = {}

    def one(n):
        q = urllib.parse.urlencode({"action": "wbsearchentities", "search": n, "language": "en", "limit": 5, "format": "json"})
        try:
            hits = json.loads(fetch(f"{WIKIDATA}?{q}", timeout=20)).get("search") or []
            ids = [h["id"] for h in hits if core(h.get("label") or "") == core(n)]
            if not ids:
                return n, []
            q = urllib.parse.urlencode({"action": "wbgetentities", "ids": "|".join(ids), "props": "claims|descriptions|labels",
                                        "languages": "en", "format": "json"})
            ents = json.loads(fetch(f"{WIKIDATA}?{q}", timeout=20)).get("entities") or {}
        except Exception:  # noqa: BLE001 - one failed lookup is a miss, not a crash
            return n, []
        rows = []
        for e in ents.values():
            desc = ((e.get("descriptions") or {}).get("en") or {}).get("value", "")
            label = ((e.get("labels") or {}).get("en") or {}).get("value", "")
            for c in (e.get("claims") or {}).get("P856", []):
                v = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
                if isinstance(v, str) and site(v) and FINANCE_WORDS.search(desc):
                    rows.append({"source": "wikidata", "name": label, "alt": desc[:80], "state": "", "url": site(v)})
        time.sleep(0.2)
        return n, rows

    with ThreadPoolExecutor(3) as ex:
        for n, rows in ex.map(one, names):
            if rows:
                out[n] = rows
    return out


# --- matching ---

def employer_keys(name, lca):
    """Core names to match a registry row against: the employer's and its LCA legal entities'."""
    keys = {core(name)}
    e = lca.get(name) or {}
    keys |= {core(x) for x in [e.get("legal_name") or ""] + [en.get("legal_name") or "" for en in e.get("entities") or []] if x}
    return {k for k in keys if len(k) >= 4}


def employer_states(name, lca):
    e = lca.get(name) or {}
    return {w.rsplit(",", 1)[-1].strip().upper() for w in e.get("worksites") or [] if "," in w}


def pick(name, rows, states):
    """One website for an employer from its matching registry rows, or (None, why)."""
    rows = [r for r in rows if r["url"]]
    urls = {r["url"] for r in rows}
    if len(urls) == 1:
        return rows[0], "unique"
    if not urls:
        return None, "no website"
    local = {r["url"] for r in rows if r["state"].upper() in states}
    if len(local) == 1:
        return next(r for r in rows if r["url"] in local), "worksite state"
    return None, f"ambiguous ({len(urls)} websites)"


def match_all(employers, lca, registry, wiki):
    idx = {}
    for r in registry:
        for nm in (r["name"], r["alt"]):
            k = core(nm)
            if len(k) >= 4:
                idx.setdefault(k, []).append(r)
    found, why = {}, {}
    for n in employers:
        rows = [r for k in employer_keys(n, lca) for r in idx.get(k, [])]
        if not BANK_WORDS.search(n):  # a bank's core name can match a trading firm's ("Ocean Bank", "Ocean Partners")
            rows = [r for r in rows if r["source"] != "fdic"]
        rows = rows or wiki.get(n, [])
        if not rows:
            continue
        r, reason = pick(n, rows, employer_states(n, lca))
        if r:
            found[n] = {"url": r["url"], "source": r["source"], "registry_name": r["name"], "how": reason}
        else:
            why[n] = reason
    return found, why


def cmd_lookup(a):
    lca = {e["name"]: e for e in json.loads(LCA.read_text(encoding="utf-8"))["employers"]}
    employers = [c["name"] for c in json.loads(UNSUPPORTED.read_text(encoding="utf-8"))["companies"] if not c.get("url")]
    registry = []
    for label, fn in (("fdic", fdic_rows), ("sec_ia", sec_ia_rows)):
        try:
            rows = fn()
            registry += rows
            print(f"# {label}: {len(rows)} rows, {sum(1 for r in rows if r['url'])} with a website", flush=True)
        except Exception as exc:  # noqa: BLE001 - one source down still leaves the others
            print(f"# {label}: failed ({type(exc).__name__}: {exc})", flush=True)
    found, why = match_all(employers, lca, registry, {})
    rest = [n for n in employers if n not in found and n not in why]
    wiki = wikidata_lookup(rest)
    print(f"# wikidata: {len(wiki)} of {len(rest)} employers", flush=True)
    f2, w2 = match_all(rest, lca, [], wiki)
    found.update(f2)
    why.update(w2)
    by = {}
    for v in found.values():
        by[v["source"]] = by.get(v["source"], 0) + 1
    Path(a.out).write_text(json.dumps({"found": found, "skipped": why}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"employers without a website {len(employers)}: website found {len(found)} {json.dumps(by, sort_keys=True)}, "
          f"left out as ambiguous {sum(1 for v in why.values() if v.startswith('ambiguous'))}")
    return 0


# --- resolve ---

def careers_urls(home, fetch_page):
    """The home page and up to two careers links on it."""
    final, page = fetch_page(home)
    out = [home]
    for href, text in re.findall(r'<a\b[^>]*href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', page or "", re.I | re.S):
        if CAREER_LINK.search(href) or CAREER_LINK.search(re.sub(r"<[^>]+>", " ", text)):
            u = urllib.parse.urljoin(final, href.strip())
            if u.startswith("http") and u not in out:
                out.append(u)
        if len(out) >= 3:
            break
    if len(out) == 1:
        out.append(urllib.parse.urljoin(final or home, "/careers"))
    return out


def cmd_resolve(a):
    import job_scout
    import resolve_hidden_ats as rh
    found = json.loads(Path(a.candidates).read_text(encoding="utf-8"))["found"]
    names = sorted(found)
    if a.shard:
        i, n = (int(x) for x in a.shard.split("/"))
        names = names[i::n]

    def one(name):
        cands = []
        for u in careers_urls(found[name]["url"], rh.get):
            cands += rh.resolve({"name": name, "url": u})
        seen, res = set(), []
        for fields, why in cands:
            k = json.dumps(fields, sort_keys=True)
            if k in seen:
                continue
            seen.add(k)
            n, detail = rh.prove(name, fields, job_scout.FETCH)
            if n:
                res.append({"name": name, "check": "name", "ats": fields["ats"], "fields": fields, "directory_name": "",
                            "source": f"website {found[name]['url']} ({found[name]['source']})", "status": "proven",
                            "jobs": n, "sample": [str(t) for t in detail][:4], "evidence": why})
        return name, res

    print(f"# employers {len(names)}", flush=True)
    with ThreadPoolExecutor(WORKERS) as ex:
        for name, res in ex.map(one, names):
            for r in res:
                print("ROW\t" + json.dumps(r, ensure_ascii=False), flush=True)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    lk = sub.add_parser("lookup")
    lk.add_argument("--out", default="website_candidates.json")
    rs = sub.add_parser("resolve")
    rs.add_argument("candidates")
    rs.add_argument("--shard")
    a = ap.parse_args(argv)
    return {"lookup": cmd_lookup, "resolve": cmd_resolve}[a.cmd](a) or 0


if __name__ == "__main__":
    sys.exit(main())
