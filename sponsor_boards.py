#!/usr/bin/env python3
"""Careers pages and job boards for H-1B sponsors job-scrap does not read yet, with proof of ownership (2026-12-31).

Covers two lists:
  part 1  every employer in data/unsupported.json (Not covered), most quant, risk or finance H-1B filings first
  part 2  sponsors in data/lca_candidates.json that match neither config.json nor unsupported.json by core name

One row per employer goes to data/sponsor_boards_found.jsonl:
  name, filings, website, careers_url, ats, fields, board_url, proof_url, proof_note, status, polled_as, checked_on
status: board_found, no_reader, own_page, email_only, linkedin_only, parent_board, already_polled, closed_or_merged,
not_found, blocked, unsure.

    python sponsor_boards.py targets [--out targets.json]                   # both lists, in working order
    python sponsor_boards.py scan --targets targets.json --shard 3/20 --out scan.jsonl   # read websites (runner only)
    python sponsor_boards.py prove --rows rows.jsonl --out proved.jsonl     # read each found board with the scout
    python sponsor_boards.py merge [scan.jsonl ...] [--research r.jsonl ...]  # build data/sponsor_boards_found.jsonl
    python sponsor_boards.py report                                         # counts for the pull request

scan reads only websites already on file (not_covered_links.json and the website files) or given in --sites; it never
opens Indeed, ZipRecruiter, Glassdoor or LinkedIn, stops on a site that answers 429 and reads one site at a time
per employer. A board counts as proven only when the firm's own site links to it or the board names the firm.
"""
import argparse
import datetime as dt
import html as htmllib
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import ats_directory as ad
import careers_links as cl
import guess_websites as gw
import resolve_hidden_ats as rh
import scan_not_covered as sn
from lca_sponsors import core

# --- config ---
HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
OUT = DATA / "sponsor_boards_found.jsonl"
POLLED_AS = DATA / "sponsor_polled_as.json"
SITE_FILES = (DATA / "lca_employer_domains.json", DATA / "guessed_websites.json", HERE / "website_candidates.json")
STATUSES = ("board_found", "no_reader", "own_page", "email_only", "linkedin_only", "parent_board", "already_polled",
            "closed_or_merged", "not_found", "blocked", "unsure")
FIELDS = ("name", "filings", "website", "careers_url", "ats", "fields", "board_url", "proof_url", "proof_note", "status",
          "polled_as", "checked_on")
NO_SCRIPT_HOSTS = re.compile(r"(^|\.)(indeed|ziprecruiter|glassdoor|linkedin)\.", re.I)
TIMEOUT_S = 15
MAX_BOARDS = 4
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml,*/*"}
CHALLENGE = re.compile(r"cf-chl|challenge-platform|just a moment\.\.\.|attention required|captcha|px-captcha|"
                       r"access denied|request unsuccessful\. incapsula|verify you are (a )?human", re.I)
EMAIL_APPLY = re.compile(r"(send|email|submit|forward)\s+(your\s+|a\s+)?(resume|cv|cover letter|application)s?\b[^.]{0,80}@|"
                         r"\b(careers|jobs|recruiting|recruitment|hr|talent|resumes?)@[a-z0-9.-]+\.[a-z]{2,}", re.I)
NO_OPENINGS = re.compile(r"no (current|open) (openings|positions|opportunities|vacancies)|"
                         r"(do not|don.t) have any (current |open )?(openings|positions|opportunities)|"
                         r"not (currently )?hiring|there are (currently )?no (open )?(positions|openings|jobs)", re.I)
LINKEDIN_JOBS = re.compile(r"linkedin\.com/(?:company/[^/\"'\s]+/)?jobs", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PORTFOLIO = re.compile(r"getro\.com|consider\.com|portfolio\s+(jobs|companies)|jobs at our portfolio", re.I)
# --- end config ---


def today():
    return dt.date.today().isoformat()


def filings_of(reason):
    m = re.search(r"\((\d+) quant", reason or "")
    return int(m.group(1)) if m else None


def load(path, default=None):
    p = Path(path)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def read_jsonl(path):
    p = Path(path)
    if not p.exists():
        return []
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]


def websites(unsupported, links, site_files):
    """{name: [{"url", "from"}]} from every website source on file, careers pages first."""
    out = {}
    names = {c["name"] for c in unsupported}
    for c in unsupported:
        if c.get("url", "").startswith("http"):
            out.setdefault(c["name"], []).append({"url": c["url"], "from": "unsupported"})
    for name, row in links.items():
        if name in names and row.get("url", "").startswith("http"):
            out.setdefault(name, []).append({"url": row["url"], "from": f"links:{row.get('kind', '')}:{row.get('from', '')}"})
    for found in site_files:
        for name, row in (found or {}).items():
            if name in names and row.get("url", "").startswith("http"):
                out.setdefault(name, []).append({"url": row["url"], "from": row.get("source", "")})
    for name, rows in out.items():
        seen, uniq = set(), []
        for r in rows:
            host = urllib.parse.urlsplit(r["url"]).netloc.lower().removeprefix("www.")
            if host and host not in seen and not NO_SCRIPT_HOSTS.search(host):
                seen.add(host)
                uniq.append(r)
        out[name] = uniq
    return out


def lca_index(lca):
    by = {}
    for e in lca:
        by.setdefault(e["name"], e)
        by.setdefault(core(e["name"]), e)
    return by


def build_targets(unsupported, cfg, lca, links, site_files, polled_map):
    """Both lists in working order: part 1 by filings (none last), then part 2 by filings."""
    idx = lca_index(lca)
    sites = websites(unsupported, links, site_files)

    def info(name):
        e = idx.get(name) or idx.get(core(name)) or {}
        legal = [x["legal_name"] for x in e.get("entities", [])][:4] or ([e["legal_name"]] if e.get("legal_name") else [])
        return {"cities": e.get("worksites", [])[:3], "legal_names": legal}

    p1 = []
    for c in unsupported:
        p1.append({"name": c["name"], "part": 1, "filings": filings_of(c.get("reason")), "reason": c.get("reason", ""),
                   "websites": sites.get(c["name"], []), **info(c["name"])})
    p1.sort(key=lambda t: (t["filings"] is None, -(t["filings"] or 0)))
    known = {core(c["name"]) for c in cfg} | {core(c["name"]) for c in unsupported}
    p2 = []
    for e in lca:
        if core(e["name"]) in known or core(e.get("legal_name", "")) in known:
            continue
        legal = [x["legal_name"] for x in e.get("entities", [])][:4] or [e.get("legal_name", "")]
        p2.append({"name": e["name"], "part": 2, "filings": e.get("matching_lcas"), "reason": "", "websites": [],
                   "cities": e.get("worksites", [])[:3], "legal_names": legal,
                   "polled_as": polled_map.get(e["name"], "")})
    p2.sort(key=lambda t: -(t["filings"] or 0))
    seen, out = set(), []
    for t in p1 + p2:
        if t["name"] not in seen:  # never check the same employer twice
            seen.add(t["name"])
            out.append(t)
    return out


def get(url):
    """(final url, html, http status). Status 0 when the site could not be reached."""
    if NO_SCRIPT_HOSTS.search(urllib.parse.urlsplit(url).netloc):
        return url, "", -1
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            return r.geturl(), r.read(800000).decode("utf-8", "ignore"), r.status
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read(200000).decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001
            pass
        return url, body, exc.code
    except Exception:  # noqa: BLE001
        return url, "", 0


class Site:
    """Page reads for one employer: at most one request at a time, and none after a 429 or a bot check."""

    def __init__(self, fetch=get):
        self.fetch, self.pages, self.blocked, self.statuses, self.cache = fetch, [], "", {}, {}

    def __call__(self, url):
        if self.blocked:
            return url, ""
        if url in self.cache:  # each address is read once per employer
            return self.cache[url]
        final, page, status = self.fetch(url)
        self.statuses[url] = status
        if status == 429:
            self.blocked = f"HTTP 429 at {url}"
        elif status in (401, 403, 503) and CHALLENGE.search(page[:20000]):
            self.blocked = f"bot check (HTTP {status}) at {url}"
        elif status == 200 and CHALLENGE.search(page[:3000]) and len(page) < 15000:
            self.blocked = f"bot check at {url}"
        if self.blocked:
            return final, ""
        page = page if 200 <= status < 300 else ""
        if page:
            self.pages.append((final, page))
        self.cache[url] = (final, page)
        return final, page


def visible(page):
    return htmllib.unescape(re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", page or "", flags=re.S | re.I))


def names_firm(target, page):
    for n in [target["name"]] + target.get("legal_names", []):
        if n and gw.page_names_firm(n, page):
            return n
    return ""


def city_on_page(target, page):
    text = visible(page).lower()
    for c in target.get("cities", []):
        city = c.split(",")[0].strip().lower()
        if city and city in text:
            return c
    return ""


FINANCE_WORDS = re.compile(r"\b(capital|invest\w*|fund|funds|asset|assets|bank\w*|insur\w*|trading|advis\w*|credit|"
                           r"lend\w*|financ\w*|wealth|equity|securities|venture|portfolio|loan|mortgage|reinsur\w*)\b", re.I)
ABOUT_LINK = re.compile(r"^\s*(about( us)?|contact( us)?|our firm|who we are|offices?|locations?)\s*$", re.I)


def brand(target):
    """The firm's distinctive first word, for matching a domain and a page title: 'Ampersand Management' -> 'ampersand'."""
    for n in [target["name"]] + target.get("legal_names", []):
        words = [w for w in gw.tokens(n) if w not in gw.LEGAL and w not in gw.GENERIC and w not in ("and", "of", "the")]
        if words and len(words[0]) >= 4:
            return words[0]
    return ""


def page_title(page):
    bits = [m.group(1) for m in (re.search(r"<title[^>]*>(.*?)</title>", page or "", re.S | re.I),
                                 re.search(r"""og:site_name["']\s+content=["']([^"']+)""", page or "", re.I)) if m]
    return htmllib.unescape(re.sub(r"\s+", " ", " | ".join(bits))).strip()[:200]


def relaxed_identity(target, website, source, pages):
    """Evidence that a site is the filer's when the page never spells out its full name: the firm's distinctive word in
    the domain and the page title on a finance site that shows an H-1B worksite city, or a domain from the firm's own
    filing email with its word or city on the site. '' when neither holds."""
    b = brand(target)
    if not b or not pages:
        return ""
    host = urllib.parse.urlsplit(website).netloc.lower().removeprefix("www.")
    home = pages[0][1]
    title = page_title(home)
    text = " ".join(visible(p) for _, p in pages)
    cities = [c for c in target.get("cities", []) if c.split(",")[0].strip().lower() in text.lower()]
    in_domain = b in host.replace("-", "").split(".")[0]
    in_title = b in re.sub(r"[^a-z0-9]", "", title.lower())
    finance = bool(FINANCE_WORDS.search(title) or FINANCE_WORDS.search(visible(home)[:6000]))
    if in_domain and in_title and finance and cities:
        return f"'{b}' in the domain and page title ({title[:60]}), a finance site, and {cities[0]} on the site"
    if source.startswith("lca_email") or source.endswith(":lca_email"):
        if cities and (in_domain or in_title):
            return f"domain of the firm's own H-1B contact email, '{b}' in the {'domain' if in_domain else 'title'}, {cities[0]} on the site"
    return ""


def board_root(url):
    """A job posting link cut back to its board, keeping the host that was opened."""
    url = re.sub(r"((?:greenhouse\.io|lever\.co|ashbyhq\.com)/[\w.-]+)/.*$", r"\1", url)
    return re.sub(r"(apply\.workable\.com/[\w-]+)/.*$", r"\1/", url)


def board_url(fields):
    """A human address for a board, from its config fields."""
    f = fields or {}
    ats = f.get("ats", "")
    tmpl = ad.BOARD_PAGE.get(ats)
    try:
        if tmpl:
            return tmpl.format(**f)
    except KeyError:
        pass
    if ats == "workday":
        return f"https://{f.get('host')}/{f.get('site')}"
    if ats == "oracle":
        return f"https://{f.get('host')}/hcmUI/CandidateExperience/en/sites/{f.get('site')}"
    if ats == "icims" and f.get("hosts"):
        return f"https://{f['hosts'][0]}/jobs/search?ss=1"
    if ats in ("paylocity", "ukg", "ukg_ready", "dayforce_board") and f.get("board"):
        return f["board"]
    if ats == "adp_wfn":
        return f"https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?cid={f.get('cid')}"
    if ats == "adp_rm":
        return f"https://myjobs.adp.com/{f.get('domain')}/cx"
    if ats == "dayforce":
        return f"https://jobs.dayforcehcm.com/en-US/{f.get('namespace')}/{f.get('board')}"
    if ats == "paycor":
        return f"https://recruitingbypaycor.com/career/CareerHome.action?clientId={f.get('client_id')}"
    if ats == "paycom":
        return f"https://www.paycomonline.net/v4/ats/web.php/jobs?clientkey={f.get('portal')}"
    if ats == "csod":
        return f"https://{f.get('corp')}.csod.com/ux/ats/careersite/{f.get('site')}/home"
    if ats == "hibob" and f.get("slug"):
        return f"https://{f['slug']}.careers.hibob.com/"
    if ats == "isolvedhire" and f.get("host"):
        return f"https://{f['host']}/"
    if ats == "neogov":
        return f"https://www.governmentjobs.com/careers/{f.get('agency')}"
    if f.get("host"):
        return f"https://{f['host']}/"
    if f.get("url"):
        return f["url"]
    return ""


def scan_one(target, fetchers, polled, fetch=get, recheck=False):
    """Evidence for one employer from its websites on file: identity, careers page, boards, page signals."""
    row = {"name": target["name"], "part": target["part"], "filings": target["filings"], "sites": []}
    for w in target.get("websites", [])[:2]:
        site = Site(fetch)
        home = w["url"]
        root = home if cl.is_root(home) else f"{urllib.parse.urlsplit(home).scheme}://{urllib.parse.urlsplit(home).netloc}/"
        final_root, root_page = site(root)
        named = names_firm(target, root_page)
        city = city_on_page(target, root_page)
        relaxed = ""
        if recheck and not named and root_page:
            extra = []
            for href, text in re.findall(r'<a\b[^>]*href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', root_page, re.I | re.S):
                u = urllib.parse.urljoin(final_root or root, htmllib.unescape(href.strip()))
                if ABOUT_LINK.match(visible(text)) and cl.same_site(root, u) and u not in extra:
                    extra.append(u)
            for u in extra[:2]:
                site(u)
            relaxed = relaxed_identity(target, final_root or root, w.get("from", ""), site.pages)
            named = relaxed
        careers, kind = (home, "careers") if not cl.is_root(home) else cl.find_careers(final_root or root,
                                                                                       lambda u: site(u))
        careers_page = next((p for u, p in site.pages if u.rstrip("/") == careers.rstrip("/")), "")
        if kind == "careers" and not careers_page:
            _, careers_page = site(careers)
        if not named and careers_page:
            named = names_firm(target, careers_page)
        boards, vendors, _ = sn.candidates({"name": target["name"], "url": careers if kind == "careers" else final_root or root},
                                           fetch_page=lambda u: site(u))
        checked = []
        for fields, why in boards[:MAX_BOARDS]:
            res = sn.check(target["name"], fields, fetchers)
            title = ""
            if res.get("jobs") is not None:
                try:
                    title = ad.board_title(fields, ad.page_text)
                except Exception:  # noqa: BLE001
                    title = ""
            checked.append({"fields": fields, "evidence": why, "dup": sn.polled_as(fields, polled), "board_title": title,
                            "board_names_firm": bool(title and names_firm(target, f"<title>{title}</title>{title}")),
                            **res})
        text = "\n".join(visible(p) for _, p in site.pages)
        raw = "\n".join(p for _, p in site.pages)
        row["sites"].append({
            "website": final_root or root, "from": w.get("from", ""), "root_status": site.statuses.get(root),
            "relaxed_identity": relaxed, "title": page_title(root_page),
            "names_firm": named, "city": city, "careers_url": careers if kind == "careers" else "",
            "careers_status": site.statuses.get(careers), "boards": checked, "vendors": vendors,
            "email_apply": bool(EMAIL_APPLY.search(text)), "linkedin_jobs": bool(LINKEDIN_JOBS.search(raw)),
            "no_openings": bool(NO_OPENINGS.search(text)), "portfolio": bool(PORTFOLIO.search(raw)),
            "jsonld_jobs": raw.count('"JobPosting"'), "blocked": site.blocked,
            "redirect_host": urllib.parse.urlsplit(final_root).netloc.lower().removeprefix("www.")
            if final_root and urllib.parse.urlsplit(final_root).netloc.lower().removeprefix("www.")
            != urllib.parse.urlsplit(root).netloc.lower().removeprefix("www.") else "",
            "pages_read": [u for u, _ in site.pages][:8]})
        if any(b.get("jobs") for b in checked) and named:
            break
    return row


def classify(scan):
    """One spec row from a scan row."""
    base = {"name": scan["name"], "filings": scan.get("filings"), "website": "", "careers_url": "", "ats": "", "fields": {},
            "board_url": "", "proof_url": "", "proof_note": "", "status": "not_found", "polled_as": "",
            "checked_on": scan.get("checked_on") or today()}
    if not scan.get("sites"):
        return {**base, "proof_note": "no website on file"}
    best = None
    for s in scan["sites"]:
        own = [b for b in s["boards"] if not b.get("dup") and (b.get("jobs") or b.get("jobs") == 0 or b.get("error"))]
        with_jobs = [b for b in s["boards"] if b.get("jobs")]
        if s.get("portfolio") and len(with_jobs) > 1:
            cand = ("unsure", s, None, "careers page lists several firms' boards (portfolio job board)")
        elif not s.get("names_firm") and s["boards"]:
            cand = ("unsure", s, s["boards"][0], "website does not name the firm, so the board is not proven")
        elif s["boards"]:
            b = next((x for x in s["boards"] if x.get("dup")), None)
            if b:
                cand = ("already_polled", s, b, f"careers page links a board polled as {b['dup']}")
            else:
                b = with_jobs[0] if with_jobs else s["boards"][0]
                if b["fields"].get("manual") or b.get("error") == "no fetcher":
                    cand = ("no_reader", s, b, f"careers page uses {b['fields']['ats']}, which has no complete reader yet")
                else:
                    live = (f"live read: {b['jobs']} jobs" if b.get("jobs") else
                            f"live read: {'0 jobs today' if b.get('jobs') == 0 and not b.get('error') else b.get('error', 'failed')}")
                    cand = ("board_found", s, b, f"{b['evidence']}; {live}")
        elif s.get("vendors") and s.get("names_firm"):
            v = [x for x in s["vendors"] if x not in ("linkedin_only", "efinancialcareers", "greenhouse_hidden")]
            if v:
                cand = ("no_reader", s, {"fields": {"ats": v[0]}, "evidence": "careers page"}, f"careers page uses {v[0]}")
            elif "linkedin_only" in s["vendors"]:
                cand = ("linkedin_only", s, None, "careers page sends applicants to LinkedIn")
            else:
                cand = ("unsure", s, None, "careers page names a job source with no board address")
        elif s.get("blocked"):
            cand = ("blocked", s, None, s["blocked"])
        elif s.get("root_status") in (0, None) or not s.get("pages_read"):
            cand = ("not_found", s, None, f"website did not answer (status {s.get('root_status')})")
        elif not s.get("names_firm"):
            cand = ("unsure", s, None, "website does not name the firm")
        elif s.get("careers_url") and s.get("email_apply"):
            cand = ("email_only", s, None, "careers page asks for resumes by email")
        elif s.get("careers_url") and s.get("linkedin_jobs"):
            cand = ("linkedin_only", s, None, "careers page links LinkedIn jobs only")
        elif s.get("careers_url"):
            note = "careers page lists openings itself" if s.get("jsonld_jobs") else (
                "careers page says no openings today" if s.get("no_openings") else "careers page with no job board link")
            cand = ("own_page", s, None, note)
        elif s.get("email_apply"):
            cand = ("email_only", s, None, "site asks for resumes by email; no careers page")
        else:
            cand = ("not_found", s, None, "website names the firm but has no careers page")
        rank = STATUSES.index(cand[0])
        if best is None or rank < STATUSES.index(best[0]):
            best = cand
    status, s, b, note = best
    out = {**base, "status": status, "website": s["website"], "careers_url": s.get("careers_url", "")}
    ident = (f"identity: {s['names_firm']}" if s.get("relaxed_identity") else
             f"home page names {s['names_firm']}" if s.get("names_firm") else "")
    if s.get("city"):
        ident += f" and {s['city']}"
    if s.get("redirect_host"):
        note += f"; site redirects to {s['redirect_host']}"
    if b:
        f = b.get("fields") or {}
        out.update(ats=f.get("ats", ""), fields={k: v for k, v in f.items() if k != "manual"}, board_url=board_url(f))
        if b.get("dup"):
            out["polled_as"] = b["dup"]
        if b.get("board_title"):
            note += f"; board title: {b['board_title'][:80]}"
    out["proof_url"] = s.get("careers_url") or s["website"]
    out["proof_note"] = "; ".join(x for x in (ident, note, f"site from {s.get('from', '')}") if x)
    return out


def research_row(r):
    """A row written by hand research: fill the fields from the board address with ats_directory.to_fields. A row with
    "final": true was checked by hand after the scans and is kept as written."""
    out = {k: r.get(k, "" if k not in ("fields", "filings") else ({} if k == "fields" else None)) for k in FIELDS}
    if r.get("ats") and r.get("board_url") and not r.get("fields"):
        out["fields"] = fields_from_url(r["ats"], r["board_url"]) or {}
    out["checked_on"] = r.get("checked_on") or today()
    if out["status"] not in STATUSES:
        out["status"] = "unsure"
    return out


SLUG_FROM_URL = {
    "greenhouse": r"greenhouse\.io/(?:embed/job_board\?for=)?([A-Za-z0-9_-]+)", "lever": r"lever\.co/([A-Za-z0-9_-]+)",
    "ashby": r"ashbyhq\.com/([A-Za-z0-9_.%-]+)", "smartrecruiters": r"smartrecruiters\.com/([A-Za-z0-9_-]+)",
    "workable": r"workable\.com/([A-Za-z0-9_-]+)", "bamboohr": r"//([a-z0-9-]+)\.bamboohr\.com",
    "breezy": r"//([a-z0-9-]+)\.breezy\.hr", "rippling": r"ats\.rippling\.com/([a-z0-9-]+)",
    "pinpoint": r"//([a-z0-9-]+)\.pinpointhq\.com", "recruitee": r"//([a-z0-9-]+)\.recruitee\.com",
    "trakstar": r"//([a-z0-9-]+)\.hire\.trakstar\.com", "personio": r"//([a-z0-9-]+)\.jobs\.personio",
}


def fields_from_url(ats, url):
    """Config fields for a board address, using the same patterns the scans use."""
    if ats == "dayforce" and "CandidatePortal" in url:
        return None  # old Dayforce portal: the board name is not in the address
    url = re.sub(r"/(?:[a-z]{2}-[A-Za-z]{2})(?=/)", "", url, count=1) if ats in ("workday", "rippling") else url
    found = rh.from_page(url, url) + sn.embed_boards(url)
    for f in found:
        if f["ats"] == ats:
            return f
    pat = SLUG_FROM_URL.get(ats)
    m = re.search(pat, url) if pat else None
    if m:
        try:
            return ad.to_fields(ats, m.group(1), url) or {"ats": ats, "slug": m.group(1)}
        except Exception:  # noqa: BLE001
            return {"ats": ats, "slug": m.group(1)}
    return found[0] if found else None


def readers():
    try:
        import job_scout
        return set(job_scout.FETCH)
    except Exception:  # noqa: BLE001
        return set()


PROVEN = ("board_found", "no_reader", "already_polled", "own_page", "email_only", "linkedin_only")


def merge(targets, scans, research, polled_map, cfg_names, fetch_names=None, upgrades=()):
    """One row per target: hand research wins over the website scan, a vetted polled name over both. An upgrade scan
    (the unsure recheck, a laptop run of blocked sites) replaces an unsure or blocked row only when it proves more."""
    fetch_names = readers() if fetch_names is None else fetch_names
    by_up = {s["name"]: s for s in upgrades}
    by_scan = {s["name"]: s for s in scans}
    by_res = {r["name"]: r for r in research}
    rows = []
    for t in targets:
        if t["name"] in by_res:
            row = research_row(by_res[t["name"]])
            scan = by_scan.get(t["name"])
            if scan and row["status"] in ("not_found", "unsure") and not by_res[t["name"]].get("final"):
                auto = classify(scan)
                if auto["status"] in ("board_found", "no_reader", "already_polled"):
                    row = auto
        elif t["name"] in by_scan:
            row = classify(by_scan[t["name"]])
        else:
            row = classify({"name": t["name"], "filings": t["filings"], "sites": []})
        if t["name"] in by_up and row["status"] in ("unsure", "blocked") and not by_res.get(t["name"], {}).get("final"):
            auto = classify(by_up[t["name"]])
            if auto["status"] in PROVEN:
                auto["proof_note"] = f"{auto['proof_note']}; was {row['status']}: {(row.get('proof_note') or '')[:120]}"
                row = auto
        row["filings"] = t["filings"]
        ats = (row.get("fields") or {}).get("ats") or row.get("ats") or ""
        if row["status"] == "board_found" and fetch_names and ats not in fetch_names:
            row["status"] = "no_reader"
            row["proof_note"] = (row.get("proof_note") or "") + f"; no job-scrap reader for {ats or 'this system'}"
        pa = polled_map.get(t["name"])
        if pa and t["part"] == 2:
            row.update(status="already_polled", polled_as=pa,
                       proof_note=row.get("proof_note") or f"same employer as {pa}, already polled")
        if row["status"] == "already_polled" and row.get("polled_as") and row["polled_as"] not in cfg_names:
            row["proof_note"] = (row.get("proof_note", "") + f"; {row['polled_as']} is a merged entry").strip("; ")
        rows.append({k: row.get(k) for k in FIELDS})
    return rows


def cmd_targets(a):
    unsupported = load(DATA / "unsupported.json")["companies"]
    cfg = load(DATA / "config.json")["companies"]
    lca = load(DATA / "lca_candidates.json")["employers"]
    links = load(DATA / "not_covered_links.json", {}).get("links", {})
    site_files = [load(p, {}).get("found", {}) for p in SITE_FILES]
    extra = load(a.sites, {}) if a.sites else {}
    targets = build_targets(unsupported, cfg, lca, links, site_files, load(POLLED_AS, {}).get("polled_as", {}))
    for t in targets:  # websites found by hand research go first
        if t["name"] in extra:
            t["websites"] = [{"url": u, "from": "research"} for u in extra[t["name"]]] + t["websites"]
    Path(a.out).write_text(json.dumps(targets, indent=0, ensure_ascii=False), encoding="utf-8")
    p1 = sum(t["part"] == 1 for t in targets)
    print(f"targets: part 1 {p1}, part 2 {len(targets) - p1}, with a website {sum(bool(t['websites']) for t in targets)}")
    return 0


def cmd_scan(a):
    import job_scout
    real = job_scout.http
    job_scout.http = lambda url, data=None, headers=None, timeout=20, raw=False, opener=None: real(
        url, data=data, headers=headers, timeout=min(timeout, 20), raw=raw, opener=opener)
    targets = [t for t in load(a.targets) if not t.get("polled_as")]
    if a.names:
        targets = [t for t in targets if t["name"] in a.names]
    if a.status:
        keep = {r["name"]: r for r in read_jsonl(a.rows) if r["status"] == a.status}
        targets = [t for t in targets if t["name"] in keep]
        for t in targets:  # the website the earlier pass judged goes first
            w = keep[t["name"]].get("website")
            if w and all(x["url"].rstrip("/") != w.rstrip("/") for x in t["websites"]):
                t["websites"].insert(0, {"url": w, "from": "earlier pass"})
    targets = [t for t in targets if t.get("websites")]
    if a.shard:
        i, n = (int(x) for x in a.shard.split("/"))
        targets = targets[i::n]
    done = {r["name"] for r in read_jsonl(a.out)}
    targets = [t for t in targets if t["name"] not in done]
    polled = load(DATA / "config.json")["companies"]
    print(f"# to scan {len(targets)}, done {len(done)}", flush=True)
    with ThreadPoolExecutor(a.workers) as ex, open(a.out, "a", encoding="utf-8") as out:
        futs = {ex.submit(scan_one, t, job_scout.FETCH, polled, recheck=a.recheck): t for t in targets}
        for n, fut in enumerate(as_completed(futs), 1):
            t = futs[fut]
            try:
                row = fut.result()
            except Exception as exc:  # noqa: BLE001  one bad site must not stop the sweep
                row = {"name": t["name"], "part": t["part"], "filings": t["filings"], "sites": [], "error": type(exc).__name__}
            row["checked_on"] = today()
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
            if n % 50 == 0:
                print(f"# {n}/{len(targets)}", flush=True)
    print("SCAN_DONE", flush=True)
    return 0


def cmd_prove(a):
    """Read each board named in research rows with the scout's own fetcher (runner only)."""
    import job_scout
    rows = read_jsonl(a.rows)
    out = []
    for r in rows:
        f = r.get("fields") or (fields_from_url(r["ats"], r["board_url"]) if r.get("ats") and r.get("board_url") else None)
        res = sn.check(r["name"], f, job_scout.FETCH) if f and f.get("ats") else {"jobs": None, "error": "no fields"}
        title = ""
        if f and f.get("ats"):
            try:
                title = ad.board_title(f, ad.page_text)
            except Exception:  # noqa: BLE001
                title = ""
        out.append({"name": r["name"], "fields": f, "board_title": title, **res})
        print(json.dumps(out[-1], ensure_ascii=False)[:300], flush=True)
    Path(a.out).write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in out), encoding="utf-8")
    return 0


def cmd_merge(a):
    targets = load(a.targets) if a.targets else None
    if targets is None:
        ns = argparse.Namespace(out=str(Path(__import__("tempfile").gettempdir()) / "sponsor_targets.json"), sites=a.sites)
        cmd_targets(ns)
        targets = load(ns.out)
    scans = [r for p in a.scans for r in read_jsonl(p)]
    research = [r for p in a.research for r in read_jsonl(p)]
    proved = {r["name"]: r for p in a.proved for r in read_jsonl(p)}
    cfg_names = {c["name"] for c in load(DATA / "config.json")["companies"]}
    upgrades = [r for p in a.upgrade for r in read_jsonl(p)]
    rows = merge(targets, scans, research, load(POLLED_AS, {}).get("polled_as", {}), cfg_names, upgrades=upgrades)
    for r in rows:
        p = proved.get(r["name"])
        if p and r["status"] == "board_found" and "live read" not in (r["proof_note"] or ""):
            live = f"live read: {p['jobs']} jobs" if p.get("jobs") else f"live read: {p.get('error') or '0 jobs today'}"
            r["proof_note"] = f"{r['proof_note']}; {live}".strip("; ")
            if p.get("fields") and not r.get("fields"):
                r["fields"] = p["fields"]
    final = {r["name"] for r in research if r.get("final")}
    hints = {}
    for p in a.hints:
        for h in read_jsonl(p):
            if h.get("hint"):
                hints[h["name"]] = h["hint"]
    for r in rows:
        r["proof_note"] = EMAIL.sub("a careers email address", r.get("proof_note") or "")
        if (r.get("fields") or {}).get("ats"):
            r["ats"] = r["fields"]["ats"]
            r["board_url"] = board_root(r.get("board_url") or "")
        h = hints.get(r["name"]) if r["name"] not in final else None
        if h and r["status"] in ("not_found", "unsure") and not r.get("board_url"):
            h = EMAIL.sub("an email address", h).replace("\u2013", "-").replace("\u2014", "-")
            r["proof_note"] = f"{r['proof_note']}; search results (not opened): {h[:220]}".strip("; ")
    Path(a.out).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    print(f"wrote {len(rows)} rows: " + ", ".join(f"{k} {v}" for k, v in Counter(r["status"] for r in rows).most_common()))
    return 0


def cmd_report(a):
    rows = read_jsonl(a.rows)
    print("| Status | Employers |\n|---|---|")
    for k, v in Counter(r["status"] for r in rows).most_common():
        print(f"| {k} | {v} |")
    print("\nTop confirmed boards by filings:\n\n| Employer | Filings | System | Board |\n|---|---|---|---|")
    top = sorted((r for r in rows if r["status"] == "board_found"), key=lambda r: -(r["filings"] or 0))[:a.top]
    for r in top:
        print(f"| {r['name']} | {r['filings'] or ''} | {r['ats']} | {r['board_url']} |")
    print("\nSystems without a reader, by employers:\n\n| System | Employers |\n|---|---|")
    for k, v in Counter(r["ats"] for r in rows if r["status"] == "no_reader").most_common():
        print(f"| {k} | {v} |")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("targets")
    t.add_argument("--out", default="targets.json")
    t.add_argument("--sites", help="JSON {name: [url, ...]} of websites found by hand research")
    s = sub.add_parser("scan")
    s.add_argument("--targets", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--shard")
    s.add_argument("--names", nargs="*")
    s.add_argument("--workers", type=int, default=12)
    s.add_argument("--recheck", action="store_true", help="also read About and Contact pages and accept the looser identity evidence")
    s.add_argument("--status", help="only employers with this status in --rows (for example unsure or blocked)")
    s.add_argument("--rows", default=str(OUT))
    p = sub.add_parser("prove")
    p.add_argument("--rows", required=True)
    p.add_argument("--out", required=True)
    m = sub.add_parser("merge")
    m.add_argument("scans", nargs="*")
    m.add_argument("--research", nargs="*", default=[])
    m.add_argument("--proved", nargs="*", default=[])
    m.add_argument("--upgrade", nargs="*", default=[], help="recheck or laptop scans that may lift unsure or blocked rows")
    m.add_argument("--hints", nargs="*", default=[], help="website search rows whose hint goes into the note")
    m.add_argument("--targets")
    m.add_argument("--sites")
    m.add_argument("--out", default=str(OUT))
    r = sub.add_parser("report")
    r.add_argument("--rows", default=str(OUT))
    r.add_argument("--top", type=int, default=20)
    a = ap.parse_args(argv)
    return {"targets": cmd_targets, "scan": cmd_scan, "prove": cmd_prove, "merge": cmd_merge, "report": cmd_report}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
