#!/usr/bin/env python3
"""Recruiter job boards as a lead feed (2026-12-13): Selby Jennings, Madison-Davis and Oxford Knight.

Recruiters post roles for clients they rarely name, so these rows can't be keyed to one config company and the feed is
not a polled board (the scout keys every queue entry to one company). Like handshake_feed.py and cfa_candidates.py it
writes its own data file instead. Only public pages that each site's robots.txt allows are read; no sign-in, no account,
no bot check passed or worked around.

Sources, checked 2026-12-13 from a GitHub runner:
- Selby Jennings (Phaidon International): robots.txt allows the sitemap; listing and job pages sit behind a Vercel bot
  check, so only the job sitemaps are read (sitemap-job-N.xml: job URL and lastmod). The title comes from the URL slug.
  A slug that names a place outside the US (or a German "m/w/d") drops the row, one that names a US city sets the
  place; the rest say "location unknown" and pass on their title alone.
- Madison-Davis: careers.madisondavis.com (Haley Marketing job board) publishes an RSS feed of every open role
  (/rss/rss.smpl, the board's own RSS link). robots.txt names only a sitemap.
- Oxford Knight: oxfordknight.co.uk/jobs/ lists every open role on one WordPress page (robots.txt allows all); the
  job sitemap gives each role's last update date.
Left out: eFinancialCareers (its terms forbid robots and data mining), Harrington Starr (its terms forbid automated
access without permission), Hunter Bond (same platform, jobs load by script, UK roles), GARP and PRMIA career centers
(Cloudflare and a firewall refuse scripted reads from GitHub; `cfa_candidates.py --board garp` on the laptop is the
route for GARP).

Output: data/recruiter_jobs.json, rows that pass the scout's title and location filters and are not in queue.json,
each kept KEEP_DAYS after it was first read; the scout merges them into queue.json (_merge_recruiter). Every row says which recruiter posted it; company is the client when the
recruiter names one, else "<Recruiter> (client undisclosed)". Links are the recruiter's own job pages.

    python recruiter_feeds.py [--only selby,madison,oxford] [--dry-run]
"""
import argparse
import html
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from pathlib import Path

import atomic_json
import job_scout

# --- config ---
HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
CONFIG = DATA / "config.json"
QUEUE = DATA / "queue.json"
JOBS_OUT = DATA / "recruiter_jobs.json"
KEEP_DAYS = 45
PAUSE_S = 2.0                 # between requests to one site
SELBY_INDEX = "https://www.selbyjennings.com/sitemap.xml"
SELBY_MAX_AGE_DAYS = 45       # sitemap rows last updated longer ago than this are skipped (old reposts stay listed)
MADISON_RSS = ("https://careers.madisondavis.com/rss/rss.smpl?ff=1&field1=&POST_EMPLOYMENT_TYPE=&field2=&field3=&field4="
               "&field5=&field6=&keywords=&state=&api=&zip=&view=1&order=&SAVED_SEARCH_ID=&location=&category=")
OXFORD_JOBS = "https://oxfordknight.co.uk/jobs/"
OXFORD_SITEMAP = "https://oxfordknight.co.uk/crb_job-sitemap.xml"
STATE = DATA / "recruiter_state.json"
LOCATION_UNKNOWN = job_scout.LOCATION_UNKNOWN
# --- end config ---

SM_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
HALEY_NS = "{http://haleymarketing.com/rss/2.0/modules/job/}"
SELBY_JOB_RE = re.compile(r"/job/(?P<slug>[a-z0-9-]+?)-pr(?P<pr>\d+)_(?P<n>\d+)/?$")
# Slug words that lost their capitals or punctuation; the rest are title-cased
SLUG_WORDS = {"vp": "VP", "svp": "SVP", "avp": "AVP", "md": "MD", "ed": "ED", "cfo": "CFO", "cro": "CRO", "coo": "COO",
              "fx": "FX", "abs": "ABS", "abf": "ABF", "mbs": "MBS", "cmbs": "CMBS", "rmbs": "RMBS", "clo": "CLO", "cre": "CRE",
              "alm": "ALM", "ftp": "FTP", "irrbb": "IRRBB", "ccar": "CCAR", "cecl": "CECL", "var": "VaR", "xva": "XVA",
              "cva": "CVA", "pe": "PE", "fp": "FP", "nyc": "NYC", "ny": "NY", "us": "US", "uk": "UK", "ai": "AI", "ml": "ML",
              "it": "IT", "hr": "HR", "otc": "OTC", "etf": "ETF", "and": "and", "of": "of", "or": "or", "the": "the",
              "in": "in", "for": "for", "to": "to", "a": "a", "vpdirector": "VP/Director", "cplusplus": "C++"}
# Places a Selby slug can name. A slug naming a place outside the US drops the row; one naming a US place sets it.
SELBY_FOREIGN = ("london", "uk", "frankfurt", "munich", "berlin", "hamburg", "dusseldorf", "zurich", "geneva", "paris",
                 "amsterdam", "dublin", "luxembourg", "madrid", "milan", "stockholm", "copenhagen", "brussels", "singapore",
                 "hong-kong", "hk", "tokyo", "japan", "shanghai", "beijing", "sydney", "melbourne", "dubai", "abu-dhabi",
                 "riyadh", "doha", "toronto", "montreal", "canada", "mwd", "mfd", "fmd", "wmd", "dmw", "m-w-d", "m-f-d",
                 "f-m-d", "w-m-d", "gn", "emea", "apac", "dach", "germany", "switzerland", "france", "netherlands")
SELBY_US = (("nyc", "New York, NY"), ("new-york", "New York, NY"), ("chicago", "Chicago, IL"), ("boston", "Boston, MA"),
            ("houston", "Houston, TX"), ("dallas", "Dallas, TX"), ("miami", "Miami, FL"), ("charlotte", "Charlotte, NC"),
            ("san-francisco", "San Francisco, CA"), ("greenwich", "Greenwich, CT"), ("stamford", "Stamford, CT"),
            ("los-angeles", "Los Angeles, CA"), ("atlanta", "Atlanta, GA"), ("new-jersey", "New Jersey"),
            ("jersey-city", "Jersey City, NJ"), ("philadelphia", "Philadelphia, PA"), ("denver", "Denver, CO"),
            ("austin", "Austin, TX"), ("seattle", "Seattle, WA"), ("washington-dc", "Washington, DC"), ("us", "United States"),
            ("usa", "United States"))
OX_ITEM_RE = re.compile(r'<a class="toggle" href="#" data-slug="jobs/(?P<slug>[^"]+)"[^>]*>(?P<body>.*?)</a>', re.S)
OX_TITLE_RE = re.compile(r"<h5>(.*?)</h5>", re.S)
OX_P_RE = re.compile(r"<p>(.*?)</p>", re.S)


def _clean(s):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", str(s or ""))).split())


def _get(url, accept="text/html"):
    body = job_scout.http(url, raw=True, timeout=40, headers={"Accept": accept, "User-Agent": job_scout.BROWSER_UA})
    time.sleep(PAUSE_S)
    return body.decode("utf-8", "ignore")


def _locs(xml_text):
    """(loc, lastmod) pairs from a sitemap or sitemap index."""
    root = ET.fromstring(xml_text.encode("utf-8"))
    out = []
    for node in root:
        loc = node.find(SM_NS + "loc")
        mod = node.find(SM_NS + "lastmod")
        if loc is not None and loc.text:
            out.append((loc.text.strip(), (mod.text or "").strip()[:10] if mod is not None else ""))
    return out


# --- Selby Jennings ---

def slug_title(slug):
    """'vp-liquidity-risk' -> 'VP Liquidity Risk'. Punctuation the slug dropped stays lost ('vpdirector' is mapped)."""
    words = [w for w in slug.split("-") if w]
    out = []
    for i, w in enumerate(words):
        fixed = SLUG_WORDS.get(w)
        if fixed and not (i == 0 and fixed.islower()):  # "and"/"of" stay lower except as the first word
            out.append(fixed)
        else:
            out.append(w.capitalize())
    return " ".join(out)


def selby_place(slug):
    """(place, foreign) from the words of a slug: ('New York, NY', False), ('', True) for 'london', ('', False) if none."""
    padded = f"-{slug}-"
    if any(f"-{w}-" in padded for w in SELBY_FOREIGN):
        return "", True
    for w, place in SELBY_US:
        if f"-{w}-" in padded:
            return place, False
    return "", False


def parse_selby_sitemap(xml_text):
    """Job rows from one sitemap-job-N.xml. The same requisition (pr id) can be listed twice; the newest wins later."""
    rows = []
    for url, mod in _locs(xml_text):
        m = SELBY_JOB_RE.search(url)
        if not m:
            continue
        place, foreign = selby_place(m.group("slug"))
        if foreign:
            continue
        rows.append(dict(id="selby-" + m.group("pr"), company="Selby Jennings (client undisclosed)",
                         title=slug_title(m.group("slug")), location=place or LOCATION_UNKNOWN, link=url, posted=mod,
                         salary="", recruiter="Selby Jennings", source="selbyjennings-sitemap"))
    return rows


def read_selby():
    children = [u for u, _ in _locs(_get(SELBY_INDEX, "application/xml"))
                if re.search(r"/sitemap-job-\d+\.xml$", u)]
    rows = []
    for child in children:
        rows += parse_selby_sitemap(_get(child, "application/xml"))
    cutoff = (date.today() - timedelta(days=SELBY_MAX_AGE_DAYS)).isoformat()
    newest = {}
    for r in rows:
        if r["posted"] and r["posted"] < cutoff:
            continue
        if r["id"] not in newest or r["posted"] > newest[r["id"]]["posted"]:
            newest[r["id"]] = r
    return list(newest.values()), f"{len(children)} job sitemaps, {len(rows)} listed, {len(newest)} updated in {SELBY_MAX_AGE_DAYS} days"


# --- Madison-Davis ---

def parse_madison_rss(xml_text):
    """Rows from the board's RSS feed (Haley Marketing's job module: job:city, job:state, job:payrate...).
    The recruiter's own contact fields are not kept."""
    root = ET.fromstring(xml_text.encode("utf-8"))
    rows = []
    for item in root.iter("item"):
        get = lambda tag: _clean(item.findtext(tag) or "")  # noqa: E731
        job = lambda tag: get(HALEY_NS + tag)  # noqa: E731
        link, title = get("link"), get("title")
        if not (link and title):
            continue
        ref = job("referencenumber") or (re.search(r"/(\d{4,})/?$", link) or re.search(r"POST_ID=(\d+)", link) or [None, link])[1]
        place = ", ".join(p for p in (job("city"), job("state")) if p)
        country = job("country")
        if country and country.upper() not in ("US", "USA", "UNITED STATES"):
            place = ", ".join(p for p in (place, country) if p)
        pub = get("pubDate")
        m = re.match(r"\w{3}, (\d{1,2}) (\w{3}) (\d{4})", pub)
        posted = job_scout.iso_date(f"{m.group(2)} {m.group(1)}, {m.group(3)}") if m else ""
        rows.append(dict(id="madison-" + str(ref), company="Madison-Davis (client undisclosed)", title=title,
                         location=place or LOCATION_UNKNOWN, link=link, posted=posted or "", salary=job("payrate"),
                         employment_type=job("customfilter1"), category=job("customfilter2") or job("category"),
                         recruiter="Madison-Davis", source="madisondavis-rss"))
    return rows


def read_madison():
    rows = parse_madison_rss(_get(MADISON_RSS, "application/rss+xml, application/xml, */*"))
    return rows, f"{len(rows)} roles in the RSS feed"


# --- Oxford Knight ---

def parse_oxford_jobs(page, dates=None):
    """Rows from the one-page job list: title (h5), client line, then place. dates maps job URL -> lastmod."""
    dates = dates or {}
    rows = []
    for m in OX_ITEM_RE.finditer(page):
        slug, body = m.group("slug").strip("/"), m.group("body")
        t = OX_TITLE_RE.search(body)
        if not t:
            continue
        ps = [_clean(p) for p in OX_P_RE.findall(body)]
        client = ps[0] if ps else ""
        info = body.split('toggle__info', 1)[1] if 'toggle__info' in body else ""
        place = next((_clean(p) for p in OX_P_RE.findall(info) if _clean(p) and _clean(p).lower() != "new listing"), "")
        link = f"https://oxfordknight.co.uk/jobs/{slug}/"
        rows.append(dict(id="oxford-" + slug, company="Oxford Knight (client undisclosed)", client_note=client,
                         title=_clean(t.group(1)), location=place or LOCATION_UNKNOWN, link=link,
                         posted=dates.get(link, ""), salary="", recruiter="Oxford Knight", source="oxfordknight-jobs"))
    return rows


OX_PUBLISHED_RE = re.compile(r'"datePublished"\s*:\s*"(\d{4}-\d\d-\d\d)')


def oxford_published(page):
    """The job page's datePublished (WordPress, in its JSON-LD), the day the role was first posted; "" if absent.
    The sitemap's lastmod is the last edit, which is all the list offers."""
    m = OX_PUBLISHED_RE.search(page or "")
    return m.group(1) if m else ""


def read_oxford():
    dates = dict(_locs(_get(OXFORD_SITEMAP, "application/xml")))
    rows = parse_oxford_jobs(_get(OXFORD_JOBS), dates)
    exact = 0
    for r in rows:
        try:
            published = oxford_published(_get(r["link"]))
        except Exception:  # noqa: BLE001  the lastmod estimate stays
            continue
        if published:
            r["posted"], r["posted_exact"] = published, True
            exact += 1
    return rows, f"{len(rows)} roles on the job page, {exact} with the page's own posting date"


SOURCES = {"selby": read_selby, "madison": read_madison, "oxford": read_oxford}


# --- shared ---

def _key(s):
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def tracked_keys():
    try:
        return {_key(r.get("role")) for r in json.loads(QUEUE.read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        return set()


def passes(row, filters):
    """The scout's title and location filters. A row with no known place is checked on its title alone."""
    loc = row["location"]
    unknown = loc == LOCATION_UNKNOWN
    return job_scout.matches(dict(title=row["title"], location="United States" if unknown else loc, link=row["link"]), filters)


def run(a):
    names = [n.strip() for n in a.only.split(",")] if a.only else list(SOURCES)
    filters = json.loads(CONFIG.read_text(encoding="utf-8")).get("filters", {})
    tracked = tracked_keys()
    today = date.today().isoformat()
    leads, failed = [], []
    for name in names:
        try:
            rows, note = SOURCES[name]()
        except Exception as e:  # noqa: BLE001  one refused site must not stop the others
            failed.append(name)
            print(f"! {name}: {e}", file=sys.stderr)
            continue
        ok = [dict(r, first_seen=today) for r in rows if passes(r, filters) and _key(r["title"]) not in tracked]
        print(f"{name}: {note}; {len(ok)} pass the title and location filters", flush=True)
        for r in sorted(ok, key=lambda r: r["posted"], reverse=True):
            print(f"  {r['recruiter']} | {r['title']} | {r['location']} | {r['posted'] or '-'} | {r['link']}")
        leads += ok
    if a.dry_run:
        return 1 if failed and len(failed) == len(names) else 0
    cutoff = (date.today() - timedelta(days=KEEP_DAYS)).isoformat()
    old = json.loads(JOBS_OUT.read_text(encoding="utf-8")) if JOBS_OUT.exists() else []
    first = {r.get("id"): r.get("first_seen") for r in old}
    leads = [dict(r, first_seen=first.get(r["id"]) or r["first_seen"]) for r in leads]  # keep the day a role first showed
    have = {r["id"] for r in leads}
    # a source that failed this run keeps its earlier rows rather than losing them
    kept = [r for r in old if r.get("first_seen", "") >= cutoff and r.get("id") not in have] + leads
    atomic_json.write(str(JOBS_OUT), kept)
    # the workflow skips a run started by the scout when this is recent
    atomic_json.write(str(STATE), dict(read_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
    print("wrote", JOBS_OUT.name, len(kept), "rows")
    return 1 if failed and len(failed) == len(names) else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", help="comma-separated sources: " + ",".join(SOURCES))
    ap.add_argument("--dry-run", action="store_true", help="read and print, write nothing")
    return run(ap.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
