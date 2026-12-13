"""Checks which career sites can stand in for Workday boards (config "mirror"), without sending Workday a request.

For every Workday company in data/config.json that has no mirror yet, it opens a few career-site pages: the known
start pages in START below, then the careers.<name>.com and jobs.<name>.com guesses find_career_mirrors.py uses.
On each site it reads the start page, job pages it links to, job pages its sitemap lists, and an Eightfold site's
public list API, then:

  - finds the platform (phenom, talentbrew, eightfold, sitemap, other),
  - collects every Workday link and checks it with job_scout._workday_id, so a link only counts when it carries
    this company's own Workday host and site,
  - compares the ids it gets with the ids data/state.json and data/queue.json already hold for that board,
  - for pages with a requisition id and no Workday link, joins it to the one known id that carries it, with
    career_req_map.py (PR 32) when it is present and knows the employer. Workday adds -1, -2 to reposted
    requisitions and puts location and title in the id, so a requisition never gives the id of a new posting:
    such a site is reported as "req_id", with the exact known id per requisition, and never proposed as a mirror.

Results (one row per company) go to career_domain_probe.json:
  status    proven   apply links carry this host and site, at least one id is already known, nothing points elsewhere
            partial  some evidence (matching ids not yet known, mixed links, or requisition ids only)
            none     nothing usable read
  method    apply_link | req_id | none
  mirror    proposed config entry for proven rows ({"ats": "phenom", "host": ..., "path": ...} and so on)
  reader    "exists" when job_scout already reads that mirror type (phenom, talentbrew), else "needed"
Proven rows with an existing reader also go to career_mirror_proposals.json as {name: mirror}, the shape
find_career_mirrors.add_to_config takes. This script never edits data/config.json.

Rules it keeps:
  - robots.txt is read first for every host and honoured; a robots.txt that refuses (401, 403, 429) or cannot be
    read blocks the host.
  - User-Agent job-scout/1.0 only. No retries: a 403, 429 or bot challenge stops that host for the rest of the run.
  - Workday hosts (*.myworkdayjobs.com, *.myworkdaysite.com, *.myworkday.com) are never requested, and a redirect
    onto one is noted, not read.
  - At most --max-pages pages per company and --gap seconds between two requests to one host.

    python probe_career_domains.py                                  # every unmirrored Workday company
    python probe_career_domains.py --only "KeyBank,Deutsche Bank"
    python probe_career_domains.py --url "KeyBank=https://www.key.com/about/careers.html"
    python probe_career_domains.py --no-guess                       # START pages only
"""
import argparse
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.cookiejar import CookieJar
from pathlib import Path

import job_scout as js
from find_career_mirrors import candidates

try:  # PR 32: per-employer requisition formats and the req -> known id join; optional until it is merged
    import career_req_map as crm
except ImportError:
    crm = None

UA = "job-scout/1.0"
MAX_HOPS = 4  # redirects followed per page

# Known career sites by the company name in data/config.json, found by web search on 2026-12-04 and not yet read:
# the probe is what checks them. Guessed careers./jobs. hosts are tried after these.
START = {
    "KeyBank": ["https://www.key.com/about/careers.html"],
    "Raymond James": ["https://www.raymondjames.com/careers"],
    "Deutsche Bank": ["https://careers.db.com/professionals/search-roles"],
    "Accenture": ["https://www.accenture.com/us-en/careers/jobsearch"],
    "Fifth Third Bank": ["https://www.53.com/careers"],
    "M&T Bank": ["https://www.mtb.com/careers"],
    "Wilmington Trust": ["https://www.wilmingtontrust.com/careers"],
    "Morgan Stanley": ["https://morganstanley.eightfold.ai/careers",
                       "https://www.morganstanley.com/careers/career-opportunities-search"],
    "Fidelity Investments": ["https://jobs.fidelity.com/"],
    "Wells Fargo": ["https://www.wellsfargojobs.com/"],
    "Cushman & Wakefield": ["https://careers.cushmanwakefield.com/"],
    "Home Depot": ["https://careers.homedepot.com/"],
    "Colliers": ["https://www.colliers.com/en/careers"],
    "PwC": ["https://careers.pwc.com/"],
    "Humana": ["https://careers.humana.com/"],
    "DaVita": ["https://careers.davita.com/"],
    "Chewy": ["https://careers.chewy.com/"],
    "Applied Materials": ["https://careers.appliedmaterials.com/"],
    "Protiviti": ["https://careers.roberthalf.com/", "https://www.protiviti.com/us-en/careers"],
}
# The Eightfold list API needs the employer's domain parameter.
EIGHTFOLD_DOMAIN = {"Morgan Stanley": "morganstanley.com", "M&T Bank": "mtb.com"}
READERS = ("phenom", "talentbrew")  # mirror types job_scout reads today

WORKDAY_HOST = re.compile(r"(^|\.)(myworkdayjobs|myworkdaysite|myworkday)\.com$", re.I)
WORKDAY_LINK = re.compile(r"https?:(?:\\?/){2}[a-z0-9.-]+\.(?:myworkdayjobs|myworkdaysite)\.com(?:\\?/[^\s\"'<>\\]*)*", re.I)
# ordinary pages load reCAPTCHA and Cloudflare's detection script, so neither word alone means a challenge
CHALLENGE = re.compile(r"cf-chl|cf_chl_opt|Just a moment\.\.\.|Attention Required!|"
                       r"_Incapsula_Resource|px-captcha|<title>Access Denied", re.I)
PLATFORMS = (("phenom", r"phenompeople|phApp\.ddo"), ("talentbrew", r"talentbrew|tbcdn\.talentbrew"),
             ("eightfold", r"eightfold|static\.vscdn\.net"), ("beesite", r"beesite"), ("avature", r"avature"),
             ("icims", r"icims\.com"), ("radancy", r"radancy"))
JOB_PATH = re.compile(r"(/jobs?/|jobdetail|job-detail|/details?/|search-roles/.+|[?&](job_?id|jobId|id)=)", re.I)
REQ = re.compile(r"\b((?:PT-)?JR\d{5,}|R-?\d{4,})\b")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would follow a redirect before any check, so each hop comes back to get() instead."""

    def redirect_request(self, *a):
        return None


def redirect_target(url, error):
    """Where a 3xx answer points, or None."""
    location = error.headers.get("Location") if 300 <= error.code < 400 and error.headers else None
    return urllib.parse.urljoin(url, location) if location else None


class Probe:
    def __init__(self, gap=1.5, opener=None):
        self.gap = gap
        self.opener = opener or urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()), _NoRedirect())
        self.robots = {}  # host -> RobotFileParser, True (no rules) or a reason string (blocked)
        self.stopped = {}  # host -> why it was stopped this run
        self.last = {}  # host -> time of the last request
        self.locks = {}
        self.lock = threading.Lock()
        self.requests = 0

    def _host_lock(self, host):
        with self.lock:
            return self.locks.setdefault(host, threading.Lock())

    def _open(self, url, headers=None):
        host = urllib.parse.urlsplit(url).netloc.lower()
        with self._host_lock(host):  # one request at a time per host, --gap apart
            wait = self.gap - (time.time() - self.last.get(host, 0))
            if wait > 0:
                time.sleep(wait)
            self.last[host] = time.time()
            with self.lock:
                self.requests += 1
            req = urllib.request.Request(url, headers=dict({"User-Agent": UA}, **(headers or {})))
            with self.opener.open(req, timeout=30) as r:
                return r.status, r.geturl(), r.read(4_000_000).decode("utf-8", "ignore"), dict(r.headers or {})

    def _rules(self, host):
        with self._host_lock("robots:" + host):
            if host not in self.robots:
                try:
                    url = f"https://{host}/robots.txt"
                    for hop in range(MAX_HOPS + 1):
                        try:
                            _, _, text, _ = self._open(url)
                            break
                        except urllib.error.HTTPError as e:
                            target = redirect_target(url, e)
                            if not target or hop == MAX_HOPS or WORKDAY_HOST.search(urllib.parse.urlsplit(target).netloc):
                                raise
                            url = target
                    rules = urllib.robotparser.RobotFileParser()
                    rules.parse(text.splitlines())
                    self.robots[host] = rules
                except urllib.error.HTTPError as e:
                    self.robots[host] = True if 400 <= e.code < 500 and e.code not in (401, 403, 429) else f"robots.txt HTTP {e.code}"
                except Exception as e:  # noqa: BLE001  unreachable or unknown host: treated as refused
                    self.robots[host] = f"robots.txt unreadable ({type(e).__name__})"
            return self.robots[host]

    def sitemaps(self, host):
        rules = self._rules(host)
        return list(rules.site_maps() or []) if isinstance(rules, urllib.robotparser.RobotFileParser) else []

    def get(self, url, headers=None, hops=0):
        """(status, final url, text); status None with a reason when the page may not or could not be read."""
        parts = urllib.parse.urlsplit(url)
        host = parts.netloc.lower()
        if WORKDAY_HOST.search(host):
            return None, "not fetched: Workday host", ""
        if parts.scheme != "https":
            return None, "not fetched: not https", ""
        if host in self.stopped:
            return None, f"host stopped: {self.stopped[host]}", ""
        rules = self._rules(host)
        if isinstance(rules, str):
            self.stopped[host] = rules
            return None, f"host stopped: {rules}", ""
        if rules is not True and not rules.can_fetch(UA, url):
            return None, "disallowed by robots.txt", ""
        try:
            status, final, text, hdrs = self._open(url, headers)
        except urllib.error.HTTPError as e:
            target = redirect_target(url, e)
            if target:
                if WORKDAY_HOST.search(urllib.parse.urlsplit(target).netloc):  # noted, never requested
                    return e.code, target, ""
                if hops >= MAX_HOPS:
                    return None, "too many redirects", ""
                return self.get(target, headers, hops + 1)  # the new address passes every check again
            if e.code in (401, 403, 429) or (e.headers and e.headers.get("cf-mitigated")):
                self.stopped[host] = f"HTTP {e.code}"  # a refusal: no retry and no other route
            return e.code, url, ""
        except Exception as e:  # noqa: BLE001
            return None, f"error {type(e).__name__}", ""
        if CHALLENGE.search(text[:20000]) or hdrs.get("cf-mitigated"):
            self.stopped[host] = "bot challenge"
            return None, "bot challenge", ""
        if WORKDAY_HOST.search(urllib.parse.urlsplit(final).netloc):  # a redirect straight onto Workday
            return status, final, ""
        return status, final, text


def workday_links(text):
    return sorted({m.replace("\\/", "/").rstrip(".,;)") for m in WORKDAY_LINK.findall(text)})


def platforms(text):
    return [name for name, pat in PLATFORMS if re.search(pat, text, re.I)]


def job_links(base, text, limit):
    """Same-site links that look like single job pages."""
    host = urllib.parse.urlsplit(base).netloc.lower()
    root = ".".join(host.split(".")[-2:])
    out = []
    for href in re.findall(r'href=["\']([^"\'#]+)', text):
        url = urllib.parse.urljoin(base, href.replace("&amp;", "&"))
        h = urllib.parse.urlsplit(url).netloc.lower()
        if (h == root or h.endswith("." + root)) and JOB_PATH.search(url) and url != base and url not in out:
            out.append(url)
        if len(out) >= limit:
            break
    return out


def sitemap_locs(text):
    return [u.strip().replace("&amp;", "&") for u in re.findall(r"<loc>\s*([^<]+?)\s*</loc>", text)]


def is_sitemap(text):
    head = text.lstrip()[:500]
    return head.startswith("<?xml") and ("<urlset" in head or "<sitemapindex" in head) or head.startswith(("<urlset", "<sitemapindex"))


def known_by_req(known_ids):
    """Requisition -> known Workday ids ending in it, with or without a -N repost suffix."""
    index = {}
    for path in known_ids:
        m = re.search(r"_([A-Za-z0-9-]+?)(?:-\d{1,2})?$", path)
        if m:
            index.setdefault(m.group(1), []).append(path)
    return index


def page_reqs(name, url, text, known, by_req):
    """[(req, exact known id or None)] on one career page. Uses career_req_map (its per-employer formats, its URL
    patterns and labelled page text, its one-known-id rule) when that module has the employer, else any R-/JR-
    shaped id on a job page that some known id ends in."""
    if crm and name in crm.REQ_FORMATS:
        req = crm.req_from_url(name, url) or crm.req_from_text(name, text)
        return [(req, crm.resolve(name, req, crm.build_index(known)))] if req else []
    if not JOB_PATH.search(url):
        return []
    return [(rid, by_req[rid][0] if len(by_req[rid]) == 1 else None) for rid in sorted(set(REQ.findall(text))) if rid in by_req]


def known_ids(name, state, queue):
    """Workday ids the scout already holds for one company: state.json ids plus queue.json "Company:/job/..." ids.
    `in` covers every one; iterating (the requisition joins) yields only ids still stored raw, as hashed ones have no path."""
    ids = js.seen_state.SeenIds(state.get(name))
    prefix = name + ":"
    ids.raw.update(e["id"][len(prefix):] for e in queue if e.get("company") == name and str(e.get("id", "")).startswith(prefix + "/job/"))
    return ids


def classify(c, links):
    """Splits Workday links into this board's job ids, this host on another site, other hosts and board pages."""
    matched, other_site, other_host, board = {}, [], [], []
    for url in links:
        found = js._workday_id(c, url)
        if found:
            matched[found[1]] = url
            continue
        if urllib.parse.urlsplit(url).netloc.lower() != c["host"].lower():
            other_host.append(url)
        elif "/job/" in url:
            other_site.append(url)
        else:
            board.append(url)
    return matched, other_site, other_host, board


def mirror_entry(r):
    """Proposed config "mirror" for the career host where matching apply links were seen."""
    host, plat = r.get("career_host"), r.get("platform")
    if not host:
        return None
    if plat == "phenom":
        path = next((urllib.parse.urlsplit(u).path for u in r["pages_read"] if u.rstrip("/").endswith("/search-results")),
                    None)
        local = next((m.group(0) for u in r["pages_read"] for m in [re.match(r"^/[a-z]{2,6}/[a-z]{2}(?=/|$)", urllib.parse.urlsplit(u).path)] if m), None)
        return {"ats": "phenom", "host": host, "path": path or f"{local or '/us/en'}/search-results"}
    if plat == "eightfold":
        return {"ats": "eightfold", "host": host, "domain": r.get("eightfold_domain")}
    return {"ats": plat, "host": host}


def finish(r, c, links, known):
    matched, other_site, other_host, board = classify(c, sorted(links))
    r["matched_ids"] = sorted(matched)
    r["known_matched"] = sorted(i for i in matched if i in known)
    r["sample_matches"] = [{"id": i, "apply": matched[i]} for i in (r["known_matched"] or r["matched_ids"])[:3]]
    r["other_site_links"], r["other_host_links"], r["board_links"] = other_site[:5], other_host[:5], board[:5]
    clean = not other_site and not other_host
    if matched:
        r["method"] = "apply_link"
        r["status"] = "proven" if r["known_matched"] and clean else "partial"
    elif r["req_only"]:
        r["method"], r["status"] = "req_id", "partial"
    else:
        r["method"], r["status"] = "none", "none"
    plat = [p for p in r["platforms"] if p in ("phenom", "talentbrew", "eightfold")]
    r["platform"] = plat[0] if plat else ("sitemap" if r["sitemap_jobs"] else (r["platforms"][0] if r["platforms"] else "other"))
    r["mirror"] = mirror_entry(r) if r["status"] == "proven" else None
    r["reader"] = ("exists" if r["platform"] in READERS else "needed") if r["mirror"] else None
    r["note"] = note(r)
    return r


def note(r):
    if r["status"] == "proven":
        return "apply links carry this Workday host and site and match known ids"
    if r["method"] == "apply_link" and not r["known_matched"]:
        return "matching apply links, but none of their ids is known yet; rerun later or check by hand"
    if r["method"] == "apply_link":
        return "some apply links point to another Workday host or site; check before mirroring"
    if r["method"] == "req_id":
        exact = sum(1 for v in r["req_only"].values() if v["id"])
        return (f"requisition ids only ({exact} of {len(r['req_only'])} join to exactly one known id); a new posting's "
                "Workday id cannot be built from a requisition, so not a mirror (see career_req_map.py)")
    if r["redirected_to_workday"] or r["board_links"]:
        return "career site links straight to the Workday board"
    if r["pages_read"]:
        return "pages read but no Workday link or requisition id found"
    return "no career page could be read"


def probe_company(p, c, starts, known, max_pages, eightfold_domain=None, guesses=()):
    r = {"name": c["name"], "workday": {"host": c["host"], "site": c["site"]}, "start": list(starts) + list(guesses),
         "pages_read": [], "refused": [], "platforms": [], "career_host": None, "sitemap_jobs": 0,
         "req_only": {}, "redirected_to_workday": [], "eightfold_domain": eightfold_domain}
    by_req = known_by_req(known)
    links, seen, sitemap_hosts = set(), set(), set()
    queue = list(starts) + list(guesses)
    while queue and len(r["pages_read"]) < max_pages:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        status, final, text = p.get(url)
        if status is None or status >= 400:
            if url not in guesses or status is not None or re.search(r"challenge|HTTP", final):  # unresolved guesses are noise
                r["refused"].append(f"{url}: {final if status is None else 'HTTP %s' % status}")
            continue
        host = urllib.parse.urlsplit(final).netloc.lower()
        if WORKDAY_HOST.search(host):
            r["redirected_to_workday"].append(final)
            links.add(final)
            continue
        r["pages_read"].append(final)
        if is_sitemap(text):
            locs = sitemap_locs(text)
            jobs = [u for u in locs if JOB_PATH.search(u)]
            r["sitemap_jobs"] += len(jobs)
            queue[0:0] = jobs[:4] + [u for u in locs if u.endswith(".xml")][:2]
            continue
        found = workday_links(text)
        plat = platforms(text)
        r["platforms"] = sorted(set(r["platforms"]) | set(plat))
        if any(js._workday_id(c, u) for u in found) and not r["career_host"]:
            r["career_host"] = host
        links.update(found)
        if not found:
            for rid, exact in page_reqs(c["name"], final, text, known, by_req):
                r["req_only"][rid] = {"page": final, "known": len(by_req.get(rid, [])), "id": exact}
        queue[0:0] = job_links(final, text, 3)
        if host not in sitemap_hosts:
            sitemap_hosts.add(host)
            queue.extend(p.sitemaps(host)[:2])
        if eightfold_domain and "eightfold" in plat and "eightfold_api" not in r:
            r["eightfold_api"] = eightfold(p, host, eightfold_domain, links)
            if any(js._workday_id(c, u) for u in links) and not r["career_host"]:
                r["career_host"] = host
    return finish(r, c, links, known)


def eightfold(p, host, domain, links):
    """Reads one list page and two positions of an Eightfold site; Workday links found go into links."""
    hdr = {"Accept": "application/json"}
    q = urllib.parse.urlencode({"domain": domain, "start": 0, "num": 10, "query": ""})
    status, final, text = p.get(f"https://{host}/api/apply/v2/jobs?{q}", hdr)
    if status != 200 or not text:
        return {"list": final if status is None else f"HTTP {status}"}
    try:
        rows = json.loads(text).get("positions") or []
    except ValueError:
        return {"list": "not JSON"}
    links.update(workday_links(text))
    out = {"list": f"{len(rows)} positions",
           "id_fields": sorted({k for row in rows for k in row if re.search(r"ats|req|display_job_id", k, re.I)})}
    for row in rows[:2]:
        s, _, t = p.get(f"https://{host}/api/apply/v2/jobs/{row.get('id')}?domain={domain}", hdr)
        if s == 200:
            links.update(workday_links(t))
    return out


def summary_line(r):
    return (f"{r['status']:8} {r['method']:10} {r['platform']:10} {r['career_host'] or '-':35} "
            f"ids {len(r['matched_ids'])}/{len(r['known_matched'])} known  {r['name']}: {r['note']}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--only", help="comma-separated company names")
    ap.add_argument("--url", action="append", default=[], help='extra start page, "Company Name=https://..."')
    ap.add_argument("--no-guess", action="store_true", help="skip the guessed careers./jobs. hosts")
    ap.add_argument("--include-mirrored", action="store_true", help="also check companies that already have a mirror")
    ap.add_argument("--max-pages", type=int, default=12, help="pages read per company (default 12)")
    ap.add_argument("--gap", type=float, default=1.5, help="seconds between two requests to one host (default 1.5)")
    ap.add_argument("--workers", type=int, default=6, help="companies probed at once (default 6)")
    ap.add_argument("--out", default=str(js.REPO_DIR / "career_domain_probe.json"))
    ap.add_argument("--proposals", default=str(js.REPO_DIR / "career_mirror_proposals.json"))
    args = ap.parse_args(argv)
    starts = {k: list(v) for k, v in START.items()}
    for item in args.url:
        name, _, url = item.partition("=")
        starts.setdefault(name.strip(), []).append(url.strip())
    only = {x.strip() for x in args.only.split(",")} if args.only else None
    todo = [c for c in js.load_json(js.HOME / "config.json", {})["companies"]
            if c.get("ats") == "workday" and (args.include_mirrored or not c.get("mirror"))
            and (only is None or c["name"] in only)]
    if not todo:
        sys.exit("no matching unmirrored Workday company in config.json")
    state = js.load_json(js.HOME / "state.json", {})
    queue = js.load_json(js.HOME / "queue.json", [])
    p = Probe(gap=args.gap)
    report = []

    def one(c):
        guesses = [] if args.no_guess else [f"https://{h}/" for h in candidates(c)]
        return probe_company(p, c, starts.get(c["name"], []), known_ids(c["name"], state, queue), args.max_pages,
                             EIGHTFOLD_DOMAIN.get(c["name"]), guesses)

    with ThreadPoolExecutor(args.workers) as ex:
        futures = [ex.submit(one, c) for c in todo]
        for n, fut in enumerate(as_completed(futures), 1):
            r = fut.result()
            report.append(r)
            if r["status"] != "none" or r["name"] in starts:
                print(f"[{n}/{len(todo)}] {summary_line(r)}", flush=True)
    report.sort(key=lambda r: ({"proven": 0, "partial": 1, "none": 2}[r["status"]], r["name"]))
    Path(args.out).write_text(json.dumps(report, indent=1), encoding="utf-8")
    proposals = {r["name"]: r["mirror"] for r in report if r["mirror"] and r["reader"] == "exists"}
    Path(args.proposals).write_text(json.dumps(proposals, indent=1), encoding="utf-8")
    counts = {s: sum(r["status"] == s for r in report) for s in ("proven", "partial", "none")}
    print(f"\n{len(report)} companies: {counts['proven']} proven, {counts['partial']} partial, {counts['none']} none; "
          f"{len(proposals)} ready mirrors in {args.proposals}; {p.requests} requests; full report in {args.out}")
    stopped = sorted(f"{h} ({why})" for h, why in p.stopped.items() if not why.startswith("robots.txt unreadable"))
    if stopped:
        print("hosts stopped (refusal or challenge, not retried): " + ", ".join(stopped))


if __name__ == "__main__":
    main()
