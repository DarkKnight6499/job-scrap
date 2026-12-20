#!/usr/bin/env python3
"""Find job boards hidden behind the 'custom' careers sites in data/unsupported.json.

The earlier passes (discover_boards.py, probe_custom.py) read one careers page and looked for a fixed set of ATS links.
Three things slip past that, and each was found by hand on 2026-12-07:
  1. A branded careers host (careers.kofc.org, careers.odysseygroup.com) that is a DNS CNAME to an ATS
     (jobs2web.com = SAP SuccessFactors Career Site Builder). The page HTML names no ATS link, but DNS does.
  2. An ATS the regexes did not know: UKG Ready (secureN.saashr.com, Alaska Housing Finance Corporation), NEOGOV
     (governmentjobs.com, Pennsylvania), UKG Pro, ADP, Dayforce, Paylocity, JazzHR, Jibe.
  3. A board one click away, behind a 'View openings' or 'Search jobs' button on the careers page.

This script checks all three for every unsupported employer with a URL, then proves each candidate with the same
fetcher the scout uses (job_scout.FETCH) and prints the ones that return jobs. It never edits config.json:
add a proven board with add_board.py and drop the employer from unsupported.json in a PR.

    python resolve_hidden_ats.py [--names "A" "B"] [--workers 8] [--out resolve_report.json]
Needs open internet (a GitHub runner or the laptop); run it through the resolve-unsupported workflow.
"""
import argparse
import html as htmllib
import json
import re
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import discover_boards as db

# --- config ---
HERE = Path(__file__).resolve().parent
UNSUPPORTED = HERE / "data" / "unsupported.json"
CONFIG = HERE / "data" / "config.json"
LINKS = HERE / "data" / "not_covered_links.json"
DOH = "https://dns.google/resolve?name={host}&type=CNAME"
TIMEOUT_S = 15
HOPS = 6  # 'openings' links followed from each careers page
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
# CNAME target suffix -> ATS. Only the first two can be filled in without a human; the rest are reported so a person
# can read the extra fields (Phenom ref_num, Avature list_path) off the site.
CNAME_ATS = {"jobs2web.com": "successfactors", "jibeapply.com": "jibe", "phenompeople.com": "phenom",
             "avature.net": "avature", "eightfold.ai": "eightfold", "myworkdayjobs.com": "workday", "icims.com": "icims"}
# ATS links the older regexes in discover_boards.py do not know: ats -> (pattern, field builder)
EXTRA_LINKS = {
    "ukg_ready": r"https://(secure\d*\.saashr\.com/ta/\d+\.careers)",
    "ukg": r"https://([a-z0-9-]+\.rec\.pro\.ukg\.net/[A-Za-z0-9]+/JobBoard/[0-9a-f-]{36})|https://(recruiting\d*\.ultipro\.com/[A-Za-z0-9]+/JobBoard/[0-9a-f-]{36})",
    "adp_wfn": r"workforcenow\.adp\.com/[^\"'\s]*?[?&]cid=([0-9a-f-]{36})",
    "adp_rm": r"myjobs\.adp\.com/([A-Za-z0-9_-]+)/cx",
    "dayforce": r"jobs\.dayforcehcm\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)/([A-Za-z0-9_-]+)",
    "paylocity": r"(https://recruiting\.paylocity\.com/recruiting/jobs/All/[0-9a-f-]{36}(?:/[A-Za-z0-9_%-]+)?)",
    "neogov": r"governmentjobs\.com/careers/([A-Za-z0-9_-]+)",
    "jazzhr": r"([a-z0-9-]+\.applytojob\.com)",
    "successfactors": r"rmkcdn\.successfactors\.com",
    # added 2026-12-19: boards found by hand on custom sites that this list did not know
    "csod": r"([a-z0-9-]+)\.csod\.com/ux/ats/careersite/(\d+)",
    "tal": r"([a-z0-9-]+\.tal\.net)/vx/[^\"'\s]*?/candidate/(?:jobboard/vacancy|so/pm/\d+/pl)/(\d+)",
    "oracle": r"([a-z0-9-]+\.fa\.[a-z0-9-]+\.oraclecloud\.com)/hcmUI/CandidateExperience/[a-z]{2}(?:-[A-Z]{2})?/sites/([A-Za-z0-9_]+)",
    "paycor": r"recruitingbypaycor\.com/career/[A-Za-z]+\.action\?clientId=([0-9a-f]{32})",
    "paycom": r"paycomonline\.net/v4/ats/web\.php/(?:portal|jobs)/([0-9A-Fa-f]{32})",
    "appone": r"appone\.com/[^\"'\s]*?[?&]SearchScreenID=(\d+)",
    "hiringthing": r"([a-z0-9-]+\.hiringthing\.com)",
    "rippling": r"ats\.rippling\.com/([a-z0-9-]+)/jobs",
    "pinpoint": r"([a-z0-9-]+)\.pinpointhq\.com",
    "recruitee": r"([a-z0-9-]+)\.recruitee\.com",
    "teamtailor": r"([a-z0-9-]+\.teamtailor\.com)",
}
SKIP_SLUGS = {"www", "app", "api", "static", "assets", "cdn", "careers", "jobs"}
OPENINGS_TEXT = re.compile(r"open(?:ings|\s+positions|\s+roles)|current\s+(?:openings|opportunities|jobs|vacancies)|"
                           r"(?:view|see|search|browse|explore|find)\s+(?:all\s+|our\s+)?(?:jobs|openings|opportunities|positions|roles|careers)|"
                           r"job\s+(?:openings|opportunities|search|board|postings)|apply\s+(?:now|today|online)|career\s+opportunities", re.I)
# --- end config ---


def get(url):
    try:
        req = urllib.request.Request(url, headers={**UA, "Accept": "text/html,application/json,*/*"})
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            return r.geturl(), r.read(800000).decode("utf-8", "ignore")
    except Exception:
        return url, ""


def cname(host):
    """The CNAME target of host through DNS-over-HTTPS, or ''."""
    _, body = get(DOH.format(host=urllib.parse.quote(host)))
    try:
        answers = json.loads(body).get("Answer") or []
    except ValueError:
        return ""
    return next((a["data"].rstrip(".").lower() for a in answers if a.get("type") == 5), "")


def from_cname(host, target):
    """Candidate from a careers host's CNAME, or None."""
    for suffix, ats in CNAME_ATS.items():
        if target == suffix or target.endswith("." + suffix):
            if ats == "successfactors":
                return {"ats": ats, "host": host, "locale": "en_US"}
            if ats == "jibe":
                return {"ats": ats, "host": host, "job_path": "jobs"}
            if ats == "icims":
                return {"ats": ats, "hosts": [target]}
            return {"ats": ats, "host": host, "manual": f"{ats} site; read the extra fields off the page"}
    return None


def from_page(page_url, page):
    """Every ATS board the page links to or is built on, as config fields."""
    out = []
    host = urllib.parse.urlsplit(page_url).netloc.lower()
    for ats, pat in db.LINK_RE.items():
        for m in re.finditer(pat, page):
            key = m.group(1)
            if key.lower() in db.GENERIC_SLUGS:
                continue
            out.append({"ats": ats, db.KEY_FIELD.get(ats, "slug"): key})
    for h in dict.fromkeys(re.findall(db.ICIMS_RE, page)):
        if not h.startswith(("www.", "api.", "static")):
            out.append({"ats": "icims", "hosts": [h]})
    for m in re.finditer(db.WORKDAY_RE, page):
        out.append({"ats": "workday", "host": m.group(1), "tenant": m.group(1).split(".")[0], "site": m.group(2)})
    for ats, pat in EXTRA_LINKS.items():
        for m in re.finditer(pat, page):
            if ats == "ukg_ready":
                out.append({"ats": ats, "board": f"https://{m.group(1)}?CareersSearch=&lang=en-US"})
            elif ats == "ukg":
                out.append({"ats": ats, "board": "https://" + (m.group(1) or m.group(2))})
            elif ats == "adp_wfn":
                out.append({"ats": ats, "cid": m.group(1)})
            elif ats == "adp_rm":
                out.append({"ats": ats, "domain": m.group(1)})
            elif ats == "dayforce":
                out.append({"ats": ats, "namespace": m.group(1), "board": m.group(2)})
            elif ats in ("paylocity",):
                out.append({"ats": ats, "board": m.group(1)})
            elif ats == "neogov":
                out.append({"ats": ats, "agency": m.group(1)})
            elif ats == "jazzhr":
                out.append({"ats": ats, "host": m.group(1)})
            elif ats == "successfactors" and host:
                out.append({"ats": ats, "host": host, "locale": "en_US"})
            elif ats == "csod":
                out.append({"ats": ats, "corp": m.group(1), "site": int(m.group(2))})
            elif ats == "tal":
                out.append({"ats": ats, "host": m.group(1), "vacancies": [int(m.group(2))]})
            elif ats == "oracle":
                out.append({"ats": ats, "host": m.group(1), "site": m.group(2)})
            elif ats == "paycor":
                out.append({"ats": ats, "client_id": m.group(1)})
            elif ats in ("paycom", "appone"):
                out.append({"ats": ats, "portal": m.group(1).lower()})
            elif ats in ("hiringthing", "teamtailor"):
                if m.group(1).split(".")[0] not in SKIP_SLUGS:
                    out.append({"ats": ats, "host": m.group(1)})
            elif ats in ("rippling", "pinpoint", "recruitee"):
                if m.group(1) not in SKIP_SLUGS:
                    out.append({"ats": ats, "slug": m.group(1)})
    seen, uniq = set(), []
    for c in out:
        k = json.dumps(c, sort_keys=True)
        if k not in seen:
            seen.add(k)
            uniq.append(c)
    return uniq


CAREERS_TEXT = re.compile(r"^\s*(?:careers?|jobs|join\s+(?:us|our\s+team)|work\s+(?:with|for)\s+us|opportunities)\s*$", re.I)


def careers_links(page_url, page):
    """Same-site links on a home page whose text reads 'Careers', 'Join us' or 'Work with us'."""
    host = urllib.parse.urlsplit(page_url).netloc.lower().removeprefix("www.")
    found = []
    for href, text in re.findall(r'<a\b[^>]*href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', page, re.I | re.S):
        text = htmllib.unescape(re.sub(r"<[^>]+>", " ", text))
        url = urllib.parse.urljoin(page_url, htmllib.unescape(href.strip()))
        if CAREERS_TEXT.match(text) and urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.").endswith(host) \
                and url.rstrip("/") != page_url.rstrip("/") and url not in found:
            found.append(url)
    return found


def openings_links(page_url, page, limit=HOPS):
    """Absolute URLs of the links whose text or address reads like 'view openings'."""
    found = []
    for href, text in re.findall(r'<a\b[^>]*href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', page, re.I | re.S):
        text = re.sub(r"<[^>]+>", " ", text)
        if OPENINGS_TEXT.search(htmllib.unescape(text)) or re.search(r"/(?:jobs|openings|search-jobs|job-search|careers/search)\b", href, re.I):
            url = urllib.parse.urljoin(page_url, htmllib.unescape(href.strip()))
            if url.startswith("http") and url not in found and url != page_url:
                found.append(url)
    return found[:limit]


def resolve(entry, fetch_page=get, lookup=cname):
    """Candidates for one unsupported employer: [(fields, evidence)]."""
    url = entry.get("url") or ""
    if not url.startswith("http"):
        return []
    cands = []
    host = urllib.parse.urlsplit(url).netloc.lower()
    hosts = [host]
    base = ".".join(host.split(".")[-2:])
    hosts += [f"{p}.{base}" for p in ("careers", "jobs", "career") if f"{p}.{base}" != host]
    for h in hosts:
        c = from_cname(h, lookup(h) or "")
        if c:
            cands.append((c, f"DNS: {h} is a CNAME to {c['ats']}"))
    final, page = fetch_page(url)
    if urllib.parse.urlsplit(final).path.strip("/") == "":  # a home page: step to its careers page first
        link = next(iter(careers_links(final, page)), None)
        if link:
            for c in from_page(final, page):
                cands.append((c, f"home page {final}"))
            final, page = fetch_page(link)
    for c in from_page(final, page):
        cands.append((c, f"careers page {final}"))
    for link in openings_links(final, page):
        if any(re.search(p, link) for p in (*db.LINK_RE.values(), db.WORKDAY_RE, db.ICIMS_RE, *EXTRA_LINKS.values())):
            hop_url, hop = link, link  # the link itself is an ATS address
        else:
            hop_url, hop = fetch_page(link)
        for c in from_page(hop_url, hop):
            cands.append((c, f"one click from the careers page: {link}"))
    seen, out = set(), []
    for c, why in cands:
        k = json.dumps(c, sort_keys=True)
        if k not in seen:
            seen.add(k)
            out.append((c, why))
    return out


def prove(name, fields, fetchers):
    """Run the scout's own fetcher on a candidate. Returns (jobs, sample titles) or (0, error)."""
    if fields.get("manual") or fields["ats"] not in fetchers:
        return None, fields.get("manual") or "no fetcher"
    try:
        jobs, _ = fetchers[fields["ats"]]({"name": name, **fields})
    except Exception as exc:  # noqa: BLE001
        return 0, f"fetch failed: {type(exc).__name__}"
    return len(jobs), [j.get("title") for j in jobs[:3]]


def with_links(companies, use_links, links_file=LINKS):
    """Employers to read: those with a url, plus (with use_links) the rest that have a careers page or home page in
    not_covered_links.json, careers pages first."""
    rows = [c for c in companies if c.get("url")]
    if use_links and links_file.exists():
        links = json.load(open(links_file, encoding="utf-8")).get("links", {})
        extra = [{**c, "url": links[c["name"]]["url"]} for c in companies
                 if not c.get("url") and links.get(c["name"], {}).get("url", "").startswith("http")]
        rows += sorted(extra, key=lambda c: links[c["name"]].get("kind") != "careers")
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--names", nargs="*", help="only these unsupported employers")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default="resolve_report.json")
    ap.add_argument("--links", action="store_true",
                    help="also read employers with no url, from the careers page or home page in data/not_covered_links.json")
    a = ap.parse_args()
    import job_scout  # imported here so the pure helpers above load without the scout
    rows = with_links(json.load(open(UNSUPPORTED, encoding="utf-8"))["companies"], a.links)
    if a.names:
        rows = [c for c in rows if c["name"] in set(a.names)]
    polled = json.load(open(CONFIG, encoding="utf-8"))["companies"]

    def one(entry):
        res = []
        for fields, why in resolve(entry):
            dup = next((c["name"] for c in polled if c.get("ats") == fields["ats"] and
                        all(c.get(k) == v for k, v in fields.items() if k not in ("ats", "locale", "manual"))), None)
            n, detail = prove(entry["name"], fields, job_scout.FETCH)
            res.append({"fields": fields, "evidence": why, "jobs": n, "detail": detail, "already_polled_as": dup})
        return entry["name"], res

    report, found = {}, 0
    with ThreadPoolExecutor(a.workers) as ex:
        for fut in as_completed([ex.submit(one, e) for e in rows]):
            name, res = fut.result()
            report[name] = res
            proven = [r for r in res if r["jobs"]]
            if proven:
                found += 1
                for r in proven:
                    sets = " ".join(f"--set {k}={json.dumps(v) if isinstance(v, list) else v}" for k, v in r["fields"].items() if k != "ats")
                    print(f"FOUND {name}: {r['fields']['ats']} {r['jobs']} jobs ({r['evidence']}) "
                          f"{'already polled as ' + r['already_polled_as'] if r['already_polled_as'] else ''}\n"
                          f"  add_board.py \"{name}\" --ats {r['fields']['ats']} {sets}", flush=True)
            elif any(r["jobs"] == 0 and isinstance(r["detail"], list) for r in res):
                # the board answered but has no openings today: still the firm's board, worth polling once a person checks it
                for r in res:
                    if r["jobs"] == 0 and isinstance(r["detail"], list):
                        print(f"EMPTY {name}: {json.dumps(r['fields'])} ({r['evidence']})", flush=True)
            elif any(r["jobs"] is None for r in res):
                print(f"MANUAL {name}: " + "; ".join(f"{r['fields']['ats']} ({r['evidence']})" for r in res if r["jobs"] is None), flush=True)
            else:
                print(f"NONE {name}", flush=True)
    json.dump(report, open(a.out, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    print(f"RESOLVE_DONE {found} of {len(rows)} employers have a board that returned jobs", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
