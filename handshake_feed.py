#!/usr/bin/env python3
"""Handshake's public job pages as a lead feed, mostly for the H-1B sponsors on the Not covered list (2026-12-12).

Handshake publishes a sitemap of its public job pages, and its robots.txt allows reading them:
https://joinhandshake.com/api/handshake-public-jobs.xml is an index of numbered child sitemaps whose <loc>s are
https://app.joinhandshake.com/public/jobs/<id>. Each public job page names the title, employer and place in its head:
a JSON-LD JobPosting when the page has one, else <title> "Title | Employer | Handshake" and og:description
"Employer is looking for Title in Place.". No sign-in and no account: the logged-in job search (app.joinhandshake.com/
job-search) is never called, because using it from a script risks the account under Handshake's terms.

Like cfa_candidates.py, the feed mixes employers, so it is not a polled board (the scout keys every queue entry to one
config company). Each run reads only job pages it has not read before, at most --max-pages, a few at a time with a
pause: first the new ids above the stored watermark (oldest first), then, while the one-time catch-up lasts, the
backlog of older listed ids below the backlog cursor (newest first), back to jobs posted --catchup-days ago. The
first run starts both cursors at the top of the list (with --no-backlog it reads only the newest --backfill jobs).
Handshake's ids rise with the posting date, so the catch-up is finished when a whole batch of pages was posted before
the cutoff (or no listed id is left below the cursor); the state then records backlog_done and the workflow drops
from hourly to daily. Handshake takes closed jobs out of the sitemap, and a page that answers 404 or 410 (closed since
the sitemap was built) counts as read; a page whose posting says it has expired is skipped.
Outputs:
- data/handshake_jobs.json: rows that pass the scout's title and location filters and are not in queue.json. The
  scout (job_scout.py) copies them into queue.json on its next run, so they show on the page. Each row
  says whether the employer is an H-1B LCA sponsor on the Not covered list ("sponsor": true) or already has a board.
  Rows are kept for KEEP_DAYS after they were first read.
- data/handshake_candidates.json: employers of those rows (and the laptop's) that have no board, with the website
  Handshake lists for each, for discover_boards.py --from-handshake.
- data/handshake_state.json: the watermark, pages read, and every Not covered sponsor seen on Handshake with its job
  count, so how much of the list Handshake reaches can be measured over time.

    python handshake_feed.py [--max-pages 6000] [--backfill 1500] [--workers 2] [--no-backlog] [--dry-run]
    python handshake_feed.py --parse-file page.html      # parse one saved job page and print the row
"""
import argparse
import copy
import html
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from pathlib import Path

import atomic_json
import job_scout
from lca_sponsors import SUFFIX, core, covered

# --- config ---
HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
CONFIG = DATA / "config.json"
UNSUPPORTED = DATA / "unsupported.json"
QUEUE = DATA / "queue.json"
STATE = DATA / "handshake_state.json"
JOBS_OUT = DATA / "handshake_jobs.json"
CANDIDATES_OUT = DATA / "handshake_candidates.json"
LAPTOP_JOBS = DATA / "handshake_laptop_jobs.json"    # written only by --laptop, so the two writers never clash
LAPTOP_STATE = DATA / "handshake_laptop_state.json"
PUSH_EVERY = 25        # --laptop: batches between pushes (about 1,000 pages)
SITEMAP_INDEX = "https://joinhandshake.com/api/handshake-public-jobs.xml"
JOB_URL = "https://app.joinhandshake.com/public/jobs/{id}"
JOB_HOST_RE = re.compile(r"(joinhandshake|linkedin|indeed|glassdoor|facebook|instagram|twitter|x\.com$|youtube)", re.I)
JOB_ID_RE = re.compile(r"app\.joinhandshake\.com/public/jobs/(\d+)\b")
MAX_PAGES = 6000       # job pages per run; the sitemap listed 263,248 public jobs on 2026-12-12, so a day brings thousands
BACKFILL = 1500        # first run with --no-backlog: read the newest this many listed jobs
CATCHUP_DAYS = 30      # the one-time catch-up reads back to jobs posted this many days ago
PAUSE_S = 0.6          # between job pages
KEEP_DAYS = 45
SPONSOR_PREFIX = "H-1B LCA sponsor"  # reason text lca_sponsors.py writes for the Not covered sponsors
WORKERS = 2            # pages read at once; each worker pauses PAUSE_S after its request (about 3 pages a second)
BATCH = 40             # pages per batch; a batch is the unit the watermark moves by
ERROR_STOP = 15        # failed pages in one batch (refusals, timeouts) that end a run early; the watermark stays put
# --- end config ---

TITLE_TAG_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
LOOKING_RE = re.compile(r"^(?P<employer>.+?) is looking for (?P<title>.+?) in (?P<place>.+?)\.?"
                        r"(?: See this and similar jobs on Handshake\.?)?$", re.S)


def _meta(page, prop):
    """One meta tag's content. The value ends at its own closing quote, so an apostrophe inside a double-quoted value
    (or the other way round) never runs the match on into the next tag."""
    value = r"""content=(?:"([^"]*)"|'([^']*)')"""
    name = rf"""(?:property|name)=["']{re.escape(prop)}["']"""
    for pat in (rf"<meta\s[^>]*?{name}[^>]*?{value}", rf"<meta\s[^>]*?{value}[^>]*?{name}"):
        m = re.search(pat, page, re.S | re.I)
        if m:
            return " ".join(html.unescape(m.group(1) or m.group(2) or "").split())
    return ""


def _clean(s):
    return " ".join(html.unescape(str(s or "")).split())


def _place(posting):
    """'City, ST' from a JSON-LD JobPosting's jobLocation (first US place), or '' ."""
    locs = posting.get("jobLocation") or []
    for loc in locs if isinstance(locs, list) else [locs]:
        addr = (loc or {}).get("address") if isinstance(loc, dict) else None
        if isinstance(addr, dict):
            parts = [_clean(addr.get("addressLocality")), _clean(addr.get("addressRegion"))]
            country = addr.get("addressCountry")
            country = _clean(country.get("name") if isinstance(country, dict) else country)
            text = ", ".join(p for p in parts if p)
            if text:
                return text + (", " + country if country and country.upper() not in ("US", "USA", "UNITED STATES") else "")
    if str(posting.get("jobLocationType") or "").upper() == "TELECOMMUTE":
        return "Remote, United States"
    return ""


# an employer's own posting: an ATS host, or a careers/jobs path that names one job
ORIGINAL_RE = re.compile(r"https?://[^\s\"'<>\\]*?(?:myworkdayjobs|greenhouse\.io|lever\.co|ashbyhq|icims|smartrecruiters|"
                         r"bamboohr|jobvite|taleo\.net|oraclecloud|successfactors|ultipro|paylocity|workforcenow|dayforcehcm|"
                         r"workable|rippling|breezy\.hr|recruitee|applytojob|paycomonline|/careers?/[^\s\"'<>]*\d|"
                         r"/jobs?/[^\s\"'<>]*\d)[^\s\"'<>\\]*", re.I)


def links(posting):
    """The employer's website, and the posting's own page when the description names one."""
    org = posting.get("hiringOrganization")
    site = str(org.get("sameAs") or "").strip() if isinstance(org, dict) else ""
    found = (m.group(0).rstrip(".,;:)") for m in ORIGINAL_RE.finditer(html.unescape(str(posting.get("description") or ""))))
    urls = [u for u in found if "joinhandshake" not in u]
    original = next((u for u in urls if job_scout.JOB_PAGE_RE.search(u)), urls[0] if urls else "")
    return dict(employer_url=site if site.lower().startswith("http") else "", original_url=original)


def read_description(row, text, keywords):
    """Sponsorship, experience, salary and keyword fields from the posting's text, which is not stored."""
    row["description_status"] = "ok" if text else "failed"
    row["sponsorship_status"], row["sponsorship_evidence"] = job_scout.classify_sponsorship(text, row["title"])
    row["experience"], row["experience_evidence"] = job_scout.classify_experience(row["title"], text)
    row["salary_range"], row["salary_evidence"] = job_scout.classify_salary(text)
    if row["salary_range"] == "Unclear" and row["salary"]:
        row["salary_range"] = row["salary"]
    row["kw_hits"] = job_scout.keyword_hits(row["title"], text, keywords)
    return row


def parse_job_page(page, job_id, keywords=()):
    """One public job page -> row dict, or None when the page names no title and employer (removed or not a job)."""
    posting = job_scout._jsonld_jobposting(page) or {}
    title = _clean(posting.get("title"))
    org = posting.get("hiringOrganization")
    employer = _clean(org.get("name") if isinstance(org, dict) else org)
    place = _place(posting) if posting else ""
    desc = _meta(page, "og:description")
    m = LOOKING_RE.match(desc)
    if m:  # "Employer is looking for Title in Place." names all three without the 'at' ambiguity of og:title
        employer, title = employer or m.group("employer").strip(), title or m.group("title").strip()
        place = place or m.group("place").strip()
    if not (title and employer):
        t = TITLE_TAG_RE.search(page)
        parts = [p.strip() for p in html.unescape(t.group(1)).split(" | ")] if t else []
        if len(parts) >= 3 and parts[-1].lower() == "handshake":
            employer, title = employer or parts[-2], title or " | ".join(parts[:-2])
    if not (title and employer):
        og = _meta(page, "og:title")
        if " at " in og:
            t2, e2 = og.rsplit(" at ", 1)
            title, employer = title or t2.strip(), employer or e2.strip()
    if not (title and employer):
        return None
    valid = str(posting.get("validThrough") or "")[:10]
    if valid and valid < date.today().isoformat():
        return None  # expired; Handshake keeps some closed jobs in the sitemap for a while
    posted = str(posting.get("datePosted") or "")[:10]
    pay = job_scout._jsonld_pay(page)
    row = dict(id=str(job_id), company=employer, title=title, location=place, link=JOB_URL.format(id=job_id),
               posted=posted if re.match(r"\d{4}-\d{2}-\d{2}$", posted) else "", salary=pay or "",
               employment_type=_clean(posting.get("employmentType")), source="handshake-public", closes=valid,
               **links(posting))
    return read_description(row, job_scout.strip_html(str(posting.get("description") or "")), keywords)


def _xml(url):
    return ET.fromstring(job_scout.http(url, raw=True, timeout=40, headers={"Accept": "application/xml, text/xml, */*",
                                                                             "User-Agent": job_scout.BROWSER_UA}))


def sitemap_ids(index_url=SITEMAP_INDEX):
    """Every public job id the sitemap lists, sorted. A child that fails to load is skipped and reported."""
    root, ids, failed = _xml(index_url), set(), 0
    tag = root.tag.rsplit("}", 1)[-1]
    locs = [(e.text or "").strip() for e in root.iter() if e.tag.rsplit("}", 1)[-1] == "loc"]
    children = locs if tag == "sitemapindex" else []
    if tag == "urlset":
        ids.update(int(m.group(1)) for u in locs for m in [JOB_ID_RE.search(u)] if m)
    for child in children:
        try:
            sub = _xml(child)
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"! sitemap {child}: {e}", file=sys.stderr)
            continue
        ids.update(int(m.group(1)) for e in sub.iter() if e.tag.rsplit("}", 1)[-1] == "loc"
                   for m in [JOB_ID_RE.search(e.text or "")] if m)
    return sorted(ids), failed


def ids_to_read(all_ids, watermark, max_pages, backfill):
    """Ids above the watermark, oldest first, capped. With no watermark, the newest `backfill` listed ids."""
    ids = sorted(all_ids)
    if watermark is None:
        return (ids[-backfill:] if backfill > 0 else [])[:max_pages]
    return [i for i in ids if i > watermark][:max_pages]


def backlog_to_read(all_ids, below, budget, done=None):
    """The catch-up: listed ids below the backlog cursor, newest first, at most `budget`. `done` is the (low, high)
    id range the laptop has already read."""
    if below is None or budget <= 0:
        return []
    lo, hi = done or (1, 0)
    return sorted((i for i in all_ids if i < below and not lo <= i <= hi), reverse=True)[:budget]


def _load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def laptop_range():
    st = _load(LAPTOP_STATE, {})
    return (st["lo"], st["upto"]) if "upto" in st else None


def sponsor_keys():
    """core name -> Not covered display name, for the H-1B LCA sponsors only."""
    rows = json.loads(UNSUPPORTED.read_text(encoding="utf-8")).get("companies", [])
    return {core(r["name"]): r["name"] for r in rows if str(r.get("reason", "")).startswith(SPONSOR_PREFIX) and core(r["name"])}


def board_keys():
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    names = [c["name"] for c in cfg["companies"]] + [a for c in cfg["companies"] for a in c.get("aliases", [])]
    return {core(n) for n in names if core(n)}


def _key(s):
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def tracked_keys():
    """(company, role) pairs already in queue.json, so a role the scout or an earlier pass queued is not listed twice."""
    try:
        return {(_key(r.get("company")), _key(r.get("role"))) for r in json.loads(QUEUE.read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        return set()


def _full(name):
    """The whole name without legal suffixes: "Ballentine Partners, LLC" -> "ballentinepartners"."""
    low = re.sub(r"\(.*?\)", " ", str(name or "").lower().replace("&", " and ")).strip()
    while True:
        cut = SUFFIX.sub("", low).strip(" ,.")
        if cut == low:
            return re.sub(r"[^a-z0-9]", "", low)
        low = cut


def match_sponsor(employer, sponsors):
    """The Not covered sponsor this employer is: same core name and the same whole name without legal suffixes.
    The core name alone drops words like Capital Management, so CSL Plasma would match CSL Capital Management."""
    name = sponsors.get(core(employer))
    return name if name and _full(name) == _full(employer) else None


def classify(row, sponsors, boards, filters):
    row["sponsor_name"] = match_sponsor(row["company"], sponsors) or ""
    row["sponsor"] = bool(row["sponsor_name"])
    row["has_board"] = covered(core(row["company"]), boards) if core(row["company"]) else False
    row["passes_filters"] = job_scout.matches(dict(title=row["title"], location=row["location"], link=row["link"]), filters)
    if not row["passes_filters"] and job_scout.watched_exclude(row["title"], filters):
        # saved so job_scout records what the rule hid; its own filter check keeps the row out of the queue
        titleless = dict(filters, title_include=[], title_exclude=[], title_exclude_unless=[])
        row["watched"] = job_scout.matches(dict(title=row["title"], location=row["location"], link=row["link"]), titleless)
    return row


def _domain(url):
    """The registrable-looking host of an employer website: "https://www.acme.com/about" -> "acme.com"."""
    host = urllib.parse.urlsplit(str(url or "") if "//" in str(url or "") else "//" + str(url or "")).hostname or ""
    host = host.lower().removeprefix("www.")
    return host if "." in host and not JOB_HOST_RE.search(host) else ""


def candidates(rows):
    """Employers of leads with no board, for discover_boards.py --from-handshake: name, the website Handshake lists
    (so the board search probes the real domain, not a guess from the name), whether the employer is a Not covered
    H-1B sponsor, and how many leads it has. Sponsors first, then by lead count."""
    out = {}
    for r in rows:
        if r.get("has_board") or r.get("watched"):
            continue
        e = out.setdefault(r["company"], dict(name=r["company"], domain="", sponsor=False, leads=0))
        e["domain"] = e["domain"] or _domain(r.get("employer_url"))
        e["sponsor"] = e["sponsor"] or bool(r.get("sponsor"))
        e["leads"] += 1
    return sorted(out.values(), key=lambda e: (not e["sponsor"], -e["leads"], e["name"]))


GONE = ""  # a removed job page: read, nothing on it


def _read_page(jid):
    """One public job page's HTML, GONE when it answers 404 or 410, or None when it was refused or timed out.
    Each worker pauses after its request."""
    try:
        return job_scout.http(JOB_URL.format(id=jid), raw=True, timeout=30,
                              headers={"Accept": "text/html", "User-Agent": job_scout.BROWSER_UA}).decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            return GONE
        print(f"! {jid}: {e}", file=sys.stderr)
        return None
    except Exception as e:  # noqa: BLE001
        print(f"! {jid}: {e}", file=sys.stderr)
        return None
    finally:
        time.sleep(PAUSE_S)


def run(a):
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    all_ids, failed_children = sitemap_ids()
    first_run = state.get("watermark") is None
    cutoff_day = (date.today() - timedelta(days=a.catchup_days)).isoformat()
    if first_run:  # start at the top of the list and walk down: the catch-up, or just the newest --backfill jobs
        new, last_ok = [], (max(all_ids) if all_ids else None)
        below = last_ok + 1 if all_ids else None
        budget = a.max_pages if a.backlog else min(a.backfill, a.max_pages)
    else:
        new, last_ok = ids_to_read(all_ids, state.get("watermark"), a.max_pages, a.backfill), state.get("watermark")
        below = None if state.get("backlog_done", True) else state.get("backlog_below")
        budget = a.max_pages - len(new) if a.backlog else 0
    old_ids = backlog_to_read(all_ids, below, budget, laptop_range())
    left = sum(1 for i in all_ids if below is not None and i < below)
    print(f"sitemap: {len(all_ids)} public jobs ({failed_children} child sitemaps failed); this run reads "
          f"{len(new)} new and {len(old_ids)} older pages (catch-up back to {cutoff_day}, {left} listed below "
          f"its cursor)", flush=True)
    sponsors, boards = sponsor_keys(), board_keys()
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    filters, keywords = cfg.get("filters", {}), cfg.get("keywords", [])
    job_scout._load_title_terms(cfg)
    tracked = tracked_keys()
    rows, read, gone, errors = [], 0, 0, 0
    stopped, reached_cutoff = False, False
    today = date.today().isoformat()
    cutoff = (date.today() - timedelta(days=KEEP_DAYS)).isoformat()
    old = json.loads(JOBS_OUT.read_text(encoding="utf-8")) if JOBS_OUT.exists() else []

    def is_lead(r):
        return (r["passes_filters"] or r.get("watched")) and (_key(r["company"]), _key(r["title"])) not in tracked

    def save():
        """Writes the three files for the pages read so far, so a run that dies partway keeps them."""
        cursor = below if a.backlog else None  # without the catch-up nothing older is owed
        done = reached_cutoff or cursor is None or not any(i < cursor for i in all_ids)
        hits = copy.deepcopy(state.get("sponsors_seen", {}))
        for r in rows:
            if r["sponsor"]:
                h = hits.setdefault(r["sponsor_name"], dict(jobs=0, last_id="", titles=[]))
                h["jobs"] += 1
                h["last_id"] = r["id"]
                h["titles"] = (h["titles"] + [r["title"]])[-5:]
        leads = [dict(r, first_seen=today) for r in rows if is_lead(r)]
        if not a.dry_run:
            have = {r["id"] for r in leads}
            kept = [r for r in old if r.get("first_seen", "") >= cutoff and r.get("id") not in have] + leads
            atomic_json.write(str(JOBS_OUT), kept)
            atomic_json.write(str(CANDIDATES_OUT), candidates(kept + _load(LAPTOP_JOBS, [])))
            done_on = state.get("backlog_done_on") or (today if done else None)
            atomic_json.write(str(STATE), dict(watermark=last_ok, backlog_below=cursor, backlog_done=done,
                                               backlog_done_on=done_on, read_on=today,
                                               read_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), sitemap_jobs=len(all_ids),
                                               pages_read_total=state.get("pages_read_total", 0) + read,
                                               sponsors_seen=hits))
        return hits, done, cursor, leads

    with ThreadPoolExecutor(max(1, a.workers)) as ex:
        for part, todo in (("new", new), ("backlog", old_ids)):
            for start in range(0, len(todo), BATCH):
                batch = todo[start:start + BATCH]
                pages = list(ex.map(_read_page, batch))
                failed = [jid for jid, page in zip(batch, pages) if page is None]
                errors += len(failed)
                if len(failed) >= ERROR_STOP:
                    print(f"stopping: {len(failed)} of {len(batch)} pages failed in one batch (refused or timed out); "
                          "the cursors stay before this batch", file=sys.stderr)
                    stopped = True
                    break
                batch_rows = []
                for jid, page in zip(batch, pages):
                    if page is not None:
                        read += 1
                        gone += page == GONE
                        row = parse_job_page(page, jid, keywords) if page else None
                        if row:
                            batch_rows.append(classify(row, sponsors, boards, filters))
                rows += batch_rows
                for r in batch_rows:  # printed as found, not held for the end of the run
                    if r["sponsor"]:
                        print(f"  ON HANDSHAKE {r['sponsor_name']} | {r['title']} | {r['location']} | {r['link']}")
                    if is_lead(r):
                        print(f"  {'SPONSOR ' if r['sponsor'] else ''}{r['company']} | {r['title']} | "
                              f"{r['location']} | {r['link']}")
                # whole batches in order, so every id between the old cursor and this one has been tried
                if part == "new":
                    last_ok = batch[-1]
                else:
                    below = batch[-1]
                    dated = [r["posted"] for r in batch_rows if r["posted"]]
                    # a whole batch posted before the cutoff: the catch-up is done
                    reached_cutoff = bool(dated) and max(dated) < cutoff_day
                save()
                print(f"{part}: {start + len(batch)}/{len(todo)} pages tried, {len(rows)} jobs, "
                      f"{sum(map(is_lead, rows))} leads so far", flush=True)
                if reached_cutoff:
                    break
            if stopped or reached_cutoff:
                break
    hits, backlog_done, below, leads = save()
    sponsor_rows = [r for r in rows if r["sponsor"]]
    print(f"read {read} pages ({gone} removed, {errors} errors), {len(rows)} jobs at {len({r['company'] for r in rows})} employers; "
          f"{len(sponsor_rows)} jobs at {len({r['sponsor_name'] for r in sponsor_rows})} Not covered sponsors; "
          f"{len(leads)} new rows pass the title and location filters ({sum(r['sponsor'] for r in leads)} at sponsors)")
    print(f"sponsors seen on Handshake so far: {len(hits)} of {len(sponsors)}")
    left = 0 if backlog_done else sum(1 for i in all_ids if i < below)
    print("catch-up: done" if backlog_done else f"catch-up: {left} older pages left")
    days = sorted(r["posted"] for r in rows if r["posted"])
    if days:
        print(f"posted dates of the pages read: {days[0]} to {days[-1]} ({len(days)} dated)")
    if a.dry_run:
        return 0
    print("wrote", JOBS_OUT.name, CANDIDATES_OUT.name, STATE.name)
    return 0


def find_start(all_ids, cutoff_day):
    """A listed id at or just below the first job posted on cutoff_day, by bisection (ids rise with posting date)."""
    lo, hi = 0, len(all_ids)
    while hi - lo > BATCH:
        mid = (lo + hi) // 2
        dated = []
        for jid in all_ids[mid:mid + 8]:
            page = _read_page(jid)
            row = parse_job_page(page, jid) if page else None
            if row and row["posted"]:
                dated.append(row["posted"])
            if len(dated) == 3:
                break
        if dated and sorted(dated)[len(dated) // 2] < cutoff_day:
            lo = mid
        else:
            hi = mid
    return all_ids[lo]


def _git(*args):
    return subprocess.run(["git", *args], cwd=HERE, capture_output=True, encoding="utf-8", errors="replace")


def sync():
    """Pushes the laptop's two files and returns the cloud job's saved state."""
    _git("add", str(LAPTOP_JOBS), str(LAPTOP_STATE))
    if _git("diff", "--cached", "--quiet").returncode:
        _git("commit", "-q", "-m", "Handshake laptop catch-up [skip ci]")
    for _ in range(3):
        _git("fetch", "-q", "origin", "main")
        if _git("rebase", "-q", "origin/main").returncode:
            _git("rebase", "--abort")
        push = _git("push", "-q", "origin", "HEAD:main")
        if not push.returncode:
            break
        print(f"! push: {push.stderr.strip()[:200]}", file=sys.stderr)
        time.sleep(5)
    try:
        return json.loads(_git("show", "origin/main:data/handshake_state.json").stdout)
    except ValueError:
        return {}


# the scorer reads these instead of fetching each page again; outside git, the repository is public
JD_DIR = (HERE.parent if HERE.parent.name == "_local" else HERE / "_local") / "handshake_jd"


def save_text(row, page):
    text = job_scout.strip_html(str((job_scout._jsonld_jobposting(page) or {}).get("description") or ""))
    if text:
        JD_DIR.mkdir(parents=True, exist_ok=True)
        (JD_DIR / f"{row['id']}.txt").write_text(text, encoding="utf-8")


def refresh(leads, workers):
    """Re-reads rows saved before closing dates and employer links were kept. A page now gone or expired is closed."""
    stale = [r for r in leads if "employer_url" not in r]
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    with ThreadPoolExecutor(max(1, workers)) as ex:
        for start in range(0, len(stale), BATCH):
            batch = stale[start:start + BATCH]
            pages = list(ex.map(_read_page, [r["id"] for r in batch]))
            if sum(page is None for page in pages) >= ERROR_STOP:
                print("refresh stopped: pages are being refused or timing out", file=sys.stderr)
                return
            for r, page in zip(batch, pages):
                if page is None:
                    continue
                row = parse_job_page(page, r["id"]) if page else None
                r.update({k: row[k] for k in ("closes", "employer_url", "original_url")} if row
                         else dict(closes=yesterday, employer_url="", original_url=""))
            atomic_json.write(str(LAPTOP_JOBS), leads)
            print(f"refresh: {start + len(batch)}/{len(stale)} saved rows re-read", flush=True)


def run_laptop(a):
    """The catch-up from the laptop. Until the cloud job has saved a run it reads the newest jobs first; once the cloud
    is reading those, it reads upward from the cutoff to meet it."""
    all_ids, _ = sitemap_ids()
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    filters, keywords = cfg.get("filters", {}), cfg.get("keywords", [])
    job_scout._load_title_terms(cfg)
    sponsors, boards, tracked = sponsor_keys(), board_keys(), tracked_keys()
    state = _load(LAPTOP_STATE, {})
    if "upto" not in state:
        first = find_start(all_ids, (date.today() - timedelta(days=a.catchup_days)).isoformat())
        state = dict(lo=first, upto=first - 1)
    leads = _load(LAPTOP_JOBS, [])
    cloud, done_batches = sync(), 0
    refresh(leads, a.workers)
    print(f"laptop catch-up: ids from {state['upto'] + 1}, newest first until the cloud job runs", flush=True)
    while True:
        newest_first = cloud.get("backlog_below") is None
        # ids from "down" upward are already read here; the cloud owns those from its cursor upward
        ceiling = min(cloud.get("backlog_below") or (all_ids[-1] + 1), state.get("down", all_ids[-1] + 1))
        open_ids = [i for i in all_ids if state["upto"] < i < ceiling]
        batch = open_ids[-BATCH:][::-1] if newest_first else open_ids[:BATCH]
        if cloud.get("backlog_done") or not batch:
            break
        with ThreadPoolExecutor(max(1, a.workers)) as ex:
            pages = list(ex.map(_read_page, batch))
        if sum(page is None for page in pages) >= ERROR_STOP:
            print("stopping: pages are being refused or timing out", file=sys.stderr)
            break
        for jid, page in zip(batch, pages):
            row = parse_job_page(page, jid, keywords) if page else None
            if not row:
                continue
            row = classify(row, sponsors, boards, filters)
            if (row["passes_filters"] or row.get("watched")) and (_key(row["company"]), _key(row["title"])) not in tracked:
                leads.append(dict(row, first_seen=date.today().isoformat()))
                save_text(row, page)
                print(f"  {'SPONSOR ' if row['sponsor'] else ''}{row['company']} | {row['title']} | "
                      f"{row['location']} | {row['link']}", flush=True)
        state["down" if newest_first else "upto"] = batch[-1]
        ceiling = min(ceiling, state.get("down", ceiling))
        atomic_json.write(str(LAPTOP_JOBS), leads)
        atomic_json.write(str(LAPTOP_STATE), state)
        done_batches += 1
        left = sum(1 for i in all_ids if state["upto"] < i < ceiling)
        print(f"{time.strftime('%H:%M')} up to id {batch[-1]}: {len(leads)} leads, {left} pages between laptop "
              "and cloud", flush=True)
        if done_batches % PUSH_EVERY == 0:
            cloud = sync()
    sync()
    print(f"laptop catch-up finished: {len(leads)} leads", flush=True)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--max-pages", type=int, default=MAX_PAGES)
    ap.add_argument("--backfill", type=int, default=BACKFILL)
    ap.add_argument("--workers", type=int, default=WORKERS)
    ap.add_argument("--catchup-days", type=int, default=CATCHUP_DAYS)
    ap.add_argument("--no-backlog", dest="backlog", action="store_false",
                    help="read only new pages, not the one-time catch-up of older ones")
    ap.add_argument("--dry-run", action="store_true", help="read and print, write nothing")
    ap.add_argument("--laptop", action="store_true",
                    help="read the catch-up from its oldest end while the cloud job reads from the newest; pushes")
    ap.add_argument("--parse-file", help="parse one saved job page and print the row")
    a = ap.parse_args(argv)
    if a.parse_file:
        print(json.dumps(parse_job_page(Path(a.parse_file).read_text(encoding="utf-8", errors="ignore"), "0"), indent=1))
        return 0
    return run_laptop(a) if a.laptop else run(a)


if __name__ == "__main__":
    sys.exit(main())
