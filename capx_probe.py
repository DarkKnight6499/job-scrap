#!/usr/bin/env python3
"""Report-only probe for cap-exempt employers (2026-12-12): find each one's job board from its career pages, read the board
through job_scout's own fetcher and print the finance titles that would pass the filters plus a title_require list."""
import concurrent.futures as cf, json, re, sys, time, urllib.request, urllib.error, urllib.parse
sys.path.insert(0, ".")
import job_scout as js

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8"}
REQUIRE = ["treasury", "treasurer", "investment", "investments", "endowment", "pension", "fixed income", "capital markets",
           "debt management", "liquidity", "quantitative analyst", "quantitative risk", "quant analyst", "financial risk",
           "market risk", "credit risk", "investment risk", "enterprise risk", "asset liability", "asset/liability",
           "derivatives", "hedging", "cash management", "valuation", "risk analyst", "risk management analyst",
           "fp&a", "financial planning and analysis", "financial planning & analysis"]
SEARCH = ["investment", "treasury", "financial analyst", "risk", "portfolio", "debt"]
PAT = {
 "workday": r"https?://([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)",
 "workdaysite": r"https?://(wd\d+)\.myworkdaysite\.com/(?:[a-z]{2}-[A-Z]{2}/)?recruiting/([a-z0-9_-]+)/([A-Za-z0-9_-]+)",
 "icims": r"https?://([a-z0-9-]+\.icims\.com)",
 "peopleadmin": r"https?://([a-z0-9.-]+)/postings(?:/search|/\d+)",
 "taleo": r"https?://([a-z0-9-]+\.taleo\.net)/careersection/([A-Za-z0-9_]+)",
 "successfactors": r"https?://(career\d*\.successfactors\.(?:com|eu))/career\?company=([A-Za-z0-9_]+)",
 "oracle": r"https?://([a-z0-9-]+\.fa\.(?:[a-z0-9]+\.)?oraclecloud\.com)/hcmUI/CandidateExperience/[a-z]{2}/sites/([A-Za-z0-9_]+)",
 "brassring": r"https?://(sjobs\.brassring\.com)/TGnewUI/Search/Home/Home\?partnerid=(\d+)&(?:amp;)?siteid=(\d+)",
 "ukg": r"(https?://[a-z0-9.-]+\.(?:ultipro|ukg)\.(?:com|net)/[A-Z0-9]+/JobBoard/[0-9a-f-]{36})",
 "greenhouse": r"(?:boards|job-boards)\.greenhouse\.io/(?:embed/job_board\?for=)?([a-z0-9_-]+)",
 "lever": r"jobs\.lever\.co/([a-z0-9_-]+)",
 "ashby": r"jobs\.ashbyhq\.com/([A-Za-z0-9_.-]+)",
 "pageup": r"https?://([a-z0-9.-]*pageuppeople\.com)",
 "jobvite": r"jobs\.jobvite\.com/([a-z0-9_-]+)",
 "smartrecruiters": r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)",
 "csod": r"https?://([a-z0-9-]+)\.csod\.com",
 "silkroad": r"([a-z0-9-]+\.silkroad\.com)",
 "applytojob": r"([a-z0-9-]+\.applytojob\.com)",
 "paylocity": r"(recruiting\.paylocity\.com/Recruiting/Jobs/All/[0-9a-f-]+)",
 "adp": r"(workforcenow\.adp\.com/[^\"' ]*cid=[0-9a-f-]{36})",
 "pageup": r"https?://([a-z0-9.-]*pageuppeople\.com)",
 "kronos": r"([a-z0-9-]+\.kronos\.net)",
 "interfolio": r"(apply\.interfolio\.com/\d+)",
 "schooljobs": r"(www\.schooljobs\.com/careers/[a-z0-9]+)",
}
LINK = re.compile(r'href=["\']([^"\']+)["\'][^>]*>([^<]{0,80})', re.I)
JOBWORD = re.compile(r"job|career|employ|opening|position|work (at|for|with)|join", re.I)


def get(url, data=None, ctype=None, timeout=15):
    h = dict(UA)
    if ctype:
        h["Content-Type"] = ctype
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h), timeout=timeout)
        return r.geturl(), r.read(600000).decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return url, ""


def find(text, final=""):
    out = set()
    host = urllib.parse.urlparse(final).netloc
    if host and re.search(r"phenompeople|\"refNum\"|phApp", text):
        out.add(("phenom?", (host,)))
    if host and re.match(r"(jobs|careers?|careersearch|employment|hr)\.", host) and not re.search(r"workday|icims|taleo|oracle|peopleadmin", host):
        out.add(("host", (host,)))
    for ats, p in PAT.items():
        for m in re.finditer(p, text):
            g = m.groups()
            if ats == "peopleadmin" and not re.search(r"peopleadmin|jobs\.|careers\.|employment\.|hr\.", g[0]):
                continue
            out.add((ats, g))
    return out


def scan(row):
    name, dom, region, status, extra = row[:5]
    urls = extra.split() + [f"https://{p}{dom}{s}" for p in ("", "www.") for s in ("/careers", "/jobs", "/employment")] + \
        [f"https://{p}.{dom}" for p in ("careers", "jobs", "hr", "employment")] + [f"https://hr.{dom}/careers", f"https://hr.{dom}/jobs"]
    hits, seen, follow = set(), set(), []
    for u in dict.fromkeys(urls):
        final, html = get(u)
        hits |= find(final + " " + html, final if html else "")
        if html:
            seen.add(u)
            for href, txt in LINK.findall(html):
                if JOBWORD.search(txt + " " + href) and not href.startswith(("mailto", "#", "javascript")):
                    follow.append(urllib.parse.urljoin(final, href))
    for u in list(dict.fromkeys(follow))[:12]:
        final, html = get(u)
        hits |= find(final + " " + html, final if html else "")
    return row, sorted(hits), len(seen)


def resolve(name, ats, g):
    """Turn a hint into config fields by reading the board's own pages."""
    if ats in ("phenom?", "host"):
        out = []
        h = g[0]
        if ats == "host":
            _, rss = get(f"https://{h}/services/rss/job/?locale=en_US&startrow=0")
            if "<item>" in rss:
                out.append(("successfactors", {"host": h, "locale": "en_US"}))
            return out
        for path in ("/us/en/search-results", "/global/en/search-results", "/search-results"):
            _, page = get(f"https://{h}{path}")
            ref, pid = re.search(r'"refNum"\s*:\s*"(\w+)"', page), re.search(r'"pageId"\s*:\s*"(page\w*)"', page)
            if ref and pid:
                return [("phenom", {"host": h, "ref_num": ref.group(1), "page_id": pid.group(1), "path": path})]
        return []
    if ats == "taleo":
        _, page = get(f"https://{g[0]}/careersection/{g[1]}/jobsearch.ftl")
        m = re.search(r"portal=(\d+)", page) or re.search(r'"portal"\s*:\s*"?(\d+)', page)
        return [("taleo", {"host": g[0], "section": g[1], "portal": m.group(1)})] if m else []
    if ats == "csod":
        return [("csod", {"corp": g[0]})]
    return []


def entry(name, ats, g):
    base = {"name": name, "title_require": REQUIRE}
    if isinstance(g, dict):
        return {**base, "ats": ats, **g, **({"search": SEARCH, "max_per_term": 60} if ats == "successfactors" else {})}
    if ats == "workday":
        return {**base, "ats": "workday", "host": f"{g[0]}.{g[1]}.myworkdayjobs.com", "tenant": g[0], "site": g[2], "search": SEARCH, "max_per_term": 60}
    if ats == "icims":
        return {**base, "ats": "icims", "hosts": [g[0]]}
    if ats == "peopleadmin":
        return {**base, "ats": "peopleadmin", "host": g[0]}
    if ats == "oracle":
        return {**base, "ats": "oracle", "host": g[0], "site": g[1], "search": SEARCH, "max_per_term": 60}
    if ats == "ukg":
        return {**base, "ats": "ukg", "board": g[0]}
    if ats == "brassring":
        return {**base, "ats": "brassring", "host": g[0], "partnerid": g[1], "siteid": g[2]}
    if ats in ("greenhouse", "lever", "ashby", "smartrecruiters"):
        return {**base, "ats": ats, "slug": g[0]}
    if ats == "jobvite":
        return {**base, "ats": "jobvite", "company": g[0]}
    return None


def read(e, f):
    t0 = time.time()
    try:
        jobs, complete = js.FETCH[e["ats"]](e)
    except Exception as ex:  # noqa: BLE001
        return f"ERROR {type(ex).__name__}: {str(ex)[:120]}"
    keep = [j for j in jobs if js.company_title_ok(e, j["title"]) and js.matches(j, f)]
    loose = [j for j in jobs if js.matches(j, f)]
    titles = "; ".join(f"{j['title']} [{(j.get('location') or '')[:30]}]" for j in keep[:15])
    return f"jobs {len(jobs)} complete={complete} pass_global {len(loose)} pass_require {len(keep)} {time.time()-t0:.0f}s :: {titles}"


def main():
    rows = [l.rstrip("\n").split("\t") for l in open(sys.argv[1], encoding="utf-8") if l.strip()]
    rows = [r + [""] * (6 - len(r)) for r in rows]
    cfg = json.load(open("data/config.json", encoding="utf-8"))
    f = cfg["filters"]
    with cf.ThreadPoolExecutor(16) as ex:
        scans = list(ex.map(scan, rows))
    for row, hits, nseen in scans:
        print(f"CAND {row[0]} | {row[2]} | {row[3]} | pages {nseen} | {[h for h in hits if h[0] != 'host']}", flush=True)
    tasks = []
    for row, hits, _ in scans:
        done = set()
        expanded = [(d.pop("ats"), d) for d in json.loads(row[5])] if row[5] else []
        hint = [(a, g) for a, g in hits if a in ("phenom?", "host", "taleo", "csod")]
        with cf.ThreadPoolExecutor(8) as ex:
            for got in ex.map(lambda h: resolve(row[0], *h), hint):
                expanded += got
        expanded += [(a, g) for a, g in hits if a not in ("phenom?", "host", "taleo", "csod")]
        for ats, g in expanded:
            if ats == "icims" and re.match(r"(www|cdn\d*|images|login)\.", g[0]):
                continue
            e = entry(row[0], ats, g)
            if e and json.dumps(e, sort_keys=True) not in done:
                done.add(json.dumps(e, sort_keys=True))
                tasks.append(e)
    with cf.ThreadPoolExecutor(8) as ex:
        for e, res in zip(tasks, ex.map(lambda e: read(e, f), tasks)):
            key = {k: v for k, v in e.items() if k not in ("name", "title_require", "search", "max_per_term")}
            print(f"READ {e['name']} | {json.dumps(key)} | {res}", flush=True)


if __name__ == "__main__":
    main()
