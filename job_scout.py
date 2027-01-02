#!/usr/bin/env python3
"""
job_scout.py - free job discovery. Polls public ATS job APIs (Greenhouse,
Lever, Ashby, SmartRecruiters, Workday, Oracle Recruiting Cloud, Personio)
for a list of target companies - no paid scraping API, no LLM tokens.

Standalone version: unlike the private-repo original, this build has no
dependency on an application tracker.

For every NEW role that matches the title/location filters it:
  1. fetches the full description and classifies sponsorship (Blocked /
     Unclear - never "Allowed", since absence of blocking language proves
     nothing either way);
  2. appends it to the triage queue and sends a phone alert (ntfy) unless
     it was auto-blocked on sponsorship.

Every run also diffs each company's current listing against its queued
entries: an id absent for CLOSE_AFTER_MISSES consecutive complete (not
paginated/capped) runs is marked closed; an id that reappears is reopened;
and a new id matching a closed entry's (title, location) fingerprint is
recorded as a repost of it (a same-role Workday req number reappearing
under a new id is common on repost, unlike Greenhouse/Lever, which usually
just reissue the same id) - only alerting if the prior posting had been
auto-blocked and the new one isn't.

Usage:
    python job_scout.py --init              create data/config.json
    python job_scout.py --check             per-company job/match counts, no state change
    python job_scout.py --dry-run           print what would be queued/sent, no state change
    python job_scout.py                     normal run (schedule this)
    python job_scout.py --queue [--all] [--json]   show the triage queue (default: state=new only)
    python job_scout.py --mark <id> <new|shortlisted|applied|dismissed|closed|open>

Runtime files live in ./data/: config.json (companies/filters - the ntfy
topic is NOT stored here, see notify() below), state.json, queue.json.
Override the data dir with JOB_SCOUT_HOME.
"""
import argparse
import collections
import gzip
import html
import hashlib
import json
import os
import random
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from http.cookiejar import CookieJar
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_DIR))

import atomic_json
import identity_lib  # noqa: E402
import outreach_links  # noqa: E402
import seen_state  # noqa: E402
from keyword_matching import contains_any, first_match  # noqa: E402

HOME = Path(os.environ.get("JOB_SCOUT_HOME", REPO_DIR / "data"))
UA = {"User-Agent": "job-scout/1.0", "Accept": "application/json"}
BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
RETRY_429_MAX = 4  # Workday 429s on bursts; a short backoff clears them (40 of 40 recovered in testing)
GEM_API = "https://api.gem.com/job_board/v0/{slug}/job_posts"
HIBOB_API = "https://{slug}.careers.hibob.com/api/job-ad"
USAJOBS_API = "https://data.usajobs.gov/api/search"
USAJOBS_KEY_ENV = "USAJOBS_API_KEY"  # free key from developer.usajobs.gov; never committed
USAJOBS_EMAIL_ENV = "USAJOBS_EMAIL"  # the key's registered email, which USAJOBS wants as User-Agent
USAJOBS_PAGE_SIZE = 500  # the API's maximum ResultsPerPage
QUEUE_STATES = ("new", "shortlisted", "applied", "dismissed", "opt_only", "auto_blocked")

CLOSE_AFTER_MISSES = 2     # consecutive complete-listing runs an id must be absent before we call it closed
REPOST_WINDOW_DAYS = 270   # a same-fingerprint match older than this (measured from when the prior
                           # posting actually went quiet, not from when it was first seen - see
                           # _find_repost_source) is a coincidence, not a repost
MASS_VANISH_GUARD = 0.5    # if more than this fraction of a company's open entries vanish in one run,
                           # treat it as a broken fetch (bad slug, API change) and skip closing anything

GHOST_MIN_COUNT = 3        # a role posted at least this many times under the same fingerprint...
GHOST_MIN_SPAN_DAYS = 120  # ...spanning at least this many days looks like an evergreen/ghost req,
                           # not a normal one-off backfill after someone leaves

FLOOD_MIN = 10             # a company that has run before and suddenly shows more than max(FLOOD_MIN, FLOOD_FRACTION of its
FLOOD_FRACTION = 0.5       # matches) as new is almost surely an id-scheme or search-term change, not real postings: queue
                           # them silently and send one summary instead of one alert per job
ALERT_MAX_ATTEMPTS = 3     # failed alerts are retried on later runs until this many total attempts
ALERT_CAP_PER_RUN = 30     # per-run ceiling on individual alerts; the rest queue silently and roll into one summary
ENRICH_RETRY_BUDGET = 40    # per run: failed description fetches and undated entries of DETAIL_DATED_ATS retried at most this many times
DETAIL_DATED_ATS = frozenset({"workday", "icims", "avature", "kpmg", "adp_rm", "talentsoft", "talentbrew",
                              "pinpoint", "trakstar", "neogov", "rippling", "hiringthing",
                              "paycom", "silkroad"})  # describe() can supply the posting date
ENRICH_MAX_ATTEMPTS = 5    # then the entry is left as it is (one try per day)
# A row that still lacks an exact date on an ATS whose detail call carries one keeps a slower retry after that: Workday's
# Cloudflare challenges most runner calls at random (3 of 30 tenants answered on 2027-01-01), so five daily tries end
# too soon. Every ENRICH_SLOW_DAYS, up to ENRICH_DATE_MAX_ATTEMPTS in all.
ENRICH_SLOW_DAYS = 3
ENRICH_DATE_MAX_ATTEMPTS = 12
# Workday's detail endpoint has the exact startDate, so a row still holding the listing's "Posted N Days Ago"
# estimate is upgraded from the laptop snapshot (free) or one detail call (this many per run; the runner is mostly
# refused on Workday since 2026-12-02, so the laptop loop reads these rows too - see workday_local.detail_targets).
APPROX_UPGRADE_ATS = frozenset({"workday", "yc", "nas_recruitment"})  # rows whose estimate describe() can replace with the page's own date
APPROX_UPGRADE_BUDGET = 40
RECALL_MAX = 150           # --recall queues at most this many never-queued matching roles per run
PRUNE_AFTER_DAYS = 60      # queue.json only ever accumulates (matches() re-runs at intake, never
                           # retroactively against what's already queued), so without a cutoff it
                           # grows forever and the generated docs/index.html gets slow to render.
                           # Measured against the live queue on 2026-09-27: 60 days drops ~26% of
                           # entries and lines up with how job hunting actually works - most listings
                           # either fill or go quiet within 4-8 weeks of the employer's own posted
                           # date, so anything older is unlikely to still be an actively-screening
                           # req. 30 days was too aggressive (cuts ~47%, including postings still in
                           # a normal review cycle); 90+ days barely trims the queue at all.

# Workday's detail-endpoint startDate is not the fixed value it looks like - confirmed live: the
# same unedited posting returned startDate one calendar day apart in two checks made hours apart,
# so it drifts across Workday's own day boundary the same way postedOn's relative text does, just
# with finer granularity. An entry captured right at the boundary can freeze the wrong date forever
# unless it's re-checked once the drift window has passed. REVERIFY_MIN_AGE_DAYS gives Workday's
# clock time to settle before re-checking; REVERIFY_MAX_AGE_DAYS bounds how long a not-yet-reverified
# entry stays eligible, so this never re-fetches the whole queue on every run.
REVERIFY_MIN_AGE_DAYS = 1
REVERIFY_MAX_AGE_DAYS = 3

BLOCK_PATTERNS = [
    # Same-sentence character window (bounded by the next period, like the other patterns
    # below), not a strict word count - a strict {0,3}-word cap missed real phrasing like
    # "do not offer any type of employment-based immigration sponsorship" or "will not provide
    # any assistance ... in support of any other form of immigration sponsorship", both of which
    # put well over 3 words between the negation and "sponsor".
    r"(?:will|would|does|do|can|could|is|are)\s+not\s+[^.]{0,150}?sponsor(?!ed\s+by\s+agenc|\s+new\s+industry)",
    r"\bcannot\s+(?:\w+\s+){0,3}sponsor",
    r"unable\s+to\s+(?:\w+\s+){0,3}sponsor",
    r"\bno\s+(?:work\s+)?(?:visa\s+)?sponsorship",
    r"visa\s+sponsorship\s+(?:is\s+)?not\s+(?:available|offered|provided)",
    r"not\s+(?:available|offered|provided)\s+for[^.]{0,60}sponsorship",
    r"\bsponsorship\s+(?:is\s+|are\s+)?not\s+(?:available|offered|provided)",
    r"\bsponsorship\s+(?:through|by|from|with)\s+[^.]{0,40}?\b(?:is|are)\s+not\s+(?:available|offered|provided)",  # PayPal 2026-11-23: "Visa Sponsorship through PayPal is not available ... now or any time in the future"
    r"\bsponsorship\s+offered\W{0,3}no\b",
    r"\bvisa\s+sponsorship\s*\??\W{0,3}no\b",
    r"(?<!visa )\bsponsorship\s*:\s*no\b(?!\s+(?:longer|restrictions?|required|needed))",  # header field "Sponsorship: No" (Nissan 2026-11-10)
    r"\bwithout\s+(?:current\s+)?(?:or\s+future\s+)?(?:visa\s+)?sponsorship",
    r"sponsor[^.]{0,120}(?:now|currently|current)[^.]{0,20}(?:or|and)\s+in\s+the\s+future",
    r"(?:now|currently|current)[^.]{0,20}(?:or|and)\s+in\s+the\s+future[^.]{0,120}sponsor",
    r"not\s+eligible\s+for[^.]{0,80}(?:h-?1b|employer.sponsored|sponsorship|work\s+visa)",
    r"without\s+the\s+need\s+for[^.]{0,150}(?:sponsor|employer.sponsored|employer\s+support)",
    r"\bITAR\b",
    r"\b(?:active|current)\s+(?:top\s+secret|secret|ts/sci)\b",
    r"must\s+be\s+a\s+u\.?s\.?\s+citizen",
    r"u\.?s\.?\s+citizens?\s+(?:only|required)",
    r"(?:u\.?s\.?\s+citizenship|permanent\s+residen(?:t|cy))\s+(?:is\s+)?required",
    r"requires?\s+permanent\s+(?:work\s+)?authorization\s+to\s+work",
    r"(?:limited|restricted)\s+to\s+(?:persons|people|individuals|candidates|applicants)\s+with\s+(?:an?\s+)?(?:indefinite|unrestricted|permanent)\s+(?:right|authori[sz]ation)\s+to\s+work",
    r"not\s+eligible\s+for[^.]{0,150}\b(?:opt|cpt)\b",
    # "immigration support/assistance" wording that never says "sponsor" (USAA 2026-10-03: "do not apply ...
    # if you will need immigration support (H-1B, TN, STEM OPT)")
    r"(?:do\s+not|don'?t|should\s+not)\s+apply[^.]{0,150}(?:immigration|visa|sponsor|work\s+authorization)",
    r"\bno\s+(?:\w+\s+)?(?:immigration|visa)\s+(?:support|assistance|sponsorship)",
    r"(?:not|unable|cannot|can'?t)\s+(?:\w+\s+){0,4}(?:offer|provide|available|support|assist|extend)[^.]{0,60}(?:immigration|visa)\s+(?:support|assistance|services)",
    r"not\s+eligible\s+for[^.]{0,80}(?:immigration|visa)\s+(?:support|assistance)",
    r"requir\w*\s+(?:\w+\s+){0,3}(?:immigration|visa|employer)\s+(?:support|assistance|sponsorship)[^.]{0,150}(?:not\s+(?:be\s+)?(?:considered|eligible)|ineligible)",
    r"(?:authorized|eligible)\s+to\s+work[^.]{0,80}without[^.]{0,60}(?:sponsor|employer\s+support|visa\s+support|immigration)",
    # 2026-12-02 misses (GM Financial and cached JDs)
    r"unable\s+to\s+(?:provide|offer|consider|support|accommodate)\b[^.]{0,60}?\bsponsorship",
    r"\bnot\s+(?:currently\s+)?offering\s+(?:\w+\s+){0,3}sponsorship",
    r"\bsponsorship(?:\s+(?:and/or|or|and)\s+assistance)?(?:\s*:)?\s+(?:(?:is|are|will)\s+)?not\s+(?:be\s+)?(?:available|offered|provided)",
    r"\bno\s+h-?1-?b\s+(?:visa\s+)?sponsorship\s+(?:(?:is|will\s+be)\s+)?(?:available|offered|provided)",  # CoreWeave 2026-12-02
]
# EnergyHub 2026-12-16: passive wording, "sponsorship of new applicants for employment authorization ... is not available"
BLOCK_PATTERNS.append(r"\bsponsorship\s+of[^.]{0,120}\b(?:employment\s+authori[sz]ation|work\s+(?:visas?|authori[sz]ation)|visas?)[^.]{0,160}\b(?:is|are)\s+(?:not\s+(?:available|offered|provided)|unavailable)")
# CarMax "Sponsorship will not be considered"; BRG "legal right to work in the United States, without company sponsorship"
BLOCK_PATTERNS += [
    r"\bsponsorship\s+(?:will|can|shall|is|are|may)\s*(?:not|n't)\s+(?:be\s+)?(?:being\s+)?(?:considered|accepted)\b",
    r"\bwon['\u2019]t\s+require\s+(?:visa\s+|work\s+|employment\s+)*sponsorship\b",
    r"\bnot\s+require\s+current\s+or\s+future\s+(?:work\s+|visa\s+|employment\s+)*sponsorship\b",
    r"\bwithout\s+(?:the\s+)?(?:need\s+(?:for|of)\s+|requiring\s+)?(?:any\s+)?(?:company|employer|corporate|firm)(?:['\u2019]s)?\s+(?:visa\s+|immigration\s+|work\s+)?sponsorship\b",
]
BLOCK_RES = [re.compile(p, re.I) for p in BLOCK_PATTERNS]

# Wording that rules out OPT/STEM OPT too (citizenship, clearance, permanent work authorization, or an
# explicit OPT/CPT exclusion). Anything else in BLOCK_PATTERNS only refuses employer sponsorship, which
# a candidate on F-1 OPT / STEM OPT does not need, so it classifies as "OPT Only" instead of "Blocked".
HARD_BLOCK_PATTERNS = [
    r"\bbe\s+(?:an?\s+)?EU\s+citizen",
    r"\bITAR\b",
    r"\b(?:active|current)\s+(?:top\s+secret|secret|ts/sci)\b",
    r"must\s+be\s+a\s+u[.\s]{0,2}s[.\s]{0,2}\s*citizen",  # abbreviation periods are already spaces after normalization
    r"u[.\s]{0,2}s[.\s]{0,2}\s*citizens?\s+(?:only|required)",
    r"(?:u[.\s]{0,2}s[.\s]{0,2}\s*citizenship|permanent\s+residen(?:t|cy))\s+(?:is\s+)?required",
    r"requires?\s+permanent\s+(?:work\s+)?authorization\s+to\s+work",
    r"(?:limited|restricted)\s+to\s+(?:persons|people|individuals|candidates|applicants)\s+with\s+(?:an?\s+)?(?:indefinite|unrestricted|permanent)\s+(?:right|authori[sz]ation)\s+to\s+work",
    r"not\s+eligible\s+for[^.]{0,150}\b(?:opt|cpt)\b",
]
_US = r"u[.\s]{0,2}s[.\s]{0,2}"  # "U.S." after abbreviation normalization
HARD_BLOCK_PATTERNS.append(r"employer\s+of\s+record[^.]{0,80}immigration")  # 2026-11-10: also refuses to act for OPT or STEM OPT
HARD_BLOCK_PATTERNS.append(r"cannot\s+support[^.]{0,200}\bstem[-\s]?opt\b")  # UMG: not enrolled in E-Verify in CA/NY
HARD_BLOCK_PATTERNS.append(r"\bonly\b[^.]{0,80}\b" + _US + r"citizens?")  # Kyndryl 2026-11-13: "we can only hire US citizens"
HARD_BLOCK_PATTERNS += [
    r"\b(?:top\s+secret|secret|ts/sci)\s+(?:level\s+)?(?:security\s+)?clearance[^.]{0,60}\b(?:required|must|necessary)",
    r"\b(?:must|required|requires?|need)[^.]{0,60}\b(?:top\s+secret|secret|ts/sci)\s+(?:level\s+)?(?:security\s+)?clearance",
    r"\bactive\s+(?:" + _US + r")?\s*(?:top\s+secret|secret|ts/sci)\b",
    r"\bonly\b[^.]{0,80}\b" + _US + r"\s*persons",
    _US + r"\s*persons?\s+only",
    _US + r"citizens?\s+or\s+(?:lawful\s+)?permanent\s+residents",
    r"requires?\s+" + _US + r"\s*citizenship",
    r"permanent\s+or\s+ongoing\s+work\s+authori[sz]ation",
    # DTFS 2026-10-14: "legally authorized to work permanently in the country of posting"
    r"authori[sz]ed\s+to\s+work\s+(?:\w+\s+){0,3}(?:permanently|indefinitely)",
    r"permanently\s+authori[sz]ed\s+to\s+work",
    r"authori[sz]ed\s+to\s+work[^.]{0,60}\bon\s+a\s+permanent\s+basis",
    r"\b(?:must|required|need)[^.]{0,60}\b(?:permanent|indefinite|unrestricted)\s+(?:right\s+to\s+work|(?:work\s+)?authori[sz]ation)",
    r"\b(?:cpt|opt)\b[^.]{0,40}\b(?:are|is)\s+restricted",
    r"(?:not|n't)\s+[^.]{0,80}?\bparticipate\s+in[^.]{0,30}\b(?:opt|cpt)\b",  # PNC 2026-10-17
    r"\bmust\s+be\s+(?:legally\s+)?(?:authori[sz]ed|eligible)\s+to\s+work\s+for\s+any\s+employer\b",  # Maersk 2026-12-02: unrestricted work authorization
]
HARD_BLOCK_PATTERNS += [  # export control: only a U.S. person can hold the role (Relativity Space 2026-12-10)
    r"\binternational\s+traffic\s+in\s+arms\b",
    r"\bexport[\s-]+control[^.]{0,120}?\bby\s+being\s+(?:an?\s+)?" + _US + r"\s*citizen",  # Amazon 2026-12-19
    r"\bmust\s+(?:\w+\s+){0,3}be\s+(?:an?\s+)?\W?" + _US + r"\s*persons?\b",
]
HARD_BLOCK_RES = [re.compile(p, re.I) for p in HARD_BLOCK_PATTERNS]
_OPT_WORD_RE = re.compile(r"\b(?:opt|cpt|f-?1)\b", re.I)  # bare "stem" is a degree field, not an OPT mention
# "won't sign OPT/CPT paperwork" (JPMorgan, Mizuho) is a corner case kept as OPT Only; a bare OPT exclusion list blocks.
_SIGNOFF_RE = re.compile(r"documentation|\bsign(?:ing)?\b|execution of|execute (?:any|the)|administrative assistance|any assistance", re.I)
_STEM_OPT_WELCOME_RE = re.compile(r"\b(?:welcome|accepts?|accepted|open\s+to|eligible\s+to\s+apply|(?:can|may)\s+apply)\b", re.I)
OPT_WINDOW_CHARS = 400 # an OPT/STEM/F-1 mention this close to a no-sponsorship phrase is read as an OPT exclusion

# 2026-11-22 (Yazad): explicit offers of sponsorship classify as Allowed; checked only after every block pattern missed.
ALLOW_PATTERNS = [
    # "support" and "assistance" count only with a visa word: "Relocation assistance is available" is not an offer (2026-12-19)
    r"\b(?:(?:visa|immigration|work\s+visa|employment[- ]based|h-?1b)\s+(?:sponsorship|support|assistance)|sponsorship)(?:\s+(?:support|assistance))?\s+(?:is|are|may\s+be|might\s+be|can\s+be|could\s+be|will\s+be)\s+(?:available|offered|provided)\b",
    r"\b(?:we|company|firm|employer|bank)\s+(?:will|do|does|can|may|could|might)?\s*(?:offer|provide|sponsor)s?\s+(?:visa|h-?1b|immigration|work\s+visa|employment\s+visa|employment[- ]based)",
    r"\bvisa\s+sponsorship\s+(?:available|offered|provided)\b",
]
# Capital One 2026-12-19: "Capital One will consider sponsoring a new qualified applicant for employment authorization
# for this position" is how its sponsoring roles say so (its careers FAQ: roles without the line do not sponsor).
ALLOW_PATTERNS.append(r"\bwill\s+consider\s+sponsor(?:ing|ship)\b")
ALLOW_RES = [re.compile(p, re.I) for p in ALLOW_PATTERNS]
_ALLOW_NEGATED_RE = re.compile(r"\b(?:not|no|never|cannot|can't|won't|unable|without|neither|nor)\b|n't\b", re.I)

# Abbreviations whose internal periods break the "[^.]{0,N}" same-sentence
# windows above (a period-based window can't span "U.S." without this) -
# normalized out of the text before matching, in classify_sponsorship() only.
_ABBREV_RE = re.compile(r"\bU\.S\.(?:A\.)?|\bU\.K\.", re.I)  # no trailing \b: it never matches before a space


def _normalize_abbreviations(text):
    """Replaces each abbreviation's internal periods with spaces (never removes
    characters), so match offsets into the ORIGINAL text still line up - lets
    classify_sponsorship() slice the evidence excerpt straight out of `text`."""
    return _ABBREV_RE.sub(lambda m: m.group(0).replace(".", " "), text)


# ---------------------------------------------------------------- http / text

TITLE_TERMS = []  # filters.title_include, set from config at startup; every search-based fetcher queries these same terms


def _terms(c):
    """Search terms for a search-capable fetcher. A company whose config has `"search": true` is searched with the
    one global title list (filters.title_include), so every site is queried for every title the user asked for; the
    per-company lists that config.json used to carry were never read (removed 2026-12-19). No `search` key means
    the fetcher pulls the whole board. A list is still honoured when no title list is loaded (tests)."""
    if c.get("_terms"):  # a chunk handed down by _parallel_terms
        return list(c["_terms"])
    if c.get("search") is True and not TITLE_TERMS:  # a tool that fetches a board without the scout's startup
        _load_title_terms(load_json(HOME / "config.json", {}))
    if c.get("search") and TITLE_TERMS:
        extra = [t for t in c.get("title_also") or [] if t not in TITLE_TERMS]
        return list(TITLE_TERMS) + extra  # a board's own title_also codes are searched there too
    return c["search"] if isinstance(c.get("search"), (list, str)) and c["search"] else [""]


def _pool_map(fn, items, workers):
    """fn over items side by side, results in item order (pages are independent once the page offsets are known)."""
    items = list(items)
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=max(1, min(int(workers), len(items)))) as pool:
        return list(pool.map(fn, items))


def _parallel_terms(fetch=None, board=None, default_workers=3):
    """Runs a term-by-term fetcher over round-robin chunks of the title list in parallel threads and merges the rows
    (first id wins, complete only if every chunk was). 78 sequential searches took 8 to 15 minutes on Deloitte, HSBC
    and KPMG; config `term_workers` sets the thread count (default 3 above 20 terms, 1 otherwise).
    `board(c)` is an optional whole-board reader tried first when there are several terms: it returns (rows, complete)
    when the board fits under config `full_board_max` (default 1900), or None to fall back to the term search. A
    board read in a few parallel pages is far cheaper than 78 searches and returns a superset, so the title list is
    then applied only by the page filter (same trade as workday())."""
    if fetch is None:
        return lambda f: _parallel_terms(f, board, default_workers)

    def wrapped(c):
        terms = _terms(c)
        if board and len(terms) > 1 and terms != [""]:
            try:
                got = board(c)
            except Exception:  # noqa: BLE001  probe failed: fall back to the term search
                got = None
            if got is not None:
                return got
        workers = max(1, min(int(c.get("term_workers", default_workers if len(terms) > 20 else 1)), len(terms)))
        if workers == 1 or terms == [""]:
            return fetch(c)
        chunks = [terms[i::workers] for i in range(workers)]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(lambda ch: fetch(dict(c, _terms=ch)), chunks))
        out, seen, complete = [], set(), True
        for rows, ok in results:
            for j in rows:
                if j["id"] not in seen:
                    seen.add(j["id"])
                    out.append(j)
            complete = complete and ok
        return out, complete
    wrapped.__name__, wrapped.__doc__ = fetch.__name__, fetch.__doc__
    return wrapped


def _load_title_terms(cfg):
    global TITLE_TERMS
    TITLE_TERMS = [t for t in dict.fromkeys((cfg.get("filters") or {}).get("title_include", [])) if t]



class _RateGate:
    """Paces one host family's requests inside this process: starts at most `per_second` requests a second, and a
    429 pauses every thread for the backoff, not only the thread that got it. Without this, 4 Workday boards each
    paging 12 at once sent up to 48 requests in a burst from one runner IP; the 429s that followed put every thread
    into its own exponential backoff while the rest kept firing, and 475 of 477 Workday boards ran out the 720s shard
    budget or failed on 429 (run 46935348505)."""

    def __init__(self, per_second):
        self.lock = threading.Lock()
        self.next_at = 0.0  # monotonic time the next request may start
        self.set_rate(per_second)

    def set_rate(self, per_second):
        self.interval = 1.0 / float(per_second) if per_second and float(per_second) > 0 else 0.0

    def wait(self):
        with self.lock:
            now = time.monotonic()
            start = max(now, self.next_at)
            self.next_at = start + self.interval
        if start > now:
            time.sleep(start - now)

    def pause(self, seconds):
        """Holds back every later request until `seconds` from now (a 429's Retry-After or backoff)."""
        with self.lock:
            self.next_at = max(self.next_at, time.monotonic() + seconds)


WORKDAY_REQUESTS_PER_SECOND = 2.0  # per process (one shard runner); config "workday_requests_per_second" overrides
_WORKDAY_GATE = _RateGate(WORKDAY_REQUESTS_PER_SECOND)


def _load_rate_limits(cfg):
    _WORKDAY_GATE.set_rate((cfg or {}).get("workday_requests_per_second", WORKDAY_REQUESTS_PER_SECOND))


def _gate_for(url):
    """The shared gate for a URL's host family, or None. Workday's CXS API is the one that rate-limits per IP
    across tenants."""
    return _WORKDAY_GATE if "/wday/cxs/" in url else None


BOT_CHALLENGE = "bot challenge, host skipped for this run"
_CHALLENGED = {}  # _challenge_key(url) -> status of the challenge reply


def _challenge_key(url):
    """The host, plus the tenant on Workday's CXS API because *.myworkdaysite.com hosts are shared."""
    parts = urllib.parse.urlsplit(url)
    path = parts.path.split("/")
    tenant = path[3] if path[1:3] == ["wday", "cxs"] and len(path) > 3 else ""
    return f"{parts.netloc}/{tenant}"


def clear_challenged(keep=()):
    """The laptop loop runs for hours, so each board visit asks again; `keep` names gateway families that stay skipped."""
    _CHALLENGED.clear()
    for family in [f for f in _GATEWAY_FAILED if f not in keep]:
        del _GATEWAY_FAILED[family]


# iCIMS answered every GitHub runner request with HTTP 504 from 2026-12-17 (133 boards), and its Jibe career sites failed
# the same day. Each board spent its 4 retries with backoff, which pushed 15 of 20 shards to the time budget and failed
# about 26 other boards a run. A family whose requests keep ending in gateway errors is skipped for the rest of the run
# once GATEWAY_BREAK_BOARDS of its hosts have failed; the first failure already drops the retries for that family.
GATEWAY_CODES = (502, 503, 504, 522, 524)
GATEWAY_FAMILY_ATS = frozenset({"icims", "jibe"})  # ATS types whose hosts sit behind one vendor's front end
GATEWAY_BREAK_BOARDS = 2
MAX_RETRY_AFTER = 60  # a longer Retry-After (maintenance pages send 3600) fails the request instead of sleeping
GATEWAY_SKIPPED = "gateway errors on {n} of this vendor's boards, skipped for this run"
_GATEWAY_FAILED = {}  # family -> set of hosts whose request ended in a gateway error or timeout after its retries
_FETCH_CTX = threading.local()  # .ats of the board this thread is fetching


def _gateway_family(url):
    """'icims' for any *.icims.com host, else the ATS of the board this thread is fetching when it is one of
    GATEWAY_FAMILY_ATS (Jibe sites run on each employer's own domain); None otherwise."""
    host = urllib.parse.urlsplit(url).netloc.lower()
    if host == "icims.com" or host.endswith(".icims.com"):
        return "icims"
    ats = getattr(_FETCH_CTX, "ats", None)
    return ats if ats in GATEWAY_FAMILY_ATS else None


def _note_gateway_failure(family, url):
    if family:
        _GATEWAY_FAILED.setdefault(family, set()).add(urllib.parse.urlsplit(url).netloc.lower())


GATEWAY_DOWN_SHARE = 0.8  # a family whose boards mostly ended in gateway errors last run starts the next run with no retries
GATEWAY_DOWN_MIN_BOARDS = 3
_GATEWAY_LAST_RUN = "(down in the last run)"  # stands in for a failed host, so one real failure trips the family


def _gateway_error(err):
    e = str(err or "")
    return ("Gateway" in e or "gateway errors on" in e or "timed out" in e
            or any(f"HTTP Error {c}" in e for c in GATEWAY_CODES))


def update_gateway_down(shards_dir, companies, path=None, today=None):
    """Records in data/gateway_down.json each family (iCIMS, Jibe) whose boards this run mostly ended in gateway errors
    or timeouts, read from the runner's own shard files (rows the laptop filled have secs None and are left out). The
    breaker above is per shard process and its boards start at once, so with one or two such boards per shard it never
    tripped and each spent about 9 minutes on retries: 30 Jibe boards cost 13,657 s on 2026-12-19. A family recorded
    here starts the next run's shards already half tripped (seed_gateway_down)."""
    path = Path(path or HOME / "gateway_down.json")
    today = today or date.today().isoformat()
    ats = {c["name"]: c.get("ats") for c in companies}
    tried, failed = {}, {}
    for p in sorted(Path(shards_dir).glob("*.json")):
        if p.name == "workday_local.json":
            continue
        for name, row in json.loads(p.read_text(encoding="utf-8")).items():
            fam = ats.get(name)
            if fam not in GATEWAY_FAMILY_ATS or row.get("err") == ROTATION_SKIP_ERROR or row.get("secs") is None:
                continue
            tried[fam] = tried.get(fam, 0) + 1
            if _gateway_error(row.get("err")):
                failed[fam] = failed.get(fam, 0) + 1
    old = load_json(path, {})
    out = {}
    for fam in sorted(GATEWAY_FAMILY_ATS):
        n, bad = tried.get(fam, 0), failed.get(fam, 0)
        if n >= GATEWAY_DOWN_MIN_BOARDS and bad / n >= GATEWAY_DOWN_SHARE:
            out[fam] = dict(since=(old.get(fam) or {}).get("since", today), failed=bad, of=n)
    atomic_json.write(str(path), out)
    return out


def seed_gateway_down(path=None):
    """Starts this process with each family that was down last run marked as failed once: its requests get no retries,
    and the first real gateway failure skips the family's other boards. A family that answers again runs normally,
    only without retries, and the next scout clears it."""
    down = load_json(Path(path or HOME / "gateway_down.json"), {})
    for fam in down:
        if fam in GATEWAY_FAMILY_ATS:
            _GATEWAY_FAILED.setdefault(fam, set()).add(_GATEWAY_LAST_RUN)
    return sorted(f for f in down if f in GATEWAY_FAMILY_ATS)


def _gateway_down(family):
    return bool(family) and len(_GATEWAY_FAILED.get(family, ())) >= GATEWAY_BREAK_BOARDS


def http(url, data=None, headers=None, timeout=20, raw=False, opener=None):
    h = dict(UA)
    body = None
    if data is not None and not raw:
        body = json.dumps(data).encode()
        h["Content-Type"] = "application/json"
    elif raw:
        body = data
    if headers:
        h.update(headers)
    gate = _gate_for(url)
    if gate:
        h.setdefault("Accept-Language", "en-US")  # bare "en" gets HTTP 500 from some tenants (Truist, Regions)
    req = urllib.request.Request(url, data=body, headers=h)
    key = _challenge_key(url)
    family = _gateway_family(url)
    retries = 0 if family in _GATEWAY_FAILED else RETRY_429_MAX  # one board's exhausted retries are enough proof
    for attempt in range(retries + 1):
        if key in _CHALLENGED:  # same status as the challenge, so callers still read it as unread, never as gone
            raise urllib.error.HTTPError(url, _CHALLENGED[key], BOT_CHALLENGE, {}, None)
        if _gateway_down(family):  # an error, never an empty board, so nothing is closed
            hosts = _GATEWAY_FAILED[family]
            why = GATEWAY_SKIPPED.format(n=len(hosts - {_GATEWAY_LAST_RUN}))
            raise urllib.error.HTTPError(url, 504, why + (" (also down last run)" if _GATEWAY_LAST_RUN in hosts else ""), {}, None)
        if gate:
            gate.wait()
        try:
            with (opener.open if opener else urllib.request.urlopen)(req, timeout=timeout) as r:
                payload = r.read()
            break
        except urllib.error.HTTPError as e:
            if e.headers and e.headers.get("cf-mitigated") == "challenge":  # retrying a bot check never passes it
                _CHALLENGED[key] = e.code
                e.msg = f"{e.msg} ({BOT_CHALLENGE})"
                if gate:
                    gate.pause(0)  # no wait; workday_local.py counts refusals here
                raise
            try:
                delay = float(e.headers.get("Retry-After"))
            except (TypeError, ValueError, AttributeError):
                delay = 2 ** (attempt + 1)
            too_long = delay > MAX_RETRY_AFTER
            if e.code in GATEWAY_CODES and (attempt == retries or too_long):
                _note_gateway_failure(family, url)
            if gate and e.code == 429:
                if attempt < retries:
                    gate.pause(min(delay, MAX_RETRY_AFTER))  # every thread on this host family backs off, not just this one
            if e.code not in (429,) + GATEWAY_CODES or attempt == retries or too_long:
                raise
            time.sleep(delay + random.random())
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            if attempt == retries:  # connection resets mid-pagination must not lose a whole deep fetch
                _note_gateway_failure(family, url)
                raise
            time.sleep(2 ** (attempt + 1) + random.random())
    return payload if raw else json.loads(payload)


def post_following(url, data, timeout=20, headers=None, hops=3):
    """http() for a POST whose endpoint has moved: urllib follows 307/308 only for GET and raises them for a POST, so
    the same body is sent again to the new https address (Natixis answered 308 from 2026-12-17)."""
    for _ in range(hops):
        try:
            return http(url, data=data, timeout=timeout, headers=headers)
        except urllib.error.HTTPError as e:
            target = _post_redirect(url, data, e)
            if not target:
                raise
            print(f"! POST to {url} moved ({e.code}) to {target}; update the board's config", file=sys.stderr)
            url = target
    return http(url, data=data, timeout=timeout, headers=headers)


def _post_redirect(url, body, err):
    """The https address a 307/308 answer to a POST points to, or None: urllib raises these instead of following them,
    because only these two codes promise the same method and body at the new address."""
    if body is None or err.code not in (307, 308) or not err.headers:
        return None
    loc = err.headers.get("Location")
    target = urllib.parse.urljoin(url, loc) if loc else ""
    return target if target.startswith("https://") and target != url else None


_PAY_UNITS = {"year": "per year", "hour": "per hour", "month": "per month", "week": "per week"}


def _pay_text(currency, lo, hi, unit="year"):
    """Structured pay (ATS API field, JSON-LD baseSalary) as a sentence classify_salary reads like any other
    posted range: " Compensation: USD 150,000 - 225,000 per year." Empty when the figures are missing/zero
    (several boards publish 0/0 placeholders), the currency is unknown, or the unit isn't a plain pay period."""
    unit = (unit or "year").lower()
    unit = next((u for u in _PAY_UNITS if u in unit), None)
    try:
        lo, hi = float(lo or 0), float(hi or 0)
    except (TypeError, ValueError):
        return ""
    if not unit or not re.fullmatch(r"[A-Za-z]{3}", currency or "") or max(lo, hi) <= 0:
        return ""
    lo, hi = (min(lo, hi) or max(lo, hi)), max(lo, hi)
    fmt = lambda x: f"{x:,.2f}".rstrip("0").rstrip(".") if unit == "hour" else f"{x:,.0f}"  # noqa: E731
    span = fmt(lo) if lo == hi else f"{fmt(lo)} - {fmt(hi)}"
    return f" Compensation: {currency.upper()} {span} {_PAY_UNITS[unit]}."


def _jsonld_pay(raw):
    """Pay text from schema.org JobPosting baseSalary (MonetaryAmount with QuantitativeValue min/max/unitText)
    in any JSON-LD block of an HTML page; "" when the page carries none."""
    out = ""
    for m in re.finditer(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', raw or "", re.S):
        try:
            data = json.loads(m.group(1))
        except ValueError:
            continue
        stack = [data]
        while stack:
            o = stack.pop()
            if isinstance(o, list):
                stack.extend(o)
            elif isinstance(o, dict):
                stack.extend(v for v in (o.get("@graph"),) if v)
                sal = o.get("baseSalary")
                if isinstance(sal, dict):
                    val = sal.get("value") if isinstance(sal.get("value"), dict) else sal
                    lo = val.get("minValue") or val.get("value")
                    hi = val.get("maxValue") or val.get("value")
                    out += _pay_text(sal.get("currency") or val.get("currency"), lo, hi, val.get("unitText"))
    return out


def iso_date(text, ref_year=None):
    """ISO YYYY-MM-DD from an ISO prefix or 'Nov 19, 2026' / 'November 19, 2026' / 'MM/DD/YYYY'; '' when unparseable.
    ref_year completes a year cut off by an old [:10] slice ('Nov 19, 20'). The page and sorts need ISO or the row ranks wrong."""
    s = str(text or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    if ref_year and re.match(r"^[A-Za-z]{3,9} \d{1,2}, \d{2}$", s):
        s = s[:-2] + str(ref_year)
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    return ""


def sane_posted(value):
    """A posting date after tomorrow is an end date or a parse slip, never a posting date, so it is left blank."""
    return value if not value or value[:10] <= (date.today() + timedelta(days=1)).isoformat() else ""


def _drop_future_dates(queue):
    n = 0
    for e in queue:
        if e.get("posted") and not sane_posted(e["posted"]):
            e["posted"], e["posted_source"] = "", ""
            n += 1
    if n:
        print(f"dates: cleared {n} posted dates that were in the future")
    return n


def strip_html(text):
    text = html.unescape(text or "")
    text = html.unescape(text)  # Greenhouse double-escapes
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


# ------------------------------------------------------------------- fetchers

def greenhouse(c):
    d = http(f"https://boards-api.greenhouse.io/v1/boards/{c['slug']}/jobs")
    jobs = [dict(id=str(j["id"]), title=j["title"], location=(j.get("location") or {}).get("name", ""),
                 url=j["absolute_url"], posted=(j.get("first_published") or "")[:10],
                 closes=(j.get("application_deadline") or "")[:10]) for j in d.get("jobs", [])]
    if not jobs:
        # Trumid and Sound Point read empty every run since Nov 12 while this same URL lists 6 and 1 jobs when read
        # from elsewhere; logging the API's own total shows whether the runner gets an empty board or a short answer.
        print(f"! {c['name']} (greenhouse {c['slug']}): 0 jobs returned, API total {(d.get('meta') or {}).get('total')}",
              file=sys.stderr)
    return jobs, True  # single uncapped call: always the full board


def lever(c):
    host = "api.eu.lever.co" if c.get("region") == "eu" else "api.lever.co"
    d = http(f"https://{host}/v0/postings/{c['slug']}?mode=json")
    out = []
    for j in d:
        if c.get("team") and (j.get("categories") or {}).get("team") != c["team"]:
            continue
        desc = j.get("descriptionPlain") or strip_html(j.get("description", ""))
        for lst in j.get("lists") or []:
            desc += " " + (lst.get("text") or "") + " " + strip_html(lst.get("content", ""))
        desc += " " + (j.get("additionalPlain") or "")
        sr = j.get("salaryRange") or {}  # structured pay, only populated when the poster filled it in
        desc += _pay_text(sr.get("currency"), sr.get("min"), sr.get("max"), (sr.get("interval") or "").replace("per-", ""))
        posted = ""
        ms = j.get("createdAt")
        if isinstance(ms, (int, float)):
            # createdAt is an absolute UTC timestamp - must convert with an explicit UTC tz, not
            # date.fromtimestamp()'s local-machine tz, or the same posting gets a different date
            # depending on whether this ran on the UTC GitHub Actions cron or a local US-Eastern
            # run (confirmed: a controlled 2026-09-26T02:00 UTC timestamp came out as 09-25 local)
            posted = datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date().isoformat()
        out.append(dict(id=j["id"], title=j["text"], location=(j.get("categories") or {}).get("location", "") or "",
                        url=j["hostedUrl"], desc=desc, posted=posted))
    return out, True  # single uncapped call: always the full board


def workable(c):
    """Workable public v3 listing; POST nextPage back as token to read the whole board."""
    out, seen, tokens = [], set(), set()
    body = {"query": "", "location": [], "department": [], "worktype": [], "remote": []}
    for _ in range(int(c.get("max_pages", 40))):
        d = http(f"https://apply.workable.com/api/v3/accounts/{c['slug']}/jobs", data=body)
        for j in d["results"]:
            jid = j["shortcode"]
            if jid in seen:
                continue
            seen.add(jid)
            loc = j.get("location") or {}
            location = ", ".join(x for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x)
            if j.get("remote"):
                location += " | Remote" if location else "Remote"
            out.append(dict(id=jid, title=j["title"].strip(), location=location,
                            url=f"https://apply.workable.com/{c['slug']}/j/{jid}/",
                            posted=(j.get("published") or "")[:10]))
        token = d.get("nextPage")
        if not token:
            return out, len(seen) >= int(d.get("total", len(seen)))
        if not d["results"] or token in tokens:
            return out, False
        tokens.add(token)
        body = dict(body, token=token)
    return out, False


def _jobposting(raw):
    """Read a JobPosting object, including JSON-LD lists and graphs."""
    for m in re.finditer(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', raw, re.S | re.I):
        try:
            data = json.loads(m.group(1))
        except ValueError:
            continue
        rows = data if isinstance(data, list) else [data]
        for row in rows:
            if not isinstance(row, dict):
                continue
            for item in [row] + (row.get("@graph") or []):
                if isinstance(item, dict) and "JobPosting" in (item.get("@type") or []):
                    return item
    return {}


def _posting_location(j):
    """Keep every advertised location in a schema.org posting."""
    locations = j.get("jobLocation") or []
    locations = locations if isinstance(locations, list) else [locations]
    out = []
    for loc in locations:
        address = loc.get("address") or {}
        if isinstance(address, str):
            out.append(address)
            continue
        country = address.get("addressCountry") or ""
        if isinstance(country, dict):
            country = country.get("name") or ""
        out.append(", ".join(x for x in (address.get("addressLocality"), address.get("addressRegion"), country) if x))
    if j.get("jobLocationType") == "TELECOMMUTE":
        out.append("Remote")
    return "; ".join(x for x in out if x)


def _public_job_detail(url):
    """Keep visible job text when a hosted page has no JSON-LD description."""
    raw = http(url, raw=True, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
    j = _jobposting(raw)
    text = j.get("description") or re.sub(r'(?is)<(script|style|form|nav|header|footer)\b.*?</\1>', " ", raw)
    return raw, j, strip_html(text)[:30000]


def jazzhr(c):
    """JazzHR hosted HTML listing and per-job JSON-LD; missing dates stay blank."""
    base = f"https://{c['host']}"
    raw = http(base, raw=True, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
    out, seen = [], set()
    for m in re.finditer(r'<a\b[^>]*href=[\'\"]([^\'\"]*/apply/([^/\'\"?]+)/[^\'\"]*)[\'\"][^>]*>(.*?)</a>', raw, re.S | re.I):
        jid = m.group(2)
        if jid in seen:
            continue
        seen.add(jid)
        url = urllib.parse.urljoin(base, html.unescape(m.group(1)))
        detail, j, desc = _public_job_detail(url)
        location = _posting_location(j)
        if not location:
            loc = re.search(r'<span[^>]*class=[\'\"][^\'\"]*\bfa-map-marker\b[^\'\"]*[\'\"][^>]*>.*?</span>\s*(.*?)</li>', detail, re.S | re.I)
            location = strip_html(loc.group(1)) if loc else ""
        out.append(dict(id=jid, title=strip_html(j.get("title") or m.group(3)), location=location,
                        url=url, posted=_page_date(detail), desc=desc))
    return out, bool(seen) or "Current Openings" in raw


def _nas_posted(raw):
    """Posting date (YYYY-MM-DD) of a NAS Recruitment job page: its "PostedDateJson" field, else the JSON-LD
    datePosted, both written M/D/YYYY ("11/5/2026"). Verified 2026-12-13 on careers.osaic.com detail pages."""
    for key in ("PostedDateJson", "datePosted"):
        m = re.search(r'"%s"\s*:\s*"([^"]+)"' % key, raw)
        v = m.group(1).strip() if m else ""
        if re.match(r"\d{4}-\d\d-\d\d", v):
            return v[:10]
        try:
            return datetime.strptime(v, "%m/%d/%Y").date().isoformat()
        except ValueError:
            continue
    return ""


def nas_recruitment(c):
    """NAS job sitemap supplies URLs and lastmod; detail pages supply title and location."""
    base = f"https://{c['host']}"
    root = ET.fromstring(http(f"{base}/jobs-site.xml", raw=True))
    if root.tag.rsplit("}", 1)[-1] != "urlset":
        raise ValueError("NAS jobs-site.xml must be a urlset")
    out, seen = [], set()
    for row in root.findall("{*}url"):
        url = (row.findtext("{*}loc") or "").strip()
        if "/search/jobdetails/" not in url:
            continue
        jid = urllib.parse.urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
        if jid in seen:
            continue
        seen.add(jid)
        raw, j, desc = _public_job_detail(url)
        title = re.search(r'<h1\b[^>]*>(.*?)</h1>', raw, re.S | re.I)
        title = j.get("title") or (strip_html(title.group(1)) if title else "")
        if not title:
            raise ValueError(f"NAS job title missing: {url}")
        location = _posting_location(j)
        if not location:
            loc = re.search(r'<li\b[^>]*>\s*(?:<(?:strong|b|span)\b[^>]*>\s*)?Location:\s*(?:</(?:strong|b|span)>)?(.*?)</li>', raw, re.S | re.I)
            location = strip_html(loc.group(1)) if loc else ""
        location = "; ".join(dict.fromkeys(p.strip() for p in location.split('">') if p.strip()))  # Osaic repeats the address after a stray ">
        posted = _nas_posted(raw)  # the page's own posted date; the sitemap lastmod is only a fallback estimate
        lastmod = (row.findtext("{*}lastmod") or "").strip()[:10]
        out.append(dict(id=jid, title=title.strip(), location=location, url=url,
                        posted=posted or lastmod, posted_source="exact" if posted else ("approx" if lastmod else ""),
                        desc=desc))
    return out, True


def _hosted_job_list(base, pattern):
    """Read hosted job links and their JSON-LD without treating unknown pages as empty boards."""
    raw = http(base, raw=True, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
    out, seen = [], set()
    for m in re.finditer(r'<a\b[^>]*href=[\'\"]([^\'\"]+)[\'\"][^>]*>(.*?)</a>', raw, re.S | re.I):
        url = urllib.parse.urljoin(base, html.unescape(m.group(1)))
        parts = urllib.parse.urlsplit(url)
        match = re.fullmatch(pattern, parts.path)
        if parts.netloc != urllib.parse.urlsplit(base).netloc or not match:
            continue
        jid = match.group(1)
        if jid in seen:
            continue
        seen.add(jid)
        url = urllib.parse.urlunsplit(parts._replace(query="", fragment=""))
        detail, j, desc = _public_job_detail(url)
        title = j.get("title") or ""
        if not title:
            heading = re.search(r'<h1\b[^>]*>(.*?)</h1>', detail, re.S | re.I)
            title = strip_html(heading.group(1)) if heading else strip_html(m.group(2))
        if not title:
            raise ValueError(f"Hosted job title missing: {url}")
        out.append(dict(id=jid, title=strip_html(title), location=_posting_location(j),
                        url=url, posted=_page_date(detail), desc=desc))
    text = strip_html(raw)
    count = re.search(r'\b(\d+)\s+(?:jobs|open positions)\b', text, re.I)
    complete = len(seen) == int(count.group(1)) if count else bool(seen)
    if not seen and re.search(r'\b(?:no (?:open positions|job openings|jobs)|0 jobs)\b', text, re.I):
        complete = True
    if re.search(r'\brel\s*=\s*[\'\"][^\'\"]*\bnext\b', raw, re.I):
        complete = False
    return out, complete


def _teamtailor_rss(c):
    """Read RSS pages of 100 jobs; a repeated page or page ceiling is incomplete."""
    base = f"https://{c['host']}"
    out, seen = [], set()
    for page in range(int(c.get("max_pages", 40))):
        suffix = f"?offset={page * 100}" if page else ""
        root = ET.fromstring(http(f"{base}/jobs.rss{suffix}", raw=True,
                                  headers={"Accept": "application/rss+xml, application/xml, */*"}))
        channel = root.find("{*}channel")
        if root.tag.rsplit("}", 1)[-1] != "rss" or channel is None:
            raise ValueError("Teamtailor jobs.rss must contain an RSS channel")
        rows, before = channel.findall("{*}item"), len(seen)
        for row in rows:
            url = urllib.parse.urljoin(base, (row.findtext("{*}link") or "").strip())
            match = re.fullmatch(r'/jobs/(\d+)(?:-[^/]+)?/?', urllib.parse.urlsplit(url).path)
            title = strip_html(row.findtext("{*}title") or "")
            if not match or not title:
                raise ValueError("Teamtailor RSS item missing a job link or title")
            jid = match.group(1)
            if jid in seen:
                continue
            seen.add(jid)
            posted = ""
            try:
                posted = parsedate_to_datetime(row.findtext("{*}pubDate") or "").date().isoformat()
            except (TypeError, ValueError, OverflowError):
                pass
            locations = [strip_html(" ".join(loc.itertext())) for loc in row.findall(".//{*}location")]
            remote = row.findtext("{*}remote_status") or row.findtext("{*}remote-status") or ""
            if remote.lower() in ("remote", "fully", "fully_remote", "fully-remote", "hybrid"):
                locations.append("Hybrid" if remote.lower() == "hybrid" else "Remote")
            out.append(dict(id=jid, title=title, location="; ".join(dict.fromkeys(x for x in locations if x)),
                            url=url, posted=posted, desc=strip_html(row.findtext("{*}description") or "")[:30000]))
        if len(rows) < 100:
            return out, True
        if len(seen) == before:
            return out, False
    return out, False


def teamtailor(c):
    """Prefer the public RSS feed; use hosted job pages when the feed is unavailable."""
    try:
        return _teamtailor_rss(c)
    except urllib.error.HTTPError as exc:
        if exc.code not in (404, 410):
            raise
    except (ET.ParseError, ValueError):
        pass
    return _hosted_job_list(f"https://{c['host']}/jobs", r'/jobs/(\d+)(?:-[^/]+)?/?')


def _comeet_credentials(raw):
    """Read inline widget settings, data attributes, or an embedded careers API URL."""
    raw = html.unescape(raw).replace(r'\/', '/').replace(r'\"', '"')
    uid = re.search(r'(?:\b(?:data-)?company[-_]?uid\b|\bcomeetvar\s*\.\s*company\b|\buid\b)[\'\"]?\s*[:=]\s*[\'\"]([^\'\"]+)', raw, re.I)
    token = re.search(r'\b(?:data-)?(?:company[-_]?)?token\b[\'\"]?\s*[:=]\s*[\'\"]([^\'\"]+)', raw, re.I)
    endpoint = re.search(r'/careers-api/2\.0/company/([^/\s\'\"]+)/positions\?([^\s\'\"<>]+)', raw)
    query = urllib.parse.parse_qs(endpoint.group(2)) if endpoint else {}
    return (uid.group(1) if uid else endpoint.group(1) if endpoint else "",
            token.group(1) if token else (query.get("token") or [""])[0])


def _comeet_embedded(raw):
    """Some careers pages inline the whole position list as comeet_data (no API token); None if absent."""
    marker = '"comeet_data":'
    i = raw.find(marker)
    if i < 0:
        return None
    try:
        data = json.JSONDecoder().raw_decode(raw[i + len(marker):])[0]
        groups = list((data.get("departments") or {}).values())
    except (ValueError, AttributeError):
        return None
    out, seen = [], set()
    for group in groups:
        for j in group:
            jid = str(j.get("uid") or "")
            if not jid or jid in seen or not j.get("name"):
                continue
            seen.add(jid)
            location = ", ".join(x for x in (j.get("city"), j.get("location_name")) if x)
            out.append(dict(id=jid, title=j["name"].strip(), location=location, url=j.get("url_active_page") or "",
                            desc="", posted="", posted_source=""))
    return out


def _comeet_url(j, jid):
    """The posting's own page. Some sites give every location variant (uid "B2.670-00.609") the first one's address."""
    url = j.get("url_active_page") or j["url_comeet_hosted_page"]
    base = jid.split("-")[0]
    page = url.split("#")[0].split("?")[0].rstrip("/")  # "#apply" and "?job=<base>" name the first location too
    return page[:-len(base)] + jid if "-" in jid and page.endswith("/" + base) else url


def comeet(c):
    """Discover public widget credentials and read the complete Careers API position list."""
    uid, token = c.get("uid"), c.get("token")
    if not uid or not token:
        raw = http(c["host"], raw=True, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
        found_uid, found_token = _comeet_credentials(raw)
        uid, token = uid or found_uid, token or found_token
        if not uid or not token:
            embedded = _comeet_embedded(raw)
            if embedded is not None:
                return embedded, True
    if not uid or not token:
        raise ValueError("Comeet company uid or token missing; set explicit uid/token in config")
    query = urllib.parse.urlencode({"token": token, "details": "true"})
    rows = http(f"https://www.comeet.co/careers-api/2.0/company/{urllib.parse.quote(uid, safe='')}/positions?{query}", timeout=60)
    if not isinstance(rows, list):
        raise ValueError("Comeet positions must be a list")
    out, seen = [], set()
    for j in rows:
        jid = str(j["uid"])
        if jid in seen:
            continue
        seen.add(jid)
        loc = j.get("location") or {}
        location = loc
        if isinstance(loc, dict):
            location = loc.get("name") or ", ".join(x for x in (loc.get("city"), loc.get("state"), loc.get("country")) if x)
        if j.get("workplace_type") == "Remote":
            location += " | Remote" if location else "Remote"
        posted = (j.get("time_updated") or "")[:10]
        desc = " ".join(strip_html(d.get("value") or "") for d in j.get("details") or [])[:30000]
        out.append(dict(id=jid, title=j["name"].strip(), location=location,
                        url=_comeet_url(j, jid), desc=desc,
                        posted=posted, posted_source="approx" if posted else ""))
    return out, True


def kula(c):
    """Read public Kula job links and per-job JSON-LD without guessing a private API."""
    slug = c["slug"].strip("/")
    return _hosted_job_list(f"https://careers.kula.ai/{slug}",
                            rf'/{re.escape(slug)}/(?:jobs/)?(\d+)(?:-[^/]+)?/?')


def breezy(c):
    """Breezy HR public JSON list at https://{slug}.breezy.hr/json (no auth). Needs 'slug' (the company
    subdomain, e.g. marex or percent-technologies). Verified live 2026-11-10 against Marex. The list
    carries no description; describe() reads the job page."""
    rows = http(f"https://{c['slug']}.breezy.hr/json")
    jobs, seen = [], set()
    for p in rows if isinstance(rows, list) else []:
        jid = str(p.get("id") or "")
        if not jid or jid in seen:
            continue
        seen.add(jid)
        places = [(loc.get("name") or "") for loc in (p.get("locations") or [p.get("location") or {}])]
        if (p.get("location") or {}).get("is_remote"):
            places.append("Remote")
        jobs.append(dict(id=jid, title=(p.get("name") or "").strip(), url=p.get("url") or "",
                         location="; ".join(dict.fromkeys(x for x in places if x)),
                         posted=(p.get("published_date") or "")[:10]))
    return jobs, True  # one uncapped call returns the whole board


SITEMAP_PAGE_CAP = 60        # job pages whose JSON-LD is read per run, newest lastmod first
SITEMAP_CHILD_CAP = 8        # child sitemaps followed from a sitemap index
SITEMAP_JOB_URL = r"/(?:jobs?|careers?|openings?|positions?|vacanc(?:y|ies)|requisitions?)/[^/]+/?$"


def _jsonld_jobposting(page):
    """First schema.org JobPosting object in a page's ld+json blocks, or None."""
    for block in re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                kind = node.get("@type")
                if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
                    return node
                stack.extend(node.get("@graph", []) if isinstance(node.get("@graph"), list) else [])
            elif isinstance(node, list):
                stack.extend(node)
    return None


def _rss_posted(pub, stamps=()):
    """ISO date of an RSS pubDate in its own time zone; '' when unparseable or equal to the feed's build stamp."""
    pub = (pub or "").strip()
    if not pub or pub in stamps:
        return ""
    try:
        return parsedate_to_datetime(pub).date().isoformat()
    except (TypeError, ValueError, IndexError):
        return iso_date(pub)


WP_FEED_PAGE_CAP = 20


def _wp_feed(c):
    """A WordPress job feed: pages through ?paged=N until the site answers 404. Dates are each post's own, and the
    full text comes from content:encoded. Verified live 2026-12-30 on usa.bnpparibas/en/jobs/feed/ (35 jobs, 4 pages)."""
    import xml.etree.ElementTree as ET
    jobs, seen = [], set()
    for page in range(1, WP_FEED_PAGE_CAP + 1):
        try:
            root = ET.fromstring(http(f"{c['sitemap']}?paged={page}", raw=True, timeout=40, headers={"User-Agent": BROWSER_UA}))
        except urllib.error.HTTPError as exc:
            if page > 1:
                return jobs, exc.code == 404
            raise
        before = len(seen)
        for item in root.iter("item"):
            f = {e.tag.rsplit("}", 1)[-1]: (e.text or "").strip() for e in item}
            link = f.get("link", "")
            if link and link not in seen:
                seen.add(link)
                jobs.append(dict(id=link, title=html.unescape(f.get("title", "")), url=link, location=c.get("location", ""),
                                 desc=strip_html(html.unescape(f.get("encoded") or f.get("description", ""))),
                                 posted=_rss_posted(f.get("pubDate", ""))))
        if len(seen) == before:
            return jobs, True
    return jobs, False


def sitemap(c):
    """Generic board for a career site without a supported ATS. Needs 'sitemap' (URL of a sitemap.xml, a sitemap
    index, or an RSS job feed) and optional 'job_pattern' (regex for job page URLs, default SITEMAP_JOB_URL).
    RSS feeds give title, link and text directly; with 'rss_posted' set, an item's pubDate becomes its posted date
    unless it equals the channel's build stamp. A urlset is filtered by job_pattern and the newest
    SITEMAP_PAGE_CAP pages are read for a JSON-LD JobPosting. Marks the list incomplete when pages were capped.
    Verified live 2026-11-20 on careers.bankwithunited.com (RSS feed served at /sitemap.xml), and 2026-12-12 on a
    BrightMove JobRSS.do feed (Essent, 14 items, rss_posted on)."""
    if c.get("wp_feed"):
        return _wp_feed(c)
    import xml.etree.ElementTree as ET

    def strip_ns(tag):
        return tag.rsplit("}", 1)[-1]

    def load(url):
        return ET.fromstring(http(url, raw=True, timeout=40, headers={"Accept": "application/xml, text/xml, */*"}))

    root = load(c["sitemap"])
    pattern = re.compile(c.get("job_pattern") or SITEMAP_JOB_URL, re.I)
    jobs, complete = [], True
    if strip_ns(root.tag) == "rss":
        chan = root.find("channel")
        stamps = {(chan.findtext(k) or "").strip() for k in ("lastBuildDate", "pubDate")} if chan is not None else set()
        for item in root.iter("item"):
            f = {strip_ns(e.tag): (e.text or "").strip() for e in item}
            link = f.get("link") or f.get("guid", "")
            if link:
                jobs.append(dict(id=f.get("guid") or link, title=html.unescape(f.get("title", "")), url=link,
                                 location=f.get("location", ""), desc=strip_html(html.unescape(f.get("description", ""))),
                                 posted=_rss_posted(f.get("pubDate", ""), stamps) if c.get("rss_posted") else ""))
        return jobs, True
    entries = []  # (lastmod, url)
    if strip_ns(root.tag) == "sitemapindex":
        for child in [e for e in root.iter() if strip_ns(e.tag) == "loc"][:SITEMAP_CHILD_CAP]:
            try:
                sub = load(child.text.strip())
            except Exception:
                continue
            entries += [((u.findtext("{*}lastmod") or ""), (u.findtext("{*}loc") or "").strip()) for u in sub.iter() if strip_ns(u.tag) == "url"]
    else:
        entries = [((u.findtext("{*}lastmod") or ""), (u.findtext("{*}loc") or "").strip()) for u in root.iter() if strip_ns(u.tag) == "url"]
    urls = sorted({(m, u) for m, u in entries if u and pattern.search(u)}, reverse=True)
    if len(urls) > SITEMAP_PAGE_CAP:
        urls, complete = urls[:SITEMAP_PAGE_CAP], False
    for mod, url in urls:
        try:
            posting = _jsonld_jobposting(http(url, raw=True, timeout=30, headers={"Accept": "text/html"}).decode("utf-8", "ignore"))
        except Exception:
            continue
        if not posting:
            continue
        place = posting.get("jobLocation")
        place = place[0] if isinstance(place, list) and place else place
        addr = (place or {}).get("address", {}) if isinstance(place, dict) else {}
        where = ", ".join(x for x in (addr.get("addressLocality"), addr.get("addressRegion")) if x) if isinstance(addr, dict) else ""
        ident = posting.get("identifier")
        jobs.append(dict(id=str(ident.get("value") if isinstance(ident, dict) else ident or url), title=html.unescape(str(posting.get("title") or "")).strip(),
                         url=url, location=where, desc=strip_html(html.unescape(str(posting.get("description") or ""))),
                         posted=iso_date(posting.get("datePosted")) or iso_date(mod)))  # PenFed's JSON-LD says "Nov 19, 2026"
    return jobs, complete


JSONLD_FOLLOW_CAP = 60  # job pages read per run when a jsonld_page board follows links


def _jsonld_all(page):
    """Every schema.org JobPosting object in a page's ld+json blocks (lists and @graph included)."""
    out = []
    for block in re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        stack = [data]
        while stack:
            node = stack.pop(0)
            if isinstance(node, list):
                stack.extend(node)
            elif isinstance(node, dict):
                kind = node.get("@type")
                if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
                    out.append(node)
                for key in ("@graph", "itemListElement"):
                    if isinstance(node.get(key), list):
                        stack.extend(node[key])
                if isinstance(node.get("item"), dict):
                    stack.append(node["item"])
    return out


def _posting_row(posting, url):
    place = posting.get("jobLocation")
    place = place[0] if isinstance(place, list) and place else place
    addr = (place or {}).get("address", {}) if isinstance(place, dict) else {}
    where = ", ".join(x for x in (addr.get("addressLocality"), addr.get("addressRegion")) if x) if isinstance(addr, dict) else ""
    if posting.get("jobLocationType") == "TELECOMMUTE":
        where = f"{where} | Remote" if where else "Remote"
    ident = posting.get("identifier")
    ident = ident.get("value") if isinstance(ident, dict) else ident
    link = posting.get("url") if isinstance(posting.get("url"), str) and posting["url"].startswith("http") else url
    title = html.unescape(str(posting.get("title") or "")).strip()
    return dict(id=str(ident or (link if link != url else f"{url}#{title}")), title=title, url=link, location=where,
                desc=strip_html(html.unescape(str(posting.get("description") or ""))), posted=iso_date(posting.get("datePosted")))


def jsonld_page(c):
    """Generic reader for a custom careers page that publishes its openings as schema.org JobPosting JSON-LD.
    Needs 'pages' (careers page URLs). Every JobPosting on those pages becomes a job. With 'follow' (a regex), links
    on the same host that match it are opened too (newest-first order is unknown, so up to JSONLD_FOLLOW_CAP) and
    each one's JobPosting is read; the list is marked incomplete when links were capped or a page failed."""
    jobs, seen, complete = [], set(), True
    follow = re.compile(c["follow"], re.I) if c.get("follow") else None
    links = []
    for page_url in c["pages"]:
        raw = http(page_url, raw=True, timeout=40, headers={"User-Agent": BROWSER_UA, "Accept": "text/html"}).decode("utf-8", "ignore")
        for posting in _jsonld_all(raw):
            row = _posting_row(posting, page_url)
            if row["title"] and row["id"] not in seen:
                seen.add(row["id"])
                jobs.append(row)
        if follow:
            host = urllib.parse.urlparse(page_url).netloc
            for href in re.findall(r'href=["\']([^"\'#]+)["\']', raw):
                full = urllib.parse.urljoin(page_url, html.unescape(href))
                if urllib.parse.urlparse(full).netloc == host and follow.search(full) and full not in links:
                    links.append(full)
    if len(links) > JSONLD_FOLLOW_CAP:
        links, complete = links[:JSONLD_FOLLOW_CAP], False
    for link in links:
        try:
            raw = http(link, raw=True, timeout=30, headers={"User-Agent": BROWSER_UA, "Accept": "text/html"}).decode("utf-8", "ignore")
        except Exception:
            complete = False
            continue
        for posting in _jsonld_all(raw)[:1]:
            row = _posting_row(posting, link)
            if row["title"] and row["id"] not in seen:
                seen.add(row["id"])
                jobs.append(row)
    return jobs, complete


CAREERS_PAGE_HOPS = 3  # "view openings" style links followed from each careers page
_CP_JOB_HREF = re.compile(r"job|career|position|opening|posting|opportunit|vacanc|role|requisition|apply|\.pdf$", re.I)
_CP_NAV = re.compile(r"^(home|about( us)?|contact( us)?|careers?|jobs?|job (search|openings|board)|search( jobs)?|apply( now| here| online)?|"
                     r"learn more|read more|view (all|more|details|job|position|openings)|see (all|more)|more|details|click here|here|"
                     r"benefits|culture|our (team|people|culture|values|story)|team|people|privacy( policy)?|terms( of use)?|"
                     r"log ?in|sign ?in|sign up|menu|news|insights|events|blog|faq|back|next|previous|open (positions|roles)|"
                     r"current (openings|opportunities)|join (us|our team)|working (here|at .*)|life at .*|students?|"
                     r"internships?|graduates?|experienced (hires|professionals)|accessibility|sitemap|linkedin|twitter|facebook)$", re.I)
_CP_OPENINGS = re.compile(r"open(ings|\s+positions|\s+roles)|current\s+(openings|opportunities|jobs|vacancies)|"
                          r"(view|see|search|browse|explore|find)\s+(all\s+|our\s+)?(jobs|openings|opportunities|positions|roles)|"
                          r"job\s+(openings|opportunities|board|postings)|career\s+opportunities", re.I)
# A careers page entry counts only when its title names a role; menus, fund names and disclaimers do not
_CP_ROLE = re.compile(r"\b(analyst|associate|manager|director|specialist|officer|engineer|developer|intern(ship)?|vice president|"
                      r"vp|accountant|controller|adviser|advisor|coordinator|assistant|representative|lead|head of|trader|"
                      r"strategist|economist|scientist|consultant|underwriter|auditor|teller|banker|counsel|administrator|"
                      r"architect|planner|actuary|quant|researcher|treasurer|examiner|clerk|processor|lender)\b", re.I)
CAREERS_PAGE_EMPTY = re.compile(r"no (current |open )?(openings|opportunities|positions|vacancies)|not currently hiring|"
                                r"no (jobs|roles) (are )?(currently )?(available|open)|check back|there are currently no", re.I)


def _cp_title(text):
    t = " ".join(strip_html(html.unescape(text)).split()).strip(" -:|>\u00bb\u203a")
    words = t.split()
    if (not (2 <= len(words) <= 14 and 6 <= len(t) <= 120) or _CP_NAV.match(t) or not re.search(r"[A-Za-z]{3}", t)
            or not _CP_ROLE.search(t)):
        return ""
    return t


def careers_page_rows(page_url, raw):
    """Job-like entries on one careers page: JobPosting JSON-LD, plus links whose address reads like a job and
    headings, both only when their text names a role (analyst, associate, trader and so on)."""
    rows, linked = [_posting_row(p, page_url) for p in _jsonld_all(raw)], set()
    body = re.sub(r"<!--.*?-->", " ", raw, flags=re.S)  # a role commented out of the page is not on it
    body = re.sub(r"<(script|style|nav|footer|header)\b.*?</\1>", " ", body, flags=re.S | re.I)
    for href, text in re.findall(r'<a\b[^>]*href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', body, re.I | re.S):
        full = urllib.parse.urljoin(page_url, html.unescape(href.strip()))
        title = _cp_title(text)
        if title and full.startswith("http") and full.rstrip("/") != page_url.rstrip("/") and _CP_JOB_HREF.search(full):
            rows.append(dict(id=full, title=title, url=full, location="", posted=""))
            linked |= {title, *(_cp_title(h) for h in re.findall(r"<h[2-5]\b[^>]*>(.*?)</h[2-5]>", text, re.I | re.S))}
    last = set()
    for text in re.findall(r"<h[2-5]\b[^>]*>(.*?)</h[2-5]>", body, re.I | re.S):
        title = _cp_title(text)
        if title and title not in linked:  # a role whose own page is linked is already listed
            words = set(re.findall(r"[a-z0-9]+", title.lower()))
            if title.lower().startswith("job title:") and words - {"job", "title"} <= last:
                continue  # the opened entry repeats the title it was listed under (PMC Treasury)
            last = words
            own = f"{page_url}#{re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')}"  # the page's own link would be shared by all its roles
            rows.append(dict(id=own, title=title, url=own, location="", posted=""))
    return rows


def careers_page(c):
    """Generic reader for an employer's own careers page with no supported ATS behind it. Needs 'pages' (careers page
    URLs). Reads each page and up to CAREERS_PAGE_HOPS of its 'view openings' links on the same host, and keeps
    JobPosting JSON-LD, plus links and headings whose text names a role; the title filters then drop roles that do
    not match. Optional 'location' fills rows that carry none (such pages rarely give one). Marked
    incomplete when a page fails."""
    jobs, seen, complete = [], set(), True
    for page_url in c["pages"]:
        try:
            raw = http(page_url, raw=True, timeout=40, headers={"User-Agent": BROWSER_UA, "Accept": "text/html"}).decode("utf-8", "ignore")
        except Exception:
            complete = False
            continue
        pages = [(page_url, raw)]
        host = urllib.parse.urlparse(page_url).netloc
        hops = []
        for href, text in re.findall(r'<a\b[^>]*href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', raw, re.I | re.S):
            full = urllib.parse.urljoin(page_url, html.unescape(href.strip()))
            if (urllib.parse.urlparse(full).netloc == host and full not in hops and full.rstrip("/") != page_url.rstrip("/")
                    and _CP_OPENINGS.search(strip_html(text))):
                hops.append(full)
        for link in hops[:CAREERS_PAGE_HOPS]:
            try:
                pages.append((link, http(link, raw=True, timeout=30, headers={"User-Agent": BROWSER_UA, "Accept": "text/html"}).decode("utf-8", "ignore")))
            except Exception:
                complete = False
        for url, body in pages:
            for row in careers_page_rows(url, body):
                if row["title"] and row["id"] not in seen:
                    seen.add(row["id"])
                    if not row["location"] and c.get("location"):
                        row["location"] = c["location"]
                    jobs.append(row)
    return jobs, complete


NEOGOV_PAGE_CAP = 30  # 20 rows per page


def neogov(c):
    """NEOGOV governmentjobs.com agency list through the XHR fragment
    https://www.governmentjobs.com/careers/home/index?agency={agency}&page=N (no auth; the plain agency page is
    JS rendered and empty). Needs 'agency' (the URL folder, e.g. lacounty). Verified live 2026-11-20 against
    lacounty (20 rows per page, rel=next marks more pages). The list has no location, so the department stands in."""
    jobs, seen = [], set()
    for page in range(1, NEOGOV_PAGE_CAP + 1):
        raw = http(f"https://www.governmentjobs.com/careers/home/index?agency={c['agency']}&sort=PostingDate&isDescendingSort=true&page={page}",
                   raw=True, timeout=40, headers={"X-Requested-With": "XMLHttpRequest", "Accept": "text/html, */*"}).decode("utf-8", "ignore")
        rows = re.findall(r'<li class="list-item" data-job-id="(\d+)">(.*?)(?=<li class="list-item" data-job-id=|</ul>\s*</div>\s*<div class="pagination|\Z)', raw, re.S)
        before = len(seen)
        for jid, body in rows:
            m = re.search(r'<a [^>]*data-department-name="([^"]*)"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', body, re.S)
            if not m or jid in seen:
                continue
            seen.add(jid)
            posted = datetime.now(timezone.utc).date().isoformat() if re.search(r"Posted today", body) else ""
            jobs.append(dict(id=jid, title=strip_html(m.group(3)), location=html.unescape(m.group(1)).title(),
                             url="https://www.governmentjobs.com" + html.unescape(m.group(2)), posted=posted))
        if 'rel="next"' not in raw or not rows or len(seen) == before:  # a repeated page means the list ended
            return jobs, True
    return jobs, False


def pinpoint(c):
    """Pinpoint public list https://{slug}.pinpointhq.com/postings.json (no auth, description included). Needs
    'slug'. Verified live 2026-11-20 against workwithus (3 postings)."""
    d = http(f"https://{c['slug']}.pinpointhq.com/postings.json")
    jobs = []
    for p in d.get("data", []) if isinstance(d, dict) else []:
        loc = p.get("location") or {}
        jobs.append(dict(id=str(p.get("id") or ""), title=(p.get("title") or "").strip(), url=p.get("url") or "",
                         location=(loc.get("name") or loc.get("city") or "") if isinstance(loc, dict) else "",
                         desc=strip_html(p.get("description") or ""), posted=""))
    return [j for j in jobs if j["id"]], True


def trakstar(c):
    """Trakstar Hire (Recruiterbox) JSON https://jsapi.recruiterbox.com/v1/openings?client_name={slug} (no auth,
    description included). Needs 'slug' (the subdomain of {slug}.hire.trakstar.com). Response shape confirmed
    2026-11-20 on htgc (empty board), so field names come from the vendor schema: UNVERIFIED on a populated board."""
    jobs, offset = [], 0
    while True:
        d = http(f"https://jsapi.recruiterbox.com/v1/openings?client_name={c['slug']}&limit=100&offset={offset}")
        rows = d.get("objects", []) if isinstance(d, dict) else []
        for p in rows:
            loc = p.get("location") or {}
            jobs.append(dict(id=str(p.get("id") or ""), title=(p.get("title") or "").strip(), url=p.get("hosted_url") or "",
                             location=", ".join(x for x in (loc.get("city"), loc.get("state"), loc.get("country")) if x) if isinstance(loc, dict) else "",
                             desc=strip_html(p.get("description") or ""), posted=""))
        offset += len(rows)
        if not rows or offset >= (d.get("meta", {}).get("total") or 0):
            return [j for j in jobs if j["id"]], True


def recruitee(c):
    """Recruitee public feed https://{slug}.recruitee.com/api/offers (no auth, one call, description included). Needs
    'slug'; a slug with a dot is the employer's own careers domain (careers.acme.com/api/offers). Shape from the
    MIT-licensed kalil0321/ats-scrapers reader (2026-12-13)."""
    host = c["slug"] if "." in c["slug"] else f"{c['slug']}.recruitee.com"
    d = http(f"https://{host}/api/offers")
    jobs = []
    for o in d.get("offers", []) if isinstance(d, dict) else []:
        loc = o.get("location")
        if not isinstance(loc, str) or not loc.strip():
            loc = ", ".join(x for x in (o.get("city"), o.get("state_name") or o.get("state_code"), o.get("country")) if x)
        if o.get("remote") is True and "remote" not in loc.lower():
            loc = f"{loc} | Remote" if loc else "Remote"
        jobs.append(dict(id=str(o.get("id") or o.get("slug") or ""), title=(o.get("title") or "").strip(),
                         url=o.get("careers_url") or f"https://{host}/o/{o.get('slug') or ''}", location=loc,
                         desc=strip_html(" ".join(x for x in (o.get("description"), o.get("requirements")) if isinstance(x, str))),
                         posted=str(o.get("published_at") or o.get("created_at") or "")[:10]))
    return [j for j in jobs if j["id"] and j["title"]], True


_HT_CARD = re.compile(r'data-job-id="(\d+)"(.*?)(?=data-job-id="\d+"|</body>|$)', re.S)


def hiringthing(c):
    """HiringThing boards, under its own name ({slug}.hiringthing.com) or a payroll partner's domain (e.g.
    *.prismhr-hire.com, *.hostedats.com). The board's front page lists every open job as a card with data-job-id,
    an h2 title, a /job/<id>/... link and a job-location line; the job page carries JSON-LD (datePosted). Needs 'host'.
    Page shape from the MIT-licensed kalil0321/ats-scrapers reader (2026-12-13)."""
    host = c["host"]
    raw = http(f"https://{host}/", headers={"User-Agent": BROWSER_UA, "Accept": "text/html"}, raw=True).decode("utf-8", "replace")
    if "HiringThing.Components.JobFiltersContainer" not in raw and "job-container" not in raw:
        raise ValueError(f"{host} is not a HiringThing board")
    jobs, seen = [], set()
    for jid, card in _HT_CARD.findall(raw):
        link = re.search(r'href="(/job/' + jid + r'(?:/[^"?#]*)?)"', card)
        title = re.search(r"<h2[^>]*>(.*?)</h2>", card, re.S)
        if not link or not title or jid in seen:
            continue
        seen.add(jid)
        loc = re.search(r'class="[^"]*\bjob-location\b[^"]*"[^>]*>(.*?)</', card, re.S)
        jobs.append(dict(id=jid, title=strip_html(title.group(1)), url=f"https://{host}{html.unescape(link.group(1))}",
                         location=strip_html(loc.group(1)) if loc else "", desc="", posted=""))
    return jobs, True


_PAYCOM_CONFIG = re.compile(r"var configsFromHost = (\{.*?\});\s*var Mountable", re.S)


def paycom(c):
    """Paycom career pages https://www.paycomonline.net/v4/ats/web.php/portal/{portal}/career-page. The page embeds
    an anonymous session token (sessionJWT) and the job service address; the page's own search call
    POST {service}/api/ats/job-posting-previews/search pages 100 previews at a time with that token in Authorization,
    an ordinary session handshake like dayforce's. Needs 'portal' (the 32-hex token). A retired portal says "Job board
    does not exist". Flow from the MIT-licensed kalil0321/ats-scrapers reader (2026-12-13)."""
    portal = c["portal"]
    page_url = f"https://www.paycomonline.net/v4/ats/web.php/portal/{portal}/career-page"
    page = http(page_url, headers={"User-Agent": BROWSER_UA, "Accept": "text/html"}, raw=True).decode("utf-8", "replace")
    if "Job board does not exist" in page:
        return [], True
    m = _PAYCOM_CONFIG.search(page)
    if not m:
        raise ValueError(f"Paycom portal {portal}: no session config on the career page")
    cfg = json.loads(m.group(1))
    lib = json.loads(cfg.get("libConfig") or "{}")
    service = (lib.get("atsPortalMantleServiceUrl") or "").rstrip("/")
    sp = urllib.parse.urlsplit(service)
    if sp.scheme != "https" or not (sp.hostname or "").endswith(".paycomonline.net"):  # only send the token to Paycom
        raise ValueError(f"Paycom portal {portal}: unexpected service address")
    hdr = {"User-Agent": BROWSER_UA, "Authorization": cfg["sessionJWT"], "Locale": lib.get("locale") or "en-US",
           "Translation-Highlights": str(bool(lib.get("translationHighlights"))).lower(), "Portal-Host-Referrer": page_url}
    filters = {"distanceFrom": 0, "workEnvironments": [], "positionTypes": [], "educationLevels": [], "categories": [],
               "travelTypes": [], "shiftTypes": [], "otherFilters": [], "keywordSearchText": "", "location": "", "sortOption": ""}
    jobs, seen, skip = [], set(), 0
    while skip < int(c.get("max_jobs", 2000)):
        d = http(f"{service}/api/ats/job-posting-previews/search", data={"skip": skip, "take": 100, "filtersForQuery": filters}, headers=hdr)
        rows = d.get("jobPostingPreviews") or []
        for r in rows:
            jid = str(r.get("jobId") or "")
            if not jid or jid in seen:
                continue
            seen.add(jid)
            loc = r.get("locations")
            loc = " | ".join(str(x) for x in loc) if isinstance(loc, list) else str(loc or "")
            jobs.append(dict(id=jid, title=(r.get("jobTitle") or "").strip(), location=loc,
                             url=f"https://www.paycomonline.net/v4/ats/web.php/portal/{portal}/jobs/{jid}",
                             desc=strip_html(r.get("description") or ""), posted=str(r.get("postedOn") or "")[:10]))
        skip += len(rows)
        if not rows or skip >= int(d.get("jobPostingPreviewsCount") or 0):
            return jobs, True
    return jobs, False


_PAGEUP_NS = "{http://pageuppeople.com/}"


def pageup(c):
    """PageUp career sites (careers.pageuppeople.com/<client>/<channel>/<locale>). Reads the tenant's RSS feed
    <base>/latest_jobs.rss, which lists every open job with title, link, pubDate, location and the full text
    (the HTML list moves to a JavaScript-challenged site for some tenants; the feed stays on this host). Needs
    path, e.g. "823/cw/en-us". Built 2026-12-13 from the field layout in kalil0321/ats-scrapers (MIT)."""
    path = c["path"].strip("/")
    if not re.fullmatch(r"\d+/[A-Za-z0-9-]+/[A-Za-z]{2}(?:-[A-Za-z]{2})?", path):
        raise ValueError(f"pageup path {path!r} is not <client>/<channel>/<locale>")
    base = f"https://careers.pageuppeople.com/{path}"
    root = ET.fromstring(http(f"{base}/latest_jobs.rss", raw=True, timeout=40, headers={"User-Agent": BROWSER_UA}))
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise ValueError("pageup feed is not RSS")
    out, seen = [], set()
    for item in channel.findall("item"):
        txt = lambda tag: (item.findtext(tag) or "").strip()
        link = txt("link")
        m = re.search(r"/job/(\d+)", link)
        title = strip_html(txt("title"))
        if not m or not title or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        loc = "; ".join(", ".join(reversed([p.strip() for p in v.split("|") if p.strip()]))
                        for v in re.split(r",(?=\S)", txt(f"{_PAGEUP_NS}location")) if v.strip())
        posted = ""
        try:
            posted = parsedate_to_datetime(txt("pubDate")).date().isoformat() if txt("pubDate") else ""
        except (TypeError, ValueError):
            pass
        desc = strip_html(txt(f"{_PAGEUP_NS}description") or txt("description"))
        url = link if link.startswith("https://careers.pageuppeople.com/") else f"{base}/job/{m.group(1)}"
        out.append(dict(id=m.group(1), title=title, location=loc, url=url, posted=posted, desc=desc[:30000]))
    return out, True


_ZOHO_INPUT = re.compile(r"""<input\b(?:[^>"']|"[^"]*"|'[^']*')*>""")


def _zoho_hidden(page, element_id):
    for tag in _ZOHO_INPUT.findall(page):
        if re.search(rf'\bid="{re.escape(element_id)}"', tag):
            v = re.search(r'\bvalue="([^"]*)"', tag)
            return json.loads(html.unescape(v.group(1))) if v else None
    return None


def zoho_recruit(c):
    """Zoho Recruit career sites (https://<tenant>.zohorecruit.<tld>/jobs/<portal>, portal usually "Careers").
    The page holds every published job as JSON in <input type="hidden" id="jobs">, with title, city, state,
    country, Date_Opened and the description. A page carries at most 750 jobs, so a full page reads as
    incomplete. Needs host; portal defaults to Careers. Built 2026-12-13 from the layout in
    kalil0321/ats-scrapers (MIT)."""
    host, portal = c["host"].strip().lower(), c.get("portal", "Careers")
    url = f"https://{host}/jobs/{portal}"
    page = http(url, raw=True, timeout=40, headers={"User-Agent": BROWSER_UA}).decode("utf-8", "ignore")
    if re.search(r"<title>\s*Page does not exist\s*</title>", page, re.I):
        return [], True
    rows = _zoho_hidden(page, "jobs")
    if not isinstance(rows, list):
        raise ValueError("zoho_recruit page carries no job list")
    out = []
    for r in rows:
        jid = str(r.get("id") or "").strip()
        title = (r.get("Posting_Title") or r.get("Job_Opening_Name") or "").strip()
        if not jid or not title or r.get("Publish") is False:
            continue
        loc = ", ".join(dict.fromkeys(p.strip() for p in (r.get(k) for k in ("City", "State", "Country")) if isinstance(p, str) and p.strip()))
        if r.get("Remote_Job") is True:
            loc = f"{loc} | Remote" if loc else "Remote"
        out.append(dict(id=jid, title=title, location=loc, url=f"{url}/{jid}", posted=str(r.get("Date_Opened") or "")[:10],
                        desc=strip_html(r.get("Job_Description") or "")[:30000]))
    return out, len(rows) < 750


CLEARCOMPANY_API = "https://careers-api.clearcompany.com/v1/{site_id}?pageIndex={page}&pageSize=100"


def clearcompany(c):
    """ClearCompany career sites (apply.clearcompany.com/<site>). The page names the widget's site id
    (data-site-id); GET careers-api.clearcompany.com/v1/<site id>?pageIndex=N&pageSize=100 lists the openings
    with title, location, postedDate and the description. Pages count from 0; the list ends on an empty page or
    once totalCount is reached. Needs site. Built 2026-12-13 from the layout in kalil0321/ats-scrapers (MIT).
    Older <site>.hrmdirect.com boards use hrmdirect()."""
    site = c["site"].strip("/")
    page = http(f"https://apply.clearcompany.com/{site}", raw=True, timeout=40,
                headers={"User-Agent": BROWSER_UA, "Accept": "text/html"}).decode("utf-8", "ignore")
    m = re.search(r"""data-site-id\s*=\s*["']([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})["']""", page, re.I)
    if not m:
        raise ValueError("clearcompany page names no site id")
    out, seen, n, total, complete = [], set(), 0, None, False
    while n < int(c.get("max_pages", 50)):
        d = http(CLEARCOMPANY_API.format(site_id=m.group(1).lower(), page=n), headers={"Accept": "application/json"}, timeout=40)
        rows = d.get("results") or []
        total = d.get("totalCount") if isinstance(d.get("totalCount"), int) else total
        for r in rows:
            jid = str(r.get("id") or "")
            if not jid or jid in seen or not (r.get("positionTitle") or "").strip():
                continue
            seen.add(jid)
            locs = r.get("locations") or []
            loc = "; ".join(", ".join(p for p in (l.get("city"), l.get("subdivision")) if p) for l in locs if isinstance(l, dict)) or (r.get("location") or "")
            if any(isinstance(l, dict) and l.get("isRemote") for l in locs) and "remote" not in loc.lower():
                loc = f"{loc} | Remote" if loc else "Remote"
            out.append(dict(id=jid, title=r["positionTitle"].strip(), location=loc,
                            url=f"https://apply.clearcompany.com/{site}?jobId={jid}", posted=str(r.get("postedDate") or "")[:10],
                            desc=strip_html(r.get("description") or "")[:30000]))
        n += 1
        if not rows or (total is not None and n * 100 >= total):
            complete = True
            break
    return out, complete


def _rel_to_iso(raw):
    """ISO date from a YC createdAt: an ISO stamp, or relative text such as '3 months' or 'about 2 hours' (rendered 'NaNd ago' when stored raw)."""
    raw = str(raw or "").strip()
    if re.match(r"\d{4}-\d{2}-\d{2}", raw):
        return raw[:10]
    m = re.match(r"(?:about |over |almost )?(\d+|a|an)\s+(hour|day|week|month|year)s?\b", raw, re.I)
    if not m:
        return ""
    n = 1 if m.group(1).lower() in ("a", "an") else int(m.group(1))
    days = {"hour": 0, "day": 1, "week": 7, "month": 30, "year": 365}[m.group(2).lower()] * n
    return (datetime.now(timezone.utc).date() - timedelta(days=days)).isoformat()


def yc(c):
    """Y Combinator company jobs page at https://www.ycombinator.com/companies/{slug}/jobs (no login). Needs
    'slug'. The page embeds every posting as JSON in its data-page attribute, including the employer's own
    visa field. Verified live 2026-11-19 (ooak-data). The aggregate /jobs page lists only 5 rows, so it is
    not used."""
    raw = http(f"https://www.ycombinator.com/companies/{c['slug']}/jobs", raw=True, timeout=40,
               headers={"Accept": "text/html, */*", "User-Agent": BROWSER_UA}).decode("utf-8", "ignore")
    m = re.search(r'data-page="([^"]+)"', raw)
    if not m:
        return [], True
    try:
        rows = json.loads(html.unescape(m.group(1)))["props"].get("jobPostings") or []
    except (ValueError, KeyError, AttributeError):
        return [], True
    jobs, seen = [], set()
    for p in rows:
        jid = str(p.get("id") or "")
        if not jid or jid in seen or not p.get("url"):
            continue
        seen.add(jid)
        visa = (p.get("visa") or "").strip()
        facts = [f"Visa field: {visa}." if visa else "", f"Experience: {p['minExperience']}." if p.get("minExperience") else "",
                 f"Salary: {p['salaryRange']}." if p.get("salaryRange") else ""]
        if visa.lower().startswith("us citizen"):  # YC's wording for 'citizen or already authorized, no sponsorship'
            facts.append("Candidates must be US citizens or already hold work authorization. The employer will not sponsor visas.")
        jobs.append(dict(id=jid, title=(p.get("title") or "").strip(), url="https://www.ycombinator.com" + p["url"],
                         location=(p.get("location") or "").replace(" / ", "; "), desc=" ".join(f for f in facts if f),
                         posted=_rel_to_iso(p.get("createdAt")), posted_source="approx" if _rel_to_iso(p.get("createdAt")) else ""))
    return jobs, True  # the page carries the company's whole board


def jobvite(c):
    """Jobvite public job list: server-rendered HTML at https://jobs.jobvite.com/{company}/jobs (no auth).
    Needs 'company' (the slug in the URL). A wrong slug returns Jobvite's generic FAQ page with no rows,
    so it reads as zero jobs. Verified live 2026-11-10 against Starwood Capital (starwoodcapitalgroup).
    The list has no dates or description; describe() reads the job page."""
    co = c["company"].strip("/")
    raw = http(f"https://jobs.jobvite.com/{co}/jobs", raw=True, timeout=40,
               headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
    pat = re.compile(r'<td class="jv-job-list-name">\s*<a href="(/[^"/]+/job/([A-Za-z0-9]+))"[^>]*>(.*?)</a>.*?'
                     r'<td class="jv-job-list-location">(.*?)</td>', re.S)
    jobs, seen = [], set()
    for path, jid, title, loc in pat.findall(raw):
        if jid in seen:
            continue
        seen.add(jid)
        jobs.append(dict(id=jid, title=strip_html(title), url=f"https://jobs.jobvite.com{path}",
                         location=re.sub(r"\s+", " ", strip_html(loc)).strip(" ,"), posted=""))
    return jobs, True  # the list page carries the whole board


def isolvedhire(c):
    """iSolved Hire / ApplicantPro boards. The page https://{host}/jobs/ embeds a numeric domainId, and the
    list is JSON at https://{host}/core/jobs/{domainId}?getParams={} (no auth). Needs 'host' (e.g.
    unitybank.isolvedhire.com or acme.applicantpro.com); the domainId is read from the page each run.
    Verified live 2026-11-10 against Unity Bank. Dates are 'Oct 20, 2026' strings; the list has no text,
    so describe() reads the job page."""
    host = c["host"].strip("/")
    page = http(f"https://{host}/jobs/", raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
    m = re.search(r"domainId\s*:\s*(\d+)", page)
    if not m:
        return [], True
    d = http(f"https://{host}/core/jobs/{m.group(1)}?getParams=%7B%7D", timeout=40)
    rows = ((d or {}).get("data") or {}).get("jobs") or []
    jobs, seen = [], set()
    for r in rows:
        jid = str(r.get("id") or "")
        if not jid or jid in seen:
            continue
        seen.add(jid)
        where = ", ".join(x for x in (r.get("city"), r.get("abbreviation") or r.get("stateName")) if x)
        if r.get("workplaceType") == "Remote":
            where = f"{where} | Remote" if where else "Remote"
        try:
            posted = datetime.strptime(r.get("startDateRef") or "", "%b %d, %Y").date().isoformat()
        except ValueError:
            posted = ""
        jobs.append(dict(id=jid, title=(r.get("title") or "").strip(), location=where,
                         url=f"https://{host}/jobs/{jid}.html", posted=posted))
    return jobs, True  # one call returns the whole board


def silkroad(c):
    """SilkRoad (jobs.silkroad.com) career portal: server-rendered HTML cards, paged with ?page=N, 10 per page.
    Needs 'portal' (path such as WPCU/Careers); 'host' defaults to jobs.silkroad.com. Verified live 2026-11-10
    against Wright-Patt Credit Union (WPCU/Careers). The list has no dates or text; describe() reads the job page."""
    host = c.get("host", "jobs.silkroad.com")
    portal = c["portal"].strip("/")
    cap = int(c.get("max_pages", 30))
    jobs, seen = [], set()
    pat = re.compile(r'<a id="Jobs_PagedJobList_Job-(\d+)" class="sr-panel" href="([^"]+)">\s*'
                     r'<div class="sr-panel__title"[^>]*>(.*?)</div>(.*?)</a>', re.S)
    for page in range(1, cap + 1):
        raw = http(f"https://{host}/{portal}?page={page}", raw=True, timeout=40,
                   headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
        rows = pat.findall(raw)
        new = 0
        for jid, href, title, rest in rows:
            if jid in seen:
                continue
            seen.add(jid)
            new += 1
            where = ", ".join(strip_html(m) for m in re.findall(r'sr-panel__meta">(.*?)</span>', rest, re.S) if strip_html(m))
            jobs.append(dict(id=jid, title=strip_html(title), location=where,
                             url=f"https://{host}{html.unescape(href)}", posted=""))
        if not new:
            return jobs, True
    return jobs, False  # hit the page cap


def jobaps(c):
    """JobAps Cloud (jobapscloud.com) agency bulletin list: one HTML table at https://www.jobapscloud.com/{agency}/
    holding every open bulletin. Needs 'agency' (e.g. MD). Verified live 2026-11-10 against State of Maryland.
    The generic 'Practice Application' and 'Application On-File' rows have no bulletin number and are skipped.
    The list has no posting date; describe() reads the bulletin page."""
    agency = c["agency"].strip("/")
    raw = http(f"https://www.jobapscloud.com/{agency}/", raw=True, timeout=60,
               headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
    jobs, seen = [], set()
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", raw, re.S):
        m = re.search(r'<a href="([^"]+)" class="JobTitle"[^>]*>(.*?)</a>', row, re.S)
        num = re.search(r'class="JobNum"[^>]*>\s*(\d{2}-\d+-\d+)', row)
        if not m or not num or num.group(1) in seen:
            continue
        seen.add(num.group(1))
        loc = re.search(r'<td class="Locs">(.*?)</td>', row, re.S)
        jobs.append(dict(id=num.group(1), title=strip_html(m.group(2)),
                         location=strip_html(loc.group(1)) if loc else "",
                         url=html.unescape(m.group(1)), posted=""))
    return jobs, True  # the agency page lists the whole board


def applicantstack(c):
    """ApplicantStack openings table at https://{host}/x/openings (server-rendered HTML, no auth). Needs 'host'
    (e.g. asetpartners.applicantstack.com). A wrong subdomain returns a generic page with no table rows. The
    columns vary by board, so Location is found by its header name. Verified live 2026-11-10 against ASET
    Partners (2 rows). 'Showing a - b of N' below the table marks a partial list as incomplete. No dates in the
    list; describe() reads the detail page."""
    host = c["host"].strip("/")
    raw = http(f"https://{host}/x/openings", raw=True, timeout=40,
               headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
    heads = [strip_html(h).lower() for h in re.findall(r"<th[^>]*>(.*?)</th>", raw, re.S)]
    loc_i = heads.index("location") if "location" in heads else None
    jobs, seen = [], set()
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", raw, re.S):
        m = re.search(r'<a href="([^"]*/x/detail/([A-Za-z0-9]+))"[^>]*>(.*?)</a>', row, re.S)
        if not m or m.group(2) in seen:
            continue
        seen.add(m.group(2))
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        where = strip_html(cells[loc_i]) if loc_i is not None and loc_i < len(cells) else ""
        jobs.append(dict(id=m.group(2), title=strip_html(m.group(3)), location=where, url=html.unescape(m.group(1)), posted=""))
    pager = re.search(r"Showing\s+\d+\s*-\s*(\d+)\s+of\s+(\d+)", raw)
    return jobs, not (pager and int(pager.group(1)) < int(pager.group(2)))


def paycor(c):
    """Paycor Recruiting (formerly Newton) career page https://recruitingbypaycor.com/career/CareerHome.action?clientId=
    {client_id}: one server-rendered table of every open job, each row a JobIntroduction.action link and a location cell.
    Needs 'client_id' (the 32-hex clientId in the employer's careers iframe). Structure checked in a browser 2026-12-09
    against Quantinno (6 rows); not yet fetched live by the scout. No dates in the list; describe() reads the detail page.
    A response with no job links that is not a Paycor page (e.g. a redirect to the employer's site) raises, so the
    board shows as failing rather than empty."""
    base = "https://recruitingbypaycor.com/career/"
    raw = http(f"{base}CareerHome.action?clientId={c['client_id']}", raw=True, timeout=40,
               headers={"Accept": "text/html, */*", "User-Agent": BROWSER_UA}).decode("utf-8", "ignore")
    link = re.compile(r'<a\b[^>]*href=["\']([^"\']*JobIntroduction\.action\?[^"\']*?\bid=([A-Za-z0-9]+)[^"\']*)["\'][^>]*>(.*?)</a>',
                      re.S | re.I)
    jobs, seen = [], set()
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", raw, re.S | re.I):
        m = link.search(row)
        if not m or m.group(2) in seen:
            continue
        seen.add(m.group(2))
        cells = [strip_html(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", row[m.end():], re.S | re.I)]
        url = html.unescape(m.group(1))
        url = url if url.startswith("http") else base + url.lstrip("/").removeprefix("career/")
        jobs.append(dict(id=m.group(2), title=strip_html(m.group(3)), location=next((x for x in cells if x), ""),
                         url=url, posted=""))
    if not jobs and "CareerHome.action" not in raw and "JobIntroduction" not in raw:
        raise ValueError("Paycor CareerHome returned no career page (redirected or wrong clientId)")
    return jobs, True  # the page lists the whole board in one table


APPONE_RSS = "https://client.hrservicesinc.com/downloads/rss/portals/{portal}.xml"


def _appone_location(raw):
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if len(parts) == 2 and re.fullmatch(r"[A-Z]{2}", parts[0]):  # AppOne writes "PA, Pittsburgh"
        return f"{parts[1]}, {parts[0]}"
    return ", ".join(parts)


def appone(c):
    """Paychex AppOne: each employer portal publishes an RSS feed of its open jobs with the full description. Needs
    'portal' (the SearchScreenID in any AppOne job link). Read with regex because the feed does not escape & in names."""
    raw = http(APPONE_RSS.format(portal=c["portal"]), raw=True, timeout=40,
               headers={"Accept": "application/rss+xml, */*", "User-Agent": BROWSER_UA}).decode("iso-8859-1")
    if "<rss" not in raw:
        raise ValueError("AppOne portal returned no RSS feed (wrong portal id)")

    def tag(item, name):
        m = re.search(rf"<{name}>(.*?)</{name}>", item, re.S)
        v = m.group(1).strip() if m else ""
        return v[9:-3] if v.startswith("<![CDATA[") and v.endswith("]]>") else html.unescape(v)

    jobs, seen = [], set()
    for item in re.findall(r"<item>(.*?)</item>", raw, re.S):
        link = tag(item, "link")
        m = re.search(r"[?&]R_ID=(\d+)", link, re.I)
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        title, location = html.unescape(tag(item, "title")).strip(), ""
        t = re.fullmatch(r"(.+?)\s*\(([^()]*)\)", title, re.S)
        if t:
            title, location = t.group(1), _appone_location(t.group(2))
        try:
            posted = datetime.strptime(tag(item, "pubDate")[5:16], "%d %b %Y").date().isoformat()
        except ValueError:
            posted = ""
        jobs.append(dict(id=m.group(1), title=title, location=location, url=link.split("&ssbgcolor")[0],
                         posted=posted, desc=strip_html(html.unescape(tag(item, "description")))[:30000]))
    return jobs, True  # the feed is the whole portal


def _gem_row(slug, j):
    places = [(j.get("location") or {}).get("name") or ""]
    places += [((o.get("location") or {}).get("name") or "") for o in j.get("offices") or []]
    if j.get("location_type") == "remote":
        places.append("Remote")
    return dict(id=str(j["id"]), title=(j.get("title") or "").strip(), location=" | ".join(dict.fromkeys(p for p in places if p)),
                url=j.get("absolute_url") or f"https://jobs.gem.com/{slug}/{j['id']}",
                posted=iso_date(j.get("first_published_at") or j.get("created_at")),
                desc=strip_html(j.get("content") or "") or (j.get("content_plain") or "").strip())


def gem(c):
    """Gem job boards (jobs.gem.com/<slug>). The board's public API GET api.gem.com/job_board/v0/<slug>/job_posts
    returns every posting in one response with full text, locations and first_published_at; job_posts/<id> is the
    per-posting route describe() uses. Needs slug. Verified live 2026-12-12 against Aeropay (4) and Bilt."""
    rows = http(GEM_API.format(slug=c["slug"]), timeout=40)
    jobs, seen = [], set()
    for j in rows if isinstance(rows, list) else []:
        if j.get("id") and str(j["id"]) not in seen:
            seen.add(str(j["id"]))
            jobs.append(_gem_row(c["slug"], j))
    return jobs, True  # one uncapped call returns the whole board


def _hibob_row(slug, j):
    places = []
    for p in j.get("postingLocations") or []:
        places.append(", ".join(x for x in (p.get("city"), p.get("region"), p.get("country")) if x) or p.get("name") or "")
    if not any(places):
        places = [", ".join(x for x in (j.get("site"), j.get("country")) if x)]
    if (j.get("workspaceTypeId") or "").lower() == "remote" or "remote" in (j.get("site") or "").lower():
        places.append("Remote")
    text = " ".join(strip_html(j.get(k) or "") for k in ("description", "responsibilities", "requirements", "benefits")).strip()
    text += _pay_text(j.get("payTransparencySalaryCurrency"), j.get("payTransparencyMinSalary"),
                      j.get("payTransparencyMaxSalary"), j.get("payTransparencySalaryPayPeriod") or "")
    return dict(id=str(j["id"]), title=(j.get("title") or "").strip(), location=" | ".join(dict.fromkeys(p for p in places if p)),
                url=f"https://{slug}.careers.hibob.com/jobs/{j['id']}", posted=iso_date(j.get("publishedAt")), desc=text)


def hibob(c):
    """HiBob career sites (<slug>.careers.hibob.com). The site's own call GET /api/job-ad with a companyIdentifier
    header naming the subdomain (routing, not a login) returns every published job ad with full text, site, posting
    locations and publishedAt. Needs slug. Verified live 2026-12-12 against Fundbox (4 jobs)."""
    d = http(HIBOB_API.format(slug=c["slug"]), headers={"companyIdentifier": c["slug"]}, timeout=40)
    jobs, seen = [], set()
    for j in (d or {}).get("jobAdDetails") or []:
        if j.get("id") and str(j["id"]) not in seen:
            seen.add(str(j["id"]))
            jobs.append(_hibob_row(c["slug"], j))
    return jobs, True  # the call is not paged


def _usajobs_text(desc):
    det = ((desc.get("UserArea") or {}).get("Details") or {})
    duties = det.get("MajorDuties")
    duties = " ".join(duties) if isinstance(duties, list) else (duties or "")
    reqs = det.get("KeyRequirements")
    reqs = " ".join(reqs) if isinstance(reqs, list) else (reqs or "")
    parts = (desc.get("QualificationSummary"), det.get("JobSummary"), duties, reqs, det.get("Requirements"))
    return strip_html(" ".join(p for p in parts if isinstance(p, str) and p))


def usajobs(c):
    """USAJOBS Search API (data.usajobs.gov/api/search) for federal agencies such as FDIC, OCC, SEC and CFTC. Needs
    'organization' (Agency Subelement code(s) from the USAJOBS Code List, ';' separated) and optional 'keyword'.
    The API wants a free key in the Authorization-Key header and the key's email as User-Agent; both come from the
    USAJOBS_KEY_ENV and USAJOBS_EMAIL_ENV environment variables and the fetch raises without them, so the board stays
    unread rather than empty. Header and paging rules checked against developer.usajobs.gov 2026-12-12; not run
    live (no key on this machine)."""
    key, email = os.environ.get(USAJOBS_KEY_ENV, "").strip(), os.environ.get(USAJOBS_EMAIL_ENV, "").strip()
    if not key or not email:
        raise RuntimeError(f"USAJOBS needs {USAJOBS_KEY_ENV} and {USAJOBS_EMAIL_ENV} in the environment")
    hdr = {"User-Agent": email, "Authorization-Key": key, "Accept": "application/json"}
    jobs, seen, page, total = [], set(), 1, 0
    while page <= int(c.get("max_pages", 10)):
        q = {"Organization": c["organization"], "ResultsPerPage": USAJOBS_PAGE_SIZE, "Page": page}
        if c.get("keyword"):
            q["Keyword"] = c["keyword"]
        res = (http(f"{USAJOBS_API}?{urllib.parse.urlencode(q)}", headers=hdr, timeout=60) or {}).get("SearchResult") or {}
        rows = res.get("SearchResultItems") or []
        total = int(res.get("SearchResultCountAll") or 0)
        for r in rows:
            d = r.get("MatchedObjectDescriptor") or {}
            jid = str(r.get("MatchedObjectId") or d.get("PositionID") or "")
            if not jid or jid in seen:
                continue
            seen.add(jid)
            jobs.append(dict(id=jid, title=(d.get("PositionTitle") or "").strip(), location=d.get("PositionLocationDisplay") or "",
                             url=d.get("PositionURI") or f"https://www.usajobs.gov/job/{jid}",
                             posted=iso_date(d.get("PublicationStartDate")), desc=_usajobs_text(d)))
        if not rows or len(seen) >= total:
            return jobs, True
        page += 1
    return jobs, False  # hit the page cap


def peopleadmin(c):
    """PeopleAdmin (many universities) Atom feed https://{host}/postings/search.atom: one request holds every open
    posting with its full text. Needs 'host' (e.g. jobs.rutgers.edu); optional 'location' for entries that carry no
    city or state. Verified live 2026-12-05 against Rutgers (1005 entries)."""
    host = c["host"].strip("/")
    root = ET.fromstring(http(f"https://{host}/postings/search.atom", raw=True, timeout=90,
                              headers={"Accept": "application/atom+xml, application/xml, */*"}))
    if root.tag.rsplit("}", 1)[-1] != "feed":
        raise ValueError("PeopleAdmin search.atom must be an Atom feed")
    jobs, seen = [], set()
    for row in root.findall("{*}entry"):
        link = row.find("{*}link")
        url = (link.get("href") if link is not None else "") or (row.findtext("{*}id") or "")
        match = re.search(r"/postings/(\d+)", url)
        title = strip_html(row.findtext("{*}title") or "")
        if not match or not title or match.group(1) in seen:
            continue
        seen.add(match.group(1))
        where = ", ".join(x for x in (strip_html(row.findtext("{*}city") or ""), strip_html(row.findtext("{*}state") or "")) if x)
        jobs.append(dict(id=match.group(1), title=title, location=where or c.get("location", ""), url=url,
                         posted=(row.findtext("{*}published") or "")[:10], desc=strip_html(row.findtext("{*}content") or "")[:30000]))
    return jobs, True


def _ashby_pay(j):
    """Salary components of Ashby's compensation block (equity/commission/bonus components are ignored)."""
    out = ""
    for comp in (j.get("compensation") or {}).get("summaryComponents") or []:
        if comp.get("compensationType") == "Salary":
            out += _pay_text(comp.get("currencyCode"), comp.get("minValue"), comp.get("maxValue"), comp.get("interval"))
    return out


def ashby(c):
    d = http(f"https://api.ashbyhq.com/posting-api/job-board/{c['slug']}?includeCompensation=true")
    jobs = [dict(id=j["id"], title=j["title"], location=j.get("location", "") or "", url=j.get("jobUrl", ""),
                 desc=(j.get("descriptionPlain") or strip_html(j.get("descriptionHtml", ""))) + _ashby_pay(j),
                 posted=(j.get("publishedAt") or "")[:10]) for j in d.get("jobs", [])]
    return jobs, True  # single uncapped call: always the full board


def smartrecruiters(c):
    out, offset = [], 0
    complete = False
    ceiling = int(c.get("max_postings", 2000))
    while offset < ceiling:
        d = http(f"https://api.smartrecruiters.com/v1/companies/{c['slug']}/postings?limit=100&offset={offset}")
        rows = d.get("content", [])
        for j in rows:
            loc = j.get("location") or {}
            out.append(dict(id=j["id"], title=j["name"],
                            location=", ".join(x for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x),
                            url=f"https://jobs.smartrecruiters.com/{c['slug']}/{j['id']}",
                            posted=(j.get("releasedDate") or "")[:10]))
        offset += 100
        if len(rows) < 100:
            complete = True  # ran out of rows before hitting the 2000 ceiling: this is everything
            break
    return out, complete


_RELATIVE_DAYS_RE = re.compile(r"posted\s+(today|yesterday|(\d+)(\+?)\s*day)", re.I)


_MULTI_LOC_RE = re.compile(r"^\s*\d+\s+locations?\s*$", re.I)


def _workday_location(text, path):
    """Workday shows "2 Locations" for multi-site postings, hiding the city from locations_exclude;
    the city is still in externalPath (/job/London/...), so append it."""
    text = text or ""
    if _MULTI_LOC_RE.match(text):
        m = re.match(r"/job/([^/]+)/", path or "")
        if m:
            return f"{text} ({m.group(1).replace('-', ' ')})"
    return text


def _workday_full_location(info):
    """Workday's detail response lists the primary site in `location` and the rest in `additionalLocations`."""
    locs = [info.get("location")] + list(info.get("additionalLocations") or [])
    seen, out = set(), []
    for l in locs:
        l = (l or "").strip()
        if l and l not in seen:
            seen.add(l)
            out.append(l)
    return "; ".join(out)


FLOOR_AGE_DAYS = 31  # youngest age Workday's "Posted 30+ Days Ago" can mean


def _workday_floor(text):
    return "+" in (text or "") and bool(_RELATIVE_DAYS_RE.search(text))


UNDATED_SORT_LAG_DAYS = 3  # age unknown, so it sits below roles really posted in the last few days


def floor_date(e):
    """The latest day an undated row can have been posted, when the board listed it as 30+ days old; "" otherwise.
    Used to sort and filter the row as old. It is a bound, so it is never shown or stored as the posting date."""
    seen = e.get("posted_floor_on")
    if e.get("posted") or not seen:
        return ""
    return (date.fromisoformat(seen) - timedelta(days=FLOOR_AGE_DAYS)).isoformat()


def _workday_posted(text):
    """Workday's postedOn is relative text ("Posted 5 Days Ago", "Posted Today", "Posted 30+ Days
    Ago") not a real date - approximate it as an ISO date so postings can be sorted/filtered by
    recency. "30+" is a floor, not a real day count (Workday caps the display at that bucket, so
    the true age could be 30 days or 300) - computing today-minus-30 for it would print a specific
    date that looks exact but is actually a guess, so treat it as unknown ("") instead. This is
    meant as a last-resort fallback when the detail endpoint (which usually has the real date via
    startDate - see _workday_detail_posted) couldn't be reached at all."""
    m = _RELATIVE_DAYS_RE.search(text or "")
    if not m:
        return ""
    if m.group(1).lower() == "today":
        days = 0
    elif m.group(1).lower() == "yesterday":
        days = 1
    elif m.group(3) == "+":
        return ""  # "30+ Days Ago" - a floor, not a count; don't dress it up as a real date
    else:
        days = int(m.group(2))
    return (date.today() - timedelta(days=days)).isoformat()


def _workday_detail_posted(info):
    """Workday's job-DETAIL response (unlike the bulk search listing) usually carries a startDate -
    prefer it over the relative postedOn bucket text, and over the bulk listing's own postedOn
    (which some tenants, e.g. Ares, omit from the bulk response entirely).

    Returns (date, source) - source is "exact" for startDate, "approx" for the relative-text
    fallback (derived from a coarse day-count string, not a timestamp - see _workday_posted), or
    "unknown" for neither. Callers surface this so a date on the tracker page never looks more
    certain than it actually is.

    "exact" is still not perfectly stable, confirmed live: the same unedited posting returned
    startDate one calendar day apart in two checks made hours apart, meaning Workday recomputes it
    relative to its own server clock at request time too, the same way postedOn's relative text is,
    just with finer granularity and a much smaller/rarer drift window (one day, around Workday's own
    day boundary, vs. every single request for postedOn). That's still far more reliable than the
    relative-text fallback, so "exact" stays the right label relative to "approx" - but it's why
    _reverify_recent_posted() re-checks a freshly captured value a day or two later instead of
    trusting it permanently from the moment of first capture."""
    start = (info.get("startDate") or "")[:10]
    try:
        if start and date.fromisoformat(start) <= date.today() + timedelta(days=1):
            return start, "exact"
    except ValueError:
        pass
    fallback = _workday_posted(info.get("postedOn"))
    return fallback, ("approx" if fallback else "unknown")


def _workday_refresh_posted(c, job_id, site):
    """Re-fetches just the detail endpoint's date fields (no description/salary/etc - this only
    runs to re-verify a date, so there's no reason to re-parse and re-classify the whole posting)."""
    d = http(f"https://{c['host']}/wday/cxs/{c['tenant']}/{site}{job_id}")
    return _workday_detail_posted(d.get("jobPostingInfo") or {})


def _probe_true_size(get_rows, page, start=2000, max_probe=None):
    """True size of a Workday board whose first-page total is 2000 or more. `get_rows(offset)` returns one page.
    Gallops from `start` doubling the offset until a page comes back empty, then bisects page-aligned offsets to the
    first empty page: about a dozen requests. Returns the size; -1 when pages past `start` just repeat page 0 (the
    offset is ignored, as on Citi and Booz Allen: the board is capped at 2000 reachable rows); None when the board is
    bigger than `max_probe`. A failed request raises."""
    first = get_rows(0)
    key = lambda r: r.get("externalPath") or r.get("title")  # noqa: E731
    first_keys = {key(r) for r in first}

    def rows_at(off):
        """Rows at an offset, [] past the end: Workday answers an offset past the end with page 0 again."""
        rows = get_rows(off)
        return [] if rows and first_keys and {key(r) for r in rows} <= first_keys else rows

    lo, lo_rows = 0, first  # highest offset known to hold rows
    hi = start  # candidate first-empty offset
    probe = get_rows(start)
    if probe and first_keys and {key(r) for r in probe} <= first_keys:
        return -1  # the board is bigger than `start` rows yet offset `start` repeats page 0: offsets are capped
    while True:
        rows = probe if hi == start else rows_at(hi)
        if not rows:
            break
        lo, lo_rows = hi, rows
        if max_probe is not None and hi > max_probe:
            return None
        hi *= 2
    while hi - lo > page:
        mid = lo + ((hi - lo) // page // 2) * page
        if mid <= lo:
            break
        rows = rows_at(mid)
        if rows:
            lo, lo_rows = mid, rows
        else:
            hi = mid
    return lo + len(lo_rows)


def _facet_parts(post, part_max=1900, max_depth=3):
    """Splits a Workday board the offset cap hides (reported total 2000, offsets past 2000 repeat page 0) into
    facet slices that each fit under the cap. `post(applied)` runs a limit-1 empty search with those appliedFacets and
    returns the response. Returns (parts, expected): parts are (appliedFacets, count) slices, expected is the sum of
    the chosen facet group's counts at the top level (what a complete read must reach), or None when the board
    exposes no usable facet. A slice still over part_max after max_depth splits stays whole and reads incomplete."""
    def groups(d, applied):
        out = []
        for f in d.get("facets") or []:
            param = f.get("facetParameter")
            vals = [v for v in f.get("values") or [] if isinstance(v.get("count"), int) and v.get("id")]
            if param and param not in applied and vals:
                out.append((param, vals))
        return out

    def best(gs):
        """The group to slice by and the posting count a complete read must reach. Facets that cover every posting
        once agree on their sum (jobFamilyGroup, workerSubType and timeType all say 2066), so the highest sum shared
        by two groups is the board size; without one, the highest sum within 1.1x the median (a facet whose values
        overlap, like states, sums far past the posting count). Among the groups that reach it, the one with the
        smallest biggest slice splits best."""
        sums = [sum(v["count"] for v in g[1]) for g in gs]
        shared = [n for n in set(sums) if sums.count(n) > 1]
        med = sorted(sums)[len(sums) // 2]
        top = max(shared) if shared else max(n for n in sums if n <= 1.1 * med)
        g = min((g for g, n in zip(gs, sums) if 0.995 * top <= n <= 1.1 * top),
                key=lambda g: max(v["count"] for v in g[1]))
        return g, top

    def split(applied, d, depth):
        gs = groups(d, applied)
        if not gs or depth >= max_depth:
            return [(applied, d.get("total") or 0)]
        param, vals = best(gs)[0]
        parts = []
        for v in vals:
            if v["count"] <= 0:
                continue
            sub = dict(applied, **{param: [v["id"]]})
            if v["count"] <= part_max:
                parts.append((sub, v["count"]))
            else:
                parts += split(sub, post(sub), depth + 1)
        return parts

    root = post({})
    gs = groups(root, {})
    if not gs:
        return None
    return split({}, root, 0), best(gs)[1]


_SEQ_RETRY_BUDGET = [4]  # sequential re-reads allowed per process, so retries cannot stretch a run


LIVE_TOTALS = {}  # company name -> exact live posting count of a Workday board read whole, logged by board_freshness


def workday(c):
    """Unofficial endpoint. Needs host, tenant, site. 'search' is a term or a list of terms; each
    term is queried separately (max_per_term results, default 60) and results are merged by id.
    'site' may also be a list of site paths under the same tenant - some subsidiaries post to a
    separate career site sharing the parent's Workday tenant (e.g. PGIM/Prudential: same host and
    tenant, "PGIM_Careers" vs "Careers"), and the same requisition can appear on both - tracking
    them as one company lets the existing repost-fingerprint matching recognize that instead of
    silently double-counting it as two unrelated postings under two different company names."""
    sites = c["site"] if isinstance(c["site"], list) else [c["site"]]
    terms = _terms(c)
    terms = [terms] if isinstance(terms, str) else terms
    cap = int(c.get("max_per_term", 60))
    ceiling = int(c.get("term_ceiling", 1000))
    out, seen = [], set()
    page = 20  # Workday's unofficial endpoint 400s on limit > 20 - confirmed by testing, not documented
    complete = True  # AND across terms/sites: one truncated one makes the whole listing untrustworthy for removal

    def post(site, term, offset, applied=None, limit=page):
        base = f"https://{c['host']}/wday/cxs/{c['tenant']}/{site}/jobs"
        return http(base, data={"appliedFacets": applied or {}, "limit": limit, "offset": offset, "searchText": term})

    def get(site, term, offset, applied=""):
        return post(site, term, offset, json.loads(applied) if applied else None)

    def first_page(st):
        site, term, applied = st
        d = get(site, term, 0, applied)  # raises on failure: nothing fetched yet, so the caller's error handling applies
        rows = list(d.get("jobPostings", []))
        total = d.get("total") if isinstance(d.get("total"), int) else None  # only the first page reliably carries total
        if st in whole:  # whole-board slice: its known size rules, plus one spare page in case the board grew
            limit = whole[st] + page
            return rows, (list(range(page, limit, page)) if len(rows) >= page else []), len(rows) < page, limit, None
        limit = max(cap, min(total, ceiling)) if total is not None else cap  # page past cap, up to ceiling
        if len(rows) < page or (total is not None and page >= total):
            return rows, [], True, limit, total
        if total and total + page < limit:  # stop one spare page past the total; completeness then needs a short page
            return rows, list(range(page, total + page, page)), False, limit, None
        return rows, list(range(page, limit, page)), False, limit, total

    def later_page(task):
        site, term, applied, offset = task
        try:
            return get(site, term, offset, applied)
        except urllib.error.HTTPError as e:
            if e.code != 429:
                raise
            return None  # a page lost to rate limiting: keep the rest, mark the term incomplete

    # Slow tenants opt in via config "term_workers" (RBC answers in ~5s per request, so 16 sequential
    # multi-page terms took 4 min). Default stays 1: running every tenant's terms in parallel got
    # 429s on unrelated tenants from the shared per-IP load. map() keeps term order, so output is unchanged.
    whole = {}  # combo -> exact row count of a slice that is read whole (empty search, no term)
    expected = {}  # site -> row count a facet-sliced read must reach to count as complete
    read_whole = False  # True when at least one site is read as a whole board (no term search)
    if len(terms) > 1 and terms != [""] and not c.get("_terms_only"):
        # A board that fits under Workday's 2000-result cap is cheaper to read whole than to query term by term,
        # and returns a superset, so the title list is then applied only by the page filter. A bigger board is read
        # whole too when its true size is below board_read_max: straight through when offsets keep working past 2000
        # (PwC, Lowe's, CVS), or in facet slices when they do not (Citi, PNC, Booz Allen: offsets >= 2000 repeat page 0).
        small, bigsites, live = [], [], 0
        for site in sites:
            try:
                tot = post(site, "", 0, limit=1).get("total")
                if isinstance(tot, int) and tot <= int(c.get("full_board_max", 1999)):  # below 2000 the total is real
                    small.append(site)
                    live += tot
                elif isinstance(tot, int) and tot >= 2000:
                    bmax = int(c.get("board_read_max", 25000))
                    size = _probe_true_size(lambda off, s=site: get(s, "", off).get("jobPostings") or [], page,
                                            max_probe=bmax * 2)
                    if size == -1:
                        got = _facet_parts(lambda ap, s=site: post(s, "", 0, ap, limit=1))
                        if got and got[1] <= bmax:
                            for ap, n in got[0]:
                                whole[(site, "", json.dumps(ap, sort_keys=True))] = n
                            expected[site] = got[1]
                            bigsites.append(site)
                    elif size is not None and size <= bmax:
                        whole[(site, "", "")] = size
                        bigsites.append(site)
            except Exception:  # noqa: BLE001  probe failed: fall back to the term search for this site
                whole = {k: v for k, v in whole.items() if k[0] != site}
                expected.pop(site, None)
                if site in bigsites:
                    bigsites.remove(site)
        if len(small) == len(sites):
            LIVE_TOTALS[c["name"]] = live
        if small or bigsites:
            cap, ceiling = 2000, 2000
            read_whole = True
        elif len(small) < len(sites):
            ceiling = min(ceiling, int(c.get("big_board_ceiling", 300)))  # 78 terms x deep paging is slow and trips 429s
        combos = []
        for site in sites:
            if site in small:
                combos.append((site, "", ""))
            elif site in bigsites:
                combos += [k for k in whole if k[0] == site]
            else:
                combos += [(site, term, "") for term in terms]
    else:
        combos = [(site, term, "") for site in sites for term in terms]
    # One flat pool of term_workers x page_workers threads serves first pages and then every remaining page of every
    # term, so short terms never leave threads idle behind a long one (nested per-term pools did).
    tw = max(1, min(int(c.get("term_workers", 3 if len(combos) > 20 else 1)), len(combos)))
    workers = tw * max(1, int(c.get("page_workers", 3)))
    if whole and all(k in whole for k in combos):  # a whole-board read is one long page queue: page_workers (default 12)
        workers = max(1, int(c.get("page_workers", 12)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        firsts = list(pool.map(first_page, combos))
        tasks = [st + (off,) for st, f in zip(combos, firsts) for off in f[1]]
        later = iter(pool.map(later_page, tasks))
    results = []
    for st, (rows_all, offsets, done, limit, total) in zip(combos, firsts):
        lost = exhausted = False
        have = {r.get("externalPath") for r in rows_all}
        for _off in offsets:
            d = next(later)
            if exhausted:
                continue
            if d is None:
                lost = True
                continue
            rows = d.get("jobPostings", [])
            if rows and all(r.get("externalPath") in have for r in rows):
                exhausted = True  # past the end Workday answers with page 0 again: nothing new is left
                continue
            rows_all.extend(rows)
            have.update(r.get("externalPath") for r in rows)
            if len(rows) < page:
                exhausted = True  # ran out of rows before hitting the limit
        # complete only if no page was lost and we reached the term's last result (not just the cap/ceiling)
        results.append((rows_all, done or ((not lost) and (exhausted or (total is not None and limit >= total)))))
    per_site = {}
    for (site, _term, _ap), (rows, term_complete) in zip(combos, results):
        for j in rows:
            path = j.get("externalPath")
            key = (site, path)
            if not path or not j.get("title") or key in seen:  # some rows are placeholder cards with no title/path
                continue
            seen.add(key)
            per_site[site] = per_site.get(site, 0) + 1
            out.append(dict(id=path, title=j["title"], location=_workday_location(j.get("locationsText"), path),
                            url=f"{c.get('url_base') or 'https://' + c['host']}/{site}{path}", site=site,
                            posted=_workday_posted(j.get("postedOn")),
                            posted_floor=_workday_floor(j.get("postedOn"))))
        complete = complete and term_complete
    for site, want in expected.items():  # facet slices must add up to the board: a short count means postings the
        if per_site.get(site, 0) < float(c.get("facet_coverage_min", 0.998)) * want:  # facet does not cover (or a mid-read change), never a complete read
            complete = False
    if not complete and read_whole and c.get("term_supplement") and not c.get("_seq_retry") and not c.get("_terms_only"):
        # Facet slices can miss postings the facets do not cover (Citi): add what the configured title terms find.
        extra, _ = workday({**c, "_terms_only": True})
        have = {(j.get("site"), j["id"]) for j in out}
        out += [j for j in extra if (j.get("site"), j["id"]) not in have]
    if not complete and read_whole and not c.get("_seq_retry") and _SEQ_RETRY_BUDGET[0] > 0:
        # Parallel paging on a live board repeats and skips rows (Truist/Wells Fargo read 1-3% short while a
        # one-page-at-a-time read gets all of it), so re-read a short whole-board once, sequentially, and merge.
        _SEQ_RETRY_BUDGET[0] -= 1
        retry_out, retry_complete = workday({**c, "_seq_retry": True, "page_workers": 1, "term_workers": 1})
        merged = {(j.get("site"), j["id"]): j for j in out}
        for j in retry_out:
            merged.setdefault((j.get("site"), j["id"]), j)
        return list(merged.values()), retry_complete
    return out, complete


def oracle(c):
    """Oracle Recruiting Cloud (Fusion HCM) - unofficial/undocumented endpoint. Needs host, site
    (Oracle's siteNumber, e.g. "CX_1001"). Same per-term paged search shape as workday(), but
    Oracle's quirks (reverse-engineered against a real tenant, not in any doc):
      - the search term goes in finder as "keyword=", not a top-level searchText param;
      - limit/offset MUST live inside the finder string too - Oracle silently ignores them as
        top-level query params and always returns a fixed first page of 25;
      - expand=requisitionList is required or the response has only facet metadata, no jobs."""
    base = f"https://{c['host']}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
    terms = _terms(c)
    terms = [terms] if isinstance(terms, str) else terms
    cap = int(c.get("max_per_term", 60))
    ceiling = int(c.get("term_ceiling", 1000))
    page = 50

    def fetch_term(term, cap, ceiling):
        rows_all, offset, limit, total = [], 0, cap, None
        while offset < limit:
            finder = f"findReqs;siteNumber={c['site']},limit={page},offset={offset}"
            if term:
                finder += f",keyword={term}"
            url = base + "?" + urllib.parse.urlencode({"onlyData": "true", "expand": "requisitionList", "finder": finder})
            d = http(url)
            items = d.get("items") or [{}]
            rows = items[0].get("requisitionList") or []
            rows_all.extend(rows)
            if offset == 0 and isinstance(items[0].get("TotalJobsCount"), int):
                total = items[0]["TotalJobsCount"]
                limit = max(cap, min(total, ceiling))  # page past cap, up to ceiling, so a broad term can still complete
            offset += page
            if len(rows) < page or (total is not None and offset >= total):
                return rows_all, True  # ran out of rows before hitting the limit
        return rows_all, False

    if len(terms) > 1 and terms != [""]:
        # A board small enough to read whole is cheaper than one query per term and returns a superset, so the
        # title list is then applied only by the page filter (same trade as workday()).
        try:
            d = http(base + "?" + urllib.parse.urlencode({"onlyData": "true", "expand": "requisitionList",
                                                          "finder": f"findReqs;siteNumber={c['site']},limit=1,offset=0"}))
            tot = ((d.get("items") or [{}])[0]).get("TotalJobsCount")
        except Exception:  # noqa: BLE001  probe failed: fall back to the term search
            tot = None
        if isinstance(tot, int) and tot <= int(c.get("full_board_max", 1900)):
            combos = [("", max(cap, 2000), 2000)]
        elif isinstance(tot, int) and tot <= int(c.get("board_read_max", 25000)):
            # a big board whose total is real (JPMorgan ~7,300): offsets work to the end, so read it once, page by
            # page in parallel, instead of 78 keyword searches; a page lost to a 429 leaves the read incomplete
            def board_page(off):
                finder = f"findReqs;siteNumber={c['site']},limit={page},offset={off}"
                url = base + "?" + urllib.parse.urlencode({"onlyData": "true", "expand": "requisitionList",
                                                           "finder": finder})
                try:
                    return ((http(url).get("items") or [{}])[0]).get("requisitionList") or []
                except urllib.error.HTTPError as e:
                    if e.code != 429:
                        raise
                    return None
            pages = _pool_map(board_page, range(0, tot + page, page), c.get("page_workers", 12))
            lost = any(p is None for p in pages)
            rows = [r for p in pages if p for r in p]
            combos = None
            results = [(rows, not lost)]
        else:
            # 78 terms x deep paging took over 30 min on JPMorgan, so big boards page shallower and run terms in parallel
            combos = [(t, cap, min(ceiling, int(c.get("big_board_ceiling", 300)))) for t in terms]
    else:
        combos = [(t, cap, ceiling) for t in terms]
    if combos is not None:
        workers = max(1, min(int(c.get("term_workers", 3 if len(combos) > 20 else 1)), len(combos)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(lambda x: fetch_term(*x), combos))
    out, seen = [], set()
    complete = True  # AND across terms: one truncated term makes the whole listing untrustworthy for removal
    for rows, term_complete in results:
        for j in rows:
            jid = str(j.get("Id") or "")
            if not jid or jid in seen:
                continue
            seen.add(jid)
            out.append(dict(id=jid, title=j.get("Title", "") or "", location=j.get("PrimaryLocation", "") or "",
                            url=f"https://{c['host']}/hcmUI/CandidateExperience/en/sites/{c['site']}/job/{jid}",
                            posted=(j.get("PostedDate") or "")[:10]))
        complete = complete and term_complete
    return out, complete


def personio(c):
    """Personio's public XML job feed - no auth, no API key. Needs 'slug' (the company subdomain
    in https://{slug}.jobs.personio.de). Verified live against a real tenant (ottonova.jobs.
    personio.de) on 2026-09-27, including a real Risk Management & Actuary posting - confirms the
    feed genuinely carries finance-relevant roles, not just this doc example.

    Each tenant must have turned the XML feed on themselves (Settings > Recruiting > Career page),
    so a candidate company with no career site on personio.de, or one that never enabled it, 404s
    or returns an empty <workzag-jobs/> - both look like "0 jobs" via --check, not an error, so
    verify a candidate by curling the URL directly before adding it to config.json, same as every
    other ATS here.

    The feed embeds the full description already (unlike Greenhouse/SmartRecruiters/Workday/
    Oracle, which need a second per-job detail call) - see the jobDescriptions/jobDescription/value
    CDATA blocks below - so describe() never needs a personio-specific branch."""
    raw = http(f"https://{c['slug']}.jobs.personio.de/xml?language=en", raw=True)
    root = ET.fromstring(raw)
    jobs = []
    for pos in root.findall("position"):
        jid = pos.findtext("id", "") or ""
        offices = [pos.findtext("office", "") or ""]
        offices += [o.text or "" for o in pos.findall("additionalOffices/office")]
        desc = " ".join(strip_html(v.text or "") for v in pos.findall("jobDescriptions/jobDescription/value"))
        jobs.append(dict(id=jid, title=pos.findtext("name", "") or "",
                         location=", ".join(o for o in offices if o),
                         url=f"https://{c['slug']}.jobs.personio.de/job/{jid}?language=en",
                         desc=desc, posted=(pos.findtext("createdAt", "") or "")[:10]))
    return jobs, True  # single uncapped call: always the full board


def goldman(c):
    """Goldman Sachs' own careers site (higher.gs.com) - unofficial GraphQL gateway, reverse-engineered
    and verified live 2026-10-02 (not in any doc). No config beyond 'search' terms. `experiences` must
    be non-empty (an empty list is a validation error); the list call already returns descriptionHtml,
    so describe() needs no goldman branch. `posted` is lastPostedDate (the real posting day; createdDate trails it by a day)."""
    terms = _terms(c)
    terms = [terms] if isinstance(terms, str) else terms
    cap = int(c.get("max_per_term", 100))
    ceiling = int(c.get("term_ceiling", 1000))
    page = 50
    query = ("query GetRoles($searchQueryInput: RoleSearchQueryInput!) { roleSearch(searchQueryInput: "
             "$searchQueryInput) { totalCount items { roleId jobTitle division descriptionHtml lastPostedDate createdDate "
             "compensation { minSalary maxSalary currency } locations { city state country } externalSource { sourceId } } } }")

    def call(term, size, number):
        return http("https://api-higher.gs.com/gateway/api/v1/graphql", data={
            "operationName": "GetRoles", "query": query, "variables": {"searchQueryInput": {
                "page": {"pageSize": size, "pageNumber": number},
                "sort": {"sortStrategy": "RELEVANCE", "sortOrder": "DESC"}, "filters": [],
                "experiences": ["PROFESSIONAL", "EARLY_CAREER"], "searchTerm": term}}})

    if len(terms) > 1:
        # The whole board (649 roles on 2026-10-11) is 4 calls at pageSize 200 (the gateway's maximum), against 78 term
        # searches of up to 4 pages each, and is a superset: the title list is then applied only by the page filter.
        try:
            tot = (((call("", 1, 0).get("data") or {}).get("roleSearch") or {}).get("totalCount"))
        except Exception:  # noqa: BLE001  probe failed: fall back to the term search
            tot = None
        if isinstance(tot, int) and tot <= int(c.get("full_board_max", 1900)):
            terms, page, cap, ceiling = [""], 200, 2000, 2000
    out, seen = [], set()
    complete = True
    for term in terms:
        offset, term_complete, limit, total = 0, False, cap, None
        while offset < limit:
            d = call(term, page, offset // page)
            if d.get("errors"):
                raise RuntimeError(f"goldman graphql: {d['errors'][0].get('message')}")
            rows = ((d.get("data") or {}).get("roleSearch") or {}).get("items") or []
            if offset == 0 and isinstance(((d.get("data") or {}).get("roleSearch") or {}).get("totalCount"), int):
                total = d["data"]["roleSearch"]["totalCount"]
                limit = max(cap, min(total, ceiling))  # page past cap, up to ceiling, so a broad term can still complete
            for j in rows:
                jid = str(j.get("roleId") or "")
                if not jid or jid in seen:
                    continue
                seen.add(jid)
                locs = [", ".join(x for x in (l.get("city"), l.get("state"), l.get("country")) if x)
                        for l in (j.get("locations") or [])]
                src = (j.get("externalSource") or {}).get("sourceId") or jid.split("_")[0]
                out.append(dict(id=jid, title=j.get("jobTitle", "") or "", location=" | ".join(locs),
                                url=f"https://higher.gs.com/roles/{src}",
                                posted=(j.get("lastPostedDate") or j.get("createdDate") or "")[:10],
                                desc=strip_html(j.get("descriptionHtml", "")) + _pay_text(
                                    (j.get("compensation") or {}).get("currency"), (j.get("compensation") or {}).get("minSalary"),
                                    (j.get("compensation") or {}).get("maxSalary"))))
            offset += page
            if len(rows) < page or (total is not None and offset >= total):
                term_complete = True
                break
        complete = complete and term_complete
    return out, complete


_SF_NO_PAGING = set()  # hosts whose RSS feed ignores startrow (page 2 repeated page 1), so a full first page is all a term gives


@_parallel_terms
def successfactors(c):
    """SAP SuccessFactors Career Site Builder tenants that expose the public RSS job feed. Needs
    host and locale (e.g. jobs.scotiabank.com / en_US). Verified live 2026-10-02 against Scotiabank,
    Standard Chartered and SMBC. Feed shape: /services/rss/job/?locale=..&keywords=(term)&startrow=N,
    20 items per page, each with the full description, link, guid and pubDate; the location is the
    trailing parenthetical of the title. Only tenants using the Career Site Builder front end have
    this feed (Moody's career8 login pages do not), so verify a host by curl before adding it."""
    terms = _terms(c)
    terms = [terms] if isinstance(terms, str) else terms
    cap = int(c.get("max_per_term", 60))
    page = 20
    out, seen = [], set()
    complete = True
    for term in terms:
        offset, term_complete, term_seen = 0, False, set()
        while offset < cap:
            if offset and c["host"] in _SF_NO_PAGING:
                term_complete = True  # the feed would only repeat page 1 (Scotiabank and Fitch, verified live 2026-10-11)
                break
            q = {"locale": c.get("locale", "en_US"), "startrow": offset}
            if term:
                q["keywords"] = f"({term})"
            raw = http(f"https://{c['host']}/services/rss/job/?" + urllib.parse.urlencode(q), raw=True, timeout=40,
                       headers={"Accept": "application/rss+xml, */*"})  # default json-only Accept gets a 406
            items = ET.fromstring(raw).findall("channel/item")
            fresh = 0
            for it in items:
                link = (it.findtext("link", "") or "").strip()
                parts = urllib.parse.urlsplit(link)
                link = urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))  # drop RSS tracking params
                jid = parts.path.rstrip("/").rsplit("/", 1)[-1]
                if not jid:
                    continue
                if jid not in term_seen:
                    term_seen.add(jid)
                    fresh += 1  # fresh is per search, so a page that only repeats earlier searches still pages on
                if jid in seen:
                    continue
                seen.add(jid)
                title = (it.findtext("title", "") or "").strip()
                m = re.match(r"^(.*)\s\(([^()]*)\)$", title)
                title, loc = (m.group(1), m.group(2)) if m else (title, "")
                try:
                    posted = parsedate_to_datetime(it.findtext("pubDate", "")).date().isoformat()
                except (TypeError, ValueError):
                    posted = ""
                out.append(dict(id=jid, title=title, location=loc, url=link, posted=posted,
                                desc=strip_html(it.findtext("description", ""))))
            if offset and items and not fresh:
                _SF_NO_PAGING.add(c["host"])  # a whole page of repeats: startrow is ignored, skip page 2 for the other terms
            offset += page
            if len(items) < page or not fresh:
                term_complete = True
                break
        complete = complete and term_complete
    return out, complete


def _icims_location(text):
    """iCIMS shows "US-NY-New York" / "PH-Makati City Manila" (country-[state-]city); rewrite it as
    "New York, NY, US" so the shared location filters read it like every other ATS."""
    parts = [x.strip() for x in (text or "").split("-", 2)]
    if len(parts) >= 2 and len(parts[0]) == 2 and parts[0].isalpha():
        return ", ".join(reversed(parts))
    return (text or "").strip()


def icims(c):
    """iCIMS career portals (server-rendered HTML job cards, no API). Needs 'hosts' (one or more
    portal hosts, e.g. MSCI splits global/us/uk/rsa across four). Verified live 2026-10-02 against
    MSCI. List pages carry title, id, location and posted date; the full description comes from each
    job page's JSON-LD block via describe(). Paged with pr=0,1,.. until a page has no cards."""
    hosts = c.get("hosts") or [c["host"]]
    cap_pages = int(c.get("max_pages", 20))
    out, seen = [], set()
    complete = True
    for host in hosts:
        for pr in range(cap_pages):
            raw = http(f"https://{host}/jobs/search?ss=1&in_iframe=1&pr={pr}", raw=True, timeout=40,
                       headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
            cards = raw.split('class="iCIMS_JobCardItem"')[1:]
            for card in cards:
                m = re.search(r'href="(https://[^"]+/jobs/(\d+)/[^"?]*)', card)
                if not m or m.group(2) in seen:  # one posting can appear on several of a tenant's portals
                    continue
                seen.add(m.group(2))
                title = re.search(r"<h3[^>]*>\s*(.*?)\s*</h3>", card, re.S)
                loc = (re.search(r"Job Locations</span>.*?<span[^>]*>\s*(.*?)\s*</span>", card, re.S)
                       or re.search(r">Locations?</span>\s*<span[^>]*>\s*(.*?)\s*</span>", card, re.S)  # Stifel-style cards
                       or re.search(r'field-label">Location : Location</span>\s*<span[^>]*>\s*(.*?)\s*</span>', card, re.S))  # WaFd header label
                posted = re.search(r'<span title="(\d{1,2})/(\d{1,2})/(\d{4})', card)
                where = _icims_location(strip_html(loc.group(1)) if loc else "")
                if not where:  # Berkley cards carry only a company name up top; the place sits in "Primary Location"
                    pl = re.search(r"Primary Location.*?<dd[^>]*>\s*<span[^>]*>\s*(.*?)\s*</span>", card, re.S)
                    where = _icims_location(strip_html(pl.group(1)) if pl else "")
                if not where:
                    # Lord Abbett / America First cards split the place into labelled City and State fields
                    # ("Location : City", "State/Province (Full Name)"); join them so US sites read "Roy, Utah".
                    parts = [strip_html(v) for lab, v in re.findall(
                        r'field-label">([^<]*(?:City|State)[^<]*)</span>.*?<span[^>]*>\s*(.*?)\s*</span>', card, re.S)]
                    where = ", ".join(dict.fromkeys(p for p in parts if p))
                out.append(dict(id=m.group(2), title=strip_html(title.group(1)) if title else "",
                                location=where,
                                url=m.group(1),
                                posted=f"{posted.group(3)}-{int(posted.group(1)):02d}-{int(posted.group(2)):02d}" if posted else ""))
            if not cards:
                break
        else:
            complete = False  # hit the page cap on this portal
    if c.get("jibe_host") and any(not j["posted"] for j in out):
        dates = _jibe_posted_dates(c["jibe_host"])
        for j in out:
            got = dates.get(j["id"], "")
            # the sitemap lastmod is an edit date, never before the posting; a later Jibe date is a repost
            if got and not j["posted"] and got <= (_icims_sitemap_dates(urllib.parse.urlsplit(j["url"]).netloc).get(j["id"]) or got):
                j["posted"], j["posted_source"] = got, "exact"
    return out, complete


def _jibe_posted_dates(host, max_pages=30):
    """{iCIMS job id: YYYY-MM-DD} from an employer's iCIMS Career Sites ("Jibe") front end, whose /api/jobs rows carry
    posted_date and an apply link with the iCIMS job id. Used where the iCIMS page's own datePosted is a render time
    (Emory) or the card has none (Rivian); checked live Dec 13 2026: careers.emory.edu, careers.rivian.com."""
    out = {}
    for page in range(1, max_pages + 1):
        try:
            d = http(f"https://{host}/api/jobs?page={page}&limit=100", headers={"Accept": "application/json"}, timeout=40)
        except Exception:  # noqa: BLE001  a bonus source: what was read still counts
            break
        rows = [r.get("data") or {} for r in d.get("jobs") or []]
        for j in rows:
            m = re.search(r"\.icims\.com/jobs/(\d+)/", j.get("apply_url") or "")
            posted = str(j.get("posted_date") or "")[:10]
            if m and iso_date(posted) == posted:
                out.setdefault(m.group(1), posted)
        if len(rows) < 100:
            break
    return out


_ICIMS_SITEMAPS = {}  # host -> {job id: lastmod date}; one sitemap fetch serves every describe() call of a run


def _icims_sitemap_dates(host):
    """{job id: YYYY-MM-DD} from the portal's /sitemap.xml lastmod values ({} if unreachable)."""
    if host not in _ICIMS_SITEMAPS:
        try:
            raw = http(f"https://{host}/sitemap.xml", raw=True, timeout=40, headers={"Accept": "application/xml, */*"}).decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001  a bonus source: the missing date just stays blank
            return {}
        _ICIMS_SITEMAPS[host] = {m.group(1): m.group(2) for m in re.finditer(r"/jobs/(\d+)/[^<]*</loc>\s*<lastmod>(\d{4}-\d\d-\d\d)", raw)}
    return _ICIMS_SITEMAPS[host]


def _icims_description(job):
    """(description, posted, source) from a job page's JSON-LD. The list card often has no posted date
    (Schwab's doesn't), so describe() returns the JSON-LD datePosted, which refines it for each new match.
    Some tenants (East West Bank, verified live 2026-10-11) stamp datePosted with the render time minus two
    years, which never lands on a whole minute while real values are midnight Eastern ("...T04:00:00.000Z");
    those fall back to the portal sitemap's lastmod, an update date, so it is labeled "approx"."""
    raw = http(job["url"] + "?in_iframe=1", raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
    m = re.search(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', raw, re.S)
    if not m:
        return "", "", ""
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return "", "", ""
    stamp = str(data.get("datePosted") or "")
    if re.match(r"\d{4}-\d\d-\d\dT\d\d:00:00(\.000)?Z?$", stamp) or re.match(r"\d{4}-\d\d-\d\d$", stamp):
        return strip_html(data.get("description", "")), stamp[:10], "exact"
    host = urllib.parse.urlparse(job["url"]).netloc
    approx = _icims_sitemap_dates(host).get(str(job["id"]), "")
    return strip_html(data.get("description", "")), approx, "approx" if approx else ""


_EIGHTFOLD_PCSX = set()  # hosts found on PCSX this run although their config has no "pcsx" flag


def _is_pcsx(c):
    return bool(c.get("pcsx")) or c.get("host") in _EIGHTFOLD_PCSX


def _eightfold_page(c, term, start):
    q = urllib.parse.urlencode({"domain": c["domain"], "start": start, "num": 10, "query": term})
    if c.get("request_gap"):
        time.sleep(float(c["request_gap"]))  # spaces requests for hosts that 429 on bursts (Microsoft)
    pcsx = lambda: http(f"https://{c['host']}/api/pcsx/search?{q}", headers={"Accept": "application/json"}).get("data") or {}  # noqa: E731
    if _is_pcsx(c):  # PCSX tenants (Qualcomm) reject /api/apply/v2 with 403 "Not authorized for PCSX"
        return pcsx()
    try:
        return http(f"https://{c['host']}/api/apply/v2/jobs?{q}", headers={"Accept": "application/json"})
    except urllib.error.HTTPError as e:
        if e.code != 403:
            raise
        try:  # a tenant moved to PCSX refuses the old endpoint (New York Life, 403 every run from 2026-12-15)
            d = pcsx()
        except Exception:  # noqa: BLE001  not PCSX either: report the original refusal
            raise e from None
        _EIGHTFOLD_PCSX.add(c.get("host"))
        print(f"! {c.get('name')} (eightfold): /api/apply/v2 refused, read through PCSX; set \"pcsx\": true in config", file=sys.stderr)
        return d


def _eightfold_detail(c, job_id):
    """Description HTML of one position; PCSX serves it from /api/pcsx/position_details."""
    hdr = {"Accept": "application/json"}
    if _is_pcsx(c):
        d = http(f"https://{c['host']}/api/pcsx/position_details?position_id={job_id}&domain={c['domain']}&hl=en", headers=hdr).get("data") or {}
        return d.get("jobDescription", "")
    return http(f"https://{c['host']}/api/apply/v2/jobs/{job_id}?domain={c['domain']}", headers=hdr).get("job_description", "")


def _eightfold_rows(c, rows, seen, out):
    """Appends the new positions of one Eightfold list page to out."""
    for j in rows:
        jid = str(j.get("id") or "")
        if not jid or jid in seen:
            continue
        seen.add(jid)
        locs = j.get("locations") or [j.get("location") or ""]
        posted = ""
        stamp = j.get("t_create") or j.get("creationTs")  # PCSX postedTs is a daily refresh stamp, creationTs the real start
        if stamp:
            posted = datetime.fromtimestamp(int(stamp), timezone.utc).date().isoformat()
        rel = j.get("positionUrl")
        out.append(dict(id=jid, title=j.get("name", "") or "", location=" | ".join(str(x) for x in locs if x),
                        url=j.get("canonicalPositionUrl") or (f"https://{c['host']}{rel}" if rel else f"https://{c['host']}/careers/job/{jid}"),
                        posted=posted))


def _eightfold_board(c):
    """Whole board: an empty query lists every position and page 1 states the count (HSBC 1364 on 2026-10-11, 137
    pages), so the other pages are fetched page_workers (default 3) at a time. 78 term searches of up to 10 pages each
    cost about 800 requests and 43 to 51 HTTP 429s on HSBC; the board read is 137 requests. None when the board is
    over full_board_max."""
    first = _eightfold_page(c, "", 0)
    total = first.get("count")
    if not isinstance(total, int) or total > int(c.get("full_board_max", 1900)):
        return None
    out, seen = [], set()
    _eightfold_rows(c, first.get("positions") or [], seen, out)
    for d in _pool_map(lambda st: _eightfold_page(c, "", st), range(10, total, 10), c.get("page_workers", 3)):
        _eightfold_rows(c, d.get("positions") or [], seen, out)  # a failed page raises: caller falls back to the term search
    return out, len(seen) >= total or _is_pcsx(c)  # PCSX pages overlap (Qualcomm 2082 listed, 2054 distinct), so every page read is complete


@_parallel_terms(board=_eightfold_board)
def eightfold(c):
    """Eightfold career sites (static assets on static.vscdn.net) - public /api/apply/v2/jobs endpoint.
    Needs host and domain (e.g. careers.newyorklife.com / newyorklife.com). Verified live 2026-10-02
    against New York Life (279 jobs, whole board) and HSBC (portal.careers.hsbc.com, thousands of jobs,
    so it opts into 'search' terms). The endpoint caps every page at 10 results whatever `num` says,
    so it pages with start += 10, once per search term (no 'search' key = the whole board, capped by
    max_per_term). With several terms a board under full_board_max is read whole instead (_eightfold_board).
    The list rows carry no description; describe() reads it from the per-job endpoint.
    Throttled hosts opt in with `partial_ok` (keep pages read when a term fails; stop after `max_term_failures`
    consecutive failed terms, default 3), `time_budget_s` (stop cleanly, listing incomplete) and `request_gap`
    (seconds before each request). Microsoft 429s on bursts and never completed a fetch before (2026-11-23)."""
    page = 10
    terms = _terms(c)
    terms = [terms] if isinstance(terms, str) else terms
    cap = int(c.get("max_per_term", 1500))
    ceiling = int(c.get("term_ceiling", 1000))
    out, seen = [], set()
    complete = True
    partial_ok = bool(c.get("partial_ok"))  # opt-in: a throttled board (Microsoft) keeps the pages it read instead of failing whole
    deadline = time.time() + float(c["time_budget_s"]) if c.get("time_budget_s") else None
    max_fail, fails, first_err = int(c.get("max_term_failures", 3)), 0, None
    for term in terms:
        if deadline and time.time() > deadline:
            complete = False  # out of time: what was read is queued, nothing is closed on an incomplete listing
            break
        start, term_complete, limit = 0, False, cap
        try:
            while start < limit:
                if deadline and time.time() > deadline:  # checked per page: one term's 429 retries can outlast the budget
                    break
                d = _eightfold_page(c, term, start)
                total = d.get("count")
                if start == 0 and isinstance(total, int):
                    limit = max(cap, min(total, ceiling))  # page past cap, up to ceiling, so a broad term can still complete
                rows = d.get("positions") or []
                _eightfold_rows(c, rows, seen, out)
                start += page
                if len(rows) < page or (total is not None and start >= total):
                    term_complete = True
                    break
            fails = 0
        except Exception as e:  # noqa: BLE001
            if not partial_ok:
                raise
            first_err = first_err or e
            fails += 1
        complete = complete and term_complete
        if fails >= max_fail:  # the host is refusing us: stop instead of hammering it
            complete = False
            break
    if not out and first_err:
        raise first_err  # nothing read at all: a real failure, not an empty board
    return out, complete


def _talentbrew_first_index(raw):
    """The day a TalentBrew (Radancy) site first indexed a job, from its gtm_firstindex meta tag (M/D/YYYY), as an ISO
    date; "" when absent or in the future. Intuit's search cards and job pages carry no posted date or datePosted, so this
    is the closest the site gives: two Intuit pages read 2026-12-02 showed 12/1/2026 and 12/2/2026, while the page's
    own site-page-timestamp is a render time and is not used. Marked "approx" because it is the index date, not a
    published posting date."""
    m = re.search(r"<meta\b[^>]*firstindex[^>]*>", raw or "", re.I)
    d = m and re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", m.group(0))
    if not d:
        return ""
    try:
        day = date(int(d.group(3)), int(d.group(1)), int(d.group(2)))
    except ValueError:
        return ""
    return "" if day > date.today() else day.isoformat()


def _jsonld_description(url):
    """Description from a job page's schema.org JobPosting JSON-LD block (used by TalentBrew)."""
    raw = http(url, raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
    return _jsonld_text(raw)


def _jsonld_text(raw):
    for m in re.finditer(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', raw, re.S):
        try:
            data = json.loads(m.group(1))
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("description"):
            return strip_html(data["description"]) + _jsonld_pay(raw)
    return ""


def talentbrew(c):
    """Radancy TalentBrew career sites (job URLs like /en/job/<city>/<title>/<site id>/<job id>, search
    at /search-jobs). Needs host. Verified live 2026-10-02 against Moody's. The site's own AJAX
    endpoint /search-jobs/results returns JSON whose "results" field is the job-card HTML (title,
    location, MM/DD/YYYY posted, data-job-id) 50 per page with data-total-pages; the description
    comes from each job page's JSON-LD via describe()."""
    out, seen = [], set()
    total_pages = 1
    page = 1
    while page <= min(total_pages, int(c.get("max_pages", 40))):
        q = urllib.parse.urlencode({
            "ActiveFacetID": 0, "CurrentPage": page, "RecordsPerPage": 50, "Distance": 50, "RadiusUnitType": 0,
            "Keywords": "", "Location": "", "ShowRadius": "False", "IsPagination": "False", "FacetType": 0,
            "SearchResultsModuleName": "Search Results", "SearchFiltersModuleName": "Search Filters",
            "SortCriteria": 0, "SortDirection": 0, "SearchType": 5, "ResultsType": 0})
        d = http(f"https://{c['host']}/search-jobs/results?{q}", headers={"X-Requested-With": "XMLHttpRequest"}, timeout=40)
        h = d.get("results", "")
        m = re.search(r'data-total-pages="(\d+)"', h)
        if m:
            total_pages = int(m.group(1))
        for card in re.finditer(r'<a href="((?:/[^"/]+)*/job/[^"]+)"[^>]*? data-job-id="(\d+)"[^>]*>(.*?)</a>(\s*<div class="job-location">.*?</div>)?', h, re.S):
            jid = card.group(2)
            if jid in seen:
                continue
            seen.add(jid)
            body = card.group(3) + (card.group(4) or "")
            if c.get("filter") and c["filter"].casefold() not in html.unescape(card.group(1) + " " + strip_html(body)).casefold():
                continue
            title = re.search(r"<h2[^>]*>(.*?)</h2>", body, re.S)
            loc = re.search(r'class="job-location">(.*?)</(?:span|div)>', body, re.S)
            posted = re.search(r'class="job-date-posted">(\d{2})/(\d{2})/(\d{4})', body)
            out.append(dict(id=jid, title=strip_html(title.group(1) if title else card.group(3)),
                            location=strip_html(loc.group(1)) if loc else "",
                            url=f"https://{c['host']}{card.group(1)}",
                            posted=f"{posted.group(3)}-{posted.group(1)}-{posted.group(2)}" if posted else ""))
        page += 1
    return out, page > total_pages


def _avature_results_page(c, term_path, off):
    return http(f"https://{c['host']}/{c['list_path']}/{term_path}?jobOffset={off}", raw=True, timeout=40,
                headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")


def _avature_result_cards(raw, seen, out):
    """Appends the Deloitte-style cards of one list page to out (new ids only); returns the page's card count."""
    arts = raw.split('class="article--result')[1:]
    for a in arts:
        m = re.search(r'<a href="([^"]+/JobDetail/[^"]+/(\d+))"[^>]*>\s*(.*?)\s*</a>', a, re.S)
        if not m or m.group(2) in seen:
            continue
        seen.add(m.group(2))
        spans = [strip_html(x) for x in re.findall(r'<span>\s*(.*?)\s*</span>', a, re.S)]
        out.append(dict(id=m.group(2), title=strip_html(m.group(3)), url=html.unescape(m.group(1)),
                        location=spans[-1] if spans else "", posted=""))
    return len(arts)


def _avature_board(c):
    """Whole board of a Deloitte-style tenant: the blank search lists every job (about 1400 on 2026-10-11, 140 pages
    of 10, while the page only says "999+"). Every page up to full_board_max is queued on page_workers (default 12)
    threads and the queue stops at the first short page, so one stalled request (they hang for 30s now and then)
    never holds a whole round back. None when the tenant is another variant or the board is over full_board_max."""
    if c.get("variant") != "results":
        return None
    page, limit = int(c.get("page_size", 10)), int(c.get("full_board_max", 1900))
    end = []  # offsets of short pages seen so far; any page after the first of them is past the board

    def get(off):
        if end and off > min(end):
            return ""
        raw = _avature_results_page(c, "", off)
        if raw.count('class="article--result') < page:
            end.append(off)
        return raw

    out, seen = [], set()
    # a failed page raises, so the caller falls back to the term search
    for raw in _pool_map(get, range(0, limit, page), c.get("page_workers", 12)):
        if _avature_result_cards(raw, seen, out) < page:
            return out, True
    return None


@_parallel_terms(board=_avature_board)
def avature(c):
    """Avature career sites with a server-rendered list page. Needs host and list_path (the tenant's
    job-list page, e.g. "careers/OpenRoles"; it differs per tenant). Verified live 2026-10-02 against
    Two Sigma. 10 results per page, paged with jobOffset; each result is an <article class="article
    article--result"> holding the JobDetail link (title), then one <span class="paragraph_inner-span">
    per field, the first being the location. Descriptions come from each JobDetail page's JSON-LD."""
    out, seen = [], set()
    offset, page = 0, int(c.get("page_size", 10))
    cap = int(c.get("max_jobs", 1000))
    dates = {}
    if c.get("feed"):
        # Two Sigma's RSS feed carries real pubDates but only its 20 oldest roles (paging params are ignored),
        # so newer jobs keep a blank `posted` here; describe() finds theirs with a quoted-title feed search (_avature_feed_date).
        try:
            for it in ET.fromstring(http(f"https://{c['host']}/{c['list_path']}/feed/", raw=True, timeout=40,
                                         headers={"Accept": "application/rss+xml, */*"})).findall("channel/item"):
                try:
                    dates[(it.findtext("link", "") or "").rstrip("/").rsplit("/", 1)[-1]] = parsedate_to_datetime(
                        it.findtext("pubDate", "")).date().isoformat()
                except (TypeError, ValueError):
                    pass
        except Exception:  # noqa: BLE001  the feed is a bonus; the list pages are the source of truth
            pass
    if c.get("variant") == "table":
        # National Bank of Canada: <tr> rows (title link, then location and attendance cells), 20 per page, whole board
        # about 400 jobs (verified live 2026-11-25); offsets step by the page size.
        page = int(c.get("page_size", 20))
        for off in range(0, int(c.get("max_jobs", 1000)), page):
            raw = http(f"https://{c['host']}/{c['list_path']}/?jobOffset={off}", raw=True, timeout=40,
                       headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
            rows = raw.split('data-map="job-detail-link"')[1:]
            for r in rows:
                m = re.search(r'href="([^"]+/JobDetail/[^"]+/(\d+))"[^>]*title="([^"]*)"', r)
                if not m or m.group(2) in seen:
                    continue
                seen.add(m.group(2))
                loc = re.search(r"<td>\s*(.*?)\s*</td>", r, re.S)
                out.append(dict(id=m.group(2), title=strip_html(html.unescape(m.group(3))), url=html.unescape(m.group(1)),
                                location=strip_html(loc.group(1)) if loc else "", posted=""))
            if len(rows) < page:
                break
        else:
            return out, False

        def sites(j):  # "N possible locations" hides the cities; the detail page lists them (verified live 2026-11-25)
            try:
                m = re.search(r"<strong>Location\(s\):</strong>\s*(.*?)\s*</div>",
                              http(j["url"], raw=True, timeout=40).decode("utf-8", "ignore"), re.S)
                return strip_html(m.group(1)) if m else j["location"]
            except Exception:  # noqa: BLE001  keep the vague label; the scout still sees the job
                return j["location"]
        multi = [j for j in out if "possible locations" in j["location"]]
        for j, loc in zip(multi, _pool_map(sites, multi, c.get("page_workers", 4))):
            j["location"] = loc
        return out, True
    if c.get("variant") == "results":
        # Deloitte-style: <article class="article--result "> cards (title link, then Org | Entity | Location spans),
        # 10 per page, about 1000 jobs firm-wide, so each search term is paged separately (verified live 2026-10-11).
        complete = True
        for term in _terms(c):
            for off in range(0, int(c.get("max_per_term", 200)), page):
                try:
                    raw = _avature_results_page(c, urllib.parse.quote(term), off)
                except Exception:  # noqa: BLE001
                    complete = False
                    break
                if _avature_result_cards(raw, seen, out) < page:
                    break
        return out, complete

    def get(off):
        return http(f"https://{c['host']}/{c['list_path']}?jobOffset={off}", raw=True, timeout=40,
                    headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")

    pages = {}  # offset -> html already fetched
    if c.get("variant") == "details":
        # Macquarie states its total on page 1 (591 results, 9 per page: 66 pages took 140s one after another), so
        # the other pages are independent: fetch them side by side (page_workers, default 4), then parse in order.
        pages[0] = get(0)
        total = re.search(r'(\d+) results"', pages[0])
        if total:
            offs = list(range(page, min(int(total.group(1)), cap), page))
            pages.update(zip(offs, _pool_map(get, offs, c.get("page_workers", 4))))
    while offset < cap:
        raw = pages.pop(offset, None) or get(offset)
        arts = raw.split('class="article article--result')[1:]
        for a in arts:
            if c.get("variant") == "details":
                # Macquarie-style cards: JobDetail?jobId=N link, then icon rows for ID, location, "dd Mon yyyy" posted date
                m = re.search(r'<a class="link" href="([^"]+JobDetail\?jobId=(\d+))"[^>]*>\s*(.*?)\s*</a>', a, re.S)
                if not m or m.group(2) in seen:
                    continue
                seen.add(m.group(2))
                loc = re.search(r'alt="Office Location:"[^>]*>\s*<p>\s*(.*?)\s*</p>', a, re.S)
                pd = re.search(r'alt="Posted Date:"[^>]*>\s*<p>\s*(.*?)\s*</p>', a, re.S)
                posted = ""
                try:
                    posted = datetime.strptime(strip_html(pd.group(1)), "%d %b %Y").date().isoformat() if pd else ""
                except ValueError:
                    pass
                out.append(dict(id=m.group(2), title=strip_html(m.group(3)), url=html.unescape(m.group(1)),
                                location=strip_html(loc.group(1)) if loc else "", posted=posted))
                continue
            m = re.search(r'<a class="link" href="([^"]+/JobDetail/[^"]+/(\d+))"[^>]*>\s*(.*?)\s*</a>', a, re.S)
            if not m or m.group(2) in seen:
                continue
            seen.add(m.group(2))
            spans = re.findall(r'<span class="paragraph_inner-span">\s*(.*?)\s*</span>', a, re.S)
            # Bloomberg-style cards have no paragraph spans; the location sits in <span class="list-item-location"> (verified 2026-10-11)
            alt = re.search(r'class="list-item-location">\s*(.*?)\s*</span>', a, re.S)
            out.append(dict(id=m.group(2), title=strip_html(m.group(3)), url=html.unescape(m.group(1)),
                            location=strip_html(spans[0]) if spans else strip_html(alt.group(1)) if alt else "",
                            posted=dates.get(m.group(2), "")))
        offset += page
        if len(arts) < page:
            return out, True
    return out, False


def _avature_feed_date(c, job):
    """Posting date of one job from the tenant's RSS feed, "" if absent. The feed ignores paging and sorting and
    only ever returns its 20 oldest items, but its `search` filter is honored, so a quoted exact title narrows it
    to the job itself (verified live 2026-10-11 on Two Sigma: 40 of 40 undated jobs found, pubDate = posting day;
    Bloomberg's /careers/SearchJobs/feed/ behaves the same, 40 of 40 found and dates rise with job id)."""
    title = re.sub(r"[^A-Za-z0-9 ]", " ", job.get("title") or "").strip()
    if not title:
        return ""
    url = f"https://{c['host']}/{c['list_path']}/feed/?search={urllib.parse.quote(chr(34) + title + chr(34))}"
    try:
        root = ET.fromstring(http(url, raw=True, timeout=40, headers={"Accept": "application/rss+xml, */*"}))
    except Exception:  # noqa: BLE001  a bonus source: the missing date just stays blank
        return ""
    for it in root.findall("channel/item"):
        if (it.findtext("link", "") or "").rstrip("/").rsplit("/", 1)[-1] == str(job["id"]):
            try:
                return parsedate_to_datetime(it.findtext("pubDate", "")).date().isoformat()
            except (TypeError, ValueError):
                return ""
    return ""


def _kpmg_cards(raw, seen, out):
    """Appends the job cards of one KPMG list page to out (new ids only); returns (cards on the page, new ones)."""
    cards = raw.split('<a href="/jobdetail/?jobId=')[1:]
    new = 0
    for a in cards:
        jid = re.match(r"(\d+)", a)
        if not jid or jid.group(1) in seen:
            continue
        seen.add(jid.group(1))
        new += 1
        t = re.search(r'<div class="h5 text-dark-grey">\s*(.*?)\s*</div>', a, re.S)
        l = re.search(r'<div class="text-xs text-dark-grey">\s*([^<]*?\|[^<]*?)\s*</div>', a, re.S)
        out.append(dict(id=jid.group(1), title=strip_html(t.group(1)) if t else "",
                        url=f"https://www.kpmguscareers.com/jobdetail/?jobId={jid.group(1)}",
                        location=strip_html(l.group(1)).split("|", 1)[-1].strip() if l else "", posted=""))
    return len(cards), new


def _kpmg_page(term, pg):
    return http(f"https://www.kpmguscareers.com/job-search/?keyword={urllib.parse.quote(term)}&spage={pg}",
                raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")


def _kpmg_board(c):
    """Whole KPMG board: an empty keyword lists every job (870 on 2026-10-11, 73 pages of 12) and page 1 states the
    total in <span data-action="count">, so the other pages are fetched side by side (page_workers, default 4)."""
    first = _kpmg_page("", 1)
    m = re.search(r'data-action="count">(\d+)<', first)
    if not m or int(m.group(1)) > int(c.get("full_board_max", 1900)):
        return None
    out, seen = [], set()
    n_pages = -(-int(m.group(1)) // 12)
    # The list repeats some jobs (870 cards, 786 distinct) and now and then one read moves a repeat across a page
    # boundary and drops a distinct job (1 read in 6), so the board is read board_passes (default 2) times and merged.
    for p in range(int(c.get("board_passes", 2))):
        pages = [first] if p == 0 else []
        # a failed page raises, so the caller falls back to the term search rather than returning a partial board
        pages += _pool_map(lambda pg: _kpmg_page("", pg), range(1 if p else 2, n_pages + 1), c.get("page_workers", 4))
        for raw in pages:
            _kpmg_cards(raw, seen, out)
    return out, True


@_parallel_terms(board=_kpmg_board)
def kpmg(c):
    """KPMG US careers (WordPress, server-rendered). /job-search/?keyword=<term>&spage=<n> returns 12 cards per
    page; each card links /jobdetail/?jobId=N and carries a "Practice | Location" line. Verified live
    2026-10-11. `posted` stays blank (cards show no date). With several terms the whole board is read first
    (_kpmg_board) and the term search is only the fallback for a board over full_board_max."""
    out, seen, complete = [], set(), True
    for term in _terms(c):
        for pg in range(1, int(c.get("max_pages", 12)) + 1):
            try:
                raw = _kpmg_page(term, pg)
            except Exception:  # noqa: BLE001
                complete = False
                break
            n_cards, new = _kpmg_cards(raw, seen, out)
            if n_cards < 12 or not new:
                break
    return out, complete


def _adp_rm_headers(dom):
    """Headers for the ADP RM job-requisitions API: the career-site endpoint hands out a short-lived myJobsToken."""
    hdr = {"User-Agent": UA["User-Agent"], "Accept": "application/json"}
    site = http(f"https://myjobs.adp.com/public/staffing/v1/career-site/{dom}", headers=hdr)
    return dict(hdr, myjobstoken=site["myJobsToken"], rolecode="manager", Referer="https://myjobs.adp.com/")


def _adp_rm_detail(c, job_id):
    """(description html, posted) from the per-requisition search-meta endpoint (the one the job page itself calls).
    The list's postingDate is always empty, but this carries postingInstructions[].timestampLastPosted, the date the
    job page's "posted" age is computed from; it moves if the requisition is re-posted."""
    d = http(f"https://my.adp.com/myadp_prefix/mycareer/public/staffing/v1/job-requisitions/search-meta/{job_id}?tz=America/New_York",
             headers=_adp_rm_headers(c["domain"]))
    req = (d.get("jobRequisitions") or [{}])[0]
    stamps = [str(p.get("timestampLastPosted") or "")[:10] for p in req.get("postingInstructions") or []]
    posted = max((x for x in stamps if re.match(r"\d{4}-\d\d-\d\d$", x)), default="")
    return req.get("requisitionDescription") or "", posted


def adp_rm(c):
    """ADP Recruiting Management career sites (myjobs.adp.com/<domain>/cx). The career-site endpoint hands out a
    short-lived myJobsToken that the job-requisitions API needs as a header (plus rolecode and Referer); the list call
    already carries the description but its postingDate is empty, so describe() reads the real posting date from the
    requisition's search-meta endpoint (_adp_rm_detail). Needs `domain` (e.g. "vnbcareers"). Verified live 2026-10-11
    against Valley National (187 jobs) and BankUnited (96 jobs)."""
    dom = c["domain"]
    h2 = _adp_rm_headers(dom)
    out, seen, skip, top = [], set(), 0, 50
    sel = "reqId,jobTitle,publishedJobTitle,jobDescription,jobQualifications,postingDate,requisitionLocations"
    while skip < int(c.get("max_jobs", 1500)):
        d = http("https://my.adp.com/myadp_prefix/mycareer/public/staffing/v1/job-requisitions/apply-custom-filters"
                 f"?$orderby=postingDate%20desc&$select={sel}&$top={top}&$skip={skip}&tz=America/New_York", headers=h2)
        rows = d.get("jobRequisitions") or []
        for r in rows:
            rid = str(r.get("reqId"))
            if rid in seen:
                continue
            seen.add(rid)
            locs = []
            for l in r.get("requisitionLocations") or []:
                a = l.get("address") or {}
                parts = [a.get("cityName"), (a.get("countrySubdivisionLevel1") or {}).get("codeValue"), (a.get("country") or {}).get("codeValue")]
                locs.append(", ".join(p for p in parts if p))
            out.append(dict(id=rid, title=r.get("publishedJobTitle") or r.get("jobTitle") or "",
                            url=f"https://myjobs.adp.com/{dom}/cx/job-details?reqId={rid}", location=" | ".join(locs),
                            posted=(r.get("postingDate") or "")[:10],
                            desc=strip_html((r.get("jobDescription") or "") + " " + (r.get("jobQualifications") or ""))))
        if len(rows) < top:
            return out, True
        skip += top
    return out, False


def adp_wfn(c):
    """ADP Workforce Now recruitment sites (workforcenow.adp.com/mascsr/.../recruitment.html?cid=...). The public
    job-requisitions API needs no token: list pages ($top/$skip) carry title, postDate and locations, and the
    description comes from the per-requisition detail call in describe(). Needs `cid` (from the careers page's ADP
    link) and optional ccId. Verified live 2026-10-11 against Prosperity Bank (212 jobs) and Hanmi (14)."""
    cid, cc = c["cid"], c.get("ccId", "19000101_000001")
    base = "https://workforcenow.adp.com/mascsr/default/careercenter/public/events/staffing/v1/job-requisitions"
    hdr = {"User-Agent": UA["User-Agent"], "Accept": "application/json"}
    out, seen, skip, top = [], set(), 0, 20
    while skip < int(c.get("max_jobs", 1500)):
        d = http(f"{base}?cid={cid}&ccId={cc}&lang=en_US&locale=en_US&$top={top}&$skip={skip}", headers=hdr)
        rows = d.get("jobRequisitions") or []
        for r in rows:
            rid = str(r.get("itemID"))
            if rid in seen:
                continue
            seen.add(rid)
            locs = [((l.get("nameCode") or {}).get("shortName") or "") for l in r.get("requisitionLocations") or []]
            req = r.get("clientRequisitionID")
            own = next((f.get("stringValue") for f in (r.get("customFieldGroup") or {}).get("stringFields") or []
                        if (f.get("nameCode") or {}).get("codeValue") == "ExternalJobID"), None)
            tail = f"jobId={own}&lang=en_US&reqNum={req}" if own and req else f"jobId={req}&lang=en_US"  # the page opens only ADP's id
            out.append(dict(id=rid, title=r.get("requisitionTitle", ""),
                            url=f"https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?cid={cid}&ccId={cc}&{tail}",
                            location=" | ".join(x for x in locs if x), posted=(r.get("postDate") or "")[:10]))
        if not rows:
            return out, True
        skip += len(rows)
    return out, False


def ukg(c):
    """UKG Pro Recruiting job boards (<tenant>.rec.pro.ukg.net/<code>/JobBoard/<uuid>). POST JobBoardView/LoadSearchResults
    pages {Top, Skip} and returns title, locations, PostedDate and a BriefDescription (all describe() gets; the full text
    sits behind the JS-rendered detail page). Needs `board` (the JobBoard URL without trailing slash). Verified live
    2026-10-11 against Cathay Bank (112 jobs)."""
    board = c["board"].rstrip("/")
    out, seen, skip, top = [], set(), 0, 50
    while skip < int(c.get("max_jobs", 1500)):
        body = {"opportunitySearch": {"Top": top, "Skip": skip, "QueryString": "",
                                      "OrderBy": [{"Value": "postedDateDesc", "PropertyName": "PostedDate", "Ascending": False}],
                                      "Filters": []},
                "matchCriteria": {"PreferredJobs": [], "Educations": [], "LicenseAndCertifications": [], "Skills": [],
                                  "hasNoLicenses": False, "SkippedSkills": []}}
        d = http(f"{board}/JobBoardView/LoadSearchResults", data=body, headers={"Accept": "application/json"}, timeout=40)
        rows = d.get("opportunities") or []
        for r in rows:
            rid = str(r.get("Id"))
            if rid in seen:
                continue
            seen.add(rid)
            locs = []
            for l in r.get("Locations") or []:
                a = l.get("Address") or {}
                locs.append(", ".join(p for p in (a.get("City"), (a.get("State") or {}).get("Code"), (a.get("Country") or {}).get("Code")) if p))
            out.append(dict(id=rid, title=r.get("Title", ""), url=f"{board}/OpportunityDetail?opportunityId={rid}",
                            location=" | ".join(x for x in locs if x), posted=(r.get("PostedDate") or "")[:10],
                            desc=strip_html(r.get("BriefDescription") or "")))
        if not rows:
            return out, True
        skip += len(rows)
    return out, False


def peoplesoft_hrs(c):
    """Oracle PeopleSoft HCM Candidate Gateway (Fluid) career sites, e.g. careers.federatedhermes.com. A session
    GET of <host>/psc/EXT/EMPLOYEE/HRMS/c/HRS_HRAM_FL.HRS_CG_SEARCH_FL.GBL?FOCUS=Applicant&Page=HRS_APP_SCHJOB&SiteId=<n>
    yields ICSID/ICStateNum form state; a form POST with ICAction=HRS_SCH_WRK_FLU_HRS_SEARCH_BTN returns the first
    50 rows as server-rendered HTML, and ICAction=HRS_AGNT_RSLT_I$hdown$0 on that state returns the rest. Rows carry
    Job Title, Job ID, Location (city only), Department, Job Family and Posted Date (mm/dd/yyyy). The detail URL
    (Page=HRS_APP_JBPST_FL&JobOpeningId=<id>&PostingSeq=1) works in a fresh cookie session. Needs host; optional
    site (default 1), path. Verified live 2026-10-11 against Federated Hermes (65 jobs)."""
    base = "https://{}/{}".format(c["host"], c.get("path", "psc/EXT/EMPLOYEE/HRMS/c/HRS_HRAM_FL.HRS_CG_SEARCH_FL.GBL").strip("/"))
    site = c.get("site", 1)
    ua = {"User-Agent": BROWSER_UA}
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

    def get(url, form=None):
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        return opener.open(urllib.request.Request(url, data=data, headers=ua), timeout=40).read().decode("utf-8", "ignore")

    def state(page):
        sid = re.search(r"name='ICSID'[^>]*value='([^']*)'", page)
        num = re.search(r"name='ICStateNum'[^>]*value='(\d+)'", page)
        return (sid.group(1), num.group(1)) if sid and num else None

    try:
        page = get(f"{base}?FOCUS=Applicant&Page=HRS_APP_SCHJOB&SiteId={site}")
        st = state(page)
        if not st:
            return [], False
        page = get(base, {"ICStateNum": st[1], "ICAction": "HRS_SCH_WRK_FLU_HRS_SEARCH_BTN", "ICSID": st[0], "HRS_SCH_WRK_HRS_SCH_TEXT100": ""})
        total = re.search(r">\s*(\d+)\s*</span>\s*(?:<[^>]+>\s*)*jobs? found", page, re.I) or re.search(r"(\d+)\s*(?:<[^>]+>\s*)*jobs found", page, re.I)
        total = int(total.group(1)) if total else None
        if total and len(re.findall(r"id='SCH_JOB_TITLE\$\d+'", page)) < total and state(page):
            st = state(page)
            page = get(base, {"ICStateNum": st[1], "ICAction": "HRS_AGNT_RSLT_I$hdown$0", "ICSID": st[0]})
    except Exception:  # noqa: BLE001
        return [], False
    out, seen = [], set()
    for chunk in re.split(r"win0divSCH_JOB_TITLE\$\d+'", page)[1:]:
        f = {k.strip(): html.unescape(v).strip() for k, v in
             re.findall(r"class='ps-label'>([^<]+)</span></DIV><span class='ps_box-value'[^>]*>([^<]*)</span>", chunk[:4000])}
        jid, title = f.get("Job ID"), f.get("Job Title")
        if not jid or not title or jid in seen:
            continue
        seen.add(jid)
        pd = re.match(r"(\d+)/(\d+)/(\d{4})", f.get("Posted Date", ""))
        out.append(dict(id=jid, title=title, location=f.get("Location", ""),
                        url=f"{base}?Page=HRS_APP_JBPST_FL&Action=U&FOCUS=Applicant&SiteId={site}&JobOpeningId={jid}&PostingSeq=1",
                        posted=f"{pd.group(3)}-{int(pd.group(1)):02d}-{int(pd.group(2)):02d}" if pd else ""))
    return out, bool(out) and (total is None or len(out) >= total)


def csod(c):
    """Cornerstone OnDemand career sites (<corp>.csod.com/ux/ats/careersite/<site>/home?c=<corp>). The home page embeds
    a public bearer token and the API cloud ("token", "cloud" in its inline JSON); POST <cloud>rec-job-search/external/jobs
    with it returns requisitions (id, displayJobTitle, locations[{city,state,country}], postingEffectiveDate m/d/yyyy)
    in pages of pageNumber/pageSize. Needs corp; optional site (default 1). Verified live 2026-10-11 against
    FHLB Cincinnati (fhlbcin, 6 jobs, all Cincinnati OH)."""
    corp, site = c["corp"], int(c.get("site", 1))
    base = f"https://{corp}.csod.com"
    page = http(f"{base}/ux/ats/careersite/{site}/home?c={corp}", raw=True, headers={"User-Agent": BROWSER_UA}).decode("utf-8", "ignore")
    tok, cloud = re.search(r'"token"\s*:\s*"([^"]+)"', page), re.search(r'"cloud"\s*:\s*"([^"]+)"', page)
    if not tok or not cloud:
        return [], False
    hdr = {"Authorization": f"Bearer {tok.group(1)}", "User-Agent": BROWSER_UA}
    out, seen, pg, total = [], set(), 1, None
    while pg <= int(c.get("max_pages", 40)):
        body = dict(careerSiteId=site, careerSitePageId=site, pageNumber=pg, pageSize=25, cultureId=1, searchText="", cultureName="en-US",
                    states=[], countryCodes=[], cities=[], placeID="", radius=None, postingsWithinDays=None,
                    customFieldCheckboxKeys=[], customFieldDropdowns=[], customFieldRadios=[])
        try:
            d = (http(cloud.group(1).rstrip("/") + "/rec-job-search/external/jobs", data=body, headers=hdr) or {}).get("data") or {}
        except Exception:  # noqa: BLE001
            return out, False
        total = d.get("totalCount", total)
        reqs = d.get("requisitions") or []
        for r in reqs:
            rid = str(r.get("requisitionId"))
            if rid in seen:
                continue
            seen.add(rid)
            locs = ["{}, {}, {}".format(l.get("city") or "", l.get("state") or "", l.get("country") or "").replace(" ,", "").strip(" ,")
                    for l in r.get("locations") or []]
            pd = re.match(r"(\d+)/(\d+)/(\d{4})", r.get("postingEffectiveDate") or "")
            out.append(dict(id=rid, title=(r.get("displayJobTitle") or "").strip(), location="; ".join(dict.fromkeys(locs)),
                            url=f"{base}/ux/ats/careersite/{site}/home/requisition/{rid}?c={corp}",
                            posted=f"{pd.group(3)}-{int(pd.group(1)):02d}-{int(pd.group(2)):02d}" if pd else "",
                            desc=strip_html(r.get("externalDescription") or "")))
        if not reqs or (total is not None and len(seen) >= total):
            return out, True
        pg += 1
    return out, False


_MONTHS = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}


def _norm_posted(raw):
    """ISO date from a JSON-LD datePosted; Taleo CWS sometimes sends 'Tue Nov 03' or 'Tue Nov 03 00:00:00 EST 2026', which the page renders as 'NaNd ago'."""
    raw = str(raw or "").strip()
    if re.match(r"\d{4}-\d{2}-\d{2}", raw):
        return raw[:10]
    m = re.match(r"[A-Za-z]{3},? ([A-Za-z]{3}) (\d{1,2})\b", raw)
    if not m or m.group(1) not in _MONTHS:
        return ""
    ym = re.search(r"\b(20\d\d)\b", raw)
    today = datetime.now(timezone.utc).date()
    year = int(ym.group(1)) if ym else today.year
    try:
        d = date(year, _MONTHS[m.group(1)], int(m.group(2)))
    except ValueError:
        return ""
    if not ym and (d - today).days > 30:
        d = date(year - 1, d.month, d.day)  # a yearless date that far ahead is last year's
    return d.isoformat()


def taleo_cws(c):
    """Oracle Taleo Business Edition Career Center v2 (CWS) boards on <host>/<path>/ats/careers/v2, e.g.
    phh.tbe.taleo.net/phh01 for FHLBank Boston. A plain GET of searchResults?org=<org>&cws=<n> lists every open
    requisition on one page (no session cookie needed): accordion rows with a viewJobLink title anchor (rid in the
    URL) and the location in the next div. No posted date in the list. Needs host, path, org, cws. Verified live
    2026-10-11 against FHLBank Boston (4 jobs)."""
    base = f"https://{c['host']}/{c['path'].strip('/')}/ats/careers/v2"
    page = http(f"{base}/searchResults?org={c['org']}&cws={c['cws']}", raw=True, headers={"User-Agent": BROWSER_UA})
    page = page.decode("utf-8", "ignore") if isinstance(page, bytes) else page
    out, seen = [], set()
    for m in re.finditer(r'<h4 class="[^"]*head-title[^"]*"><a href="([^"]+)" class="viewJobLink">(.*?)</a></h4>\s*<div[^>]*>(.*?)</div>', page, re.S):
        url = html.unescape(m.group(1))
        rid = re.search(r"[?&]rid=(\d+)", url)
        if not rid or rid.group(1) in seen:
            continue
        seen.add(rid.group(1))
        out.append(dict(id=rid.group(1), title=strip_html(m.group(2)), url=url, location=strip_html(m.group(3)), posted=""))
    return out, "oracletaleocwsv2" in page  # the Career Center chrome is present, so an empty list is a real empty board


def taleo_be(c):
    """Oracle Taleo Business Edition career sites (TVAPP pages such as careers.zionsbancorp.com, job URLs
    /jobs/<slug>-<id>). The list is a saved search: POST /ajax/content/job_results?JobSearch.id=<id>&page_index=N
    returns JSON whose Result is the HTML of 10 job rows (title link, location, category). The AJAX layer rejects
    requests without a session cookie and the page's hidden #tsstoken sent as header tss-token, so one GET of the
    search page comes first. Needs host, search_id, site_name (TVAPP.property.site.short_name in the page source).
    No posted date is published. Verified live 2026-10-11 against Zions Bancorporation (101 jobs)."""
    base = f"https://{c['host']}"
    ua = {"User-Agent": BROWSER_UA}  # the site answers 403 to non-browser user agents
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    page = opener.open(urllib.request.Request(f"{base}/jobs/search/{c['search_id']}", headers=ua), timeout=40).read().decode("utf-8", "ignore")
    m = re.search(r'id\s*=\s*"tsstoken"\s*value\s*=\s*"([^"]+)"', page)
    if not m:
        return [], False
    hdr = dict(ua, **{"tss-token": m.group(1), "X-Requested-With": "XMLHttpRequest", "Referer": f"{base}/jobs/search/{c['search_id']}"})
    out, seen = [], set()
    max_pages, pg = int(c.get("max_pages", 60)), 0
    while pg < max_pages:
        pg += 1
        url = f"{base}/ajax/content/job_results?JobSearch.id={c['search_id']}&page_index={pg}&site-name={c['site_name']}&include_site=true"
        try:
            res = json.loads(opener.open(urllib.request.Request(url, data=b"", headers=hdr), timeout=40).read())
        except Exception:  # noqa: BLE001
            return out, False
        html_rows = res.get("Result") or ""
        rows = re.split(r'<div id="job_list_(\d+)"', html_rows)[1:]
        if not rows:
            return out, True
        total = re.search(r'id="jPaginateNumPages"[^>]*>(\d+)', html_rows)  # past the last page the server errors instead of returning nothing
        max_pages = min(max_pages, int(total.group(1))) if total else max_pages
        for jid, body in zip(rows[0::2], rows[1::2]):
            lm = re.search(r'<a href="([^"]+)" class="job_link[^"]*">(.*?)</a>', body, re.S)
            if not lm or jid in seen:
                continue
            seen.add(jid)
            loc = re.search(r'<span class="location">(.*?)</span>', body, re.S)
            out.append(dict(id=jid, title=strip_html(lm.group(2)), url=html.unescape(lm.group(1)),
                            location=strip_html(loc.group(1)) if loc else "", posted=""))
    return out, pg >= max_pages and bool(total)


def talentsoft(c):
    """Cegid Talentsoft career sites (e.g. jobs.ca-cib.com, job URLs /job/<slug>_<id>.aspx). Server-rendered list at
    <list_path>?LCID=2057&page=N (100 offer cards per page, each with contract, country and city items). Needs host
    and optional list_path (default /offre-de-emploi/liste-offres.aspx). No posted date is published (the page only
    shows a "Date de mise a jour" that varies per job and is never earlier than the posting), so describe() reads
    that from the detail page as an "approx" date. Verified live 2026-10-11 against Credit Agricole CIB (332 jobs)."""
    base = f"https://{c['host']}"
    path = c.get("list_path", "/offre-de-emploi/liste-offres.aspx")
    ua = {"User-Agent": BROWSER_UA, "Accept": "text/html, */*"}
    out, seen = [], set()
    for pg in range(1, int(c.get("max_pages", 30)) + 1):
        raw = http(f"{base}{path}?LCID=2057&page={pg}", raw=True, timeout=40, headers=ua).decode("utf-8", "ignore")
        cards = raw.split('class="ts-offer-card Layer"')[1:]
        fresh = 0
        for card in cards:
            m = re.search(r'ts-offer-card__title-link[^>]*href="([^"]+_(\d+)\.aspx)[^>]*>(.*?)</a>', card, re.S)
            if not m or m.group(2) in seen:
                continue
            seen.add(m.group(2))
            fresh += 1
            items = [strip_html(x) for x in re.findall(r"<li[^>]*>(.*?)</li>", card, re.S)]
            loc = ", ".join(x for x in reversed(items[1:3]) if x)  # items are contract, country, city
            out.append(dict(id=m.group(2), title=strip_html(m.group(3)), url=base + html.unescape(m.group(1)), location=loc, posted=""))
        if not fresh:  # past the last page the site repeats or empties the list
            return out, True
    return out, False


def bpce(c):
    """BPCE group WordPress career sites (recrutement.natixis.com). One POST to /app/wp-json/bpce/v1/search/jobs
    with a large `size` returns every job with its full HTML description, posting date and city, so there is no
    paging and describe() has nothing to fetch. Needs host. Country is "International" for non-French sites, in
    which case the region field holds the real country (e.g. "United States"). Applications go to a shared Oracle
    site whose public list is a stale subset, which is why the oracle fetcher is not used. Verified live
    2026-10-11 against Natixis (174 jobs, 16 in New York)."""
    base = f"https://{c['host']}"
    body = {"lang": "en", "keyword": "", "tax_sector": "", "tax_contract": "", "tax_place": "", "tax_job": "", "tax_experience": "",
            "tax_degree": "", "tax_brands": "", "tax_department": "", "tax_city": "", "tax_country": "", "tax_channel": "",
            "jobcode": "", "tax_community_job": "", "external": False, "userID": "", "from": 0, "size": int(c.get("max_jobs", 1000))}
    d = (post_following(f"{base}/app/wp-json/bpce/v1/search/jobs", body, timeout=60, headers={"User-Agent": BROWSER_UA}) or {}).get("data") or {}
    items = d.get("items") or []
    out = []
    for it in items:
        locs = []
        for l in it.get("localisations") or []:
            country = l.get("region") if l.get("country") == "International" else l.get("country")
            locs.append(", ".join(x for x in (l.get("city"), country) if x))
        out.append(dict(id=str(it.get("job_number") or it.get("post_id")), title=strip_html(it.get("title", "")),
                        url=base + ((it.get("link") or {}).get("url") or ""), location=" | ".join(locs),
                        posted=(it.get("date") or "")[:10], desc=strip_html(it.get("description", ""))))
    return out, bool(items) and len(items) >= int(d.get("total") or 0)


def paylocity(c):
    """Paylocity Recruiting job boards (recruiting.paylocity.com/recruiting/jobs/All/<guid>/<name>). The board page
    embeds every job in window.pageData ("Jobs": id, title, city/state, ISO PublishedDate, 110-char snippet), so one
    GET lists the lot with real posting dates; describe() reads the detail page's JSON-LD. Needs `board` (the board
    URL). Verified live 2026-10-11 against ConnectOne Bank (36 jobs)."""
    raw = http(c["board"], raw=True, timeout=40, headers={"Accept": "text/html, */*", "User-Agent": BROWSER_UA}).decode("utf-8", "ignore")
    m = re.search(r"window\.pageData\s*=\s*(\{.*?\});\s*\n", raw, re.S)
    if not m:
        return [], False
    out = []
    for j in json.loads(m.group(1)).get("Jobs") or []:
        loc = j.get("JobLocation") or {}
        place = ", ".join(x for x in (loc.get("City") or j.get("LocationName"), loc.get("State")) if x)
        out.append(dict(id=str(j["JobId"]), title=j.get("JobTitle", ""), location=place,
                        url=f"https://recruiting.paylocity.com/Recruiting/Jobs/Details/{j['JobId']}",
                        posted=(j.get("PublishedDate") or "")[:10]))

    def page_date(job):  # the job page's own datePosted is the posting date; the list date disagrees on some jobs
        try:
            raw = http(job["url"], raw=True, timeout=40, headers={"Accept": "text/html, */*", "User-Agent": BROWSER_UA}).decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001  keep the list date
            return ""
        d = _page_date(raw)
        return "" if d == date.today().isoformat() else d  # today's date is a render stamp, not a posting date

    with ThreadPoolExecutor(max_workers=int(c.get("page_workers", 8))) as pool:
        for job, d in zip(out, pool.map(page_date, out)):
            if d:
                job["posted"] = d
    return out, True


def deshaw(c):
    """D. E. Shaw's own careers site (Next.js, server-rendered). The job list is the set of
    /careers/<slug>-<id> links on /careers/choose-your-path; each job page embeds the full job as
    __NEXT_DATA__ JSON (jobData: displayName, jobLocations, description fields), so one page fetch per
    job gives title, location and description. Verified live 2026-10-02 (about 95 jobs). The
    "all-positions-in-..." slugs are category landing pages, not jobs, and are skipped. datePosted on
    the page is just the render time, so `posted` stays blank."""
    raw = http("https://www.deshaw.com/careers/choose-your-path", raw=True, timeout=40,
               headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
    paths = sorted(set(re.findall(r'href="(/careers/(?!all-positions)[a-z0-9-]+-\d{4})"', raw)))

    def one(path):
        page = http("https://www.deshaw.com" + path, raw=True, timeout=40,
                    headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
        jd = json.loads(m.group(1))["props"]["pageProps"]["jobData"]
        desc = jd.get("jobDescription") or {}
        text = " ".join(strip_html(x or "") for x in (desc.get("websiteDescription"), desc.get("responsibilitiesHtml"),
                                                       desc.get("peopleWeAreLookingForStr")))
        locs = [x.get("name", "") for x in (jd.get("jobMetadata") or {}).get("jobLocations") or []]
        return dict(id=str(jd["id"]), title=jd.get("displayName", ""), location=" | ".join(x for x in locs if x),
                    url="https://www.deshaw.com" + path, posted="", desc=text)

    out, complete = [], True
    with ThreadPoolExecutor(max_workers=6) as pool:
        for r in pool.map(lambda x: _try(one, x), paths):
            if r is None:
                complete = False  # a page failed: don't let a partial list close queued postings
            else:
                out.append(r)
    return out, complete


def _try(fn, arg):
    try:
        return fn(arg)
    except Exception:  # noqa: BLE001
        return None


def brassring(c):
    """Kenexa/IBM BrassRing "TGnewUI" career sites. Needs host, partnerid, siteid. Verified live
    2026-10-02 against UBS (jobs.ubs.com, about 530 jobs). The AJAX search needs a browser-like session,
    reverse-engineered from the page: (1) GET the search page with a cookie jar, which sets tg_session
    cookies; (2) the cookie tg_session_<partner>_<site> is the `encryptedsessionvalue` for every call;
    (3) every POST also needs header RFT = the hidden __RequestVerificationToken input (apply.js reads
    it the same way) plus Referer/Origin; (4) POST /Search/Ajax/MatchedJobs returns page 1 (50 jobs),
    POST /Search/Ajax/ProcessSortAndShowMoreJobs with pageNumber 2.. returns the rest. Each job is a
    Questions list of name/value pairs; the list call already includes the full jobdescription, so
    describe() needs no brassring branch. Location is formtext23 ("United States - New York")."""
    import http.cookiejar
    base = f"https://{c['host']}"
    pid, sid = str(c["partnerid"]), str(c["siteid"])
    ref = (f"{base}/TGnewUI/Search/home/HomeWithPreLoad?partnerid={pid}&siteid={sid}"
           f"&PageType=searchResults&SearchType=linkquery&LinkID={c.get('linkid', '')}")
    ua = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    page = opener.open(urllib.request.Request(ref, headers=ua), timeout=60).read().decode("utf-8", "ignore")
    tok = next(ck.value for ck in cj if ck.name == f"tg_session_{pid}_{sid}")
    rft = re.search(r'name="__RequestVerificationToken"[^>]*value="([^"]+)"', page).group(1)

    def post(path, body):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers={
            **ua, "Content-Type": "application/json; charset=UTF-8", "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json, text/javascript, */*; q=0.01", "Referer": ref, "Origin": base, "RFT": rft})
        return json.loads(opener.open(req, timeout=60).read())

    kw, loc = "FORMTEXT2,FORMTEXT21,AutoReq,Department,JobTitle", "FORMTEXT2,FORMTEXT23,Location"
    first = post("/TgNewUI/Search/Ajax/MatchedJobs", {
        "PartnerId": pid, "SiteId": sid, "Keyword": "", "Location": "", "KeywordCustomSolrFields": kw,
        "LocationCustomSolrFields": loc, "FacetFilterFields": None, "TurnOffHttps": False, "Latitude": 0,
        "Longitude": 0, "PowerSearchOptions": {"PowerSearchOption": []}, "encryptedsessionvalue": tok})
    total = int(first.get("JobsCount") or first.get("TotalJobsCount") or 0)
    rows = list((first.get("Jobs") or {}).get("Job") or [])
    page_no = 2
    while len(rows) < total and page_no <= int(c.get("max_pages", 40)):
        d = post("/TgNewUI/Search/Ajax/ProcessSortAndShowMoreJobs", {
            "partnerId": pid, "siteId": sid, "keyword": "", "location": "", "keywordCustomSolrFields": kw,
            "locationCustomSolrFields": loc, "linkId": "", "Latitude": 0, "Longitude": 0,
            "facetfilterfields": {"Facet": []}, "powersearchoptions": {"PowerSearchOption": []},
            "SortType": "LastUpdated", "pageNumber": page_no, "encryptedSessionValue": tok})
        got = (d.get("Jobs") or {}).get("Job") or []
        if not got:
            break
        rows.extend(got)
        page_no += 1
    out, seen = [], set()
    for j in rows:
        q = {x.get("QuestionName"): x.get("Value") for x in j.get("Questions") or []}
        jid = str(q.get("reqid") or "")
        if not jid or jid in seen:
            continue
        seen.add(jid)
        posted = ""
        try:
            posted = datetime.strptime(q.get("lastupdated") or "", "%d-%b-%Y").date().isoformat()
        except ValueError:
            pass
        out.append(dict(id=jid, title=strip_html(q.get("jobtitle") or ""), location=strip_html(q.get("formtext23") or ""),
                        url=j.get("Link") or ref, posted=posted, desc=strip_html(q.get("jobdescription") or ""),
                        posted_source="approx" if posted else ""))  # lastupdated is an update date: the detail page has no PostDate value
    return out, len(rows) >= total


def jibe(c):
    """iCIMS Career Sites ("Jibe") front ends - public /api/jobs?page=N&limit=100 on the careers host.
    Needs host and job_path (the site's public job URL prefix, e.g. "us/jobs"). Verified live 2026-10-02
    against Principal Financial (careers.principal.com, 139 jobs). Each job carries title, location
    fields, the full description/responsibilities/qualifications and an exact posted_date, so no
    describe() call is needed. Optional `params` (dict) adds the site's own list filters to every call,
    e.g. {"country": "United States"} for a global portal such as AXA's careers.axa.com."""
    out, seen = [], set()
    page, limit = 1, 100
    extra = ("&" + urllib.parse.urlencode(c["params"])) if c.get("params") else ""
    while page <= int(c.get("max_pages", 30)):
        d = http(f"https://{c['host']}/api/jobs?page={page}&limit={limit}{extra}", headers={"Accept": "application/json"}, timeout=40)
        rows = d.get("jobs") or []
        for r in rows:
            j = r.get("data") or {}
            jid = str(j.get("req_id") or j.get("slug") or "")
            if not jid or jid in seen:
                continue
            seen.add(jid)
            loc = j.get("full_location") or ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country_code")) if x)
            text = " ".join(strip_html(j.get(k) or "") for k in ("description", "responsibilities", "qualifications"))
            out.append(dict(id=jid, title=j.get("title", "") or "", location=loc or "",
                            url=f"https://{c['host']}/{c.get('job_path', 'jobs').strip('/')}/{j.get('slug') or jid}",
                            posted=str(j.get("posted_date") or j.get("create_date") or "")[:10], desc=text))
        if len(rows) < limit:
            return out, True
        page += 1
    return out, False


def amazon(c):
    """Amazon.jobs public /en/search.json (no login). One call per search term, 100 rows a page, newest first;
    `country` defaults to USA. Each row carries the full description and qualifications and a "Month D, YYYY"
    posted date, so no describe() call is needed. Verified live 2026-11-21 ("treasury": 28 hits)."""
    out, seen = [], set()
    complete = True
    cap = int(c.get("max_per_term", 200))
    for term in _terms(c):
        offset, term_done = 0, False
        while offset < cap:
            q = urllib.parse.urlencode({"base_query": term, "country": c.get("country", "USA"), "result_limit": 100,
                                        "offset": offset, "sort": "recent"})
            d = http(f"https://www.amazon.jobs/en/search.json?{q}", headers={"Accept": "application/json"}, timeout=40)
            rows = d.get("jobs") or []
            for r in rows:
                jid = str(r.get("id_icims") or "")
                if not jid or jid in seen:
                    continue
                seen.add(jid)
                try:
                    posted = datetime.strptime(r.get("posted_date") or "", "%B %d, %Y").date().isoformat()
                except ValueError:
                    posted = ""
                text = " ".join(strip_html(r.get(k) or "") for k in ("description", "basic_qualifications", "preferred_qualifications"))
                out.append(dict(id=jid, title=r.get("title", "") or "", location=r.get("normalized_location") or r.get("location") or "",
                                url="https://www.amazon.jobs" + (r.get("job_path") or f"/en/jobs/{jid}"), posted=posted, desc=text))
            offset += 100
            if len(rows) < 100 or offset >= int(d.get("hits") or 0):
                term_done = True
                break
        complete = complete and term_done
    return out, complete


_TALEO_AGE_BUCKETS = {1: (0, 0), 2: (1, 1), 3: (2, 7), 4: (8, 14), 5: (15, 21), 6: (22, 28)}  # POSTING_DATE filter id -> age range in days


def _taleo_page(c, page, age_bucket=None):
    """One page of the section's searchjobs POST, optionally limited to a POSTING_DATE age bucket id."""
    empty = lambda ids: [dict(id=i, selectedValues=[]) for i in ids]
    sel = empty(["POSTING_DATE", "LOCATION", "JOB_FIELD", "JOB_TYPE", "JOB_SCHEDULE", "JOB_LEVEL"])
    if age_bucket:
        sel[0]["selectedValues"] = [str(age_bucket)]
    body = {"multilineEnabled": False, "sortingSelection": {"sortBySelectionParam": "3", "ascendingSortingOrder": "false"},
            "fieldData": {"fields": {"KEYWORD": "", "LOCATION": ""}, "valid": True},
            "filterSelectionParam": {"searchFilterSelections": sel},
            "advancedSearchFiltersSelectionParam": {"searchFilterSelections": empty(["ORGANIZATION", "LOCATION", "JOB_FIELD", "JOB_NUMBER", "URGENT_JOB", "EMPLOYEE_STATUS", "STUDY_LEVEL", "WILL_TRAVEL", "JOB_SHIFT"])},
            "pageNo": page}
    return http(f"https://{c['host']}/careersection/rest/jobboard/searchjobs?lang=en&portal={c['portal']}", data=body, timeout=40,
                headers={"Accept": "application/json", "tz": "GMT-05:00", "tzname": "America/New_York", "X-Requested-With": "XMLHttpRequest"})


def _taleo_age_dates(c):
    """{job number: approx ISO date} for sections whose list has no date column. The POSTING_DATE filter (Today,
    Yesterday, Last 7/14/21/28 Days; honored even when the section shows no such facet) buckets each job's age, so
    the bucket midpoint is its date. Jobs older than 28 days stay undated. A failed call keeps what was found."""
    out = {}
    for bucket, (lo, hi) in _TALEO_AGE_BUCKETS.items():
        mid = (date.today() - timedelta(days=(lo + hi) // 2)).isoformat()
        for page in range(1, 9):
            try:
                d = _taleo_page(c, page, bucket)
            except Exception:  # noqa: BLE001
                return out
            rows = d.get("requisitionList") or []
            for r in rows:
                out.setdefault(str(r.get("contestNo") or r.get("jobId") or ""), mid)  # buckets are cumulative: the smallest one wins
            if len(rows) < int((d.get("pagingData") or {}).get("pageSize") or 25):
                break
    return out


def taleo(c):
    """Oracle Taleo Enterprise career sections - POST /careersection/rest/jobboard/searchjobs (25 per page).
    Needs host, section and portal (the number in the section's jobsearch.ftl?portal= URL). The list
    columns are title, locations (JSON string) and an exact posted date. Verified live 2026-10-02
    against Equitable (equitable.taleo.net, section eqh_1) and 2026-10-11 against Cincinnati Financial. Sections
    that order the columns differently (Cincinnati: job number, title, locations, no date) set "columns":
    [title, location, posted] indexes, -1 for a missing one; with no date column the jobs get an "approx" date
    from the POSTING_DATE age buckets (_taleo_age_dates, verified live 2026-10-11 on Cincinnati Financial; the
    detail page carries no date either)."""
    ti, li, pi = c.get("columns", [0, 1, 2])
    host, sec = c["host"], c["section"]
    out, seen, page, complete = [], set(), 1, False
    while page <= int(c.get("max_pages", 60)):
        d = _taleo_page(c, page)
        rows = d.get("requisitionList") or []
        for r in rows:
            jid = str(r.get("contestNo") or r.get("jobId") or "")
            if not jid or jid in seen:
                continue
            seen.add(jid)
            col = r.get("column") or []
            at = lambda i: col[i] if 0 <= i < len(col) else ""
            try:
                locs = json.loads(at(li)) if at(li) else []
                loc = "; ".join(locs) if isinstance(locs, list) else str(locs)
            except ValueError:
                loc = at(li)
            posted = ""
            try:
                posted = datetime.strptime(at(pi).strip(), "%b %d, %Y").date().isoformat() if at(pi) else ""
            except ValueError:
                pass
            out.append(dict(id=jid, title=strip_html(at(ti)), location=loc,
                            url=f"https://{host}/careersection/{sec}/jobdetail.ftl?job={jid}&lang=en", posted=posted))
        if len(rows) < int((d.get("pagingData") or {}).get("pageSize") or 25):
            complete = True
            break
        page += 1
    if pi < 0:
        dates = _taleo_age_dates(c)
        for j in out:
            if dates.get(j["id"]):
                j["posted"], j["posted_source"] = dates[j["id"]], "approx"
    return out, complete


def hrmdirect(c):
    """ClearCompany HRM Direct boards (e.g. Oppenheimer, opco.hrmdirect.com) - server-rendered list at
    /employment/job-openings.php, one detail page per req for location and description. No posted date is
    published, so first_seen stands in. Verified live 2026-10-03 (51 reqs)."""
    base = f"https://{c['host']}/employment"
    raw = http(f"{base}/job-openings.php?search=true&nohd=&dept=-1&office=-1&cust_sort1=-1", raw=True, timeout=40,
               headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
    if "job-opening.php?req=" not in raw and re.search(r"data-site-id|cc-widget", raw):
        # Oppenheimer's board read empty from Oct 22 to Dec 15 2026: HRM Direct now serves a ClearCompany widget
        # shell with no reqs in it, so say so loudly instead of passing for an empty board.
        raise ValueError(f"{c['host']} moved to a ClearCompany widget; use ats clearcompany with its apply.clearcompany.com site")
    out, seen = [], set()
    for req, title in re.findall(r"""<a href="job-opening\.php\?req=(\d+)[^"]*">([^<]+)</a>""", raw):
        if req in seen:
            continue
        seen.add(req)
        url = f"{base}/job-opening.php?req={req}&&nohd"
        page = http(url, raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
        page = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", page)
        text = strip_html(page)
        m = re.search(r"Location:\s*(.+?)\s+Type of Hire:", text)
        out.append(dict(id=req, title=strip_html(title), location=m.group(1) if m else "", url=url, posted="", desc=text[:30000]))
    return out, True


def commerzbank(c):
    """Commerzbank's own job board (jobs.commerzbank.com) - public POST api-jobs.commerzbank.com/search/ with
    an OData-style SearchParameters body; FirstItem is 1-based. Each item carries title, URI, locations and
    an exact PublicationStartDate. Verified live 2026-10-03 (450 jobs). The description comes from describe()."""
    out, seen, first, step = [], set(), 1, 100
    while first < int(c.get("max_jobs", 2000)):
        body = {"SearchParameters": {"FirstItem": first, "CountItem": step, "Sort": [{"Criterion": "PublicationStartDate", "Direction": "DESC"}],
                                     "MatchedObjectDescriptor": ["ID", "PositionTitle", "PositionURI", "PositionLocation.CountryName", "PositionLocation.CityName", "PublicationStartDate"]},
                "SearchCriteria": [], "LanguageCode": "EN"}
        d = http("https://api-jobs.commerzbank.com/search/", data=body, timeout=40,
                 headers={"Accept": "application/json", "Origin": "https://jobs.commerzbank.com", "Referer": "https://jobs.commerzbank.com/"})
        items = (d.get("SearchResult") or {}).get("SearchResultItems") or []
        for it in items:
            m = it.get("MatchedObjectDescriptor") or {}
            jid = str(m.get("ID") or it.get("MatchedObjectId") or "")
            if not jid or jid in seen:
                continue
            seen.add(jid)
            locs = ["{}, {}".format(x.get("CityName", ""), x.get("CountryName", "")).strip(", ") for x in m.get("PositionLocation") or []]
            out.append(dict(id=jid, title=m.get("PositionTitle", "") or "", location="; ".join(locs), url=m.get("PositionURI") or f"https://jobs.commerzbank.com/index.php?ac=jobad&id={jid}",
                            posted=str(m.get("PublicationStartDate") or "")[:10]))
        if len(items) < step:
            return out, True
        first += step
    return out, False


def dzbank(c):
    """DZ Bank's karriere.dzbank.de publishes the whole board, descriptions included, as one JSON array at
    /bin/dzbank/sapjobs.json (SuccessFactors behind it). Verified live 2026-10-03 (56 jobs, dd.mm.yyyy dates)."""
    rows = http("https://karriere.dzbank.de/bin/dzbank/sapjobs.json", timeout=40)
    out = []
    for r in rows:
        posted = ""
        try:
            posted = datetime.strptime(r.get("publiziert") or "", "%d.%m.%Y").date().isoformat()
        except ValueError:
            pass
        out.append(dict(id=str(r.get("jobReqId")), title=r.get("stellenbezeichnung", "") or "", location=r.get("standort", "") or "",
                        url=r.get("joblink") or "", posted=posted, desc=strip_html(r.get("beschreibung") or "")))
    return [j for j in out if j["id"] and j["url"]], True


SG_SITE = "https://careers.societegenerale.com"
SG_CACHE = HOME / "societegenerale_cache.json"
SG_OFFER_RE = re.compile(r"<url>\s*<loc>([^<]*/en/job-offers/[^<]+)</loc>\s*<lastmod>([^<]+)</lastmod>")
SG_LD_RE = re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.S)


def _sg_offer(url, lastmod):
    """One offer page's JobPosting JSON-LD as a cache row; None when the page has no JobPosting."""
    raw = http(url, raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
    for block in SG_LD_RE.findall(raw):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for node in (data.get("@graph", [data]) if isinstance(data, dict) else []):
            if node.get("@type") != "JobPosting":
                continue
            addr = (node.get("jobLocation") or {}).get("address") or {}
            place = ", ".join(p for p in (addr.get("addressLocality"), addr.get("addressRegion"), addr.get("addressCountry")) if p)
            title = html.unescape(node.get("title") or "")
            country = str(addr.get("addressCountry") or "")
            head, _, tail = title.rpartition(" - ")
            if head and country and tail.endswith(country):  # the page title ends with its own "City, State, Country"
                title = head
            posted, valid = (str(node.get(k) or "").replace("/", "-") for k in ("datePosted", "validThrough"))
            return dict(lastmod=lastmod, id=str((node.get("identifier") or {}).get("value") or ""), title=title, location=place, posted=posted, valid=valid)
    return None


def societegenerale(c):
    """Societe Generale's own careers site (Drupal). Its SmartRecruiters board is empty, so the sitemap lists every
    /en/job-offers/ URL with a lastmod and each page carries a JobPosting JSON-LD (title, city, country, datePosted,
    validThrough). Pages are fetched only when the sitemap lastmod changed; the row cache keeps hourly runs small and
    expired offers (about 60% of the sitemap) are dropped by validThrough. Verified live 2026-11-30 (601 offers, 36 US live)."""
    sitemap = http(SG_SITE + "/sitemap.xml", raw=True, timeout=60, headers={"Accept": "application/xml, text/xml, */*"}).decode("utf-8", "ignore")
    pairs = SG_OFFER_RE.findall(sitemap)
    if not pairs:
        raise RuntimeError("societegenerale sitemap lists no offers")
    cache = load_json(SG_CACHE, {})
    todo = [(u, lm) for u, lm in pairs if (cache.get(u) or {}).get("lastmod") != lm]
    complete = True
    if todo:
        with ThreadPoolExecutor(max_workers=int(c.get("page_workers", 6))) as pool:
            futures = {pool.submit(_sg_offer, u, lm): u for u, lm in todo}
            for fut in as_completed(futures):
                try:
                    row = fut.result()
                except Exception:
                    complete = False
                    continue
                if row:
                    cache[futures[fut]] = row
    live_urls = {u for u, _ in pairs}
    cache = {u: r for u, r in cache.items() if u in live_urls}
    atomic_json.write(str(SG_CACHE), cache)
    today = date.today().isoformat()
    out = [dict(id=r["id"], title=r["title"], location=r["location"], url=u, posted=r["posted"]) for u, r in cache.items()
           if r.get("id") and (not r.get("valid") or r["valid"] >= today)]
    return out, complete


def marketaxess(c):
    """MarketAxess serves its Greenhouse Harvest data through a public proxy: harvest.php?path=/jobs/ (opened_at,
    offices) and /job_posts/ (title, location, HTML content). Detail URL is /careers/current-openings/detail/<slug>-<job_id>.
    Verified live 2026-10-03 (6 open jobs)."""
    base = "https://www.marketaxess.com/harvest.php?path="
    hdr = {"Accept": "application/json"}
    opened = {str(j.get("id")): str(j.get("opened_at") or "")[:10] for j in http(base + "/jobs/", headers=hdr, timeout=40)}
    out = []
    for p in http(base + "/job_posts/", headers=hdr, timeout=40):
        jid = str(p.get("job_id") or p.get("id"))
        title = p.get("title", "") or ""
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
        out.append(dict(id=jid, title=title, location=(p.get("location") or {}).get("name", ""),
                        url=f"https://www.marketaxess.com/careers/current-openings/detail/{slug}-{jid}",
                        posted=opened.get(jid, ""), desc=strip_html(p.get("content") or "")))
    return out, True


def bofa_campus(c):
    """Bank of America student/campus programs (careers.bankofamerica.com/en-us/students): public
    /services/campusjobssearchservlet JSON, start/rows paging, no login. The lateral roles live on the Workday
    `Lateral-US` site, this is the separate analyst/intern/apprenticeship feed. Verified live 2026-12-01 (28 jobs);
    rows carry the full description and a MM/DD/YYYY posted date, so no describe() call is needed."""
    out, seen = [], set()
    start, rows_per = 0, 100
    while start < int(c.get("max_rows", 3000)):
        d = http(f"https://careers.bankofamerica.com/services/campusjobssearchservlet?search=getAllJobs&start={start}&rows={rows_per}",
                 headers={"Accept": "application/json"}, timeout=40)
        rows = d.get("jobsList") or []
        for r in rows:
            jid = str(r.get("jobRequisitionId") or "")
            if not jid or jid in seen or not r.get("postingTitle"):
                continue
            seen.add(jid)
            loc = ", ".join(x for x in (r.get("city"), r.get("state"), r.get("country")) if x)
            try:
                posted = datetime.strptime(r.get("postedDate") or "", "%m/%d/%Y").date().isoformat()
            except ValueError:
                posted = ""
            out.append(dict(id=jid, title=r["postingTitle"], location=loc,
                            url="https://careers.bankofamerica.com" + (r.get("jcrURL") or f"/en-us/students/job-detail/{jid}"),
                            posted=posted, desc=strip_html(r.get("jobDescriptionExternal") or "")))
        start += rows_per
        total = d.get("totalMatches")
        if len(rows) < rows_per or (isinstance(total, int) and start >= total):
            return out, True
    return out, False


_TAL_DESC_LABEL_RE = re.compile(r'hform_lbl_text"\s*>\s*((?:job|programme|program)\s+description)', re.I)
_TAL_TITLE_PAREN_RE = re.compile(r"\(([^()]+)\)\s*$")
_TAL_TITLE_DASH_RE = re.compile(r"\s[-\u2013\u2014]\s+")


def _tal_title_place(title):
    """The place a title ends with ("(Los Angeles)", "- London"), or "". A trailing segment that is neither a US site
    nor one the location filter rejects (a team name) is not read as a place."""
    m = _TAL_TITLE_PAREN_RE.search(title)
    seg = (m.group(1) if m else _TAL_TITLE_DASH_RE.split(title)[-1]).strip()
    if seg == title.strip():
        return ""
    return seg if _us_site(seg) or not _location_ok(seg, load_json(HOME / "config.json", {}).get("filters", {})) else ""


def _tal_fields(page):
    """Label -> value for the read-only form fields on a Tal.net posting page (Region, Location, Group, ...), plus the
    job description text (the field that follows the "Job description" label)."""
    fields = {}
    for m in re.finditer(r'hform_lbl_text"\s*>\s*(.*?)\s*</span>.*?form-control-static"[^>]*>\s*(.*?)\s*</div>', page, re.S):
        fields.setdefault(strip_html(m.group(1)), strip_html(m.group(2)))
    m = _TAL_DESC_LABEL_RE.search(page)
    i = m.start(1) if m else page.find("Job description")
    fields["_desc"] = strip_html(re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", page[i:]))[:30000] if i >= 0 else ""
    return fields


_TAL_OPP_LINK_RE = re.compile(r'<a\b[^>]*\bhref="([^"]*/opp/(\d+)-[^"]*)"[^>]*>(.*?)</a>', re.S | re.I)
_TAL_RESULTS_RE = re.compile(r"(\d+)\s+results?\s+match", re.I)


def _tal_board_page(page):
    """({id: (posting url, title)}, stated result count or None) from a Tal.net job board page. A posting can have
    more than one link (title and button); the longest link text is taken as its title."""
    found = {}
    for m in _TAL_OPP_LINK_RE.finditer(page):
        url, jid, text = html.unescape(m.group(1)), m.group(2), strip_html(m.group(3))
        if jid not in found or len(text) > len(found[jid][1]):
            found[jid] = (found.get(jid, (url, ""))[0], text)
    total = _TAL_RESULTS_RE.search(strip_html(page))
    return {k: v for k, v in found.items() if v[1]}, int(total.group(1)) if total else None


def tal(c):
    """Tal.net (Oleeo) candidate job boards, e.g. evercore.tal.net. Each board (vacancy N) publishes a public Atom feed at
    /vx/mobile-0/appcentre-1/candidate/jobboard/vacancy/N/feed (title, posting date, posting URL) and the career site's
    ALTCHA gate only guards applying, not reading. The feed has no place, so each posting page is read once for its
    Location (and Region) field and description, 8 at a time. Needs host and vacancies (board numbers, default [1]).
    Verified live 2026-10-11 against Evercore (vacancies 2 and 3: 96 jobs).
    Some sites publish no feed (Morgan Stanley's campus board answers the feed URL with an error). For those, set
    board_path to the site's own job board page with {n} for the board number, e.g.
    "vx/lang-en-GB/mobile-0/brand-2/candidate/jobboard/vacancy/{n}/adv/": that page links every posting as
    .../opp/<id>-<slug> with its title and states "<N> results match"; fewer links than N flags the list incomplete.
    The board page carries no posting date, so posted stays empty for those boards."""
    base = f"https://{c['host']}"
    ns = {"a": "http://www.w3.org/2005/Atom"}
    entries, listed_ok = {}, True
    board_path = c.get("board_path")
    for n in c.get("vacancies") or [1]:
        if board_path:
            page = http(f"{base}/{board_path.lstrip('/').format(n=n)}", raw=True, timeout=40,
                        headers={"Accept": "text/html, */*", "User-Agent": BROWSER_UA}).decode("utf-8", "ignore")
            found, total = _tal_board_page(page)
            for jid, (url, title) in found.items():
                entries.setdefault(jid, (urllib.parse.urljoin(base + "/", url), title, ""))
            listed_ok = listed_ok and (total is None or len(found) >= total)
            continue
        root = ET.fromstring(http(f"{base}/vx/mobile-0/appcentre-1/candidate/jobboard/vacancy/{n}/feed", raw=True, timeout=40,
                                  headers={"User-Agent": BROWSER_UA}))
        for e in root.findall("a:entry", ns):
            url = (e.findtext("a:id", "", ns) or "").strip()
            m = re.search(r"/opp/(\d+)-", url)
            if m:
                entries.setdefault(m.group(1), (url, (e.findtext("a:title", "", ns) or "").strip(), (e.findtext("a:published", "", ns) or "")[:10]))

    def one(item):
        jid, (url, title, posted) = item
        try:
            f = _tal_fields(http(url, raw=True, timeout=40, headers={"Accept": "text/html, */*", "User-Agent": BROWSER_UA}).decode("utf-8", "ignore"))
        except Exception:  # noqa: BLE001 - one bad posting page must not drop the board; flag the list incomplete instead
            return None
        loc = f.get("Location", "")
        region = f.get("Region", "")
        place = loc if not region or region in loc else f"{loc}, {region}" if loc else region
        if not place:  # campus sites label the place City or Country, or only name it in the title
            place = ", ".join(x for x in (f.get("City"), f.get("Country")) if x)
        if not place and c.get("place_from_title"):
            place = _tal_title_place(title)
        return dict(id=jid, title=title, url=url, posted=posted, desc=f["_desc"], location=place)

    with ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(one, entries.items()))
    ok = listed_ok and all(r is not None for r in rows)
    return [r for r in rows if r], ok and bool(entries)


def dayforce(c):
    """Dayforce candidate portals (jobs.dayforcehcm.com/<culture>/<namespace>/<board>). The portal's own search call
    POST /api/geo/<namespace>/jobposting/search pages 25 postings at a time (paginationStart = offset) with title,
    full description, exact posting timestamp and structured locations. It wants the NextAuth CSRF token from
    GET /api/auth/csrf (and its cookie) echoed in X-CSRF-Token, an ordinary session handshake. Needs namespace and
    board (jobBoardCode). Job page is <portal>/jobs/<jobPostingId>. Verified live 2026-10-11 against Interactive
    Brokers (182 jobs, about 77 with a US place)."""
    host, ns, board = c.get("host", "jobs.dayforcehcm.com"), c["namespace"], c["board"]
    portal = f"https://{host}/en-US/{ns}/{board}"
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    hdr = {"User-Agent": BROWSER_UA, "Accept": "application/json, text/plain, */*", "Referer": portal}
    tok = json.loads(opener.open(urllib.request.Request(f"https://{host}/api/auth/csrf", headers=hdr), timeout=40).read()).get("csrfToken", "")
    out, seen, start = [], set(), 0
    while start < int(c.get("max_jobs", 2000)):
        body = {"clientNamespace": ns, "jobBoardCode": board, "cultureCode": "en-US", "distanceUnit": 0, "paginationStart": start}
        d = json.loads(opener.open(urllib.request.Request(f"https://{host}/api/geo/{ns}/jobposting/search", data=json.dumps(body).encode(),
                                                          headers=dict(hdr, **{"Content-Type": "application/json", "X-CSRF-Token": tok})), timeout=60).read())
        rows = d.get("jobPostings") or []
        for r in rows:
            jid = str(r.get("jobPostingId") or "")
            if not jid or jid in seen:
                continue
            seen.add(jid)
            places = [l.get("formattedAddress") for l in r.get("postingLocations") or [] if l.get("formattedAddress")]
            if r.get("hasVirtualLocation"):
                places.append("Remote")
            out.append(dict(id=jid, title=(r.get("jobTitle") or "").strip(), location=" | ".join(places), url=f"{portal}/jobs/{jid}",
                            posted=str(r.get("postingStartTimestampUTC") or "")[:10], desc=strip_html(r.get("jobDescription") or "")))
        start += len(rows)
        if not rows or start >= int(d.get("maxCount") or 0):
            return out, True
    return out, False


def _rippling_text(d):
    desc = d.get("description")
    parts = list(desc.values()) if isinstance(desc, dict) else [desc or ""]
    return strip_html(" ".join(p for p in parts if isinstance(p, str)))


def _rippling_post(slug, jid):
    """One Rippling posting from its public job page https://ats.rippling.com/<slug>/jobs/<id>: the page's
    __NEXT_DATA__ props.pageProps.apiData.jobPost holds name, description {company, role} and createdOn (the
    exact creation time). The API detail /api/v2/board/<slug>/jobs/<id> it replaces answers 404 since late 2026
    (checked 2026-12-13 on six boards); the page was checked the same day on Order.co and Renaissance."""
    raw = http(f"https://ats.rippling.com/{slug}/jobs/{jid}", raw=True, timeout=40,
               headers={"Accept": "text/html, */*", "User-Agent": BROWSER_UA}).decode("utf-8", "ignore")
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', raw, re.S)
    if not m:
        return {}
    try:
        post = json.loads(m.group(1))["props"]["pageProps"]["apiData"]["jobPost"]
    except (ValueError, KeyError, TypeError):
        return {}
    return post if isinstance(post, dict) else {}


def rippling(c):
    """Rippling ATS boards (ats.rippling.com/<slug>/jobs). The page's own API /api/v2/board/<slug>/jobs lists every
    posting (pageSize 100, page is 0-based, totalPages stated) but carries no date or text, so each posting's
    job page is read too (_rippling_post): exact createdOn plus the description. Needs slug. Verified live
    2026-10-12 against Webull (23 jobs); detail source moved to the job page 2026-12-13."""
    items, seen, page, d = [], set(), 0, {}
    base = f"https://ats.rippling.com/api/v2/board/{c['slug']}/jobs"
    while page < int(c.get("max_pages", 50)):
        d = http(f"{base}?page={page}&pageSize=100", headers={"Accept": "application/json"}, timeout=40)
        for j in d.get("items") or []:
            if j.get("id") and j["id"] not in seen:
                seen.add(j["id"])
                items.append(j)
        page += 1
        if page >= int(d.get("totalPages") or 0):
            break
    complete = page >= int(d.get("totalPages") or 0) and len(items) >= int(d.get("totalItems") or 0)

    def one(j):
        try:
            det = _rippling_post(c["slug"], j["id"])
        except Exception:  # noqa: BLE001  a failed detail keeps the row, undated
            det = {}
        locs = [l.get("name") for l in j.get("locations") or [] if l.get("name")] or det.get("workLocations") or []
        if any((l.get("workplaceType") or "") == "REMOTE" for l in j.get("locations") or []):
            locs = locs + ["Remote"]
        return dict(id=j["id"], title=(j.get("name") or "").strip(), location=" | ".join(locs),
                    url=j.get("url") or f"https://ats.rippling.com/{c['slug']}/jobs/{j['id']}",
                    posted=str(det.get("createdOn") or "")[:10], desc=_rippling_text(det))
    return list(_pool_map(one, items, int(c.get("detail_workers", 6)))), complete


def careerpuck(c):
    """CareerPuck job boards (app.careerpuck.com/job-board/<slug>). The page's own call
    GET api.careerpuck.com/v1/public/job-boards/<slug> returns every posting in one response with full (entity
    encoded) content, location and an exact postedAt; one row per posting-location permalink. Needs slug. Verified
    live 2026-10-12 against Fortitude Re (35 rows)."""
    d = http(f"https://api.careerpuck.com/v1/public/job-boards/{c['slug']}", headers={"Accept": "application/json"}, timeout=40)
    out, seen = [], set()
    for j in d.get("jobs") or []:
        jid = str(j.get("permalink") or "")
        if not jid or jid in seen or j.get("status") not in (None, "public"):
            continue
        seen.add(jid)
        places = [j["location"]] if j.get("location") else [o.get("name") for o in j.get("offices") or [] if o.get("name")]  # offices lists every site of the role
        text = strip_html(j.get("content") or "")
        if j.get("salaryDescription"):
            text += " " + strip_html(j["salaryDescription"])
        out.append(dict(id=jid, title=(j.get("title") or "").strip(), location=" | ".join(dict.fromkeys(places)),
                        url=j.get("publicUrl") or f"https://app.careerpuck.com/job-board/{c['slug']}/job/{j.get('atsSourceId') or jid}",
                        posted=str(j.get("postedAt") or "")[:10], desc=text))
    return out, True


def ukg_ready(c):
    """UKG Ready / saashr career boards (secure<N>.saashr.com/ta/<id>.careers?ein_id=...). The page is a JS app over
    /ta/rest/ui/recruitment/companies/%7C<id>/job-requisitions, which pages {offset,size} and returns the first
    256 characters of each description (describe() reads the rest) and no posting date. Needs `board` (the careers URL with its ein_id). Verified live 2026-11-09 against Cambridge
    Savings Bank (26 jobs)."""
    host = re.match(r"(https://[^/]+)/ta/(\d+)\.careers", c["board"])
    base, cid = host.group(1), host.group(2)
    ein = (re.search(r"ein_id=(\d+)", c["board"]) or [None, ""])[1]
    out, offset, size = [], 0, 50
    while True:
        d = http(f"{base}/ta/rest/ui/recruitment/companies/%7C{cid}/job-requisitions?offset={offset}&size={size}&sort=desc&ein_id={ein}&lang=en-US",
                 headers={"Accept": "application/json"}, timeout=40)
        rows = d.get("job_requisitions") or []
        for j in rows:
            loc = j.get("location") or {}
            place = ", ".join(x for x in (loc.get("city"), loc.get("state")) if x)
            if j.get("is_remote_job"):
                place = (place + " | Remote") if place else "Remote"
            out.append(dict(id=str(j["id"]), title=(j.get("job_title") or "").strip(), location=place,
                            url=f"{base}/ta/{cid}.careers?ShowJob={j['id']}" + (f"&ein_id={ein}" if ein else ""), posted="",  # an empty ein_id= breaks the page
                            desc=strip_html(j.get("job_description") or "")))
        total = int((d.get("_paging") or {}).get("total") or 0)
        offset += size
        if not rows or offset >= total:
            return out, True


def _bamboohr_row(base, j):
    try:
        det = http(f"{base}/careers/{j['id']}/detail", headers={"Accept": "application/json"}, timeout=40)["result"]["jobOpening"]
    except Exception:  # noqa: BLE001  a failed detail keeps the row, undated
        det = {}
    loc = j.get("location") or {}
    place = ", ".join(x for x in (loc.get("city"), loc.get("state")) if x)
    if j.get("isRemote"):
        place = (place + " | Remote") if place else "Remote"
    return dict(id=str(j["id"]), title=(j.get("jobOpeningName") or "").strip(), location=place,
                url=f"{base}/careers/{j['id']}", posted=str(det.get("datePosted") or "")[:10], desc=strip_html(det.get("description") or ""))


def bamboohr(c):
    """BambooHR career pages (<slug>.bamboohr.com/careers). GET /careers/list returns every opening in one response
    (no paging) but no text or date, so each /careers/<id>/detail is read too: exact datePosted plus the description.
    Needs slug. Verified live 2026-10-17 against Splitit (4 jobs)."""
    base = f"https://{c['slug']}.bamboohr.com"
    d = http(f"{base}/careers/list", headers={"Accept": "application/json"}, timeout=40)
    rows = [j for j in d.get("result") or [] if j.get("id")]
    return list(_pool_map(lambda j: _bamboohr_row(base, j), rows, int(c.get("detail_workers", 4)))), True


def sitecore_search(c):
    """Sitecore Search (Discover) career sites, e.g. careers.kroll.com. The site's browser bundle carries a public
    apiKey and customerKey; the results widget POSTs to discover.sitecorecloud.io/discover/v2/<domain hash> with
    rfk_id rfkid_7 (the stock content_grid widget) and the entity name, and pages with offset/limit (100 per call,
    total_item stated). Rows carry job_url, exact posted_date and the full description. Needs discover_id (the part
    of customerKey after the dash), api_key and entity. Verified live 2026-10-12 against Kroll (366 jobs)."""
    url = f"https://discover.sitecorecloud.io/discover/v2/{c['discover_id']}"
    out, seen, offset, total = [], set(), 0, None
    while total is None or offset < total:
        body = {"context": {"page": {"uri": c.get("page_uri", "/listing-page")}, "locale": {"country": "us", "language": "en"}},
                "widget": {"items": [{"rfk_id": c.get("rfk_id", "rfkid_7"), "entity": c["entity"],
                                      "search": {"content": {}, "limit": 100, "offset": offset}}]}}
        w = (http(url, data=body, headers={"Authorization": c["api_key"]}, timeout=60).get("widgets") or [{}])[0]
        rows = w.get("content") or []
        total = int(w.get("total_item") or 0)
        for j in rows:
            jid = str(j.get("job_id") or j.get("id") or "")
            if not jid or jid in seen:
                continue
            seen.add(jid)
            city = j.get("job_primary_city") or ", ".join(j.get("job_city") or [])
            country = j.get("job_primary_country") or ", ".join(j.get("job_country") or [])
            loc = ", ".join(x for x in (city, j.get("job_primary_region") or "", country) if x)
            if j.get("working_mode") == "Remote":
                loc += " | Remote"
            out.append(dict(id=jid, title=(j.get("name") or "").strip(), location=loc, url=j.get("job_url") or "",
                            posted=str(j.get("posted_date") or "")[:10], desc=strip_html(j.get("job_description") or "")))
        offset += len(rows)
        if not rows:
            break
    return out, bool(total) and len(seen) >= total


_BALYASNY_SITE = "https://bambusdev.my.site.com"  # BAM's careers app lives on its Salesforce Experience Cloud site


def _balyasny_aura(classname, method, params):
    """One anonymous Salesforce Aura call to an @AuraEnabled Apex method the public careers page itself makes.
    The framework id (fwuid) and app build id are read from the /s/ page each time, so a Salesforce release
    does not break the call."""
    page = urllib.parse.unquote(http(_BALYASNY_SITE + "/s/", raw=True, timeout=40, headers={"User-Agent": BROWSER_UA}).decode("utf-8", "ignore"))
    m = re.search(r'"fwuid":"([^"]+)","loaded":\{"APPLICATION@markup://siteforce:communityApp":"([^"]+)"', page)
    if not m:
        raise ValueError("Balyasny Aura context not found")
    ctx = {"mode": "PROD", "fwuid": m.group(1), "app": "siteforce:communityApp", "dn": [], "globals": {}, "uad": True,
           "loaded": {"APPLICATION@markup://siteforce:communityApp": m.group(2)}}
    msg = {"actions": [{"id": "1;a", "descriptor": "aura://ApexActionController/ACTION$execute", "callingDescriptor": "UNKNOWN",
                        "params": {"namespace": "", "classname": classname, "method": method, "params": params,
                                   "cacheable": True, "isContinuation": False}}]}
    body = urllib.parse.urlencode({"message": json.dumps(msg), "aura.context": json.dumps(ctx), "aura.pageURI": "/s/", "aura.token": "null"}).encode()
    raw = http(_BALYASNY_SITE + "/s/sfsites/aura?r=2&aura.ApexAction.execute=1", data=body, raw=True, timeout=60,
               headers={"User-Agent": BROWSER_UA, "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"})
    act = (json.loads(raw).get("actions") or [{}])[0]
    if act.get("state") != "SUCCESS":
        raise ValueError(f"Balyasny Aura call failed: {act.get('error')}")
    return (act.get("returnValue") or {}).get("returnValue")


def balyasny(c):
    """Balyasny Asset Management's careers site is a Salesforce Experience Cloud (Aura) app with no REST feed, but
    its public Apex method BamJobRequisitionInfoDataService.searchJobRequisitions answers anonymous POSTs to
    /s/sfsites/aura with every open requisition (title, REQ number, per-position cities, relative "Posted N Days
    Ago"), so one call lists the lot. Job id is the Salesforce record id; describe() fetches the description with
    rolePage.getDescription(id). Detail page is /s/details?jobReq=<url title>_<REQ>. Verified live 2026-10-11
    (129 jobs, about 60 with a US city)."""
    rows = _balyasny_aura("BamJobRequisitionInfoDataService", "searchJobRequisitions",
                          {"isVendorPortal": False, "site": "BAM Website", "searchKey": "", "locationFilters": [],
                           "departmentFilter": [], "availableLocations": [], "experienceLevelFilter": []}) or []
    out = []
    for r in rows:
        cities = []
        for pos in r.get("Job_Requisition_Positions__r") or []:  # a role can list several offices, including secondary ones
            for loc in [pos.get("Location__r") or {}] + [(q.get("Location__r") or {}) for q in pos.get("Job_Requisition_Position_Locations__r") or []]:
                name = loc.get("External_Name__c")
                if name and name not in cities:
                    cities.append(name)
        req = r.get("Requisition_Number__c") or ""
        out.append(dict(id=r["Id"], title=r.get("Publish_Title__c") or r.get("Name") or "", location=" | ".join(cities),
                        url=f"{_BALYASNY_SITE}/s/details?jobReq={r.get('Job_Req_Title_in_URL__c') or ''}_{req}",
                        posted=_workday_posted(r.get("Posted_Ago__c"))))  # relative text, so the date is approximate
    return [j for j in out if j["title"]], bool(rows)


def phenom(c):
    """Phenom People career sites. POST https://<host>/widgets with ddoKey "refineSearch" after one GET of the
    search page for the session cookie. Needs host, ref_num (the site's refNum), page_id (the search page's
    pageId) and optionally path (search page path, default /us/en/search-results) and lang/country. The list
    carries title, location and an exact postedDate; descriptions come from each job page's JSON-LD.
    Verified live 2026-10-03 against Franklin Templeton (198 jobs)."""
    jar = CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    hdr = {"User-Agent": UA["User-Agent"]}
    host, country = c["host"], c.get("country", "us")
    opener.open(urllib.request.Request(f"https://{host}{c.get('path', '/us/en/search-results')}", headers=hdr), timeout=40).read()
    out, seen, offset, size = [], set(), 0, 50
    while offset < int(c.get("max_jobs", 2000)):
        body = {"sortBy": "", "subsearch": "", "from": offset, "jobs": True, "counts": True,
                "all_fields": ["category", "country", "state", "city", "type"], "pageName": "search-results", "size": size,
                "clearAll": False, "jdsource": "facets", "isSliderEnable": False, "pageId": c["page_id"], "siteType": "external",
                "keywords": "", "global": True, "selected_fields": {}, "sort": {"order": "desc", "field": "postedDate"},
                "lang": c.get("lang", "en_us"), "deviceType": "desktop", "country": country, "refNum": c["ref_num"], "ddoKey": "refineSearch"}
        raw = opener.open(urllib.request.Request(f"https://{host}/widgets", data=json.dumps(body).encode(),
                                                 headers=dict(hdr, **{"Content-Type": "application/json"})), timeout=40).read()
        data = json.loads(raw).get("refineSearch") or {}
        rows = (data.get("data") or {}).get("jobs") or []
        for r in rows:
            jid = str(r.get("jobSeqNo") or r.get("jobId") or "")
            if not jid or jid in seen:
                continue
            seen.add(jid)
            slug = re.sub(r"[^A-Za-z0-9]+", "-", r.get("title", "") or "").strip("-")
            out.append(dict(id=jid, title=r.get("title", "") or "", location=r.get("location") or r.get("cityStateCountry") or "",
                            url=f"https://{host}/{c.get('url_country', country)}/{c.get('lang', 'en_us')[:2]}/job/{jid}/{slug}",
                            posted=str(r.get("postedDate") or r.get("dateCreated") or "")[:10]))
        if len(rows) < size:
            return out, True
        offset += size
    return out, False


# UN duty stations carry no country, so keep only the US ones (PANAMA CITY is Panama, kept out here only for the UN)
UN_US_STATIONS = {"new york", "washington", "washington, d.c.", "washington d.c."}


def uncareers(c):
    """UN Secretariat careers.un.org (Inspira successor) - unofficial public JSON, found in the site bundle 2026-11-24 (not in any doc).
    One POST returns every open job with its description (423 on 2026-11-24, covers PD staff, CON, INT, GS, YPP exam rows).
    Needs host=careers.un.org. Agency graduate programmes (UNDP etc.) are separate boards."""
    host, page = c["host"], int(c.get("page_size", 200))
    out, seen, number, total = [], set(), 0, None
    while True:
        d = http(f"https://{host}/api/public/opening/jo/list/filteredV2/en", timeout=60, data={
            "filterConfig": {"jle": [], "jc": []},
            "pagination": {"page": number, "itemPerPage": page, "sortBy": "startDate", "sortDirection": -1}})
        body = d.get("data") or {}
        rows = body.get("list") or []
        total = body.get("count") if isinstance(body.get("count"), int) else total
        for j in rows:
            jid = str(j.get("jobId") or "")
            if not jid or jid in seen:
                continue
            seen.add(jid)
            where = " | ".join(x.get("description", "") for x in (j.get("dutyStation") or []) if x.get("description"))
            if not any(part.strip().lower() in UN_US_STATIONS for part in where.split("|")):
                continue
            dept = (j.get("dept") or {}).get("name", "")
            out.append(dict(id=jid, title=j.get("postingTitle") or j.get("jobTitle") or "", location=where,
                            url=f"https://{host}/jobSearchDescription/{jid}", posted=str(j.get("startDate") or "")[:10],
                            desc=strip_html(f"{dept}. {j.get('jobDescription') or ''}")))
        number += 1
        if len(rows) < page or (total is not None and len(seen) >= total):
            return out, total is None or len(seen) >= total
        if number > 20:
            return out, False


USE_MIRRORS = True  # workday_local.py turns this off: its job is the Workday listing itself
MIRRORED = set()  # companies this process read from the employer's career site instead of Workday
_US_LOCATION = re.compile(r"United States|\bUSA\b|, US\b")


def _workday_id(c, apply_url):
    """(site, path) in the exact form the Workday listing uses, from a career site's apply link; None if it is not
    this company's board, so a mirror row can never get an id Workday would not."""
    parts = urllib.parse.urlsplit((apply_url or "").strip())
    m = re.match(r"^/(?:[a-z]{2}-[A-Z]{2}/)?(?:recruiting/([^/]+)/)?([^/]+)(/job/.+?)(?:/apply)?/?$", parts.path)
    if parts.netloc.lower() != c["host"].lower() or not m:
        return None
    if m.group(1) and m.group(1).lower() != str(c.get("tenant", "")).lower():  # a shared host: another employer's job
        return None
    sites = c["site"] if isinstance(c["site"], list) else [c["site"]]
    site = next((s for s in sites if s.lower() == m.group(2).lower()), None)
    return (site, m.group(3)) if site else None


def _mirror_row(c, found, title, location, career_url, posted, posted_source=""):
    site, path = found
    row = dict(id=path, title=title, location=location, site=site, posted=posted, career_url=career_url,
               url=f"{c.get('url_base') or 'https://' + c['host']}/{site}{path}")
    if posted and posted_source:
        row["posted_source"] = posted_source
    return row


def _mirror_date_agrees(mirror_date, estimate="", floored=False, today=None):
    """True when a career site's exact posting date fits what Workday's own listing says. A Phenom career site can
    show a newer date after the employer refreshes a posting (about 1 in 100, Dec 2026 check), so the date is
    taken only when Workday's "Posted N Days Ago" estimate is within a day of it, or "30+ Days Ago" and the
    date is at least that old. With no Workday reading at all, the career site's date stands."""
    try:
        d = date.fromisoformat(mirror_date)
    except (TypeError, ValueError):
        return False
    if estimate:
        try:
            return abs((d - date.fromisoformat(estimate)).days) <= 1
        except ValueError:
            return False
    if floored:
        return d <= (today or date.today()) - timedelta(days=FLOOR_AGE_DAYS - 1)
    return True


def _phenom_mirror(c):
    m = c["mirror"]
    host, search = m["host"], m["path"]
    base = search.rsplit("/", 1)[0]  # "/us/en/search-results" -> "/us/en", where job pages live
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()), CareerRedirects())
    hdr = {"User-Agent": UA["User-Agent"]}
    page = opener.open(urllib.request.Request(f"https://{host}{search}", headers=hdr), timeout=40).read().decode("utf-8", "ignore")

    def setting(key):
        hit = re.search(r'"%s"\s*:\s*"([^"]+)"' % key, page)
        if not hit:
            raise ValueError(f"{host}: no {key} on the search page")
        return hit.group(1)
    body = {"sortBy": "", "subsearch": "", "jobs": True, "counts": True, "pageName": "search-results", "size": 100,
            "all_fields": ["category", "country", "state", "city", "type"], "clearAll": False, "jdsource": "facets",
            "isSliderEnable": False, "pageId": setting("pageId"), "siteType": "external", "keywords": "", "global": True,
            "selected_fields": {}, "sort": {"order": "desc", "field": "postedDate"}, "lang": setting("locale"),
            "deviceType": "desktop", "country": setting("country"), "refNum": setting("refNum"), "ddoKey": "refineSearch"}
    out, seen, offset = [], set(), 0
    while offset < int(m.get("max_jobs", 6000)):
        raw = opener.open(urllib.request.Request(f"https://{host}/widgets", data=json.dumps(dict(body, **{"from": offset})).encode(),
                                                 headers=dict(hdr, **{"Content-Type": "application/json"})), timeout=60).read()
        data = json.loads(raw).get("refineSearch") or {}
        rows = (data.get("data") or {}).get("jobs") or []
        for r in rows:
            found = _workday_id(c, r.get("applyUrl"))
            if not found or found in seen:
                continue
            seen.add(found)
            places = [p for p in (r.get("multi_location") or []) if isinstance(p, str)]
            location = next((p for p in places if _US_LOCATION.search(p)), r.get("location") or r.get("cityStateCountry") or "")
            slug = re.sub(r"[^A-Za-z0-9]+", "-", r.get("title") or "").strip("-")
            # postedDate is the Workday posting day: same day as startDate for 887 of 912 postings on 37 career sites
            # (Dec 13 2026), most of the rest one day apart, the drift startDate itself shows. The page's own
            # JSON-LD datePosted is a render date on many of these sites, so only the list value is used.
            posted = str(r.get("postedDate") or "")[:10]
            out.append(_mirror_row(c, found, r.get("title") or "", location, f"https://{host}{base}/job/{r.get('jobSeqNo')}/{slug}",
                                   posted, "exact" if iso_date(posted) == posted else ""))
        offset += len(rows)
        if not rows or offset >= int(data.get("totalHits") or 0):
            break
    return out


def _talentbrew_mirror(c):
    """TalentBrew lists carry no Workday link, so only postings that pass the filters are opened to read it."""
    filters = load_json(HOME / "config.json", {}).get("filters", {})
    listed, _ = talentbrew({"host": c["mirror"]["host"]})
    wanted = [j for j in listed if matches(j, filters)]

    def resolve(j):
        try:
            page = http(j["url"], raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001  one page that fails is left out of an already partial read
            return None
        links = re.findall(r'https://[^"\'<> ]+/job/[^"\'<> ?]+/apply', html.unescape(page))
        found = next((f for f in (_workday_id(c, u) for u in links) if f), None)
        return _mirror_row(c, found, j["title"], j["location"], j["url"], j["posted"]) if found else None
    return [r for r in _pool_map(resolve, wanted, 4) if r]


# Sitemap career sites whose job pages' JSON-LD datePosted matched Workday's startDate (same day or one day off) on
# every sampled posting, 4 to 10 each (live check, Dec 13 2026). Elsewhere it was a render, refresh or repost date
# (Accenture, Labcorp, DaVita, LPL, MassMutual, Amgen) or absent (Cardinal Health, Parsons, Centene), so it stays an
# estimate there. Even here the date is taken only when Workday's own listing agrees (_mirror_date_agrees).
MIRROR_PAGE_DATES = frozenset({"Citi", "Gap Inc", "Beth Israel Lahey Health", "Nike", "Gartner", "Eversource",
                               "Xcel Energy", "Bank of America", "Carrier", "BlackRock", "Sanofi"})
MIRROR_RECHECK_CAP = 40  # stored pages re-opened per board per run to learn where their date came from
MIRROR_GAP_MIN, MIRROR_GAP_SHARE = 3, 0.2  # below both, a gap is just the career site lagging
MIRROR_PAGE_CAP = 120  # new job pages a sitemap mirror opens per board per run; the rest wait for later runs
MIRROR_JOB_URL = re.compile(r"/(?:jobs?|jobdetails|vacanc(?:y|ies))/[^?#]*\d|/jobdetails\?id=[A-Z]*\d|/job-detail/\d", re.I)
_OTHER_LANGUAGE = re.compile(r"/(?:fr|fr-ca|de|es|pl|zh|zh-cn|ja|pt|pt-br)/", re.I)


_WORKDAY_DOMAIN = re.compile(r"(^|\.)(myworkdayjobs|myworkdaysite|myworkday)\.com$", re.I)


class CareerRedirects(urllib.request.HTTPRedirectHandler):
    """urllib follows redirects by itself, so a career site could hand a request to Workday or past robots.txt."""

    def __init__(self, rules=None):
        self.rules = rules

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _WORKDAY_DOMAIN.search(urllib.parse.urlsplit(newurl).hostname or ""):
            raise urllib.error.HTTPError(req.full_url, code, "redirect onto Workday not followed", headers, fp)
        if self.rules is not None and not _robots_ok(newurl, self.rules):
            raise urllib.error.HTTPError(req.full_url, code, "redirect disallowed by robots.txt", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _career_get(url, rules=None, **kw):
    return http(url, raw=True, opener=urllib.request.build_opener(CareerRedirects(rules)), **kw)


def _site_of(url):
    return ".".join(urllib.parse.urlsplit(url).netloc.lower().split(".")[-2:])


def _robots_ok(url, rules):
    parts = urllib.parse.urlsplit(url)
    if parts.netloc not in rules:
        parser = urllib.robotparser.RobotFileParser()
        try:
            text = _career_get(f"https://{parts.netloc}/robots.txt", timeout=20, headers={"Accept": "text/plain, */*"})
            parser.parse(text.decode("utf-8", "ignore").splitlines())
        except urllib.error.HTTPError as e:
            parser.parse([] if 400 <= e.code < 500 and e.code not in (401, 403, 429) else ["User-agent: *", "Disallow: /"])
        rules[parts.netloc] = parser
    return rules[parts.netloc].can_fetch(UA["User-Agent"], url)


def _live_host(page, sitemap):
    """A sitemap generated on a test copy (careers-sit1.acme.com) names pages that live on the sitemap's own host."""
    listed, own = urllib.parse.urlsplit(page), urllib.parse.urlsplit(sitemap).netloc
    label, _, rest = own.partition(".")
    if re.fullmatch(r"%s-(?:sit|uat|qa|stg|stage|test|dev)\d*\.%s" % (re.escape(label), re.escape(rest)), listed.netloc, re.I):
        return listed._replace(netloc=own).geturl()
    return page


def _sitemap_job_urls(url, rules):
    """[(lastmod, job page url)] under a sitemap or sitemap index, staying on the employer's own domain."""
    found, queue, read = {}, [url], 0
    while queue and read < SITEMAP_CHILD_CAP:
        current = queue.pop(0)
        if not _robots_ok(current, rules):
            continue
        read += 1
        try:
            text = _career_get(current, rules, timeout=60, headers={"Accept": "application/xml, text/xml, */*"}).decode("utf-8", "ignore")
        except Exception:
            if current == url:
                raise
            continue
        loc = r"<loc>\s*(?:<!\[CDATA\[)?\s*([^<\]\s]+)"
        if "<sitemapindex" in text:
            children = [html.unescape(u) for u in re.findall(loc, text)]
            queue += sorted((u for u in children if _site_of(u) == _site_of(url)), key=lambda u: not re.search("job|vacan", u, re.I))
            continue
        for block in re.findall(r"<url>(.*?)</url>", text, re.S):
            hit, mod = re.search(loc, block), re.search(r"<lastmod>\s*([^<\s]+)", block)
            page = _live_host(html.unescape(hit.group(1)) if hit else "", url)
            if MIRROR_JOB_URL.search(page) and not _OTHER_LANGUAGE.search(page) and _site_of(page) == _site_of(url):
                found[page] = mod.group(1) if mod else ""
    return [(m, u) for u, m in found.items()]


def _page_workday_id(c, page):
    """The one Workday posting a job page links to; None when it links to none or to several."""
    links = re.findall(r"https://%s/[^\"'<>\s\\]+?/job/[^\"'<>\s\\?#&]+" % re.escape(c["host"]), html.unescape(page), re.I)
    ids = {f for f in (_workday_id(c, re.sub(r"/apply(/.*)?$", "", u.rstrip("/"))) for u in links) if f}
    return ids.pop() if len(ids) == 1 else None


def _jsonld_us_location(posting):
    places = posting.get("jobLocation")
    out = []
    addresses = []
    for place in places if isinstance(places, list) else [places]:
        found = place.get("address") if isinstance(place, dict) else None
        addresses += found if isinstance(found, list) else [found]
    for addr in addresses:
        if not isinstance(addr, dict):
            continue
        country = addr.get("addressCountry")
        country = country.get("name") if isinstance(country, dict) else country
        parts = (addr.get("addressLocality"), addr.get("addressRegion"), country)
        out.append(", ".join(dict.fromkeys(html.unescape(x).strip() for x in parts if isinstance(x, str) and x.strip())))
    return next((p for p in out if _US_LOCATION.search(p)), out[0] if out else "")


def _og_title(page):
    """The page's og:title without the site-name tail, for career sites that publish no JobPosting data."""
    tag = next((t for t in re.findall(r"<meta\b[^>]*>", page, re.I) if re.search(r"""["']og:title["']""", t)), "")
    hit = re.search(r"""\bcontent=(["'])(.*?)\1""", tag, re.S)
    return " ".join(html.unescape(hit.group(2)).split(" | ")[0].split()) if hit else ""


def _quoted_url(url):
    return urllib.parse.quote(url, safe=":/?#[]@!$&'()*+,;=%")  # some sitemaps list non-ASCII paths


def _career_page_text(url):
    """Description from a sitemap mirror's job page; empty when the page publishes no JobPosting text."""
    raw = _career_get(_quoted_url(url), {}, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
    text = _jsonld_text(raw)
    if text:
        return text
    body = (_jsonld_jobposting(raw) or {}).get("description")  # a list or @graph block
    return strip_html(html.unescape(body)) + _jsonld_pay(raw) if isinstance(body, str) else ""


def _title_words(text):
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())


def _sitemap_mirror(c):
    """A career site's own sitemap and job pages. Each page is opened once; what it held is kept in data/mirror_pages."""
    rules = {}
    listed = _sitemap_job_urls(c["mirror"]["sitemap"], rules)
    include = [_title_words(t) for t in _area_terms(load_json(HOME / "config.json", {}).get("filters", {}).get("title_include", []))]
    if include and c["mirror"].get("title_in_url", True):  # then pages that cannot match are never opened
        listed = [(m, u) for m, u in listed if contains_any(_title_words(urllib.parse.unquote(urllib.parse.urlsplit(u).path)), include)]
    store = HOME / "mirror_pages" / (re.sub(r"[^a-z0-9]+", "-", c["name"].lower()).strip("-") + ".json")
    known = load_json(store, {})
    wanted = [(m, u) for m, u in sorted(listed, reverse=True) if u not in known][:int(c["mirror"].get("page_cap", MIRROR_PAGE_CAP))]
    if c["name"] in MIRROR_PAGE_DATES:  # pages stored before the date's origin was kept, for rows still short of a date
        need = _undated_workday_ids(c["name"])
        wanted += [(m, u) for m, u in sorted(listed, reverse=True)
                   if known.get(u) and len(known[u]) < 6 and known[u][1] in need][:MIRROR_RECHECK_CAP]

    def resolve(item):
        mod, url = item
        try:
            if not _robots_ok(url, rules):
                return None
            page = _career_get(_quoted_url(url), rules, timeout=30, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001  not remembered, so a later run tries again
            return None
        found, posting = _page_workday_id(c, page), _jsonld_jobposting(page)
        title = html.unescape(str((posting or {}).get("title") or "")).strip() or _og_title(page)
        if not (found and title):
            return url, 0
        on_page = iso_date((posting or {}).get("datePosted"))
        return url, [found[0], found[1], title, _jsonld_us_location(posting or {}), on_page or iso_date(mod), "page" if on_page else "lastmod"]
    fresh = dict(r for r in _pool_map(resolve, wanted, 4) if r)
    live = {u for _, u in listed}
    kept = {u: v for u, v in {**known, **fresh}.items() if u in live}
    if kept != known:
        store.parent.mkdir(parents=True, exist_ok=True)
        atomic_json.write(str(store), dict(sorted(kept.items())))
    rows = {}
    for url, v in kept.items():
        if v:
            exact = c["name"] in MIRROR_PAGE_DATES and len(v) > 5 and v[5] == "page"
            rows.setdefault(v[1], _mirror_row(c, (v[0], v[1]), v[2], v[3], url, v[4], "exact" if exact else ""))
    return list(rows.values())


_UNDATED_IDS, _UNDATED_LOCK = {}, threading.Lock()


def _undated_workday_ids(name):
    """Workday ids of this company's open queue rows that still lack an exact posted date. Read once per run."""
    with _UNDATED_LOCK:
        if not _UNDATED_IDS:
            for e in load_json(HOME / "queue.json", []):
                if e.get("state") in ("new", "opt_only") and not e.get("closed_on") and e.get("posted_source") != "exact":
                    _UNDATED_IDS.setdefault(e.get("company", ""), set()).add(str(e.get("id", "")).split(":", 1)[-1])
            _UNDATED_IDS.setdefault("", set())  # loaded, even when nothing is missing
        return _UNDATED_IDS.get(name, set())


def workday_mirror(c):
    """The employer's own career site, as a stand-in for a Workday board. Ids match the Workday listing, and the read
    is always incomplete, so it adds postings and never closes one."""
    jobs = {"phenom": _phenom_mirror, "talentbrew": _talentbrew_mirror, "sitemap": _sitemap_mirror}[c["mirror"]["ats"]](c)
    if not jobs:
        raise ValueError("career site returned no postings")
    return jobs, False


FETCH = dict(greenhouse=greenhouse, lever=lever, ashby=ashby, smartrecruiters=smartrecruiters, workday=workday,
             uncareers=uncareers, oracle=oracle, personio=personio, goldman=goldman, successfactors=successfactors, icims=icims, eightfold=eightfold, talentbrew=talentbrew, avature=avature, kpmg=kpmg, adp_rm=adp_rm, adp_wfn=adp_wfn, ukg=ukg, ukg_ready=ukg_ready, taleo_be=taleo_be, taleo_cws=taleo_cws, csod=csod, peoplesoft_hrs=peoplesoft_hrs, talentsoft=talentsoft, bpce=bpce, paylocity=paylocity, deshaw=deshaw, brassring=brassring, jibe=jibe, taleo=taleo, hrmdirect=hrmdirect, commerzbank=commerzbank, dzbank=dzbank, societegenerale=societegenerale, marketaxess=marketaxess, phenom=phenom,
             balyasny=balyasny, tal=tal, amazon=amazon, bofa_campus=bofa_campus,
             dayforce=dayforce, rippling=rippling, careerpuck=careerpuck, sitecore_search=sitecore_search, bamboohr=bamboohr,
             jazzhr=jazzhr, workable=workable, nas_recruitment=nas_recruitment,
             teamtailor=teamtailor, comeet=comeet, kula=kula, breezy=breezy, neogov=neogov, pinpoint=pinpoint, trakstar=trakstar, recruitee=recruitee, hiringthing=hiringthing, paycom=paycom, pageup=pageup, zoho_recruit=zoho_recruit, clearcompany=clearcompany, sitemap=sitemap, jsonld_page=jsonld_page, careers_page=careers_page, jobvite=jobvite, isolvedhire=isolvedhire, silkroad=silkroad, jobaps=jobaps, applicantstack=applicantstack, paycor=paycor, appone=appone, yc=yc, peopleadmin=peopleadmin,
             gem=gem, hibob=hibob, usajobs=usajobs)
STALE_ALERT_HOURS = 10  # page shows a red banner when the last scout run is older than this
FETCH_WORKERS = 12  # fetches are I/O-bound (network wait); parallelizing across companies cuts wall-clock a lot


def fetch_company(c):
    """Runs on a worker thread. Retries once after a 5s sleep on any error - absorbs a scheduled
    run firing right as the runner's network isn't fully up yet."""
    if USE_MIRRORS and c.get("mirror"):
        try:
            jobs, complete = workday_mirror(c)
            MIRRORED.add(c["name"])
            return c["name"], jobs, complete, None
        except Exception as e:  # noqa: BLE001  fall back to Workday itself
            print(f"! {c['name']}: career site read failed: {e}", file=sys.stderr)
    try:
        jobs, complete = FETCH[c["ats"]](c)
        return c["name"], jobs, complete, None
    except Exception:
        time.sleep(5)
        try:
            jobs, complete = FETCH[c["ats"]](c)
            return c["name"], jobs, complete, None
        except Exception as e2:
            return c["name"], None, None, e2


def _timed_fetch(c):
    start = time.time()
    _FETCH_CTX.ats = c.get("ats")
    try:
        name, jobs, complete, err = fetch_company(c)
    finally:
        _FETCH_CTX.ats = None
    return name, jobs, complete, err, time.time() - start


SHARD_BUDGET_SECONDS = 720  # a shard job is killed at 15 min, which cancelled the whole run; stragglers become errors (skip, close nothing) instead. 2400 did not help: Cloudflare challenges runner IPs on Workday whatever the time
SHARD_BUDGET_ERROR = "fetch exceeded the {budget}s shard budget"  # health.py counts this text as a time-limit failure
SHARD_SLOW_ERROR = SHARD_BUDGET_ERROR + " after running most of it"  # health.py lists these boards in slow_boards
SLOW_FRACTION = 0.5  # unfinished after running this share of the budget marks a board slow
WORKDAY_WORKERS = 12  # 4 read only 2 of 477 Workday boards in run 46935348505: 429 retries held the slots
HEALTH_PATH = REPO_DIR / "health.json"  # committed by every run; its last_fetch_ok orders each shard's queue
WORKDAY_PINNED = ("Citi", "PNC")  # read every run and before any other Workday board (Yazad, 2026-12-03)
WORKDAY_BIG_PER_RUN = 20  # big boards read per run, in turn: reading all Workday boards in run 47179251969 drew 429s on 305 of 454
WORKDAY_LANES_PATH = HOME / "workday_lanes.json"  # tiny and big board names, from the last pre-block timings; any other board is mid-sized
ROTATION_SKIP_ERROR = "skipped: not in this run's Workday rotation group"  # health.py and run() count this as a skip, not a failure


def _workday_lanes():
    d = load_json(WORKDAY_LANES_PATH, {})
    return set(d.get("tiny") or ()), set(d.get("big") or ())


def rotation_split(companies, slot, per_run=WORKDAY_BIG_PER_RUN):
    """(read, skipped). With a run slot, every small Workday board and the pinned ones are read each run, and the big
    boards take turns, `per_run` at a time in name order, so each big board comes round every ceil(big / per_run) runs.
    Other ATSs are always read. Without a slot (local runs) everything is read."""
    if slot is None:
        return list(companies), []
    big = _workday_lanes()[1]
    queue = sorted(c["name"] for c in companies if c.get("ats") == "workday" and c["name"] in big and c["name"] not in WORKDAY_PINNED
                   and not c.get("mirror"))  # a career-site read costs Workday nothing, so it happens every run
    turns = -(-len(queue) // per_run) if queue else 1
    start = (slot % turns) * per_run
    off_turn = set(queue) - set(queue[start:start + per_run])
    return [c for c in companies if c["name"] not in off_turn], [c for c in companies if c["name"] in off_turn]


LOCAL_WORKDAY_MAX_AGE_HOURS = 6  # an older laptop read is not used
# Read by the laptop loop as well (workday_local.py), because the runner is refused on them: every iCIMS host answers
# HTTP 504 and the Jibe sites fail from 2026-12-17, Rippling bot-checks the runner. merge_local_workday fills any board.
LOCAL_EXTRA_ATS = ("icims", "jibe", "rippling")


def write_skip_shards(directory, companies=None):
    """A shard file marking every board unread, so a laptop-only run closes nothing and merge_local_workday fills it."""
    if companies is None:
        companies = load_json(HOME / "config.json", {}).get("companies", [])
    Path(directory).mkdir(parents=True, exist_ok=True)
    rows = {c["name"]: dict(jobs=None, complete=None, err=ROTATION_SKIP_ERROR, secs=None) for c in companies}
    (Path(directory) / "unread.json").write_text(json.dumps(rows), encoding="utf-8")


def _read_local_snapshot(path):
    """The laptop loop's snapshot (gzip or plain JSON) as a dict with "boards", or None."""
    try:
        raw = Path(path).read_bytes()
        snap = json.loads(gzip.decompress(raw) if raw[:2] == bytes((31, 139)) else raw)  # gzip magic
    except (OSError, ValueError, EOFError):
        return None
    return snap if isinstance(snap, dict) and isinstance(snap.get("boards"), dict) else None


_LOCAL_DETAILS = (None, {})  # (snapshot path, {queue id: detail})


def _local_detail(eid):
    """The description the laptop loop read for this posting, from the snapshot named by JOB_SCOUT_WORKDAY_SNAPSHOT."""
    global _LOCAL_DETAILS
    path = os.environ.get("JOB_SCOUT_WORKDAY_SNAPSHOT")
    if not path:
        return None
    if _LOCAL_DETAILS[0] != path:
        boards = (_read_local_snapshot(path) or {}).get("boards", {})
        _LOCAL_DETAILS = (path, {f"{n}:{i}": d for n, r in boards.items() for i, d in (r.get("details") or {}).items()})
    return _LOCAL_DETAILS[1].get(eid)


def mirror_gaps(fill, mirrored, filters):
    """Warning lines for career sites that miss matching postings the Workday listing shows."""
    out = []
    for n in sorted(set(fill) & set(mirrored)):
        have = {j["id"] for j in mirrored[n]["jobs"]}
        want = [j for j in fill[n]["jobs"] or [] if matches(j, filters)]
        missed = sum(j["id"] not in have for j in want)
        if missed >= MIRROR_GAP_MIN and missed > MIRROR_GAP_SHARE * len(want):
            out.append(f"::warning::MIRROR SHORT {n}: career site lacks {missed} of {len(want)} matching Workday postings")
    return out


def _with_mirror(j, m):
    """A Workday listing row with its career-site link, and the career site's exact date when Workday's estimate
    agrees with it (_mirror_date_agrees)."""
    out = dict(j, career_url=m["career_url"])
    if m.get("posted_source") == "exact" and _mirror_date_agrees(m.get("posted"), "" if j.get("posted_floor") else j.get("posted", ""),
                                                                 bool(j.get("posted_floor"))):  # "30+ Days Ago" is a bound
        out.update(posted=m["posted"], posted_source="exact", posted_floor=False)
    return out


def merge_local_workday(snapshot_path, shards_dir, marker_path=None, now=None):
    """Fills this run's unread Workday boards from the laptop loop's snapshot (workday_local.py). A board this run read
    itself keeps its own newer result. Each laptop read is used once (marker per board), because reusing one would count
    a single absence twice and close roles early. Replaced rows are removed from the shard files, since health.py
    reports one board in two files as a conflict. Returns a status line."""
    marker_path = Path(marker_path or HOME / "workday_local_used.json")
    snap = _read_local_snapshot(snapshot_path)
    if snap is None:
        return "no local Workday snapshot"
    now = now or datetime.now(timezone.utc)
    used = load_json(marker_path, {})
    fresh = {}
    for name, row in snap["boards"].items():
        stamp = row.get("read_at") or ""
        if not stamp or row.get("err") is not None or stamp <= used.get(name, ""):
            continue
        if now - datetime.fromisoformat(stamp.replace("Z", "+00:00")) <= timedelta(hours=LOCAL_WORKDAY_MAX_AGE_HOURS):
            fresh[name] = row
    shards = {p: json.loads(p.read_text(encoding="utf-8")) for p in sorted(Path(shards_dir).glob("*.json"))}
    own = {n for rows in shards.values() for n, r in rows.items() if r.get("err") is None and not r.get("mirror")}
    mirrored = {n: r for rows in shards.values() for n, r in rows.items() if r.get("mirror")}
    fill = {n: dict(jobs=r["jobs"], complete=r["complete"], err=None, secs=None, **({"live": r["live"]} if "live" in r else {}))
            for n, r in fresh.items() if n not in own}  # secs None: laptop timings must not steer the shard split
    cfg = load_json(HOME / "config.json", {})
    if set(fill) & set(mirrored) and cfg.get("filters"):
        for line in mirror_gaps(fill, mirrored, cfg["filters"]):
            print(line)
    for n in set(fill) & set(mirrored):  # the Workday listing decides closures; the career site adds its links and newer postings
        site = {j["id"]: j for j in mirrored[n]["jobs"]}
        both = [_with_mirror(j, site[j["id"]]) if j["id"] in site else j for j in fill[n]["jobs"]]
        have = {j["id"] for j in both}
        fill[n]["jobs"] = both + [j for i, j in site.items() if i not in have]
    for p, rows in shards.items():
        kept = {k: v for k, v in rows.items() if k not in fill}
        if len(kept) != len(rows):
            p.write_text(json.dumps(kept), encoding="utf-8")
    if fill:
        (Path(shards_dir) / "workday_local.json").write_text(json.dumps(fill), encoding="utf-8")
    if fresh:
        used.update({n: r["read_at"] for n, r in fresh.items()})
        atomic_json.write(str(marker_path), used)
    return f"local Workday snapshot: {len(snap['boards'])} boards, {len(fresh)} new reads, {len(fill)} used to fill boards this run did not read"


def _rotation_slot():
    raw = os.environ.get("JOB_SCOUT_ROTATION_SLOT", "").strip()  # scout.yml passes github.run_number, the same for every shard
    return int(raw) if raw.isdigit() else None


def _fetch_order(companies, last_ok=None, slow=()):
    """Pinned Workday boards first, then Workday boards by size (tiny, mid, big), because a refusal limit is a request
    budget and small boards cost few requests. Within a tier, boards read longest ago go first, never-read ones before
    all. Slow boards (ran most of the budget without finishing) go last, so they cannot hold every worker first."""
    last_ok, slow = last_ok or {}, set(slow or ())
    tiny, big = _workday_lanes()

    def key(c):
        name, wd = c["name"], c.get("ats") == "workday"
        pinned = wd and name in WORKDAY_PINNED
        tier = (0 if name in tiny else 2 if name in big else 1) if wd else 1
        return (not pinned, not pinned and name in slow, tier, last_ok.get(name) is not None, last_ok.get(name) or "")
    return sorted(companies, key=key)


def fetch_all(companies, budget=SHARD_BUDGET_SECONDS, last_ok=None, slow=()):
    """Fetches every company in two pools sharing one deadline: Workday boards (WORKDAY_WORKERS at once, since its
    rate limit is per IP) and the rest (FETCH_WORKERS). Each pool's queue is least-recently-read first. A board still
    queued or running at the deadline gets a budget error and no timing, so it does not skew fetch_times.json."""
    fetched, secs, started = {}, {}, {}
    ordered = _fetch_order(companies, last_ok, slow)

    def run(c):
        started[c["name"]] = time.monotonic()
        return _timed_fetch(c)
    workday = [c for c in ordered if c.get("ats") == "workday"]
    rest = [c for c in ordered if c.get("ats") != "workday"]
    pools = [ThreadPoolExecutor(max_workers=n) for n, group in ((WORKDAY_WORKERS, workday), (FETCH_WORKERS, rest)) if group]
    futures = {}
    for pool, group in zip(pools, [g for g in (workday, rest) if g]):
        futures.update({pool.submit(run, c): c for c in group})
    done, pending = wait(futures, timeout=budget) if futures else (set(), set())
    deadline = time.monotonic()
    for fut in done:
        name, jobs, complete, err, took = fut.result()
        fetched[name] = (jobs, complete, err)
        secs[name] = took
    for fut in pending:
        name = futures[fut]["name"]
        ran_long = name in started and deadline - started[name] >= budget * SLOW_FRACTION
        fetched[name] = (None, None, (SHARD_SLOW_ERROR if ran_long else SHARD_BUDGET_ERROR).format(budget=budget))
        secs[name] = None
    for pool in pools:
        pool.shutdown(wait=False, cancel_futures=True)
    return fetched, secs


def _fetch_cost(c):
    if c["ats"] != "workday":
        return 1
    sites = c["site"] if isinstance(c["site"], list) else [c["site"]]
    terms = _terms(c)
    return len(sites) * (1 if isinstance(terms, str) else len(terms))


FETCH_TIMES_PATH = HOME / "fetch_times.json"  # committed, so every shard job of a run splits identically


def shard_companies(companies, index, total, times=None):
    """Deterministic longest-first split onto the least-loaded shard, using measured seconds per
    company (falls back to the call-count estimate for a company with no measurement yet)."""
    times = times or {}
    ordered = sorted(companies, key=lambda c: (-times.get(c["name"], _fetch_cost(c)), c["name"]))
    loads = [0.0] * total
    mine = []
    for c in ordered:
        k = loads.index(min(loads))
        loads[k] += times.get(c["name"], _fetch_cost(c))
        if k == index:
            mine.append(c)
    return mine


def update_fetch_times(directory, path=None):
    """Blends each shard file's measured seconds into the stored per-company times (moving average, so one 429-retry spike doesn't skew the split)."""
    path = Path(path or FETCH_TIMES_PATH)
    times = load_json(path, {})
    for p in sorted(Path(directory).glob("*.json")):
        for name, row in json.loads(p.read_text(encoding="utf-8")).items():
            took = row.get("secs")
            if took is not None:
                times[name] = round(0.5 * times[name] + 0.5 * took, 2) if name in times else round(took, 2)
    atomic_json.write(str(path), times)


def cmd_fetch_shard(args):
    cfg = load_json(HOME / "config.json", None)
    if cfg is None:
        sys.exit(f"No config at {HOME / 'config.json'}.")
    _load_title_terms(cfg)
    _load_rate_limits(cfg)
    index, total = (int(x) for x in args.fetch_shard.split("/"))
    down = seed_gateway_down()
    if down:
        print(f"down in the last run, read once with no retries: {', '.join(down)}")
    active, skipped = rotation_split(cfg["companies"], _rotation_slot())
    mine = shard_companies(active, index, total, load_json(FETCH_TIMES_PATH, {}))
    report = load_json(HEALTH_PATH, {})
    last_ok, slow = report.get("last_fetch_ok"), report.get("slow_boards")
    fetched, secs = fetch_all(mine, last_ok=last_ok if isinstance(last_ok, dict) else None,
                              slow=slow if isinstance(slow, list) else ())
    out = {name: dict(jobs=jobs, complete=complete, err=None if err is None else str(err), secs=secs[name],
                      **({"live": LIVE_TOTALS[name]} if name in LIVE_TOTALS else {}),
                      **({"mirror": True} if name in MIRRORED else {}))
           for name, (jobs, complete, err) in fetched.items()}
    if index == 0:  # one shard records the off-turn boards, so the merge does not report them as missing
        out.update({c["name"]: dict(jobs=None, complete=None, err=ROTATION_SKIP_ERROR, secs=None) for c in skipped})
    Path(args.out).write_text(json.dumps(out), encoding="utf-8")
    print(f"shard {index}/{total}: fetched {len(out)} companies -> {args.out}")
    sys.stdout.flush()
    os._exit(0)  # budget stragglers are still running in non-daemon threads


BOARD_FRESHNESS_PATH = HOME / "board_freshness.json"  # per company: posting count, id signature and the date that signature last changed


def update_board_freshness(fetched, path=None, live=None):
    """Records when each board's set of posting ids last changed, so a frozen or emptied board can be reported by board_freshness.py."""
    path = Path(path or HOME / BOARD_FRESHNESS_PATH.name)  # read HOME at call time so a test that moves HOME never writes the real file
    rec = load_json(path, {})
    today = date.today().isoformat()
    for name, (jobs, complete, err) in fetched.items():
        if err is not None or jobs is None:
            continue
        sig = hashlib.md5(",".join(sorted(str(j["id"]) for j in jobs)).encode()).hexdigest()[:12]
        old = rec.get(name)
        rec[name] = dict(n=len(jobs), sig=sig, checked=today,
                         changed=today if not old or old.get("sig") != sig else old.get("changed", today))
        if live and name in live:  # exact live total next to the fetched count, so a short read shows in board_freshness.py
            rec[name]["live"] = live[name]
    atomic_json.write(str(path), rec)


def load_live(directory):
    """Live posting totals the shards logged for whole-board Workday reads."""
    live = {}
    for p in sorted(Path(directory).glob("*.json")):
        for name, row in json.loads(p.read_text(encoding="utf-8")).items():
            if isinstance(row.get("live"), int):
                live[name] = row["live"]
    return live


def load_fetched(directory, companies):
    """Merges every shard file; a company missing from all of them (failed shard) is an error, which
    run() already treats as skip-without-closing-anything."""
    merged = {}
    for p in sorted(Path(directory).glob("*.json")):
        merged.update(json.loads(p.read_text(encoding="utf-8")))
    return {c["name"]: ((merged[c["name"]]["jobs"], merged[c["name"]]["complete"],
                         merged[c["name"]]["err"]) if c["name"] in merged
                        else (None, None, "shard result missing"))
            for c in companies}


def _page_date(raw):
    """Posting date (YYYY-MM-DD) from a job page's datePosted field, ISO or "Oct 1, 2026"; "" if absent."""
    m = re.search(r'"datePosted"\s*:\s*"([^"]+)"', raw)
    if not m:
        return ""
    v = m.group(1).strip()
    if re.match(r"\d{4}-\d\d-\d\d", v):
        return v[:10]
    for fmt in ("%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(v, fmt).date().isoformat()
        except ValueError:
            pass
    return ""


_SILKROAD_POSTED = re.compile(r'id="ConfigurablePageDetail__PostingDate"[^>]*>\s*<h2>[^<]*</h2>\s*<div>\s*(\d{1,2})/(\d{1,2})/(\d{4})\s*</div>')


def _silkroad_posted(raw):
    """A SilkRoad job page's "Posted Date" field (M/D/YYYY), which portals such as Boston University's show and the
    page's markup has no JSON-LD for; "" when the portal hides it (NYU Langone's does, checked 2027-01-01)."""
    m = _SILKROAD_POSTED.search(raw)
    if not m:
        return ""
    try:
        return date(int(m.group(3)), int(m.group(1)), int(m.group(2))).isoformat()
    except ValueError:
        return ""


def _brassring_detail(c, jid):
    """Description for one BrassRing req: same cookie + RFT session as brassring(), then the page's own
    Ajax/JobDetails call, whose textarea answers (responsibilities, skills, about us...) are the posting body."""
    import http.cookiejar
    base = f"https://{c['host']}"
    pid, sid = str(c["partnerid"]), str(c["siteid"])
    ref = f"{base}/TGnewUI/Search/home/HomeWithPreLoad?partnerid={pid}&siteid={sid}&PageType=JobDetails&jobid={jid}"
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    page = opener.open(urllib.request.Request(ref, headers={"User-Agent": BROWSER_UA}), timeout=60).read().decode("utf-8", "ignore")
    tok = next(ck.value for ck in cj if ck.name == f"tg_session_{pid}_{sid}")
    rft = re.search(r'name="__RequestVerificationToken"[^>]*value="([^"]+)"', page).group(1)
    body = {"partnerId": pid, "siteId": sid, "jobid": str(jid), "configMode": "", "jobSiteId": sid, "encryptedSessionValue": tok}
    req = urllib.request.Request(base + "/TgNewUI/Search/Ajax/JobDetails", data=json.dumps(body).encode(), headers={
        "User-Agent": BROWSER_UA, "Content-Type": "application/json; charset=UTF-8", "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json, text/javascript, */*; q=0.01", "Referer": ref, "Origin": base, "RFT": rft})
    d = json.loads(opener.open(req, timeout=60).read())
    qs = ((d.get("ServiceResponse") or {}).get("Jobdetails") or {}).get("JobDetailQuestions") or []
    return strip_html(" ".join(f"{q.get('QuestionName') or ''} {q.get('AnswerValue') or ''}" for q in qs
                               if q.get("QuestionType") == "textarea"))[:30000]


def _ukg_detail(c, job):
    """Full description for a UKG board posting: the detail page embeds the opportunity as JSON in a
    CandidateOpportunityDetail({...}) call, with the HTML text in its Description field."""
    req = urllib.request.Request(job["url"], headers={"User-Agent": BROWSER_UA})
    page = urllib.request.urlopen(req, timeout=40).read().decode("utf-8", "ignore")
    m = re.search(r"CandidateOpportunityDetail\(", page)
    if not m:
        return ""
    obj, _ = json.JSONDecoder().raw_decode(page, m.end())
    text = strip_html(obj.get("Description") or "")
    pay = obj.get("PayRange") or {}  # the posted range lives in its own field, not in the description text
    if obj.get("PayRangeVisible") and pay.get("PayRangeMinimum") and pay.get("PayRangeMaximum"):
        text += f" Pay range: ${float(pay['PayRangeMinimum']):,.0f} to ${float(pay['PayRangeMaximum']):,.0f}"
    return text


MULTISITE_CACHE = HOME / "multisite_cache.json"  # job id -> full site list, so a rejected multi-site posting is fetched once
MULTISITE_MAX_FETCH = 150  # new detail fetches per run (Workday 429s on bursts)


def _rescue_multi_site(c, jobs, hits, filters):
    """Workday lists "N Locations (first city)", so the location filters judge only the first site. For multi-site
    postings the title filters pass but the location filters reject, read the full site list from the detail
    response and re-run matches() per site (one acceptable site is enough). Returns the rescued jobs (location replaced)."""
    if c.get("ats") != "workday":
        return []
    filters = company_filters(c, filters)
    in_hits = {j["id"] for j in hits}
    title_only = dict(filters, locations_include=[], locations_exclude=[])
    cand = [j for j in jobs if j["id"] not in in_hits and _MULTI_LOC_RE.match((j.get("location") or "").split(" (")[0])
            and matches(dict(j, location="United States"), title_only)]
    if not cand:
        return []
    cache = load_json(MULTISITE_CACHE, {})
    fetched, rescued = 0, []
    for j in cand:
        key = f"{c['name']}:{j['id']}"
        full = cache.get(key)
        if full is None:
            if fetched >= MULTISITE_MAX_FETCH:
                continue
            fetched += 1
            probe = dict(j)
            try:
                describe(c, probe)
            except Exception:  # noqa: BLE001  detail unreachable: leave it for a later run
                continue
            finally:
                time.sleep(0.3)
            full = cache[key] = probe["location"]
        if full != j["location"] and any(matches(dict(j, location=site), filters) for site in full.split("; ")):
            rescued.append(dict(j, location=full))
    if fetched:
        atomic_json.write(str(MULTISITE_CACHE), cache)
    return rescued


_CSOD_DESC = {}


def jd_key(entry_id):
    return hashlib.sha1(entry_id.encode("utf-8")).hexdigest()[:20]


def jd_render(entry, text):
    head = [entry["role"], entry["company"], f"Location: {entry.get('location', '')}", f"Link: {entry.get('link', '')}"]
    return "\n".join(head) + "\n\n" + text


def save_jd_text(entry, text):
    """Keeps a description the run already read, so jd_cache.py does not ask the employer for it again."""
    if len(text or "") >= 120:  # shorter is a stub, not a description
        out = HOME.parent / "docs" / "jd"
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{jd_key(entry['id'])}.txt").write_text(jd_render(entry, text), encoding="utf-8")


def describe(c, job):
    """Full description text for one job, plus a Workday date refinement. Returns (text, posted,
    posted_source) - posted_source is "exact" for Workday's detail-endpoint startDate and the other
    detail-page dates (iCIMS/Avature/KPMG JSON-LD, ADP RM search-meta, Two Sigma feed), "approx" for
    Workday's relative-text fallback and update-date proxies (Talentsoft, iCIMS sitemap lastmod), and ""
    otherwise (the list call already returns an exact native date, or the site publishes none - see the
    per-fetcher functions above). Lever/
    Ashby already carry the description from the list call."""
    ats = c["ats"]
    if ats in LOCAL_EXTRA_ATS:
        hit = _local_detail(f"{c.get('name')}:{job.get('id')}")
        if hit:  # read from the laptop: the runner is refused on these hosts
            return hit["text"], hit.get("posted", ""), hit.get("posted_source", "")
    if ats == "adp_rm":  # the list call carries the text, but only this endpoint has the posting date
        text, posted = _adp_rm_detail(c, job["id"])
        return job.get("desc") or strip_html(text), posted, "exact" if posted else ""
    if ats in ("pinpoint", "trakstar", "yc", "hiringthing", "paycom") and job.get("url"):  # the list call has no posting date (YC's is relative text, Paycom's postedOn is blank); the page's JSON-LD datePosted is exact
        try:
            raw = http(job["url"], raw=True, timeout=40, headers={"Accept": "text/html, */*", "User-Agent": BROWSER_UA}).decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001  the list text still stands; the date retry reads the page another day
            if job.get("desc"):
                return job["desc"], "", ""
            raise
        posted = _page_date(raw)
        return job.get("desc") or _jsonld_text(raw), posted, "exact" if posted else ""
    if job.get("desc"):
        return job["desc"], "", ""
    if ats == "neogov" and job.get("url"):  # the list says only "Posted today" or nothing; the job page's JSON-LD has the date and text
        raw, ld, text = _public_job_detail(job["url"])
        posted = _page_date(raw)
        job["closes"] = str(ld.get("validThrough") or "")[:10]  # NEOGOV's own Closing Date; blank when open until filled
        return text, posted, "exact" if posted else ""
    if ats == "ukg":
        return _ukg_detail(c, job), "", ""
    if ats == "gem":  # queued rows keep no text; the per-posting route carries it
        return _gem_row(c["slug"], http(f"{GEM_API.format(slug=c['slug'])}/{job['id']}", timeout=40))["desc"], "", ""
    if ats == "hibob":  # no per-ad route answers; the list call carries every ad's text
        return next((r["desc"] for r in hibob(c)[0] if r["id"] == str(job["id"])), ""), "", ""
    if ats == "amazon":  # the list call carries the text; a queued row has none, so look the job up by its id
        q = urllib.parse.urlencode({"base_query": job["id"], "country": c.get("country", "USA"), "result_limit": 10})
        rows = http(f"https://www.amazon.jobs/en/search.json?{q}", headers={"Accept": "application/json"}, timeout=40).get("jobs") or []
        r = next((r for r in rows if str(r.get("id_icims") or "") == str(job["id"])), None)
        if not r:
            return "", "", ""
        return " ".join(strip_html(r.get(k) or "") for k in ("description", "basic_qualifications", "preferred_qualifications")).strip(), "", ""
    if ats == "greenhouse":
        d = http(f"https://boards-api.greenhouse.io/v1/boards/{c['slug']}/jobs/{job['id']}")
        pay = ""
        for r in d.get("pay_input_ranges") or []:  # the posted range is a structured field, often absent from the text
            lo, hi = (r.get("min_cents") or 0) / 100, (r.get("max_cents") or 0) / 100
            unit = "hour" if 0 < hi <= 400 else "year" if hi >= 20000 else ""  # Greenhouse states no unit; skip the ambiguous middle
            pay += _pay_text(r.get("currency_type"), lo, hi, unit)
        return strip_html(d.get("content", "")) + pay, "", ""
    if ats == "smartrecruiters":
        d = http(f"https://api.smartrecruiters.com/v1/companies/{c['slug']}/postings/{job['id']}")
        secs = (d.get("jobAd") or {}).get("sections") or {}
        return strip_html(" ".join((s or {}).get("text", "") for s in secs.values())), "", ""
    if ats == "workday":
        hit = _local_detail(f"{c['name']}:{job['id']}")
        if hit:  # read from the laptop: the runner is refused on most detail calls
            if hit.get("location") and _MULTI_LOC_RE.match((job.get("location") or "").split(" (")[0]):
                job["location"] = hit["location"]
            if hit.get("closes"):
                job["closes"] = hit["closes"]
            return hit["text"], hit.get("posted", ""), hit.get("posted_source", "")
        if c.get("mirror") and job.get("career_url"):  # same text as Workday, from a host that answers the runner
            try:
                if c["mirror"]["ats"] == "sitemap":
                    text = _career_page_text(job["career_url"])
                else:
                    text = describe(dict(c, ats=c["mirror"]["ats"], host=c["mirror"]["host"]), dict(job, url=job["career_url"]))[0]
            except Exception:  # noqa: BLE001  fall back to Workday
                text = ""
            if len(text) >= 200:
                return text, "", ""
        cand = [job["site"]] if job.get("site") else (c["site"] if isinstance(c["site"], list) else [c["site"]])
        d, err = None, None
        for site in cand:  # queue entries without a per-job site try each configured site
            try:
                d = http(f"https://{c['host']}/wday/cxs/{c['tenant']}/{site}{job['id']}")
                break
            except Exception as e:  # noqa: BLE001
                err = e
        if d is None:
            raise err
        info = d.get("jobPostingInfo") or {}
        posted, posted_source = _workday_detail_posted(info)
        if info.get("endDate"):
            job["closes"] = str(info["endDate"])[:10]
        full = _workday_full_location(info)
        if full and _MULTI_LOC_RE.match((job.get("location") or "").split(" (")[0]):
            job["location"] = full  # replaces "2 Locations (City)" with every site the posting lists
        return strip_html(info.get("jobDescription", "")), posted, posted_source
    if ats == "oracle":
        finder = f"ById;Id={job['id']}"
        url = (f"https://{c['host']}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?"
               + urllib.parse.urlencode({"onlyData": "true", "finder": finder}))
        d = http(url)
        items = d.get("items") or []
        if not items:
            return "", "", ""
        it = items[0]
        if it.get("ExternalPostedEndDate"):
            job["closes"] = str(it["ExternalPostedEndDate"])[:10]
        parts = [it.get(k) for k in ("ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr", "CorporateDescriptionStr")]
        return strip_html(" ".join(p for p in parts if p)), "", ""
    if ats == "csod":  # no public detail endpoint; the list call carries externalDescription, so cache it per corp
        key = (c["corp"], int(c.get("site", 1)))
        if key not in _CSOD_DESC:
            rows, _ok = csod(c)
            _CSOD_DESC[key] = {r["id"]: r.get("desc", "") for r in rows}
        return _CSOD_DESC[key].get(str(job["id"]), ""), "", ""
    if ats == "jibe":  # list rows are queued without desc; the job page JSON-LD carries it
        return (_jsonld_description(job["url"]) if job.get("url") else ""), "", ""
    if ats == "tal":  # list rows keep no description; the posting page carries it (same parser tal() uses)
        if not job.get("url"):
            return "", "", ""
        page = http(job["url"], raw=True, timeout=40, headers={"Accept": "text/html, */*", "User-Agent": BROWSER_UA}).decode("utf-8", "ignore")
        return _tal_fields(page).get("_desc", "")[:30000], "", ""
    if ats == "dayforce":  # the search call returns each posting's description; pick ours out of the board list
        rows, _ = dayforce(c)
        hit = next((r for r in rows if str(r["id"]) == str(job["id"])), None)
        return ((hit or {}).get("desc", "") or "")[:30000], ((hit or {}).get("posted", "") or ""), ("exact" if hit and hit.get("posted") else "")
    if ats == "peoplesoft_hrs":  # the detail page opens in a fresh cookie session; the posting text starts at "JOB OPENING"
        if not job.get("url"):
            return "", "", ""
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        page = opener.open(urllib.request.Request(job["url"], headers={"User-Agent": BROWSER_UA}), timeout=40).read().decode("utf-8", "ignore")
        text = strip_html(re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", page))
        i = text.find("JOB OPENING")
        return (text[i:] if i >= 0 else "")[:30000], "", ""
    if ats == "taleo_cws":  # list rows have no description or date; the requisition page JSON-LD carries both
        url = job.get("url") or ""
        if not url:
            return "", "", ""
        raw = http(url, raw=True, timeout=40, headers={"User-Agent": BROWSER_UA}).decode("utf-8", "ignore")
        for m in re.finditer(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', raw, re.S):
            try:
                data = json.loads(m.group(1))
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("description"):
                dp = _norm_posted(data.get("datePosted"))
                return strip_html(data["description"])[:30000], dp, ("exact" if dp else "")
        return "", "", ""
    if ats == "icims":
        return _icims_description(job)
    if ats == "adp_wfn":
        d = http(f"https://workforcenow.adp.com/mascsr/default/careercenter/public/events/staffing/v1/job-requisitions/{job['id']}"
                 f"?cid={c['cid']}&ccId={c.get('ccId', '19000101_000001')}&lang=en_US&locale=en_US",
                 headers={"User-Agent": UA["User-Agent"], "Accept": "application/json"})
        return strip_html(d.get("requisitionDescription", "")), "", ""
    if ats in ("avature", "kpmg"):
        raw = http(job["url"], raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
        posted = _page_date(raw)  # the JobPosting JSON-LD carries the real posting day the list cards lack
        if not posted and c.get("feed") and not job.get("posted"):
            posted = _avature_feed_date(c, job)  # Two Sigma pages have no JSON-LD; its feed does
        pay = _jsonld_pay(raw)
        raw = re.sub(r"(?is)<(script|style|nav|header|footer)\b.*?</\1>", " ", raw)
        return strip_html(raw)[:30000] + pay, posted, "exact" if posted else ""  # Avature job pages carry no JSON-LD; whole-page text is enough for the sponsorship/experience regexes
    if ats == "balyasny":  # the list call carries no description
        d = _balyasny_aura("rolePage", "getDescription", {"req": job["id"]}) or {}
        return strip_html(d.get("Description__c", "")), "", ""
    if ats == "taleo_be":
        raw = http(job["url"], raw=True, timeout=40, headers={"Accept": "text/html, */*", "User-Agent": BROWSER_UA}).decode("utf-8", "ignore")
        i = raw.find('class="job_description"')
        return (strip_html(re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", raw[i:]))[:30000] if i >= 0 else ""), "", ""
    if ats == "talentsoft":
        raw = http(job["url"], raw=True, timeout=40, headers={"Accept": "text/html, */*", "User-Agent": BROWSER_UA}).decode("utf-8", "ignore")
        i = raw.find("ts-offer-page__body")
        upd = re.search(r'ts-offer-page__maj-date">\s*<h3>[^<]*</h3>\s*(\d\d)/(\d\d)/(\d{4})', raw)  # "Date de mise a jour", dd/mm/yyyy
        posted = f"{upd.group(3)}-{upd.group(2)}-{upd.group(1)}" if upd else ""
        return (strip_html(re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", raw[i:]))[:30000] if i >= 0 else ""), posted, "approx" if posted else ""
    if ats in ("commerzbank", "societegenerale"):
        raw = http(job["url"], raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
        return strip_html(re.sub(r"(?is)<(script|style|nav|header|footer)\b.*?</\1>", " ", raw))[:30000], "", ""
    if ats == "phenom":
        raw = http(job["url"], raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
        for m in re.finditer(r'"description":"((?:[^"\\]|\\.)*)"', raw):
            try:
                text = strip_html(json.loads('"' + m.group(1) + '"'))
            except ValueError:
                continue
            if len(text) > 200:  # the page also carries short site-level descriptions
                return text + _jsonld_pay(raw), "", ""
        return _jsonld_description(job["url"]), "", ""
    if ats in ("workable", "jazzhr", "nas_recruitment", "teamtailor", "comeet", "kula", "breezy", "jobvite", "isolvedhire", "silkroad", "jobaps", "applicantstack", "paycor", "peopleadmin"):
        raw, _, text = _public_job_detail(job["url"])
        posted = _nas_posted(raw) if ats == "nas_recruitment" else _page_date(raw) if ats != "comeet" else ""
        if not posted and ats == "silkroad":
            posted = _silkroad_posted(raw)
        return text, posted, "exact" if posted else ""
    if ats == "paylocity":  # the page's own datePosted beats the list date; a date equal to today is a render stamp, so ignored
        raw = http(job["url"], raw=True, timeout=40, headers={"Accept": "text/html, */*", "User-Agent": BROWSER_UA}).decode("utf-8", "ignore")
        posted = _page_date(raw)
        if posted == date.today().isoformat():
            posted = ""
        return _jsonld_text(raw), posted, "exact" if posted else ""
    if ats == "talentbrew":
        raw = http(job["url"], raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
        if job.get("posted"):  # the search card's own date (Moody's and others) is exact: keep it
            return _jsonld_text(raw), "", ""
        posted = _page_date(raw)
        if posted:
            return _jsonld_text(raw), posted, "exact"
        posted = _talentbrew_first_index(raw)
        return _jsonld_text(raw), posted, "approx" if posted else ""
    if ats == "taleo":
        raw = http(job["url"], raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
        i = raw.find("api.fillList('requisitionDescriptionInterface', 'descRequisition'")
        if i < 0:
            return "", "", ""
        arr = raw[i:raw.find("]);", i)]
        parts = [urllib.parse.unquote(m) for m in re.findall(r"'([^']*)'", arr)[3:] if len(m) > 40]  # description fields are the long URL-encoded strings
        return strip_html(" ".join(p.replace("!*!", " ") for p in parts))[:30000], "", ""
    if ats == "successfactors":  # list call carries desc, but a queue entry has only its link; read the page's description block
        raw = http(job["url"], raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
        i = raw.find('itemprop="description"')
        if i < 0:
            return "", "", ""
        return strip_html(re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", raw[raw.find(">", i) + 1:]))[:30000], "", ""
    if ats == "lever":  # queue rows carry no desc; the single-posting API returns the fields lever() builds it from
        host = "api.eu.lever.co" if c.get("region") == "eu" else "api.lever.co"
        j = http(f"https://{host}/v0/postings/{c['slug']}/{job['id']}")
        text = j.get("descriptionPlain") or strip_html(j.get("description", ""))
        for lst in j.get("lists") or []:
            text += " " + (lst.get("text") or "") + " " + strip_html(lst.get("content", ""))
        return " ".join((text + " " + (j.get("additionalPlain") or "")).split())[:30000], "", ""
    if ats == "deshaw":  # JSON-LD holds only the intro paragraph; the full text is in __NEXT_DATA__ jobDescription
        raw = http(job["url"], raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', raw, re.S)
        if not m:
            return "", "", ""
        desc = (((json.loads(m.group(1)).get("props") or {}).get("pageProps") or {}).get("jobData") or {}).get("jobDescription") or {}
        return " ".join(strip_html(desc.get(k) or "") for k in ("websiteDescription", "responsibilitiesHtml", "peopleWeAreLookingForStr")).strip()[:30000], "", ""
    if ats == "hrmdirect":  # static detail page; body text minus scripts/styles, as hrmdirect() reads it
        raw = http(job["url"], raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
        return strip_html(re.sub(r"(?is)<(script|style|nav|header|footer)\b.*?</\1>", " ", raw))[:30000], "", ""
    if ats == "goldman":  # the list call returns descriptionHtml but queue rows drop it; role() takes the numeric id from the URL
        src = job["url"].rstrip("/").rsplit("/", 1)[-1] if job.get("url") else str(job["id"]).split("_")[0]
        d = http("https://api-higher.gs.com/gateway/api/v1/graphql", data={
            "query": "query GetRole($id: String!) { role(externalSourceId: $id) { descriptionHtml } }", "variables": {"id": src}})
        return strip_html(((d.get("data") or {}).get("role") or {}).get("descriptionHtml") or "")[:30000], "", ""
    if ats == "brassring":  # list rows carry desc but queue rows do not; the page's own JobDetails Ajax call has it
        return _brassring_detail(c, job["id"]), "", ""
    if ats == "bpce":  # job_number (our id) is not the WP post id: resolve it via the slug, then read the page JSON
        slug = job["url"].rstrip("/").rsplit("/", 1)[-1]
        base = f"https://{c['host']}/app/wp-json"
        hdr = {"User-Agent": BROWSER_UA}
        hit = http(f"{base}/wp/v2/job?slug={urllib.parse.quote(slug)}&lang=en", headers=hdr)
        if not hit:
            return "", "", ""
        d = http(f"{base}/bpce/v1/posts/?lang=en&_uid=job-{hit[0]['id']}-x", headers=hdr, timeout=60)
        return strip_html(((d.get("content") or {}).get("main") or {}).get("text") or "")[:30000], "", ""
    if ats == "eightfold":
        return strip_html(_eightfold_detail(c, job["id"])), "", ""
    if ats == "rippling":
        d = _rippling_post(c["slug"], job["id"])
        return _rippling_text(d)[:30000], str(d.get("createdOn") or "")[:10], "exact" if d.get("createdOn") else ""
    if ats == "bamboohr":
        det = http(f"https://{c['slug']}.bamboohr.com/careers/{job['id']}/detail", headers={"Accept": "application/json"})["result"]["jobOpening"]
        return strip_html(det.get("description") or "")[:30000], str(det.get("datePosted") or "")[:10], "exact" if det.get("datePosted") else ""
    if ats == "ukg_ready":  # the list call cuts every description at 256 characters
        base, cid = re.match(r"(https://[^/]+)/ta/(\d+)\.careers", c["board"]).groups()
        d = http(f"{base}/ta/rest/ui/recruitment/companies/%7C{cid}/job-requisitions/{job['id']}?lang=en-US", headers={"Accept": "application/json"}, timeout=40)
        return strip_html("\n".join(d.get(k) or "" for k in ("job_description", "job_requirement")))[:30000], "", ""
    if ats in ("careerpuck", "sitecore_search", "hibob", "usajobs"):  # one call lists every posting with its text; pick ours out
        rows, _ = FETCH[ats](c)
        hit = next((r for r in rows if str(r["id"]) == str(job["id"])), None)
        return ((hit or {}).get("desc", "") or "")[:30000], "", ""
    return "", "", ""


# ------------------------------------------------------------------ analysis

def _fold_accents(s):
    """"México"/"Bogotá"/"São Paulo" -> "Mexico"/"Bogota"/"Sao Paulo" so plain-ASCII
    locations_exclude terms still match accented location strings from non-US ATS entries."""
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


_MEXICO_RE = re.compile(r"(?<!new )(?<![a-z0-9])mexico(?![a-z0-9])")

# "Dublin" collides with two real US instances (Cardinal Health's "OH-Dublin-Cardinal Place" and
# Fifth Third Bank's "Dublin, OH") among otherwise-all-Ireland hits, so it needs the same
# negative-lookaround treatment as Mexico rather than a plain locations_exclude entry.
_DUBLIN_RE = re.compile(r"(?<!\boh-)(?<!\boh )(?<![a-z0-9])dublin(?![a-z0-9])(?!, oh\b)")  # "oh ": a blank-location slug has its dashes spaced

# Same story for "Athens": bare "Athens" (PwC's Greece office listings) vs. Gopuff's "Athens, OH"/
# "Athens, GA" (real US college towns) - the state suffix is what disambiguates, not the word itself.
_ATHENS_RE = re.compile(r"(?<![a-z0-9])athens(?![a-z0-9])(?!, oh\b)(?!, ga\b)")

# US towns that share a name with an excluded foreign place; only the exact "town, state" text is exempt.
_US_NAMESAKE_RE = re.compile(r"(?<![a-z0-9])(?:brisbane,? (?:ca|california)|cheshire,? (?:ct|connecticut)|genoa,? (?:oh|ohio))(?![a-z0-9])")

# Bare "Vancouver" (Workday shows just the city) is Canadian; Vancouver, WA is a real US city.
_VANCOUVER_RE = re.compile(r"(?<![a-z0-9])vancouver(?![a-z0-9])(?!, wa\b)(?!, washington\b)")

# FIS (and similar Workday tenants) write locations as "<ISO country code> <site code> ...", e.g.
# "IND HYDB 18-23 OB3"; US sites start with "US", so only non-US country codes are listed here.
# Saxo Bank's Copenhagen roles carry the bare Workday location "Headquarters"; as a locations_exclude term it also
# dropped US sites like "US-NJ-Princeton-100-Headquarters" and "Office - USA - CA - Headquarters", so only the
# whole-string form is excluded.
_BARE_HQ_RE = re.compile(r"^\s*headquarters\s*$")

# Whole-string city names that are foreign on Workday ("OTTAWA", "NORTH YORK") but also real US place names
# ("Ottawa, IL", "Nassau County, NY", "San Sebastian, PR"), so only the bare form is excluded.
_BARE_NON_US_CITY_RE = re.compile(r"^\s*(?:ottawa|north york|nassau|surrey|san sebastian|san jos\ufffd"
                                  r"|perth|belfast|glasgow|leeds|nottingham|coventry|cologne|seville|porto|panama|southampton)\s*$")

# Canadian Ontario, but not Ontario, California / Oregon / New York / Ohio.
_ONTARIO_RE = re.compile(r"\bontario\b(?!,?\s*(?:ca|california|or|oregon|ny|oh|ohio)\b)")

# Lever-style boards (Tala) give a bare country code as the whole location ("PH", "MX"). Only codes that are not US
# state or territory abbreviations are listed, so "IN", "DE", "CA", "ID", "AR" never match.
_BARE_NON_US_CODE_RE = re.compile(
    r"^\s*(?:ph|mx|uk|gb|sg|hk|jp|kr|cn|br|pl|au|my|th|vn|tw|nz|ng|ke|pk|bd|lk|ae|il|ch|se|dk|fi|pt|ro|bg|cz|hu|ua|tr|cl)\s*$"
)

# "Wellington, nz" / "Adelaide, AU": trailing non-US country code. Codes that double as US state codes are absent.
_TRAILING_NON_US_CC_RE = re.compile(
    r",\s*(?:nz|au|uk|gb|sg|hk|jp|kr|cn|br|pl|ph|mx|ae|ie|nl|be|fr|es|it|se|dk|fi|pt|ro|bg|cz|hu|ua|tr|cl|za|eg|ch|th|vn|tw|ng|ke|pk|bd|lk|my)\s*$"
)

# "Wellington, nz" / "Adelaide, AU": trailing non-US country code. Codes that are also US state codes
# (de, il, ma, co, ca, in, id, ar, pa, ga, md, me, mt, tn, va, al...) are deliberately absent.
_TRAILING_NON_US_CC_RE = re.compile(
    r",\s*(?:nz|au|uk|gb|sg|hk|jp|kr|cn|br|pl|ph|mx|ae|ie|nl|be|fr|es|it|se|dk|fi|pt|ro|bg|cz|hu|ua|tr|cl|za|eg|ch|th|vn|tw|ng|ke|pk|bd|lk|my)\s*$"
)

_COUNTRY_CODE_SITE_RE = re.compile(
    r"^(ind|esp|pol|phl|cyp|hgk|can|gbr|irl|deu|fra|ita|nld|sgp|jpn|aus|bra|mex|chn|zaf|are|isr|che|swe|nor|dnk"
    r"|fin|prt|rou|bgr|cze|hun|ltu|lva|est|ukr|tur|arg|chl|col|per|pak|bgd|lka|mys|tha|vnm|idn|kor|twn|nzl|egy"
    r"|mar|ken|nga|sau|qat|kwt) [a-z]{4}(?![a-z])"
)

# Generic non-US shapes so each new overseas Workday site stops needing its own exclude term
# (candidates are US-only). "<ISO3> - City" / "IND-BLR-Site", "CA-<province>-" and "DE/FR/...-<state>-"
# triples, Canadian province codes and Canadian postal codes. Raw (un-lowered) location for postal.
_ISO3_DASH_RE = re.compile(
    r"^(ind|esp|pol|phl|cyp|hgk|can|gbr|irl|deu|fra|ita|nld|sgp|jpn|aus|bra|mex|chn|zaf|isr|che|swe|dnk"
    r"|fin|prt|rou|bgr|cze|hun|ltu|lva|ukr|tur|arg|chl|pak|bgd|lka|mys|tha|vnm|idn|kor|twn|nzl|egy|ken|nga"
    r"|sau|qat|kwt)\s*[-|]\s*[a-z]"
)
_ISO2_SUBDIV_RE = re.compile(
    r"^(?:ca-(?:on|bc|qc|ab|ns|nb|mb|sk|nl|pe|yt|nt|nu)-[a-z]|(?:de|fr|it|nl|es|au|jp|cn|br|mx|ie|sg|se|pl)-[a-z]{2,3}-[a-z])"
)
# EY writes "City, region, CC, postcode" ("Adelaide, SA, AU, 5000"; US rows say "US") and sometimes "City, CC, postcode"
# with a non-ZIP postcode ("Diegem, BE, 1831"); a 5-digit ZIP or "US" keeps the US rows.
_EY_NON_US_RE = re.compile(
    r"^[^,]+,\s*[a-z]{1,3},(?!\s*us\b)\s*[a-z]{2},\s*[a-z0-9][a-z0-9 -]*$"
    r"|^[^,]+,\s*[a-z]{2},(?!\s*\d{5}(?:-\d{4})?$)\s*[a-z0-9 -]*\d[a-z0-9 -]*$"
)
_CA_POSTAL_RE = re.compile(r"\b[ABCEGHJ-NPRSTVXY]\d[ABCEGHJ-NPRSTV-Z]\s?\d[ABCEGHJ-NPRSTV-Z]\d\b")
_CA_PROVINCE_CODE_RE = re.compile(r",\s*(?:on|bc|qc|ab|ns|nb|mb|sk|nl|pe)\s*(?:,|$)", re.I)
# Workday multi-site rows show only a count and the first site ("2 Locations (Dryden ON)", "(NLD   North Brabant)").
_MULTI_SITE_RE = re.compile(r"^\s*\d+\s+locations?\s*\((.*)\)\s*$", re.I)
_CA_PROVINCE_TAIL_RE = re.compile(r"\s(?:on|bc|qc)(?:\s+can)?\s*$", re.I)
# Foreign towns that share a name with a US place or word, so only the whole-string form is excluded.
_BARE_NON_US_TOWN_RE = re.compile(r"^\s*(?:stafford|rugby|roma|caba|florence|valencia|buc|panama - panama)\s*$")
_TRAILING_NON_US_CC_EXTRA_RE = re.compile(r",\s*(?:lu|cw|ps|cr|gt)\s*$")
# "Bogota, DC, CO", "Darmstadt, HE, de", "Khajaguda, TS, in": city, region code, then a country code that is also a US
# state code. As the last of three fields it is the country (Scotiabank, SAP and others write US rows "City, ST, US"),
# so the middle code is a region, not Washington DC or a US state. A repeated code ("Boulder, CO, CO") is left alone.
_REGION_COUNTRY_TAIL_RE = re.compile(
    r"^[^,]+,\s*([a-z]{2,3}),\s*(co|ca|in|de|il|ma|md|me|mt|tn|va|al|ar|pa|ga|id|la|mn|mo|ms|ne|sc|sd|ky|nc|az|mi|or|wa)\s*$")


def _region_country_tail(loc_folded):
    m = _REGION_COUNTRY_TAIL_RE.match(loc_folded)
    return bool(m) and m.group(1) != m.group(2)
_BNC_COUNT_RE = re.compile(r"^\s*\d+\s+possible locations\s*$", re.I)


_WORKDAY_SLUG_RE = re.compile(r"/job/([^/]+)/", re.I)
_TITLE_TAIL_RE = re.compile(r"\(([^()]*(?:\([^()]*\)[^()]*)*)\)\s*$")


def effective_location(job):
    """Blank-location rows (Fidelity International, Moderna, EY Germany) hide the site in the Workday link slug
    ("Kronberg-Office", "Warsaw---Poland") or in the title's last parenthetical, so the location filters read those."""
    loc = (job.get("location") or "").strip()
    if _BNC_COUNT_RE.match(loc) and "emplois.bnc.ca" in (job.get("link") or "") and "united-states" not in job["link"].lower():
        return "Canada"  # National Bank of Canada hides the sites behind a count
    if loc:
        return job["location"]
    m = _WORKDAY_SLUG_RE.search(job.get("link") or "")
    if m and "myworkdayjobs" in (job.get("link") or ""):
        return re.sub(r"-+", " ", m.group(1)).strip()
    m = _TITLE_TAIL_RE.search(job.get("title") or "")
    return m.group(1) if m else ""


# Spring 2027 rows get the report's "Spring only" chip.
_SPRING_2027_RE = re.compile(r"\b(?:spring\s*(?:of\s*|semester\s*|term\s*)?(?:20)?27|2027\s*spring)\b", re.I)
# Spring, winter and off-cycle internships are wanted even though the generic intern/summer/co-op excludes drop other
# internships, but only in the target areas: the title still needs a title_include hit other than a season term such
# as "spring 2027", which stays in title_include as a search term. Summer-only internships stay excluded.
_INTERN_EXCLUDE_TERMS = {"intern", "internship", "summer", "co-op"}
_OFF_CYCLE_SEASON_RE = re.compile(r"\b(?:spring|winter|off[\s-]*cycle|year[\s-]*round)\b", re.I)
_INTERN_WORD_RE = re.compile(r"\b(?:intern|interns|internship|internships|co[\s-]*ops?|coop|off[\s-]*cycle)\b", re.I)
_YEAR_RE = re.compile(r"\b20(\d\d)\b|\b(?:spring|winter)\s*'?(\d\d)\b", re.I)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
# "January- June 2027", "Jan-Jun", "January to June": a term starting December to May is off-cycle, June to August
# is summer, and September to November is fall, which the off-cycle rules leave out like a "Fall 2026" title.
_MONTH_RANGE_RE = re.compile(rf"\b({_MONTH})\.?\s*(?:-|–|—|to|through|thru)\s*{_MONTH}\b", re.I)
_COOP_RE = re.compile(r"\b(?:co[\s-]*ops?|coop)\b", re.I)
_ON_CYCLE_RE = re.compile(r"\b(?:summer|fall|autumn)\b", re.I)
# "Risk and Controls Co-op with Drexel University": open only to that school's students.
_ONE_SCHOOL_RE = re.compile(r"\bwith\s+(?:the\s+)?(?:[A-Z][\w&.'-]*\s+){1,4}(?:University|College)\b")


# An internship whose title names one of filters.intern_keep_terms ("Payment Risk Intern", "Internship - Equity
# Derivatives Quantitative Pricing") passes the intern and internship excludes without a season word. "summer" and
# "co-op" stay excluded, and a title that names only past years ("2025 Risk Intern") still drops. A title with a season
# or month range ("Risk Intern - Spring 2026", "June-August 2027") is left to the off-cycle rule above.
_KEEP_INTERN_LIFTS = {"intern", "internship"}


# Campus full-time roles labelled by start date (Deloitte "Summer/Fall 2027, Winter 2028", KPMG "Summer/Fall 2027", EY
# "S/F 2027"), 2026-12-19: "summer" there is a start window, not an internship, so it is not excluded when the title
# names no intern word. The role still needs a title_include hit.
_FULL_TIME_START_RE = re.compile(r"\b(?:summer\s*/\s*fall|s\s*/\s*f)\s*'?(?:20)?(2[6-9])\b", re.I)
# "Value Creation Associate - Summer 2027": a full-time hire labelled by its start season after a dash, comma or
# bracket (Grant Thornton's campus titles). "Summer Associate 2027" and "Summer Analyst" stay interns: the season must
# be followed straight by the year, and a title naming a summer analyst or associate anywhere is left alone.
_SEASON_START_LABEL_RE = re.compile(r"[-\u2013\u2014(|,:]\s*summer\s*'?(?:20)?(2[6-9])\b", re.I)
_SUMMER_PROGRAM_RE = re.compile(r"\bsummer\s+(?:analyst|associate)s?\b", re.I)


def _full_time_start(t):
    m = _FULL_TIME_START_RE.search(t)
    if m:
        return m
    return None if _SUMMER_PROGRAM_RE.search(t) else _SEASON_START_LABEL_RE.search(t)


def _lifted_intern_excludes(t, inc, f):
    """The title_exclude terms that do not apply to this title: all the intern, summer and co-op terms for an
    off-cycle internship in a target area, just "intern" and "internship" for one that names a keep term, "summer"
    for a full-time role labelled by its Summer/Fall start, else none.
    matches() and title_filter_reason() both use this so the two stay in step."""
    start = _full_time_start(t)
    if start and int(start.group(1)) >= 27 and not _INTERN_WORD_RE.search(t):
        return frozenset({"summer"})
    if is_off_cycle_internship(t) and contains_any(t, _off_cycle_area_terms(inc)):
        return _INTERN_EXCLUDE_TERMS
    keep = f.get("intern_keep_terms") or []
    seasonal = _OFF_CYCLE_SEASON_RE.search(t) or _ON_CYCLE_RE.search(t) or _MONTH_RANGE_RE.search(t)
    if keep and not seasonal and _INTERN_WORD_RE.search(t) and contains_any(t, keep):
        years = [int(a or b) for a, b in _YEAR_RE.findall(t)]
        if not years or max(years) >= 26:
            return _KEEP_INTERN_LIFTS
    return frozenset()


def _off_cycle_months(title):
    """True when the title gives a month range that starts December to May."""
    m = _MONTH_RANGE_RE.search(title)
    return bool(m) and _MONTHS.index(m.group(1)[:3].lower()) in (11, 0, 1, 2, 3, 4)


def is_off_cycle_internship(title):
    """True for a spring, winter or off-cycle internship or co-op that is not for a past year: a title that names
    years must name 2027 or later, so "Spring 2026 Intern" is stale but "Winter 2026/2027 Intern" is not. A month range
    starting December to May counts as a season, and so does a co-op that names no summer or fall term, since a co-op
    runs a semester rather than the summer. A co-op or internship open to one named school's students is left out."""
    t = title or ""
    if not _INTERN_WORD_RE.search(t) or _ONE_SCHOOL_RE.search(t):
        return False
    if not (_OFF_CYCLE_SEASON_RE.search(t) or _off_cycle_months(t)
            or (_COOP_RE.search(t) and not _ON_CYCLE_RE.search(t))):
        return False
    years = [int(a or b) for a, b in _YEAR_RE.findall(t)]
    return not years or max(years) >= 27


def _area_terms(inc):
    """title_include minus season terms ("spring 2027"), which find roles in searches but say nothing about the area."""
    return [x for x in inc if not _OFF_CYCLE_SEASON_RE.search(x)]


# Include terms too broad to show an internship or co-op is in a target area: "Assembly Associate Co-op",
# "2027 Co-op: Capital Projects", "Data Analytics & Digital Tools Co-op" and "Spring 2027 Analyst Intern" hit only these.
_GENERIC_AREA_TERMS = {"associate", "capital", "analytics", "analyst"}


def _off_cycle_area_terms(inc):
    """The area terms that let an off-cycle internship or co-op past the intern and co-op excludes."""
    return [x for x in _area_terms(inc) if x.lower().strip() not in _GENERIC_AREA_TERMS]


def company_filters(c, filters):
    """The filters for one board: its optional title_also list adds title_include terms for that board only, for an
    employer whose titles use its own group codes (EY's "FSO QAS - MLR - Staff"). Excludes still apply."""
    extra = c.get("title_also") if c else None
    return dict(filters, title_include=list(filters.get("title_include", [])) + list(extra)) if extra else filters


def company_title_ok(c, title):
    """A company's optional title_require list narrows the global filters for a board whose broad matches are mostly noise."""
    required = c.get("title_require")
    return not required or contains_any(" ".join((title or "").split()), required)


def title_filter_reason(job, f):
    """The title rule that hides a role that has a title_include hit, as (kind, term), else None. Mirrors the title
    checks in matches() in the same order; test_filter_reason.py keeps the two in step. Roles with no include hit are
    not reported: they were never candidates."""
    t = " ".join(job["title"].split())
    inc, exc = f.get("title_include", []), f.get("title_exclude", [])
    lifted = _lifted_intern_excludes(t, inc, f)
    exc = [x for x in exc if x.lower() not in lifted]
    if inc and not contains_any(t, _area_terms(inc)):
        return None
    term = first_match(t, exc)
    if term:
        return ("title_exclude", term.lower())
    for rule in f.get("title_exclude_unless", []):
        if contains_any(t, rule["terms"]) and not contains_any(t, rule["unless"]):
            return ("title_exclude_unless", (first_match(t, rule["terms"]) or "").lower())
    return None


_US_UNAMBIG_CODES = frozenset("ak ct dc fl hi ia ks mi nd nh nj nm nv ny oh ok or ri tx ut vt wi wv wy".split())
# Full state names; "georgia" is left out because it is also a country.
_US_STATE_NAMES = frozenset((
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware", "florida",
    "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine", "maryland",
    "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "montana", "nebraska", "nevada",
    "new hampshire", "new jersey", "new mexico", "new york", "north carolina", "north dakota", "ohio", "oklahoma",
    "oregon", "pennsylvania", "rhode island", "south carolina", "south dakota", "tennessee", "texas", "utah",
    "vermont", "virginia", "washington", "west virginia", "wisconsin", "wyoming", "district of columbia"))
# Unambiguous US cities that count as a US site inside a multi-site string.
_US_CITIES = frozenset(("new york", "new york city", "nyc", "chicago", "boston", "houston", "charlotte",
                        "san francisco", "jersey city", "los angeles", "dallas", "atlanta", "baltimore"))
# US towns named like a foreign place, whose state code also means a country: (town, code, state name).
_US_TOWN_PAIRS = (("vienna", "va", "virginia"), ("geneva", "il", "illinois"), ("london", "ky", "kentucky"),
                  ("rome", "ga", "georgia"), ("moscow", "id", "idaho"), ("paris", "tx", "texas"),
                  ("melbourne", "fl", "florida"), ("kingston", "ny", "new york"), ("berlin", "ct", "connecticut"),
                  ("milan", "oh", "ohio"))
# A site qualified by one of these is foreign even when it starts with a US name ("New York, England").
_FOREIGN_QUALIFIERS = frozenset(("england", "scotland", "wales", "northern ireland", "united kingdom", "uk", "gb",
                                 "great britain", "canada", "australia", "india", "germany", "france", "ireland"))
_SITE_SPLIT_RE = re.compile(r";|\||\s/\s|\sor\s|\sand\s|,\s*or\s|,\s*and\s", re.I)
_TOKEN_SPLIT_RE = re.compile(r"[,()\-/]|\s-\s")
_FIELD_SPLIT_RE = re.compile(r"[,()]|\s-\s")
_US_USA_TOKENS = frozenset(("us", "usa", "u.s.", "u.s.a.", "united states", "united states of america"))
_ZIP_RE = re.compile(r"\d{5}(?:-\d{4})?")
_EY_US_ZIP_RE = re.compile(r"^[^,]+,\s*[a-z]{1,3},\s*([a-z]{2}),\s*\d{5}(?:-\d{4})?$")


def _is_us_state_zip(loc):
    """"1114 Avenue of the Americas, NYC, NY, 10036": an unambiguous US state code then a ZIP is not an EY non-US row.
    DE/CA/IN... stay out because "Berlin, BE, DE, 10115" is German."""
    m = _EY_US_ZIP_RE.match(loc.strip())
    return bool(m) and m.group(1) in _US_UNAMBIG_CODES


def _site_tokens(seg):
    return [t.strip() for t in _TOKEN_SPLIT_RE.split(seg.lower()) if t.strip()]


def _us_site(seg):
    """The part of one site string that is positively US ("new york" in "New York, London"; the whole text for
    "Vienna, Virginia, United States"), else None. Bare ambiguous codes (CA, DE, IN, ID, VA...) never count."""
    toks = _site_tokens(_fold_accents(seg))
    if not toks or any(t in _FOREIGN_QUALIFIERS for t in toks):
        return None
    for t in toks:
        if t in _US_CITIES:
            return t
    # A code counts as a comma/dash-separated field or a leading "NJ-" prefix, never a hyphen piece ("Hi-Tec City").
    fields = [t.strip() for t in _FIELD_SPLIT_RE.split(_fold_accents(seg).lower()) if t.strip()]
    if (any(t in _US_USA_TOKENS or t in _US_STATE_NAMES for t in toks)
            or any(t in _US_UNAMBIG_CODES for t in fields) or toks[0] in _US_UNAMBIG_CODES):
        return seg
    if any(town in toks and (code in toks or name in toks) for town, code, name in _US_TOWN_PAIRS):
        return seg
    return None


def _location_ok(job_loc, f):
    """Keep a role when any of its sites is positively US and passes the location filters, or the whole text does."""
    multi = _MULTI_SITE_RE.match(job_loc or "")
    if multi:
        job_loc = " ".join(multi.group(1).split())
    if _location_ok_text(job_loc, f):
        return True
    for seg in _SITE_SPLIT_RE.split(job_loc or ""):
        site = _us_site(seg)
        if site and _location_ok_text(site, f, us_site=True):
            return True
    return False


def _location_ok_text(job_loc, f, us_site=False):
    loc = job_loc.lower()
    loc_folded = _fold_accents(loc)
    locs = [x.lower() for x in f.get("locations_include", [])]
    loc_exc = f.get("locations_exclude", [])
    if not us_site and _BARE_HQ_RE.match(loc_folded):
        return False
    if not us_site and _BARE_NON_US_CITY_RE.match(loc_folded):
        return False
    if not us_site and _BARE_NON_US_CODE_RE.match(loc_folded):
        return False
    if not us_site and _ONTARIO_RE.search(loc_folded):
        return False
    if not us_site and _MEXICO_RE.search(loc_folded):
        return False
    if not us_site and _DUBLIN_RE.search(loc_folded):
        return False
    if not us_site and _ATHENS_RE.search(loc_folded):
        return False
    if not us_site and _VANCOUVER_RE.search(loc_folded):
        return False
    if not us_site and (_CA_PROVINCE_TAIL_RE.search(loc_folded) or _BARE_NON_US_TOWN_RE.match(loc_folded)
                        or _TRAILING_NON_US_CC_EXTRA_RE.search(loc_folded)):
        return False
    if _COUNTRY_CODE_SITE_RE.match(loc_folded):
        return False
    if _TRAILING_NON_US_CC_RE.search(loc_folded):
        return False
    if _region_country_tail(loc_folded):
        return False
    if _EY_NON_US_RE.match(loc_folded) and not _is_us_state_zip(loc_folded):
        return False
    if (_ISO3_DASH_RE.match(loc_folded) or _ISO2_SUBDIV_RE.match(loc_folded)
            or _CA_POSTAL_RE.search(job_loc) or _CA_PROVINCE_CODE_RE.search(job_loc)):
        return False
    if locs and not any(x in loc for x in locs):
        return False
    if not us_site and contains_any(_US_NAMESAKE_RE.sub(" ", loc_folded), loc_exc):
        return False
    return True


def matches(job, f):
    # Title include/exclude use word-boundary matching (keyword_matching.contains_term) so a short
    # term like "intern" doesn't false-positive inside "Internal"/"International". locations_include
    # stays plain substring: filters like ", nj" rely on punctuation that word-boundary matching
    # would reject (the comma has no alnum neighbor to anchor against). locations_exclude uses
    # word-boundary matching instead, on an accent-folded location string, so a bare country name
    # matches regardless of where it sits ("Mexico" / "Argentina - Buenos Aires" / "Ciudad de
    # Mexico, Mexico") while still not false-matching inside a longer word ("Indianapolis" for
    # "india"). "Mexico" gets its own regex with a negative lookbehind for "new " since "New
    # Mexico" is a real US state name containing "Mexico" as its own bounded word - no amount of
    # word-boundary anchoring alone can tell those apart. "Georgia" (also a real US state name) and
    # "Jersey" (a Channel Island, also a real US state's shorthand) are deliberately left out of
    # locations_exclude for the same reason and aren't worth the collision risk.
    job_loc = effective_location(job)
    t = " ".join(job["title"].split())  # collapse double spaces so excludes match
    inc = f.get("title_include", [])
    exc = f.get("title_exclude", [])
    lifted = _lifted_intern_excludes(t, inc, f)
    exc = [x for x in exc if x.lower() not in lifted]
    if inc and not contains_any(t, _area_terms(inc)):
        return False
    if contains_any(t, exc):
        return False
    for rule in f.get("title_exclude_unless", []):  # non-finance engineering/trade titles only; a finance word keeps the role
        if contains_any(t, rule["terms"]) and not contains_any(t, rule["unless"]):
            return False
    return _location_ok(job_loc, f)


NO_DESCRIPTION = "Description unavailable; not checked."


# RSM boilerplate refuses sponsorship for entry-level hires only (2026-12-05): other levels are OPT Only, entry-level titles stay Blocked.
_ENTRY_ONLY_REFUSAL_RE = re.compile(r"does not intend to hire entry[\s-]*level candidates who will (?:require|need) sponsorship[^(]{0,60}\([^)]*\)", re.I)
_ABOVE_ENTRY_TITLE_RE = re.compile(r"\b(?:senior|sr|experienced|manager|director|supervisor|lead|principal)\b", re.I)


# Federal Reserve Banks (2026-12-19): roles with confidential supervisory or FOMC access say non-citizens "may be eligible
# for the information access required for this position and sponsorship for a work visa ... if they sign a declaration
# of intent to become a U.S. citizen". That offers sponsorship on a condition; its "who are not U.S. citizens" used to
# read as a refusal. Matched on abbreviation-normalized text, so "U.S." is "U S " here.
_DECLARATION_OF_INTENT_RE = re.compile(
    r"(?:candidates|applicants|individuals)\s+who\s+are\s+not\s+u\s?s?\s*\s?citizens[^.]{0,120}?\bmay\s+be\s+eligible\s+for"
    r"[^.]{0,200}?\bsponsorship\s+for\s+an?\s+(?:work\s+)?visa[^.]{0,300}?\bdeclaration\s+of\s+intent\s+to\s+become"
    r"\s+an?\s+u\s?s?\s*\s?citizen[^.]{0,200}", re.I)
DECLARATION_TAG = "[sponsorship if you sign a declaration of intent to become a U.S. citizen] "

# PwC H-1B lottery policy (pwc.com/us/en/careers/H-1B_lottery_policy.html, read 2026-12-19): no hire of anyone needing
# H-1B sponsorship now or later, except listed groups. The language-network, JD/LLM and intern exceptions are left out.
_PWC_REFUSAL_RE = re.compile(  # \s+: descriptions stripped from HTML carry line breaks and hard spaces
    r"PwC\s+does\s+not\s+intend\s+to\s+hire\s+experienced\s+or\s+entry[\s-]*level\s+job\s+seekers\s+who\s+will\s+need", re.I)
_PWC_CLAUSE_CHARS = 400  # the refusal sentence and its "except as set forth" link; role-specific lines sit outside it
_PWC_EXCEPTION_TITLE_RE = re.compile(
    r"\bcyber\b|risk (?:&|and) reg|strategy\s?&|financial analytics|\bFAD\b|diligence analytics|tech(?:nology)? (?:and|&) data|"
    r"\bDDV\b|digital products?\b|commercial technology|app(?:lication)?s? (?:&|and) emerging|cloud computing|"
    r"licens\w+ management|contract compliance|risk architect|financial engineering|insurance structured finance|"
    r"products? (?:&|and) technology|PwC intelligence|insights factory|"
    # team names not on the policy page that usually sit in Cyber Risk & Reg or Deals Tech and Data
    r"deal data technology|deals tech strategy|financial risk management|regulatory risk (?:&|and) compliance|"
    r"cyber\s?security|cyber defen[cs]e|security (?:&|and) risk engineering|security risk (?:&|and) engineering|"
    r"enterprise (?:&|and) cloud security|identity (?:&|and) access|privileged access management|financial crimes", re.I)


# Employer-wide sponsorship policies that the postings themselves do not state (EY early careers, 2026-12-19):
# data/sponsor_policies.json gives, per board, the page's default (OPT Only or Blocked) and the exception groups with
# the title words that place a posting in them. It decides only rows whose posting left sponsorship Unclear, so a
# posting's own wording always wins. A missing or broken file changes nothing.
POLICY_TAG = "H-1B policy exception"


def load_sponsor_policies(path=None):
    """data/sponsor_policies.json -> list of {employer, names, source, default, default_note, exceptions}."""
    path = path or (HOME / "sponsor_policies.json")
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for p in (data.get("policies") or []) if isinstance(data, dict) else []:
        if not isinstance(p, dict) or not p.get("employer"):
            continue
        exceptions = [x for x in p.get("exceptions") or [] if isinstance(x, dict) and x.get("group") and x.get("title_any")]
        names = {n.strip().lower() for n in [p["employer"], *(p.get("aliases") or [])] if isinstance(n, str) and n.strip()}
        default = p.get("default_status") if p.get("default_status") in ("OPT Only", "Blocked") else None
        out.append(dict(employer=p["employer"], names=names, source=p.get("source", ""), exceptions=exceptions,
                        default=default, default_note=p.get("default_note") or "employer policy"))
    return out


_SPONSOR_POLICIES = None


def sponsor_policies():
    global _SPONSOR_POLICIES
    if _SPONSOR_POLICIES is None:
        _SPONSOR_POLICIES = load_sponsor_policies()
    return _SPONSOR_POLICIES


def policy_exception_group(policy, title):
    """The first exception of `policy` whose title words appear in `title` (case-insensitive), else None."""
    t = " ".join((title or "").split()).lower()
    for x in policy["exceptions"]:
        if any(w.lower() in t for w in x["title_any"]):
            return x
    return None


def policy_label(policy, x):
    label = f'{policy["employer"]} {POLICY_TAG}: {x["group"]}'
    if x.get("condition"):
        label += f'; {x["condition"]}'
    return label


def classify_sponsorship(text, title=None):
    """Blocked on language that rules out OPT too (citizenship, clearance, permanent authorization, OPT
    exclusion), "OPT Only" on plain no-sponsorship language, "Allowed" on an explicit offer of sponsorship
    (only when no block wording is present), else Unclear."""
    if not text:
        return "Unclear", NO_DESCRIPTION
    normalized = _normalize_abbreviations(text)  # same length as `text` - offsets stay valid

    def evidence(m):
        s, e = max(0, m.start() - 50), min(len(text), m.end() + 50)
        return "..." + text[s:e].strip() + "..."
    pwc = _PWC_REFUSAL_RE.search(text)
    if pwc and title is not None:
        if not _PWC_EXCEPTION_TITLE_RE.search(title):
            return "Blocked", "[PwC H-1B policy] " + evidence(pwc)
        end = min(len(text), pwc.start() + _PWC_CLAUSE_CHARS)
        rest = text[:pwc.start()] + " " * (end - pwc.start()) + text[end:]
        status, found = classify_sponsorship(rest, title)  # a role's own "Sponsorship? No" still counts
        return (status, found) if status != "Unclear" else ("Unclear", "[PwC exception group] " + evidence(pwc))
    entry_only = _ENTRY_ONLY_REFUSAL_RE.search(text)
    if entry_only and (title is None or _ABOVE_ENTRY_TITLE_RE.search(title)):
        rest = text[:entry_only.start()] + " " * (entry_only.end() - entry_only.start()) + text[entry_only.end():]
        status, found = classify_sponsorship(rest, title)
        return (status, found) if status in ("Blocked", "OPT Only") else ("OPT Only", "[entry level only] " + evidence(entry_only))
    doi = _DECLARATION_OF_INTENT_RE.search(normalized)
    if doi:  # blank out the offer sentence: any real refusal elsewhere in the posting still decides
        rest = text[:doi.start()] + " " * (doi.end() - doi.start()) + text[doi.end():]
        status, found = classify_sponsorship(rest, title)
        return (status, found) if status in ("Blocked", "OPT Only") else ("Allowed", DECLARATION_TAG + evidence(doi))
    for rx in HARD_BLOCK_RES:
        m = rx.search(normalized)
        if m:
            return "Blocked", evidence(m)
    first = None
    tag = ""
    for rx in BLOCK_RES:
        for m in rx.finditer(normalized):  # every match: the OPT list can follow a later sentence, not the first hit
            first = first or m
            window = normalized[max(0, m.start() - OPT_WINDOW_CHARS):m.end() + OPT_WINDOW_CHARS]
            for k in _OPT_WORD_RE.finditer(window):
                if _SIGNOFF_RE.search(window[max(0, k.start() - 300):k.start()]):
                    if re.search(r"stem\s*opt", window, re.I):
                        return "Blocked", evidence(m)  # refuses STEM OPT paperwork (I-983) too, so no OPT route
                    return "Blocked", evidence(m)  # 2026-10-19: refusing OPT paperwork excludes OPT, so Blocked
                elif k.group(0).lower() == "opt" and re.search(r"stem\s*$", window[max(0, k.start() - 8):k.start()], re.I):
                    around = normalized[max(0, k.start() - 150):k.end() + 150]
                    if not _STEM_OPT_WELCOME_RE.search(around):  # 2026-11-10: refusing STEM OPT support is an OPT exclusion
                        return "Blocked", "[no STEM OPT] " + evidence(m)
                    tag = tag or "[STEM OPT welcome] "
                else:
                    return "Blocked", evidence(m)
    if first:
        if not tag and re.search(r"\bfuture\b", normalized[first.start():first.end() + 60], re.I):
            tag = "[now or future] "
        return "OPT Only", tag + evidence(first)
    for rx in ALLOW_RES:
        for m in rx.finditer(normalized):
            before = normalized[max(0, m.start() - 40):m.start()]
            after = normalized[m.end():m.end() + 25]
            if _ALLOW_NEGATED_RE.search(before) or re.match(r"\s*[:\-]?\s*no\b", after, re.I):
                continue  # "no immigration support is available", "Sponsorship available: No"
            return "Allowed", evidence(m)
    return "Unclear", "No sponsorship language in the description."


def heal_pwc(e):
    """Applies the PwC policy rule to a stored row from its saved evidence (no fetch). Returns 1 when the row changed.
    Dismissed and applied rows keep their state."""
    found = e.get("sponsorship_evidence") or ""
    blocked_by_policy = found.startswith("[PwC H-1B policy]")  # re-read when the exception list grows
    if not (e.get("sponsorship_status") in ("OPT Only", "Unclear") and not found.startswith("[PwC") or blocked_by_policy):
        return 0
    base = found.removeprefix("[PwC H-1B policy] ")
    if not _PWC_REFUSAL_RE.search(base):
        return 0
    status, evidence = classify_sponsorship(base, e.get("role") or "")
    if (status == e.get("sponsorship_status") and blocked_by_policy) or (status, evidence) == (e.get("sponsorship_status"), found):
        return 0
    e["sponsorship_status"], e["sponsorship_evidence"] = status, evidence
    if e.get("state") in ("new", "opt_only", "auto_blocked"):
        e["state"] = {"Blocked": "auto_blocked", "OPT Only": "opt_only"}.get(status, "new")
    return 1


_EXPERIENCE_YEARS_RE = re.compile(
    r"(?<![\d,.])(\d{1,2})\s*(?:-|to|–)\s*(\d{1,2})\s*\+?\s*years?|"      # "3-5 years" / "3 to 5 years"
    r"(?<![\d,.])(\d{1,2})\s*\+\s*years?|"                                     # "5+ years"
    r"(?:minimum|min\.?|at least)\s*(?:of\s*)?(\d{1,2})\s*years?",  # "minimum of 3 years"
    re.I,
)
_ENTRY_PHRASE_RE = re.compile(
    r"\bentry[- ]level\b(?!\s+(?:employees?|staff|to\s+(?:senior|executive|c-suite)))|\bnew grad(?:uate)?s?\b|\brecent graduate\b|\bcampus hire\b|"
    r"\bno (?:prior )?experience (?:required|necessary)\b",
    re.I,
)
_SENIOR_TITLE_RE = re.compile(r"\b(senior|sr\.?|vice president|vp|svp|principal|lead|staff)\b", re.I)
_MID_TITLE_RE = re.compile(r"\bassociate\b", re.I)
# Added after the two above so existing title-inferred values are unchanged ("Associate Director" stays 3).
_DIRECTOR_TITLE_RE = re.compile(r"\b(?:managing director|director|head of)\b", re.I)
_ENTRY_TITLE_RE = re.compile(
    r"\bintern(?:ship)?s?\b|\bsummer analyst\b|\btrainee\b|\bapprentice(?:ship)?\b|\bgraduate (?:program|scheme|analyst)\b|"
    r"\bentry[- ]level\b|\b(?:junior|jr\.?)\b", re.I)

_NUM_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split())}
_NUM = r"(\d{1,2}|" + "|".join(sorted(_NUM_WORDS, key=len, reverse=True)) + r")"
_NUM_PAREN = r"(?:\s*\(\d{1,2}\))?"
# "3 years", "3+ yrs", "three (3) years", "3-5 years", "3 to 5 years", "five or more years", "5 years or more"
_STATED_YEARS_RE = re.compile(
    r"\b" + _NUM + _NUM_PAREN + r"(?:\s*(?:-|–|to)\s*" + _NUM + _NUM_PAREN + r")?"
    r"\s*(?:\+|\bplus\b)?\s*(?:or\s+more\s+)?[-\s]*(?:years?|yrs?)\b['’]?(?!\s+(?:old|ago)\b)",
    re.I)
_EXP_WORD_RE = re.compile(r"\bexperience[ds]?\b|\bexp\b", re.I)
# a number before "years" that cannot be a requirement: tenure of the employer, an age, a service award, a
# contract term ("within three years of hire") or fiscal/calendar years
_YEARS_NOT_REQ_AFTER_RE = re.compile(
    r"^['’]?\s*(?:(?:college|university|degree|bachelor|undergraduate|program|plan|period|term|contract|cycle|"
    r"horizon|track|accredited|institution|school|vision|strategy|roadmap|associate|master)\b|"
    r"of\s+(?:age|service|history|operations?|growth|business|profitab|unbroken|heritage|legacy|"
    r"success|innovation|tradition)|in\s+business|old|ago|from\s+(?:now|hire|the\s+date)|fiscal|calendar|"
    r"after|since|prior|post)", re.I)
_YEARS_NOT_REQ_BEFORE_RE = re.compile(
    r"(?:within|after|every|each|per|during|for\s+the\s+(?:next|past|last)|over\s+the\s+(?:next|past|last)|"
    r"next|past|last|previous|prior|fiscal|calendar|founded|established|since|for)\s+(?:the\s+)?(?:\w+\s+)?$", re.I)
_ORG_WORDS_RE = re.compile(
    r"\b(?:we|we've|our|firm|company|bank|organization|organisation|group|heritage|legacy|history|founded|"
    r"established|serving|providing|leader|leading)\b", re.I)
_DEGREE_WORD_RE = re.compile(r"degree|diploma|\bged\b|bachelor|master|\bmba\b|ph\.?d|doctorate|associate'?s|education", re.I)
_PREFERRED_NEAR_RE = re.compile(
    r"\bpreferred\b|\bdesired\b|\bdesirable\b|\ba plus\b|\bnice to have\b|\bbonus\b|\bideal(?:ly)?\b|\bbeneficial\b|"
    r"\ban? (?:advantage|asset)\b|\bhelpful\b|\bfavou?rable\b", re.I)
_PREF_HEADING_RE = re.compile(
    r"\b(?:preferred|desired|nice[- ]to[- ]have|bonus|ideal|additional|plus)\s+(?:qualifications?|skills?|experience|"
    r"requirements?|attributes|points)\b|\bbonus points\b|\bwhat would make you stand out\b|\bnice to haves?\b|"
    r"\bit'?s a plus\b|\bpreferred:", re.I)
_REQ_HEADING_RE = re.compile(
    r"\b(?:required|minimum|basic|mandatory)\s+(?:qualifications?|skills?|experience|requirements?|education)\b|"
    r"\byou'?ll need\b|\byou will need\b|\bmust have\b|\bwhat you'?ll bring\b|\bwe'?re looking for\b|"
    r"\bwhat we look for\b|\brequirements?:|\bqualifications?\s*:|\bminimum:", re.I)
# "Minimum Years of Work Experience: 3" (Workday-style structured field)
_STRUCTURED_YEARS_RE = re.compile(r"\bminimum years of (?:work |related |relevant )?experience\s*:\s*(\d{1,2})\b", re.I)


def _num_val(tok):
    tok = tok.lower()
    return int(tok) if tok.isdigit() else _NUM_WORDS[tok]


_YEARS_MAX_BEFORE_RE = re.compile(r"(?:no more than|not more than|at most|up to|less than|fewer than|under|maximum of|a maximum of)\s+(?:about\s+)?$", re.I)


def _stated_experience_years(text):
    """Stated years-of-experience requirement the original regexes miss: number words, "(3)" parentheticals,
    ranges, "or more", bare "N years of ... experience", "N years' experience", structured fields. Returns
    (lower bound, snippet) or None. Conservative: the number must sit next to the word "experience", and
    employer tenure ("over 30 years"), ages, service awards, fiscal years, preferred-only years, and
    degree-or-experience alternatives are skipped (None = Unclear beats a wrong value)."""
    if not text:
        return None
    for m in _STRUCTURED_YEARS_RE.finditer(text):
        n = int(m.group(1))
        if n <= 20 and n > 0:
            return n, text[max(0, m.start() - 20):m.end() + 20].strip()
    for m in _STATED_YEARS_RE.finditer(text):
        try:
            lo = _num_val(m.group(1))
            hi = _num_val(m.group(2)) if m.group(2) else lo
        except KeyError:
            continue
        if max(lo, hi) > 20 or min(lo, hi) == 0 and not m.group(2):
            continue
        before = text[max(0, m.start() - 90):m.start()]
        sent_before = re.split(r"[.;!?]\s", before)[-1]
        after = text[m.end():m.end() + 100]
        if _YEARS_NOT_REQ_AFTER_RE.match(after) or _YEARS_NOT_REQ_BEFORE_RE.search(sent_before):
            continue
        if _YEARS_MAX_BEFORE_RE.search(sent_before):
            continue  # "no more than three years of experience" is a ceiling (an entry-level pitch), not a floor
        if re.search(r"(?:over|more than|nearly|almost|for|with)\s*$", sent_before, re.I) and _ORG_WORDS_RE.search(
                sent_before) and not re.search(r"\b(?:candidates?|applicants?|you|looking|seeking|require[sd]?|need)\b",
                                               sent_before, re.I):
            continue  # "a bank with more than 20 years of experience"
        # must be talking about experience: right after ("years of relevant experience") or a label right before
        after_sent = re.split(r"[.;!?]\s", after)[0]
        near_after = _EXP_WORD_RE.search(after_sent[:80])
        near_before = re.search(r"\bexperience\s*(?:required|level|needed)?\s*[:\-–]\s*(?:minimum\s+)?(?:of\s+)?"
                                r"(?:at least\s+|more than\s+|over\s+)?$", sent_before, re.I)
        if not (near_after or near_before):
            continue
        # preferred-only years are not a requirement
        if _PREFERRED_NEAR_RE.search(sent_before[-30:]) or _PREFERRED_NEAR_RE.search(after_sent[:100]):
            continue
        head_ctx = text[max(0, m.start() - 700):m.start()]
        pref = [h.end() for h in _PREF_HEADING_RE.finditer(head_ctx)]
        req = [h.end() for h in _REQ_HEADING_RE.finditer(head_ctx)]
        if pref and (not req or max(pref) > max(req)):
            continue
        # "Bachelor's degree or 4 years of experience" / "degree and/or 3 years": an alternative, not a floor
        alt_before = re.split(r"[.!?]\s", before)[-1]  # keeps ';' so "university; or at least 5 years" stays one clause
        if re.search(r"\b(?:or|and/or)\s+(?:(?:have|having|with|at least|minimum of|minimum|a|an|the equivalent of)\s+)*$",
                     alt_before, re.I) and _DEGREE_WORD_RE.search(alt_before):
            continue
        if re.match(r"[^.;]{0,50}?\bor\s+(?:a|an|the)?\s*(?:bachelor|master|mba|ph\.?d|doctorate|advanced degree|degree)", after, re.I):
            continue
        n = min(lo, hi)
        s, e = max(0, m.start() - 40), min(len(text), m.end() + 40)
        return n, text[s:e].strip()
    return None


_NOT_EXPERIENCE_AFTER_RE = re.compile(r"\s*(?:\+\s*)?(?:years?\s*)?(?:old\b|of age|heritage|history|legacy|tradition|anniversary|of service)", re.I)


def classify_experience(title, text):
    """Best-effort years-of-experience, keyed off the LOWER bound stated (e.g. "5+ years" or "3-5
    years" both key off 3/5, not an average or the upper end) since that's the number that actually
    gates whether someone can apply. Returns (years, evidence): years is an exact integer whenever
    the description states one, or 0 for explicit entry-level phrasing. The title is never used: no
    signal in the description is (None, ...) - Unclear, not assumed from the title or entry-level - same
    "never guess beyond the evidence" rule as sponsorship classification."""
    hay = text or ""
    m = _ENTRY_PHRASE_RE.search(hay)
    if m:
        s, e = max(0, m.start() - 40), min(len(hay), m.end() + 40)
        return 0, hay[s:e].strip()
    for m in _EXPERIENCE_YEARS_RE.finditer(hay):
        min_years = min(int(g) for g in m.groups() if g)
        if min_years > 20 or _NOT_EXPERIENCE_AFTER_RE.match(hay[m.end():m.end() + 40]):
            continue  # "50+ year heritage", "18 years old": a firm's age or a person's age is not a requirement
        s, e = max(0, m.start() - 40), min(len(hay), m.end() + 40)
        return min_years, hay[s:e].strip()
    stated = _stated_experience_years(hay)
    if stated:
        return stated
    return None, "No years-of-experience language found."


_SAL_CUR = r"(?:US\$|CA\$|C\$|CAD\s?\$|USD\s?\$|\$|£|€|USD|CAD|GBP|EUR)"
_SAL_NUM = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_SAL_TAIL = r"(?:\s?(?:USD|CAD|GBP|EUR)\b)?"
_SALARY_RANGE_RE = re.compile(
    rf"(?<![\w,.])(?P<c1>{_SAL_CUR})?\s?(?P<n1>{_SAL_NUM})\s?(?P<k1>k\b)?(?P<t1>{_SAL_TAIL})(?:\s?/?\s?(?:hr|hrs|hour|yr|year)\b)?"
    rf"\s*(?P<sep>[-‐-―−]|\bto\b|\bthrough\b|\band\b)\s*"
    rf"(?P<c2>{_SAL_CUR})?\s?(?P<n2>{_SAL_NUM})\s?(?P<k2>k\b)?(?P<t2>{_SAL_TAIL})",
    re.I,
)
_SAL_LABEL = r"(?:\s*/?\s*(?:salary|pay|pay range|base pay|base salary|rate|compensation|range))*"


def _sal_amt(i):
    return (rf"(?P<c{i}>{_SAL_CUR})\s?(?P<n{i}>{_SAL_NUM})\s?(?P<k{i}>k\b)?(?P<t{i}>{_SAL_TAIL})"
            rf"\s*(?P<u{i}>/\s?(?:yr|year|hr|hour))?")


# "Min USD $82,400.00/Yr. Max USD $109,867.00/Yr." / "Minimum Salary: $155,000 per year Maximum Salary: $225,000 per year"
_SALARY_MINMAX_RE = re.compile(
    rf"\bmin(?:imum)?\b{_SAL_LABEL}[\s:]*" + _sal_amt(1) + r"[^\d$\u00a3\u20ac]{0,45}?\bmax(?:imum)?\b" + _SAL_LABEL + r"[\s:]*" + _sal_amt(2),
    re.I,
)
# "ranges from $200,000/year in our lowest geographic market up to $300,000" / "ranges from $138,771 and $208,156 USD"
_SALARY_FROMTO_RE = re.compile(
    r"\bfrom\s+" + _sal_amt(1) + r"[^\d$\u00a3\u20ac]{0,70}?\b(?:to|and)\s+" + _sal_amt(2),
    re.I,
)
_SALARY_SINGLE_RE = re.compile(
    rf"(?<![\w,.])(?P<c1>{_SAL_CUR})\s?(?P<n1>{_SAL_NUM})\s?(?P<k1>k\b)?(?P<t1>{_SAL_TAIL})", re.I)
_SALARY_CONTEXT_RE = re.compile(
    r"\b(?:salary|salaries|compensation|pay|base pay|base rate|pay range|pay ranges|pay rate|pay scale|pay band|"
    r"base range|total comp|shift range|wage|wages|hourly|remuneration|on[- ]target earnings|"
    r"(?:base|annual|starting|expected|estimated|current) (?:pay|salary)|range (?:is|for this|of)|"
    r"estimate of the (?:current )?range)\b", re.I)
# finance JDs are full of unrelated dollar figures ("$2B in assets", "$500M portfolio") - a nearby
# context word alone isn't always enough, so also reject anything sitting next to an asset-scale word
_SALARY_DISQUALIFY_RE = re.compile(
    r"\b(million|billion|trillion|aum|assets under management|in assets|portfolio|book of business|minimum wage|revenues?|valuation|funding|raised|deposits|loans?|transactions)\b", re.I)
# the pay figure itself must not be a scale shorthand ("$500M", "$2B", "$2.5bn")
_SALARY_SCALE_AFTER_RE = re.compile(r"^\s?(?:mm?|bn?|mn|tn|million|billion|trillion)\b", re.I)
# non-base amounts: a bonus / sign-on / match / equity figure is not the salary. Checked on the words directly
# before the amount ("sign-on bonus of $25,000", "401(k) match up to $5,000") and directly after it
# ("$25,000 sign-on bonus"), but "excluding bonus: $150,000" or "$150,000 plus bonus" still pass.
_SALARY_NONBASE_WORDS = (r"bonus|bonuses|sign[- ]?on|signing|retention|relocation|referral|stipend|401\s?\(?k\)?|"
                         r"match(?:ing)?|equity|stock|rsus?|commissions?|incentive|ote|on[- ]target|target earnings|"
                         r"variable|allowance|reimbursement|tuition|hsa|fsa|contribution|per diem|spot award|profit sharing")
_SALARY_NONBASE_BEFORE_RE = re.compile(rf"\b(?:{_SALARY_NONBASE_WORDS})(?![a-z])[^.;\d$]{{0,22}}$", re.I)
_SALARY_NONBASE_AFTER_RE = re.compile(rf"^\s{{0,2}}(?:usd\s*)?(?:annual\s+|cash\s+|one[- ]time\s+)?(?:{_SALARY_NONBASE_WORDS})", re.I)
_SALARY_EXCLUDING_RE = re.compile(r"\b(?:excluding|exclusive of|not including|without|before|plus|in addition to)\b", re.I)
_SALARY_PERIOD_RES = (
    ("hour", re.compile(r"\b(?:per\s+hour|an\s+hour|each\s+hour|per\s+hr|hourly)\b|/\s?(?:hr|hour|h)\b", re.I)),
    ("week", re.compile(r"\b(?:per\s+week|a\s+week|weekly)\b|/\s?(?:wk|week)\b", re.I)),
    ("month", re.compile(r"\b(?:per\s+month|a\s+month|monthly)\b|/\s?(?:mo|month)\b", re.I)),
    ("year", re.compile(r"\b(?:per\s+year|a\s+year|yearly|annual(?:ly)?|per\s+annum)\b|p\.a\.|/\s?(?:yr|year)\b", re.I)),
)
_SALARY_ANNUALIZE = {"hour": 2080, "week": 52, "month": 12, "year": 1}
# plausible magnitude per period (before annualising), so "$30 per week" or "$4,000 per hour" never survive
_SALARY_PERIOD_BOUNDS = {"hour": (10, 400), "week": (400, 12000), "month": (1700, 50000), "year": (20000, 600000)}
_SALARY_CUR_SYMBOL = {"$": "$", "usd": "$", "us": "$", "ca": "C$", "c": "C$", "cad": "C$", "gbp": "£", "£": "£",
                      "eur": "€", "€": "€"}


def _salary_num(digits, k_suffix):
    n = float(digits.replace(",", ""))
    return n * 1000 if k_suffix else n


def _salary_symbol(*marks):
    """Display symbol from the currency marks seen on a range ("USD $" counts as "$", "CAD" as "C$"); first
    informative one wins (so "$113,000 CAD - $163,000 CAD" is Canadian), a bare "$" meaning US dollars."""
    for mark in marks:
        mark = (mark or "").strip().lower()
        key = re.sub(r"\s*\$$", "", mark) if len(mark) > 1 else mark
        if key in _SALARY_CUR_SYMBOL and key != "$":
            return _SALARY_CUR_SYMBOL[key]
    return "$"


def _salary_period(hay, end, start):
    """Pay period named right after the amount ("per hour", "/yr", "USD Hourly") or, failing that, a short
    "hourly rate:" style lead-in; the earliest mention wins. None when unstated."""
    after = hay[end:end + 32]
    best = None
    for name, rx in _SALARY_PERIOD_RES:
        m = rx.search(after)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), name)
    if best:
        return best[1]
    before = hay[max(0, start - 30):start]
    for name in ("hour",):
        if re.search(r"\bhourly\b[^.]{0,22}$", before, re.I):
            return name
    for name, rx in (("month", re.compile(r"\bmonthly\b[^.]{0,22}$", re.I)), ("year", re.compile(r"\b(?:annual|yearly)\b[^.]{0,22}$", re.I))):
        if rx.search(before):
            return name
    return None


def _salary_fmt(x, sym):
    return f"{sym}{x:,.0f}" if abs(x - round(x)) < 0.005 else f"{sym}{x:,.2f}"


def _salary_k(x, sym):
    return f"{sym}{x / 1000:.1f}k".replace(".0k", "k")


_SALARY_MINWAGE_RE = re.compile(r"\bminimum wage\b[^.;\d$]{0,35}$", re.I)


def _salary_nonbase(hay, start, end):
    before = hay[max(0, start - 40):start]
    if _SALARY_MINWAGE_RE.search(before):  # statutory minimum wage notices, not this role's pay
        return True
    if _SALARY_NONBASE_BEFORE_RE.search(before) and not _SALARY_EXCLUDING_RE.search(before):
        return True
    return bool(_SALARY_NONBASE_AFTER_RE.search(hay[end:end + 30]))


def _salary_candidates(hay):
    """Every plausible pay figure in document order as dicts (kind range|single, start, end, lo, hi, period,
    sym), each already gated on a salary/compensation context word, the non-base/AUM guards and a plausible
    magnitude for its pay period."""
    out = []
    rejected = []  # spans of ranges refused for what they are (bonus, AUM, no context): their halves must not resurface as singles
    for is_minmax, m in [(True, x) for x in _SALARY_MINMAX_RE.finditer(hay)] + [(False, x) for x in _SALARY_FROMTO_RE.finditer(hay)]:
        lo, hi = _salary_num(m.group("n1"), m.group("k1")), _salary_num(m.group("n2"), m.group("k2"))
        unit = m.group("u1") or m.group("u2")
        period = ("hour" if re.search(r"h", unit, re.I) else "year") if unit else (_salary_period(hay, m.end(), m.start()) or "year")
        if lo > hi or not _salary_in_bounds(lo, hi, period):
            continue
        # a "/Yr." stated on Min/Max figures is structured pay and stands alone; every other pair needs the usual context
        if not (unit and is_minmax) and (not _SALARY_CONTEXT_RE.search(hay[max(0, m.start() - 120):m.end() + 20])
                         or _SALARY_DISQUALIFY_RE.search(hay[max(0, m.start() - 20):m.end() + 20])
                         or _SALARY_SCALE_AFTER_RE.search(hay[m.end():m.end() + 12])):
            rejected.append((m.start(), m.end()))
            continue
        out.append(dict(kind="range", start=m.start(), end=m.end(), lo=lo, hi=hi, period=period,
                        sym=_salary_symbol(m.group("c1"), m.group("c2"), m.group("t1"), m.group("t2"))))
    for m in _SALARY_RANGE_RE.finditer(hay):
        sep = m.group("sep").lower()
        c1, c2, t1, t2, k1, k2 = (m.group(g) for g in ("c1", "c2", "t1", "t2", "k1", "k2"))
        if sep == "and" and not re.search(r"\bbetween\s*$", hay[max(0, m.start() - 12):m.start()], re.I):
            continue
        if not (c1 or c2 or (t1 or "").strip() or (t2 or "").strip() or (k1 and k2)):
            continue  # "3 to 5 years", "2020 - 2024": a bare number pair is not money
        n1, n2 = m.group("n1"), m.group("n2")
        lo, hi = _salary_num(n1, k1 or k2 and float(n1.replace(",", "")) < 1000), _salary_num(n2, k2)
        if hi < lo:
            lo, hi = hi, lo
        period = _salary_period(hay, m.end(), m.start())
        if period is None:
            period = "year"  # no stated pay period: read as annual, so a small figure like "$31 - $36" fails the bounds check instead of being guessed as hourly
        if not _salary_in_bounds(lo, hi, period.rstrip("?")):
            continue
        if period == "year" and lo < 1000 and not (k1 or k2):
            continue
        context = hay[max(0, m.start() - 200):m.end() + 40]
        nearby = hay[max(0, m.start() - 20):m.end() + 20]
        # a location table continues the previous accepted range, whose context word may be out of reach by now
        continues = any(d["kind"] == "range" and 0 <= m.start() - d["end"] <= 250 for d in out)
        if (not (_SALARY_CONTEXT_RE.search(context) or continues) or _SALARY_DISQUALIFY_RE.search(nearby)
                or _SALARY_SCALE_AFTER_RE.search(hay[m.end():m.end() + 12]) or _salary_nonbase(hay, m.start(), m.end())):
            rejected.append((m.start(), m.end()))
            continue
        out.append(dict(kind="range", start=m.start(), end=m.end(), lo=lo, hi=hi, period=period,
                        sym=_salary_symbol(c1, c2, t1, t2)))
    out.sort(key=lambda d: d["start"])
    taken = [d for d in out if d["kind"] == "range"]
    for m in _SALARY_SINGLE_RE.finditer(hay):
        if any(d["start"] <= m.start() < d["end"] for d in taken) or any(a <= m.start() < b for a, b in rejected):
            continue  # already part of a range
        val = _salary_num(m.group("n1"), m.group("k1"))
        period = _salary_period(hay, m.end(), m.start()) or "year"
        if not _salary_in_bounds(val, val, period):
            continue
        if period == "year" and val < 1000:
            continue
        context = hay[max(0, m.start() - 60):m.end() + 15]
        nearby = hay[max(0, m.start() - 20):m.end() + 20]
        if not _SALARY_CONTEXT_RE.search(context) or _SALARY_DISQUALIFY_RE.search(nearby):
            continue
        if _SALARY_SCALE_AFTER_RE.search(hay[m.end():m.end() + 12]) or _salary_nonbase(hay, m.start(), m.end()):
            continue
        lead = hay[max(0, m.start() - 24):m.start()].lower()
        qual = "up to " if re.search(r"\bup to\W*$", lead) else "from " if re.search(r"\b(?:starting (?:at|from)|from|minimum(?: salary| base)?(?: of)?|min)\W*$", lead) else ""
        out.append(dict(kind="single", start=m.start(), end=m.end(), lo=val, hi=val, period=period, qual=qual,
                        sym=_salary_symbol(m.group("c1"), m.group("t1"))))
    out.sort(key=lambda d: d["start"])
    return out


def _salary_in_bounds(lo, hi, period):
    a, b = _SALARY_PERIOD_BOUNDS[period.rstrip("?")]
    return a <= lo <= b and a <= hi <= b


def _salary_render(lo, hi, period, sym, qual=""):
    """Display string. Annual keeps the plain "$120,000 - $150,000" form; other periods keep the stated rate and
    add the annualised estimate so the conversion is visible ("$45 - $55/hr (~$93.6k - $114.4k/yr)")."""
    p = period.rstrip("?")
    single = lo == hi
    if p == "year":  # whole dollars, as the original annual output always was
        lo, hi = int(lo), int(hi)
        return qual + (_salary_fmt(lo, sym) if single else f"{_salary_fmt(lo, sym)} - {_salary_fmt(hi, sym)}")
    unit = {"hour": "hr", "week": "wk", "month": "mo"}[p]
    f = _SALARY_ANNUALIZE[p]
    rate = qual + (_salary_fmt(lo, sym) if single else f"{_salary_fmt(lo, sym)} - {_salary_fmt(hi, sym)}") + f"/{unit}"
    ann = _salary_k(lo * f, sym) if single else f"{_salary_k(lo * f, sym)} - {_salary_k(hi * f, sym)}"
    assumed = ", assumed hourly" if period.endswith("?") else ""
    return f"{rate} (~{ann}/yr{assumed})"


def classify_salary(text):
    """Best-effort salary range from explicit description text, gated on BOTH a nearby salary/
    compensation context word and a plausible annual-salary magnitude ($20k-$600k) - a raw dollar
    regex alone would happily "find" a salary in "manages a $500M portfolio". Hourly / weekly / monthly
    pay is converted to an annual estimate and labelled as such; bonus, sign-on, match and equity figures
    and asset-scale amounts are rejected. When a posting lists several location ranges back to back the
    widest span is reported (evidence says so). Unclear when no confident match, never guessed from
    title/company alone."""
    hay = re.sub(r"\s+", " ", (text or "").replace(" ", " "))
    cands = _salary_candidates(hay)
    ranges = [d for d in cands if d["kind"] == "range"]
    if ranges:
        first = ranges[0]
        grp = [first]
        for d in ranges[1:]:  # location tables: same period and symbol, each right after the previous one
            if d["period"] == first["period"] and d["sym"] == first["sym"] and d["start"] - grp[-1]["end"] <= 400:
                grp.append(d)
        lo, hi = min(d["lo"] for d in grp), max(d["hi"] for d in grp)
        distinct = {(d["lo"], d["hi"]) for d in grp}  # a structured field often repeats the range in the text
        if len(distinct) > 1 and hi <= 2.2 * lo:
            note = f"[{len(distinct)} ranges listed, widest shown] "
        else:
            grp, lo, hi, note = [first], first["lo"], first["hi"], ""
        if first["period"] != "year" or note:
            note = (f"[converted from {first['period'].rstrip('?')}ly pay] " if first["period"] != "year" else "") + note
        s, e = grp[0]["start"], grp[-1]["end"]
        evidence = (note + hay[max(0, s - 40):min(len(hay), e + 40)].strip())[:400]
        return _salary_render(lo, hi, first["period"], first["sym"]), evidence
    for d in cands:
        evidence = hay[max(0, d["start"] - 40):min(len(hay), d["end"] + 40)].strip()
        if d["period"] != "year":
            evidence = f"[converted from {d['period'].rstrip('?')}ly pay] " + evidence
        return _salary_render(d["lo"], d["hi"], d["period"], d["sym"], d.get("qual", "")), evidence
    return "Unclear", ""


def keyword_hits(title, text, keywords):
    hay = f"{title} {text}".lower()
    return [k for k in keywords if re.search(r"(?<![a-z])" + re.escape(k) + r"(?![a-z])", hay)]


_REQ_NUMBER_RE = re.compile(r"\b[a-z]*-?\d{4,}(?:-\d+)*\b")  # also swallow a trailing -2/-3 repost suffix


def role_fingerprint(title, location):
    """Identity for 'is this the same role reposted under a new id' - not a job id, since a repost
    on Greenhouse/Lever usually mints a new one while Workday keeps the same req number, so id alone
    can't tell a repost from a genuinely different opening. Strips requisition-number-shaped tokens
    (e.g. "R249058-2") since those change on repost even when the role itself didn't."""
    def norm(s):
        s = _REQ_NUMBER_RE.sub("", (s or "").lower())
        s = re.sub(r"[^a-z0-9]+", " ", s)
        return re.sub(r"\s+", " ", s).strip()
    return f"{norm(title)}|{norm(location)}"


def _apply_sponsor_policies(queue, policies=None):
    """Queue-wide pass for data/sponsor_policies.json, run every run so rows queued before a policy (or a policy edit)
    follow it too. Only open rows (state new or opt_only) at a listed board whose posting left sponsorship Unclear, or
    that an earlier pass tagged, are touched: an exception title becomes Unclear (state new, since the page only says the group may sponsor), any other title the
    policy's default (OPT Only -> opt_only). Returns the count changed."""
    policies = sponsor_policies() if policies is None else policies
    by_name = {n: p for p in policies for n in p["names"]}
    changed = 0
    for e in queue:
        p = by_name.get((e.get("company") or "").strip().lower())
        if not p or e.get("state") not in ("new", "opt_only") or e.get("closed_on"):
            continue
        status, ev = e.get("sponsorship_status"), e.get("sponsorship_evidence") or ""
        default_tag = f'[{p["employer"]} {p["default_note"]}] '
        if not (status == "Unclear" or ev.startswith(f'[{p["employer"]} {POLICY_TAG}') or ev.startswith(default_tag)):
            continue
        x = policy_exception_group(p, e["role"])
        if x:
            new_status, new_ev = "Unclear", f"[{policy_label(p, x)}] {p['source']}"
        elif p["default"]:
            new_status, new_ev = p["default"], default_tag + p["source"]
        else:
            new_status, new_ev = "Unclear", "No sponsorship language in the description."
        if (new_status, new_ev) == (status, ev):
            continue
        e["sponsorship_status"], e["sponsorship_evidence"] = new_status, new_ev
        e["state"] = {"OPT Only": "opt_only", "Blocked": "auto_blocked"}.get(new_status, "new") if e["state"] in ("new", "opt_only") else e["state"]
        changed += 1
    if changed:
        print(f"sponsor policies: reclassified {changed} rows")
    return changed


SPONSORSHIP_RULES_VERSION = "2026-12-25"  # bump when classify_sponsorship changes, so silent rows are read again


def _recheck_unclear_sponsorship(queue):
    """Open rows that are Unclear with "No sponsorship language", or Allowed, are read again once per
    SPONSORSHIP_RULES_VERSION, so a rule change reaches rows queued before it: Capital One's "will consider
    sponsoring" now counts as an offer, and "Relocation assistance is available" no longer does. The saved
    description (docs/jd) is used when there is one; an Allowed row without one is re-read from its quote, and a
    silent row without one waits until a description is saved. Returns the count changed."""
    jd_dir = HOME.parent / "docs" / "jd"
    silent = "No sponsorship language in the description."
    changed = 0
    for e in queue:
        status, ev = e.get("sponsorship_status"), e.get("sponsorship_evidence") or ""
        if (e.get("state") not in ("new", "opt_only") or e.get("closed_on") or e.get("spons_rules") == SPONSORSHIP_RULES_VERSION
                or not (status == "Allowed" or (status == "Unclear" and ev == silent))):
            continue
        f = jd_dir / f"{jd_key(e['id'])}.txt"
        if f.exists():
            new_status, found = classify_sponsorship(f.read_text(encoding="utf-8", errors="replace"), e["role"])
        elif status == "Allowed" and not ev.startswith("["):  # tagged rows come from other rules; leave them
            new_status, found = classify_sponsorship(ev, e["role"])
            if new_status == "Unclear":
                found = silent
        else:
            continue
        e["spons_rules"] = SPONSORSHIP_RULES_VERSION
        if new_status == status:
            continue
        status = new_status
        e["sponsorship_status"], e["sponsorship_evidence"] = status, found
        e["state"] = {"Blocked": "auto_blocked", "OPT Only": "opt_only"}.get(status, "new")
        changed += 1
    if changed:
        print(f"sponsorship recheck: {changed} rows reclassified under the current rules")
    return changed


def _classify_ghosts(queue):
    """Flags evergreen/repeat-posting ("ghost") lineages: a role classified as "Likely" here has
    appeared GHOST_MIN_COUNT+ times under the same company+fingerprint, spanning GHOST_MIN_SPAN_DAYS+
    days, with each appearance starting only after the previous one went quiet (serial, not two
    genuinely concurrent openings for a common title). Deliberately never asserts the opposite - a
    role with no repost history yet is "Unclear", not "Clear", the same caution classify_sponsorship
    uses, since a role just hasn't had the chance to repeat yet doesn't mean it never will.

    This is unwindowed by design (checks the WHOLE queue, not just entries linked via repost_of/
    REPOST_WINDOW_DAYS) and recomputed queue-wide on every run, not classified once at creation like
    sponsorship - the signal only exists at the lineage level, and a chain that REPOST_WINDOW_DAYS
    fails to link (a very long gap between reposts) should still be visible here. It only ever
    tags entries red for review; nothing gets hidden or removed based on this."""
    groups = {}
    for e in queue:
        key = (e["company"], role_fingerprint(e["role"], e["location"]))
        groups.setdefault(key, []).append(e)

    for entries in groups.values():
        for e in entries:
            e["ghost_status"], e["ghost_evidence"] = "Unclear", ""
        if len(entries) < GHOST_MIN_COUNT:
            continue
        entries.sort(key=lambda e: e.get("first_seen") or "")
        serial = True
        for prev, cur in zip(entries, entries[1:]):
            boundary = prev.get("closed_on") or prev.get("last_seen_live") or prev.get("first_seen") or ""
            if not boundary or (cur.get("first_seen") or "") < boundary:
                serial = False
                break
        if not serial:
            continue
        first_seen, last_seen = entries[0].get("first_seen") or "", entries[-1].get("first_seen") or ""
        try:
            span = (date.fromisoformat(last_seen) - date.fromisoformat(first_seen)).days
        except ValueError:
            continue
        if span < GHOST_MIN_SPAN_DAYS:
            continue
        evidence = (f"posted {len(entries)}x since {first_seen} (span {span}d), "
                    f"most recently {last_seen}")
        for e in entries:
            e["ghost_status"], e["ghost_evidence"] = "Likely", evidence


REVERIFY_MAX_PER_RUN = 300
REVERIFY_WORKERS = 4


REFRESH_MIN_JUMP_DAYS = 2  # startDate drifts by one day at Workday's boundary; a 2+ day jump is a real renewal
REFRESH_MAX_PER_RUN = 100
_refresh_candidates = []


def _note_possible_refresh(e, c, listed):
    """Queues a live Workday entry whose bulk-listing age (relative postedOn text) is 2+ days newer than the
    stored posted date: the employer renewed the same requisition in place (same id and URL), which the
    new-id repost detection never sees. Confirmed against the detail endpoint in _apply_refreshed_dates."""
    stored = e.get("posted") or ""
    if not listed or not stored or e.get("closed_on") or e.get("posted_est"):
        return
    gap = (date.fromisoformat(listed) - date.fromisoformat(stored)).days
    if gap < REFRESH_MIN_JUMP_DAYS:
        return
    site = e.get("site") or c["site"]
    if isinstance(site, list):
        site = site[0]
    _refresh_candidates.append((e, c, e["id"].split(":", 1)[1], site))


def _apply_refreshed_dates(queue=None):
    """Confirms each queued candidate with the detail endpoint's exact startDate and, when it is 2+ days later
    than the stored date, moves `posted` to the latest date and records it as a repost (count + reposted_on)."""
    todo, moved = _refresh_candidates[:REFRESH_MAX_PER_RUN], 0
    del _refresh_candidates[:]

    def check(item):
        e, c, job_id, site = item
        try:
            return _workday_refresh_posted(c, job_id, site)
        except Exception:
            return None
        finally:
            time.sleep(0.3)

    with ThreadPoolExecutor(REVERIFY_WORKERS) as ex:
        results = list(ex.map(check, todo))
    for (e, _c, _j, _s), res in zip(todo, results):
        if not res or not res[0] or not e.get("posted"):
            continue
        new, src = res
        if (date.fromisoformat(new) - date.fromisoformat(e["posted"])).days >= REFRESH_MIN_JUMP_DAYS:
            e["posted_before_refresh"] = e["posted"]
            e["posted"], e["posted_source"], e["posted_reverified"] = new, src, True
            e["repost_count"] = e.get("repost_count", 0) + 1
            e["reposted_on"] = new
            moved += 1
    if todo:
        print(f"refresh: checked {len(todo)} renewed-looking Workday postings, moved {moved} to the newer date")
    return moved


def _reverify_recent_posted(queue, cfg):
    """Re-checks posted/posted_source once for each Workday entry first_seen between
    REVERIFY_MIN_AGE_DAYS and REVERIFY_MAX_AGE_DAYS ago - startDate can drift by a day depending on
    exactly when it's queried relative to Workday's own day boundary (see _workday_detail_posted),
    so a value captured right at first sighting isn't fully trustworthy until re-observed a day or
    two later. Marks every eligible entry posted_reverified=True whether or not the value actually
    changed, so each entry is only ever re-checked once - not every run for its whole eligible
    window, which would multiply this into dozens of redundant refetches per entry."""
    by_company = {c["name"]: c for c in cfg["companies"]}
    today = date.today()
    lo = (today - timedelta(days=REVERIFY_MAX_AGE_DAYS)).isoformat()
    hi = (today - timedelta(days=REVERIFY_MIN_AGE_DAYS)).isoformat()
    todo = []
    for e in queue:
        if e.get("posted_reverified") or e.get("closed_on") or _is_lead(e):
            continue
        first_seen = e.get("first_seen") or ""
        if not (lo <= first_seen <= hi):
            continue
        c = by_company.get(e["company"])
        if not c or c.get("ats") != "workday":
            continue
        site = e.get("site") or c["site"]
        if isinstance(site, list):
            site = site[0]  # pre-existing entry with no stored site - best-effort on a multi-site company
        todo.append((e, c, e["id"].split(":", 1)[1], site))
    todo = todo[:REVERIFY_MAX_PER_RUN]  # whole-board reads queued thousands at once; the rest wait for later runs
    changed = 0
    checked = len(todo)

    def refresh(item):
        e, c, job_id, site = item
        try:
            return _workday_refresh_posted(c, job_id, site)
        except Exception:
            return None  # likely closed since first_seen - the separate liveness check handles that
        finally:
            time.sleep(0.3)  # Workday 429s on bursts - see describe_pool's own comment in run()

    with ThreadPoolExecutor(REVERIFY_WORKERS) as ex:
        results = list(ex.map(refresh, todo))
    for (e, _c, _j, _s), res in zip(todo, results):
        if res is None:
            continue
        posted, posted_source = res
        e["posted_reverified"] = True
        if posted and posted != e.get("posted"):
            e["posted"], e["posted_source"] = posted, posted_source
            changed += 1
    if checked:
        print(f"reverify: checked {checked} recent Workday postings, corrected {changed}")
    return changed


def _set_exact_date(e, posted, posted_source):
    """Replaces an estimated or missing posted date with an exact one. Returns 1 when the row changed, else 0. An
    exact date already stored is left alone: moving it is the renewal check's job (_apply_refreshed_dates)."""
    if not sane_posted(posted) or posted_source != "exact" or (e.get("posted") and e.get("posted_source") == "exact"):
        return 0
    if e.get("posted") and e.get("posted_source") == "approx":
        e["posted_estimate"] = e["posted"]  # kept so a change in the row can be traced
    e["posted"], e["posted_source"] = posted, "exact"
    e.pop("posted_est", None)
    return 1


def _upgrade_approx_date(e, c, local):
    """Swaps a row's estimate for the employer's exact date. Workday: the detail endpoint's startDate, from the
    laptop snapshot when it has the row, otherwise one detail call. Other APPROX_UPGRADE_ATS: one describe() call
    (the posting page's own date). Returns 1 when the row changed, else 0."""
    if c.get("ats") != "workday":
        job = dict(id=e["id"].split(":", 1)[1], url=e.get("link") or "", title=e.get("role", ""), location=e.get("location", ""))
        try:
            _text, posted, source = describe(c, job)
        except Exception:  # noqa: BLE001  unreachable today: try again tomorrow, up to the attempt limit
            return 0
        return _set_exact_date(e, posted, source)
    if local:
        hit = _local_detail(e["id"]) or {}
        return _set_exact_date(e, hit.get("posted", ""), hit.get("posted_source", ""))
    site = e.get("site") or c.get("site")
    if isinstance(site, list):
        site = site[0]
    try:
        posted, source = _workday_refresh_posted(c, e["id"].split(":", 1)[1], site)
    except Exception:  # noqa: BLE001  refused or closed: try again tomorrow, up to the attempt limit
        return 0
    finally:
        time.sleep(0.3)  # Workday 429s on bursts
    return _set_exact_date(e, posted, source)


_DECLARATION_EVIDENCE = "sponsorship for a work visa"


def _heal_declaration_rows(queue):
    """Rows queued before the Federal Reserve declaration-of-intent rule (2026-12-19) still read OPT Only from the
    offer sentence. Re-reads each open one from its saved description (docs/jd) when there is one, else trusts the
    quote kept at intake. Returns the count changed; runs every run, so it settles after one pass."""
    jd_dir = HOME.parent / "docs" / "jd"
    changed = 0
    for e in queue:
        ev = e.get("sponsorship_evidence") or ""
        if (e.get("state") not in ("new", "opt_only") or e.get("closed_on") or e.get("sponsorship_status") != "OPT Only"
                or _DECLARATION_EVIDENCE not in ev or "may be eligible" not in ev):
            continue
        f = jd_dir / f"{jd_key(e['id'])}.txt"
        if f.exists():
            status, found = classify_sponsorship(f.read_text(encoding="utf-8", errors="replace"), e["role"])
        else:
            status, found = "Allowed", DECLARATION_TAG + ev
        if status == "OPT Only":
            continue
        e["sponsorship_status"], e["sponsorship_evidence"] = status, found
        if status == "Allowed" and e["state"] == "opt_only":
            e["state"] = "new"
        elif status == "Blocked":
            e["state"] = "auto_blocked"
        changed += 1
    if changed:
        print(f"declaration of intent: reclassified {changed} rows")
    return changed


def _needs_detail_date(e, c):
    """An open row whose exact date can still come from one detail call: undated on a DETAIL_DATED_ATS, or holding an
    estimate on an APPROX_UPGRADE_ATS."""
    ats = c.get("ats")
    return (ats in DETAIL_DATED_ATS and not e.get("posted")) or (
        ats in APPROX_UPGRADE_ATS and bool(e.get("posted")) and e.get("posted_source") == "approx")


def _host_refused_this_run(e, c):
    """True when this run already met a bot challenge on the host a retry for this row would call, so http() would
    raise at once without sending anything. Before 2027-01-01 such skips still spent the run's budget and one of the
    row's attempts, so a challenged tenant early in the newest-first order starved the rest and used up its rows' tries.
    A Workday row with a career-site mirror is not skipped: describe() reads its text there first."""
    if c.get("ats") == "workday":
        if c.get("mirror") and e.get("career_link"):
            return False
        url = f"https://{c.get('host', '')}/wday/cxs/{c.get('tenant', '')}/"
    else:
        url = e.get("link") or ""
    return bool(url) and _challenge_key(url) in _CHALLENGED


def _count_enrich_attempt(e):
    """One retry spent: next try tomorrow, or every ENRICH_SLOW_DAYS once the first ENRICH_MAX_ATTEMPTS are used."""
    e["enrich_attempts"] = e.get("enrich_attempts", 0) + 1
    wait = 1 if e["enrich_attempts"] < ENRICH_MAX_ATTEMPTS else ENRICH_SLOW_DAYS
    e["enrich_next"] = (date.today() + timedelta(days=wait)).isoformat()


def _retry_enrichment(queue, cfg, keywords, dry=False):
    """Retries what failed at intake, a few per run and at most once a day per entry: (1) description fetches
    that errored, which left sponsorship/experience/salary unchecked, and (2) undated entries of the ATSs in
    DETAIL_DATED_ATS (their detail call carries the date), which fall outside the one-shot 1-to-3-day date recheck above. Success reclassifies the entry."""
    by_company = {c["name"]: c for c in cfg["companies"]}
    today = date.today().isoformat()
    budget, approx_budget, fixed = ENRICH_RETRY_BUDGET, APPROX_UPGRADE_BUDGET, 0
    for e in sorted(queue, key=lambda x: x.get("first_seen") or "", reverse=True):  # newest first: those are about to be scored
        local = _local_detail(e["id"]) is not None  # costs no request, so the daily and total limits do not apply
        if budget <= 0 and approx_budget <= 0 and not local:
            continue  # out of requests, but a laptop read further down the queue still costs nothing
        if e.get("closed_on") or (not local and e.get("enrich_next", "") > today):
            continue
        c = by_company.get(e["company"])
        if not c or _is_lead(e):
            continue
        if not local and e.get("enrich_attempts", 0) >= (ENRICH_DATE_MAX_ATTEMPTS if _needs_detail_date(e, c) else ENRICH_MAX_ATTEMPTS):
            continue
        if not local and _host_refused_this_run(e, c):
            continue  # the call would raise without a request: no budget or attempt is spent on it
        desc_failed = e.get("description_status") == "failed" or (e.get("state") in ("new", "opt_only")
                                                                  and e.get("sponsorship_evidence") == NO_DESCRIPTION)
        undated = c.get("ats") in DETAIL_DATED_ATS and not e.get("posted")
        approx = c.get("ats") in APPROX_UPGRADE_ATS and e.get("posted") and e.get("posted_source") == "approx"
        # a NEOGOV row never read for its closing date, or listed past it (the employer may have extended it)
        unclosed = c.get("ats") == "neogov" and ("closes" not in e or "" < (e["closes"] or "") < date.today().isoformat())
        if not (desc_failed or undated or approx or unclosed):
            continue
        if not (desc_failed or undated or unclosed):  # only the date needs work: read just the date, not the description
            if not local and approx_budget <= 0:
                continue
            fixed += _upgrade_approx_date(e, c, local)
            if not local:
                approx_budget -= 1
                _count_enrich_attempt(e)
            continue
        if budget <= 0 and not local:
            continue
        if not local:
            budget -= 1
            _count_enrich_attempt(e)
        job = dict(id=e["id"].split(":", 1)[1], url=e["link"], site=e.get("site"), title=e["role"], location=e["location"],
                   career_url=e.get("career_link"))
        try:
            text, posted, posted_source = describe(c, job)
        except Exception:  # noqa: BLE001  still failing: try again tomorrow, up to the attempt limit
            continue
        finally:
            if c.get("ats") == "workday" and not local:
                time.sleep(0.3)  # Workday 429s on bursts
        save_jd_text(e, text)
        if "closes" in job:
            e["closes"] = job["closes"]
        if job["location"] != e["location"]:
            e["location"] = job["location"]  # describe() replaced "N Locations (city)" with every site
            fixed += 1
        posted = sane_posted(posted)
        if posted and not e.get("posted"):
            e["posted"], e["posted_source"] = posted, posted_source
            fixed += 1
        elif _set_exact_date(e, posted, posted_source):
            fixed += 1
        if desc_failed and text:
            e["sponsorship_status"], e["sponsorship_evidence"] = classify_sponsorship(text, e["role"])
            e["experience"], e["experience_evidence"] = classify_experience(e["role"], text)
            e["salary"], e["salary_evidence"] = classify_salary(text)
            e["kw_hits"] = keyword_hits(e["role"], text, keywords)
            e["description_status"] = "ok"
            if e["state"] == "new" and e["sponsorship_status"] == "Blocked":
                e["state"] = "auto_blocked"
            elif e["state"] == "new" and e["sponsorship_status"] == "OPT Only":
                e["state"] = "opt_only"
            fixed += 1
    if fixed:
        print(f"retry: recovered {fixed} descriptions or posted dates")
    return fixed


ID_DATE_MIN_ANCHORS = 6    # fewest dated neighbours before the id-to-date relation is trusted at all
ID_DATE_MIN_SPEARMAN = 0.8  # rank correlation of numeric id vs date the anchors must show


def _spearman(xs, ys):
    """Spearman rank correlation (average ranks for ties); 0.0 when either side is constant."""
    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        out, i = [0.0] * len(v), 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                out[order[k]] = (i + j) / 2
            i = j + 1
        return out
    rx, ry = ranks(xs), ranks(ys)
    n = len(xs)
    mx, my = sum(rx) / n, sum(ry) / n
    den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    return sum((a - mx) * (b - my) for a, b in zip(rx, ry)) / den if den else 0.0


def estimate_posted_from_id(job_id, first_seen, anchors):
    """Approximate posting date (ISO) of a job with numeric `job_id` whose first_seen is the company's seed run, by
    interpolating its id between the nearest lower and higher ids in `anchors` ([(numeric id, ISO date)], dates the
    caller trusts). "" when no estimate is justified: non-numeric id, id already an anchor, a missing neighbour
    (a single bound is not an interpolation; the lower one alone is used only when it predates first_seen), fewer than
    ID_DATE_MIN_ANCHORS anchors, an id-vs-date rank correlation under ID_DATE_MIN_SPEARMAN, or neighbours whose dates
    run backwards. The estimate never exceeds first_seen: the job was already live at the seed run."""
    if not str(job_id).isdigit() or not first_seen:
        return ""
    jid = int(job_id)
    pts = sorted({(int(i), date.fromisoformat(d[:10]).toordinal()) for i, d in anchors if str(i).isdigit() and d})
    if len(pts) < ID_DATE_MIN_ANCHORS or any(i == jid for i, _ in pts):
        return ""
    if _spearman([i for i, _ in pts], [d for _, d in pts]) < ID_DATE_MIN_SPEARMAN:
        return ""
    lo = max((p for p in pts if p[0] < jid), default=None)
    hi = min((p for p in pts if p[0] > jid), default=None)
    cap = date.fromisoformat(first_seen[:10]).toordinal()
    if lo and hi:
        if lo[1] > hi[1]:
            return ""
        est = lo[1] + round((hi[1] - lo[1]) * (jid - lo[0]) / (hi[0] - lo[0]))
    elif lo and lo[1] <= cap:
        est = lo[1]
    else:
        return ""
    return date.fromordinal(min(est, cap)).isoformat()


def _fill_dates_from_id(queue, cfg):
    """Gives undated seed-run entries of companies with `date_from_id: true` an approximate posted date from
    estimate_posted_from_id (marked posted_source "approx" and posted_est so a later run may refine it). Anchors are
    the company's rows with a real or approx posted date, plus rows first seen after the seed run, whose first_seen
    is accurate to about a day. Never overrides a posted value that is not one of its own estimates."""
    filled = 0
    for c in cfg["companies"]:
        if not c.get("date_from_id"):
            continue
        rows = [(e, e["id"].split(":", 1)[1]) for e in queue if e["company"] == c["name"] and not _is_lead(e)]
        anchors = []
        for e, jid in rows:
            if e.get("posted") and not e.get("posted_est"):
                anchors.append((jid, e["posted"]))
            elif not e.get("first_run") and e.get("first_seen"):
                anchors.append((jid, e["first_seen"]))
        for e, jid in rows:
            if not e.get("first_run") or (e.get("posted") and not e.get("posted_est")):
                continue
            est = estimate_posted_from_id(jid, e.get("first_seen"), anchors)
            if est and est != e.get("posted"):
                e["posted"], e["posted_source"], e["posted_est"] = est, "approx", True
                filled += 1
    if filled:
        print(f"date_from_id: estimated {filled} posted dates from neighbouring ids")
    return filled


# ------------------------------------------------------------------ low odds

def load_low_odds(path=None):
    """data/low_odds.json -> {lowercased company name or alias: entry}. Postings at companies listed there are
    flagged as low odds: tagged on the queue page, sorted last, hideable, and marked in alerts. A missing
    or malformed file means no company is flagged - it must never break a scout run or the page."""
    path = path or (HOME / "low_odds.json")
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    table = {}
    for c in (data.get("companies") or []) if isinstance(data, dict) else []:
        if not isinstance(c, dict) or not c.get("name"):
            continue
        for n in [c["name"], *(c.get("aliases") or [])]:
            if isinstance(n, str) and n.strip():
                table[n.strip().lower()] = c
    return table


def low_odds_entry(company, table):
    return table.get((company or "").strip().lower()) if table else None


def low_odds_title(c):
    n = c.get("rejections")
    head = f"Low odds: {n} past rejection{'' if n == 1 else 's'}" if isinstance(n, int) else "Low odds"
    return head + (f" ({c['note']})" if c.get("note") else "")


# --------------------------------------------------------------------- notify

def notify(cfg, entry, dry):
    """Returns True when the alert was delivered (or printed), False when it failed or was skipped."""
    line = (f"{entry['company']}: {entry['role']} ({entry['location'] or 'n/a'}) | "
            f"sponsorship {entry['sponsorship_status']}"
            + (f" | {', '.join(entry['kw_hits'][:5])}" if entry["kw_hits"] else "")
            + (" | low odds" if low_odds_entry(entry.get("company"), load_low_odds()) else ""))
    kind = cfg.get("type", "stdout")
    if dry or kind == "stdout":
        print(("[dry-run] " if dry else "[alert] ") + line + "\n    " + entry["link"])
        return True
    topic = cfg.get("topic") or os.environ.get("NTFY_TOPIC")
    if kind == "ntfy" and not topic:
        print(f"! notify skipped: no ntfy topic (set NTFY_TOPIC env var or cfg.notify.topic): {line}", file=sys.stderr)
        return False
    try:
        if kind == "ntfy":
            server = cfg.get("server", "https://ntfy.sh").rstrip("/")
            tracker_url = cfg.get("tracker_url")
            hdr = {"Title": f"New job: {entry['company']}".encode("ascii", "ignore").decode(), "Click": entry["link"]}
            if tracker_url:  # secondary button - keeps the main tap on the job link, adds a way into the full queue
                hdr["Actions"] = f"view, Open Jobs Tracker, {tracker_url}"
            http(f"{server}/{topic}", data=line.encode(), headers=hdr, raw=True)
        elif kind == "telegram":
            http(f"https://api.telegram.org/bot{cfg['bot_token']}/sendMessage",
                 data={"chat_id": cfg["chat_id"], "text": f"{line}\n{entry['link']}"})
    except Exception as e:  # an alert failure must not lose the queue entry
        print(f"! notify failed: {e}", file=sys.stderr)
        return False
    return True


# ------------------------------------------------------------------- commands

def load_json(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def cmd_init():
    HOME.mkdir(parents=True, exist_ok=True)
    cfg_path = HOME / "config.json"
    if cfg_path.exists():
        print(f"{cfg_path} already exists; not overwriting.")
        return
    example = REPO_DIR / "config.example.json"
    cfg = json.loads(example.read_text(encoding="utf-8"))
    atomic_json.write(str(cfg_path), cfg)
    print(f"Wrote {cfg_path}\nSet the NTFY_TOPIC env var (or GitHub Actions secret) to your ntfy.sh topic - "
          f"it is deliberately not stored in config.json since this repo is public.")


def cmd_queue(args):
    q = load_json(HOME / "queue.json", [])
    for e in q:  # heal stored non-ISO dates (4 PenFed rows 'Nov 19, 20') that sorted above today's rows
        if e.get("posted") and not re.match(r"^\d{4}-\d{2}-\d{2}$", e["posted"]):
            e["posted"] = iso_date(e["posted"], (e.get("first_seen") or "")[:4])
    if not args.all:
        q = [e for e in q if e["state"] == "new" and not e.get("closed_on")]
    if args.days is not None:
        cutoff = (date.today() - timedelta(days=args.days)).isoformat()
        # postings with no parseable date are kept, not dropped - "unknown" isn't the same as "old"
        q = [e for e in q if not e.get("posted") or e["posted"] >= cutoff]
    low_odds = load_low_odds()
    def sort_key(e):
        posted = e.get("posted") or ""
        try:
            ordinal = date.fromisoformat(posted).toordinal()
        except ValueError:
            # no posted date: rank by when we first saw it instead of letting every undated
            # posting tie and fall through entirely to the keyword-count tiebreak
            try:
                ordinal = (date.fromisoformat(floor_date(e)).toordinal() if floor_date(e)
                           else date.fromisoformat(e.get("first_seen") or "").toordinal() - UNDATED_SORT_LAG_DAYS)
            except ValueError:
                ordinal = 0
        # low-odds companies (data/low_odds.json) go after everything else, newest first among themselves
        return (bool(low_odds_entry(e["company"], low_odds)), -ordinal, not posted, -len(e["kw_hits"]), e["company"])

    q = sorted(q, key=sort_key)
    if args.json:
        print(json.dumps(q, indent=1))
        return
    if args.html:
        updated_at = (datetime.fromtimestamp((HOME / "queue.json").stat().st_mtime, tz=ZoneInfo("America/New_York"))
                      if (HOME / "queue.json").exists() else None)
        # public page: never expose applied/shortlisted/dismissed status; opt_only and auto_blocked are properties of the posting, not decisions
        q = [e for e in q if e["state"] in ("new", "opt_only", "auto_blocked")]
        write_queue_html(q, args.html, updated_at, closed_json=args.closed_json, filtered_json=getattr(args, 'filtered_json', None),
                         search_links=True, compact=True)
        print(f"wrote {len(q)} entries to {args.html}")
        return
    for e in q:
        print(f"{e['id']}  {e['company']}: {e['role']} ({e['location']}) posted {posted_label(e)} "
              f"[{e['state']}, spons {e['sponsorship_status']}, exp {e.get('experience', 'Unclear')}, "
              f"salary {e.get('salary', 'Unclear')}, kw {', '.join(e['kw_hits']) or 'none'}]\n    {e['link']}")
    print(f"{len(q)} queue entr{'y' if len(q) == 1 else 'ies'}.")


def posted_label(e):
    posted = e.get("posted") or ""
    # "~" flags an estimated date (posted_source "approx"): Workday's relative "Posted N Days Ago" text
    # before the detail endpoint's startDate replaces it, or a site that publishes only an update date.
    # It's not wrong, but it isn't the recorded posting date, so it shouldn't look as certain as one.
    prefix = "~" if e.get("posted_source") == "approx" else ""
    if posted == date.today().isoformat():
        return prefix + "today"
    if posted:
        return prefix + posted
    if floor_date(e):
        return "30+ days ago"
    first_seen = e.get("first_seen") or ""
    return f"seen {first_seen[5:]}" if first_seen else "unknown"  # MM-DD, no real posted date to trust


# states shown collapsed below the main "new" table, in this order; any other state found (e.g.
# a custom state from a hand-edit) is appended after these
DATE_FILTER_DAYS = [0, 1, 3, 7, 14, 30, 45, 60, 90, 180, 365, 730]
_SECONDARY_STATE_ORDER = ["shortlisted", "applied", "opt_only", "auto_blocked", "dismissed"]
_STATE_LABELS = {"opt_only": "No H1B (no employer sponsorship stated)", "auto_blocked": "Blocked (citizenship, clearance or STEM OPT excluded)"}


# Cloudflare Worker that returns a posting's full JD text (see worker/README.md). Blank = the Copy JD
# button reports "not configured" instead of failing silently.
JD_PROXY_URL = "https://job-scout-jd-proxy.yazad-jobscout.workers.dev"

ACTIONS_TD = '<td class="act"><button type="button" class="skip-btn copy-act">Copy JD</button></td>'

HIDE_COMPANIES = ["JPMorgan Chase", "Capital One"]  # one "Hide <company>" chip each; the first keeps the legacy localStorage key

# Title-only, word-boundary matched in the page script; unticked = no restriction.
_FINE_ROLE_CATEGORIES = {
    "Treasury/ALM/Liquidity": [
        "treasury", "alm", "asset liability management", "asset/liability management", "asset-liability",
        "liquidity risk", "liquidity management", "lcr", "nsfr", "liquidity",
    ],
    "FP&A/Financial Analysis": [
        "fp&a", "fp & a", "financial planning and analysis", "financial planning & analysis", "financial analyst",
        "financial analysis", "finance analyst", "finance manager", "finance business partner", "business finance",
        "budget", "budgeting", "financial modeler", "financial modeling", "planning and analysis",
        "planning & analysis", "financial planning", "finance and business management",
        "finance & business management", "portfolio finance", "finance lead", "forecasting", "finance control",
        "finance analytics", "finance decision", "capital allocation", "capital mgmt", "capital controls",
        "capital governance", "capital reporting", "capital optimization",
    ],
    "Credit Risk": [
        "credit risk", "credit analyst", "credit analysis", "counterparty credit risk", "credit portfolio",
    ],
    "Fixed Income/Trading/Markets": [
        "fixed income", "trader", "trading", "trade support", "derivatives", "global markets", "equity derivatives",
        "swap", "swaps", "fx", "foreign exchange", "rates trading", "commodity trading", "commodities trading",
        "sales and trading", "sales & trading", "equity structuring", "structuring desk", "structurer",
        "prime brokerage", "market making", "xva", "us rates", "swapclear", "prime services", "secured financing",
        "equity financing",
    ],
    "Operational Risk": [
        "operational risk", "business risk", "internal controls", "enterprise risk", "risk governance",
        "governance risk",
    ],
    "Model & Quantitative Risk": [
        "quantitative risk", "quantitative analyst", "quant analyst", "quantitative analytics",
        "model risk", "model validation", "model risk management",
    ],
    "Capital Planning": [
        "capital planning", "resolution planning", "ccar", "icaap", "basel", "rwa", "pillar 3", "capital adequacy",
        "stress testing", "regulatory reporting",
    ],
    "Market Risk": [
        "market risk", "value at risk", "var", "trading risk",
    ],
    "Investment Banking/M&A": [
        "capital markets", "investment banking", "equity capital markets", "corporate finance",
        "corporate development", "m&a", "mergers", "mergers and acquisitions", "restructuring", "financial sponsor",
        "financial sponsors", "coverage group", "industry coverage", "ib", "ecm", "dcm", "debt capital markets",
        "leveraged finance associate", "leveraged finance analyst", "leveraged finance origination",
        "capital markets leveraged finance", "investment banking, leveraged finance",
        "investment banking & capital markets, leveraged finance", "capital solutions", "debt capital market",
        "capital market group", "capital structure advisory", "corporate coverage", "financial institutions group",
        "global financial institutions", "corporate advisory", "financial advisory", "strategic advisory",
        "fig advisory",
    ],
    "Risk Management (General)": [
        "risk management", "risk compliance", "risk controls", "risk control", "security risk",
        "information security", "third party risk", "third-party risk", "technology risk", "financial risk",
        "risk advisory", "risk analyst", "risk manager", "risk officer", "risk advisor", "risk consultant",
        "risk lead", "risk partner", "risk associate", "risk analytics", "risk engineer", "risk reporting",
        "risk and controls", "risk & controls", "risk and control", "risk & control", "risk strategy", "risk policy",
        "portfolio risk", "investment risk", "investments risk", "counterparty risk", "global markets risk",
        "credit policy", "risk oversight", "risk operations", "tech risk", "technology & data risk",
        "technology and data risk", "data risk", "risk and governance", "risk & governance", "risk director",
        "risk specialist", "risk senior", "chief risk officer", "risk/compliance", "risk and compliance",
        "risk & compliance", "business controls", "first line risk", "business line risk", "control officer",
        "capital risk", "risk analysis", "risk program", "risk policy management", "risk / policy management",
        "risk/policy management", "risk business partner", "risk mitigation", "risk monitoring", "risk assessment",
        "integrated risk", "emerging risk", "clearing risk", "resilience risk", "climate risk",
        "environmental and social risk", "risk identification", "ai risk", "ai validation", "ai model validation",
    ],
    "Portfolio/Asset Management & Research": [
        "portfolio management", "asset management", "investment management", "portfolio analytics",
        "investment operations", "equity research", "portfolio manager", "portfolio managers", "portfolio analyst",
        "portfolio specialist", "portfolio associate", "portfolio analysts", "portfolio construction",
        "portfolio strategy", "portfolio strategist", "portfolio consultant", "portfolio implementation",
        "portfolio solutions", "portfolio director", "portfolio mgr", "portfolio research", "research analyst",
        "research associate", "investment analyst", "investment associate", "credit research", "global research",
        "fundamental", "investment research", "research analysts", "quantitative research", "investment professional",
    ],
    "Banking/Lending/Underwriting": [
        "underwriting", "commercial portfolio", "commercial banking", "commercial credit", "commercial lending",
        "commercial loan", "relationship manager", "relationship banking", "relationship lending", "corporate banker",
        "portfolio banker", "client banker", "relationship banker", "commercial banker", "business banker",
        "community banker", "corporate banking", "middle market", "market manager", "credit officer",
        "credit products", "credit delivery", "credit administration", "credit underwriter", "loan officer",
        "loan portfolio", "loan operations", "loan servicing", "loans", "workout", "special assets",
        "loss mitigation", "collections", "dealer funding", "asset based lending", "asset-based lending",
        "leveraged lending", "business banking", "lending specialist", "lending group", "lending officer",
        "lending associate", "lending analyst", "lending advisor", "home lending", "consumer lending",
        "direct lending", "branch", "banking center", "financial center", "personal banker", "teller",
        "consumer banking", "retail banking", "retail management", "retail loan", "retail credit", "retail lending",
        "retail operations", "retail application", "retail and small business", "retail & small business",
        "home loan", "home equity", "mortgage loan", "mortgage lending", "mortgage servicing", "mortgage banker",
        "mortgage business", "deposit operations", "deposit ops", "deposit admin", "mobile deposit",
        "deposit acquisition", "deposit products", "auto lending", "auto finance", "closing specialist",
    ],
    "Private Markets/Real Estate/Structured Finance": [
        "real estate", "commercial real estate", "real assets", "private equity", "private credit", "private capital",
        "capital advisory", "structured finance", "structured credit", "structured products", "securitized",
        "securitization", "asset backed", "asset-backed", "asset based", "mortgage backed", "mortgage-backed",
        "backed securities", "clo", "clos", "abs", "rmbs", "cmbs", "abf", "energy", "power & utilities",
        "power and utilities", "power finance", "power generation", "power infrastructure", "capital projects",
        "capital project", "construction lending", "construction finance", "construction loan",
        "construction management", "construction engineer", "project finance", "renewable", "utilities",
        "oil and gas", "infrastructure finance", "infrastructure & project finance",
    ],
    "Wealth/Trust": [
        "wealth management", "registered client", "private banking", "wealth advisor", "wealth adviser",
        "wealth planning", "wealth planner", "private wealth", "wealth solutions", "wealth strategies",
        "wealth associate", "global wealth", "wealth studio", "wealth mgmt", "wealth services", "wealth analyst",
        "trust administrator", "trust officer", "trust portfolio manager", "trust and estates", "trust & estates",
        "trust company", "trust services", "fiduciary", "estate trust", "estate planning", "financial advisor",
        "financial consultant", "private client", "philanthropic", "private bank", "family office",
        "investment specialist", "ocio", "ayco", "financial planner",
    ],
    "Accounting/Controllership/Tax": [
        "accounting", "accountant", "controller", "controllers", "controllership", "financial reporting",
        "external reporting", "management reporting", "tax", "general ledger", "product control",
        "product controller", "fund accounting", "consolidation",
    ],
    "Compliance/Audit": [
        "compliance", "aml", "bsa", "kyc", "financial crime", "financial crimes", "anti-money laundering",
        "sanctions", "fraud", "surveillance", "regulatory affairs", "cdd", "audit", "auditor", "internal audit",
        "risk assurance", "assurance associate", "compliance assurance", "sox",
    ],
    "Quant/Modeling/Pricing": [
        "quant", "quantitative", "financial engineering", "valuation", "valuations", "modeler", "model development",
        "pricing analytics", "xva", "capital modeling",
    ],
    "Operations/Payments": [
        "operations associate", "operations analyst", "operations specialist", "operations manager",
        "operations lead", "operations client", "operations senior", "operations officer", "operations coordinator",
        "securities operations", "derivatives operations", "derivative operations", "investor services",
        "asset services", "asset servicing", "client order management", "client reporting", "letters of credit",
        "documentation negotiator", "commodities documentation", "operations expert", "clearing", "loan funding",
        "loan booking", "funding specialist", "loan management", "credit facility management", "portfolio reporting",
        "core operations", "deposit operations", "service operations", "conversion operations",
        "banking services operations", "client operations", "fund operations", "middle office", "back office",
        "settlements", "settlement", "servicing", "securities processing", "processing", "onboarding",
        "client service", "client services", "fund services", "corporate actions", "corporate action", "custody",
        "reconciliation", "document control", "trade operations", "payment operations", "announcement capture",
        "collateral", "process manager", "process associate", "payments", "payment", "cash management",
        "merchant services", "merchant onboarding", "merchant acquiring", "merchant solutions", "commercial card",
        "card sales", "card solutions", "fintech", "treasury services", "liquidity solutions",
    ],
    "Technology/Data": [
        "software", "developer", "data engineer", "data analytics", "data analyst", "data product", "data science",
        "data scientist", "data governance", "data management", "data architect", "data and ai", "data & ai",
        "data and analytics", "data & analytics", "data platform", "machine learning", "cloud engineer",
        "cloud architect", "cloud platform", "cloud security", "solutions architect", "solution architect",
        "enterprise architect", "technical architect", "ai architect", "platform architect", "application architect",
        "cyber", "cybersecurity", "devops", "sre", "network engineer", "systems administrator", "systems engineer",
        "salesforce", "technologist", "database", "etl", "information technology", "it analyst",
        "it business analyst", "it infrastructure", "it service desk", "it support", "it operations",
        "technology analyst", "technology associate", "technology director", "technology operations",
        "technology infrastructure", "technology rotation", "technology solutions", "technology support",
        "technology management", "technology integration", "domain architect", "delivery architect", "ai solutions",
        "ai engineer", "ai engineering", "genai", "gen ai", "generative ai", "applied ai", "ai/ml", "ai automation",
        "ai platform", "advanced analytics", "business intelligence", "business analytics", "analytics solutions",
        "decision science", "product analytics", "healthcare analytics", "data protection", "data quality",
        "data visualization", "data exchange", "data solutions", "data validation", "data initiatives",
        "analytics engineer", "analytics engineering", "ml engineer", "platform engineer", "front end engineer",
        "mobile engineer", "qa engineer", "release engineer", "production engineer", "engineering manager",
        "director of engineering", "director, engineering", "associate director engineering",
        "associate director, engineering",
    ],
    "Product/Program/Strategy": [
        "product manager", "product management", "product owner", "product delivery", "product analyst",
        "product lead", "product strategy", "product development", "product specialist", "product director",
        "product marketing", "product operations", "product associate", "corporate strategy", "business strategy",
        "strategy and operations", "strategy & operations", "strategy and insights", "strategy & insights",
        "strategy and business development", "strategy and planning", "strategy & planning", "growth strategy",
        "digital strategy", "finance & strategy", "finance and strategy", "strategy specialist",
        "strategy enablement", "bank strategy", "strategy, associate", "strategy, senior associate",
        "management & strategy", "leadership and strategy", "strategic advisory", "strategic initiatives",
        "strategic planning", "strategic change", "strategic partnerships", "strategic finance",
        "strategic intelligence", "senior consultant", "associate consultant", "principal consultant",
        "business consultant", "consulting", "management consulting", "engagement manager", "transformation",
        "chief of staff", "business analyst", "business analysis", "business systems analyst", "program manager",
        "program management", "project manager", "project management", "pmo", "change management",
        "process improvement", "business solutions", "business management", "implementation manager",
        "implementation consultant", "implementation associate", "implementation lead", "implementation officer",
        "implementation specialist", "implementation analyst", "program control", "program controls",
        "business process",
    ],
    "Sales/Business Development": [
        "sales", "business development", "account executive", "client solutions", "account manager", "client success",
        "wholesaler", "distribution sales", "investor relations", "consultant relations", "client advisor",
        "client partner", "solutions specialist", "institutional client", "client specialist", "capital introduction",
        "capital formation", "client coverage", "national accounts", "client engagement",
    ],
    "Insurance/Actuarial": [
        "insurance", "actuary", "actuarial", "claims", "reinsurance", "annuity", "annuities", "employee benefits",
        "health & benefits", "retirement income", "absence consultant", "benefits consultant", "associate, brokerage",
        "property casualty", "production underwriter", "personal lines", "commercial lines", "excess & surplus",
        "excess and surplus",
    ],
    "Early Careers/Internships": [
        "intern", "internship", "summer analyst", "summer associate", "graduate", "analyst program",
        "development program", "accelerated career track", "trainee", "rotation", "rotational", "early careers",
        "early career", "talent program", "campus", "apprentice", "2027",
    ],
}

# Chips shown on the page: neighbouring fine categories above merged into one chip (merged label -> members).
# Quant/Modeling/Pricing stays separate because its exclusions ("valuation control", "controllers") would
# wrongly drop a "Quantitative Analyst, Valuation Control" title from the model/quant risk chip.
CHIP_MERGES = {
    "Treasury/ALM/Capital": ["Treasury/ALM/Liquidity", "Capital Planning"],
    "Credit & Lending": ["Credit Risk", "Banking/Lending/Underwriting"],
    "Market, Model & Quant Risk": ["Market Risk", "Model & Quantitative Risk", "Quant/Modeling/Pricing"],
    "Risk & Compliance": ["Operational Risk", "Risk Management (General)", "Compliance/Audit"],
    "Markets & Investment Banking": ["Fixed Income/Trading/Markets", "Investment Banking/M&A"],
    "Asset Mgmt & Private Markets": ["Portfolio/Asset Management & Research", "Wealth/Trust", "Private Markets/Real Estate/Structured Finance"],
    "Other Business Roles": ["Operations/Payments", "Technology/Data", "Product/Program/Strategy",
                             "Sales/Business Development", "Insurance/Actuarial", "Early Careers/Internships"],
}


def _merge_chips(fine, merges):
    to_new = {m: new for new, members in merges.items() for m in members}
    out = {}
    for label, terms in fine.items():
        key = to_new.get(label, label)
        bucket = out.setdefault(key, [])
        bucket.extend(t for t in terms if t not in bucket)
    return out


ROLE_CATEGORIES = _merge_chips(_FINE_ROLE_CATEGORIES, CHIP_MERGES)

# Titles containing any of these phrases never join the category, even when a term matches
# (same word-boundary matching as the terms). Kept to the one case rewording cannot fix.
ROLE_CATEGORY_EXCLUDE = {
    "Treasury/ALM/Capital": ["sales"],  # "Treasury Management Sales Officer" sells treasury products; it belongs under Sales only
    "Asset Mgmt & Private Markets": ["operations research"],
    "Market, Model & Quant Risk": ["valuation controller", "valuation control", "controllers", "valuation advisory"],
    "Risk & Compliance": ["risk engineer", "cyber", "cybersecurity", "information security"],  # engineering and IT security risk are not finance risk
}

_EXTRA_SCRIPT = r"""
<script>
(function() {
  var CATEGORIES = __CATEGORIES__;
  var COMPANIES = __COMPANY__;
  var bar = document.getElementById('filterBar');
  var rows = Array.prototype.slice.call(document.querySelectorAll('table tbody tr'));
  var HIDE = ['hidden-by-filter', 'hidden-by-category', 'hidden-by-company', 'hidden-by-location'];
  var COL_COMPANY = 'company', COL_ROLE = 'role', COL_LOCATION = 'location';
  // Cell lookup by header text, never by position: tables differ (the dedup page adds columns).
  function cellOf(tr, name) {
    var table = tr.closest('table');
    if (!table) return null;
    if (!table._cols) {
      table._cols = {};
      Array.prototype.forEach.call(table.querySelectorAll('thead th'), function(th, i) {
        table._cols[th.textContent.trim().toLowerCase()] = i;
      });
    }
    var i = table._cols[name];
    return i === undefined ? null : (tr.cells[i] || null);
  }
  function textOf(tr, name) { var c = cellOf(tr, name); return c ? c.textContent : ''; }

  var counters = [];
  document.querySelectorAll('h2, summary').forEach(function(el) {
    var table = el.tagName === 'SUMMARY' ? el.parentElement.querySelector('table') : el.nextElementSibling;
    if (!table || table.tagName !== 'TABLE') return;
    var m = el.textContent.match(/^(.*)\((\d+)\)$/);
    if (m) counters.push({el: el, table: table, label: m[1]});
  });
  function recount() {
    counters.forEach(function(c) {
      var n = Array.prototype.filter.call(c.table.querySelectorAll('tbody tr'), function(tr) {
        return !HIDE.some(function(k) { return tr.classList.contains(k); });
      }).length;
      c.el.textContent = c.label + '(' + n + ')';
    });
  }
  ['filterSearchBtn', 'optOnlyBtn', 'springBtn', 'lowOddsBtn', 'expMin', 'expMax', 'expIncludeNA', 'expReset', 'dateMin', 'dateMax', 'dateIncludeNA', 'pfMain'].forEach(function(id) {
    var el = document.getElementById(id);
    if (el) el.addEventListener(el.tagName === 'BUTTON' ? 'click' : 'change', function() {
      setTimeout(function() { applyCategory(); applyCompany(); applyLocation(); }, 0);
    });
  });

  // Categories
  var wrap = document.createElement('div');
  wrap.className = 'fb-row';
  wrap.innerHTML = '<span class="lbl">Categories</span>' + CATEGORIES.map(function(c) {
    return '<label class="chip"><input type="checkbox" data-cat-key="' + c.key + '"> ' +
           c.label.replace(/&/g, '&amp;') + '</label>';
  }).join('');
  if (bar) bar.appendChild(wrap);
  var checkboxes = Array.prototype.slice.call(wrap.querySelectorAll('input[type=checkbox]'));
  function escapeRegex(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }
  CATEGORIES.forEach(function(c) {
    c.re = c.terms.length ? new RegExp('\\b(?:' + c.terms.map(function(t) { return escapeRegex(t.toLowerCase()); }).join('|') + ')\\b') : null;
    c.ex = c.exclude.length ? new RegExp('\\b(?:' + c.exclude.map(function(t) { return escapeRegex(t.toLowerCase()); }).join('|') + ')\\b') : null;
  });
  rows.forEach(function(tr) {
    var role = textOf(tr, COL_ROLE).toLowerCase();
    var matched = [];
    CATEGORIES.forEach(function(c) { if (c.re && c.re.test(role) && !(c.ex && c.ex.test(role))) matched.push(c.key); });
    if (!matched.length) matched.push('other');
    tr.dataset.cats = matched.join(',');
  });
  function applyCategory() {
    var ticked = checkboxes.filter(function(cb) { return cb.checked; }).map(function(cb) { return cb.dataset.catKey; });
    rows.forEach(function(tr) {
      var rc = tr.dataset.cats ? tr.dataset.cats.split(',') : [];
      tr.classList.toggle('hidden-by-category', ticked.length > 0 && !ticked.some(function(k) { return rc.indexOf(k) !== -1; }));
    });
    recount();
    try { localStorage.setItem('jobScoutCategoryTicks', JSON.stringify(ticked)); } catch (e) {}
  }
  try {
    var saved = JSON.parse(localStorage.getItem('jobScoutCategoryTicks') || '[]');
    checkboxes.forEach(function(cb) { cb.checked = saved.indexOf(cb.dataset.catKey) !== -1; });
  } catch (e) {}
  checkboxes.forEach(function(cb) { cb.addEventListener('change', applyCategory); });
  var metroBox = null;
  var resetBtn = document.getElementById('expReset');
  if (resetBtn) resetBtn.addEventListener('click', function() {
    checkboxes.forEach(function(cb) { cb.checked = false; });
    applyCategory();
    if (metroBox) { metroBox.checked = false; applyLocation(); }
    hideBoxes.forEach(function(h) { h.box.checked = false; });
    applyCompany();
    if (typeof updateCoLabel === 'function') updateCoLabel();
  });

  // Hide companies (dropdown)
  var toggles = document.getElementById('fbToggles');
  var label = null;
  var hideBoxes = [];
  function applyCompany() {
    var hidden = {};
    hideBoxes.forEach(function(h) { if (h.box.checked) hidden[h.name] = true; });
    rows.forEach(function(tr) {
      var c = textOf(tr, COL_COMPANY).trim();
      tr.classList.toggle('hidden-by-company', hidden[c] === true);
    });
    recount();
    hideBoxes.forEach(function(h) {
      try { localStorage.setItem(h.key, h.box.checked ? '1' : '0'); } catch (e) {}
    });
  }
  // Dropdown of every company in the table; a ticked company is hidden. The first pinned company keeps the legacy key.
  var coCount = {};
  rows.forEach(function(tr) { var c = textOf(tr, COL_COMPANY).trim(); if (c) coCount[c] = (coCount[c] || 0) + 1; });
  COMPANIES.forEach(function(n) { if (!(n in coCount)) coCount[n] = 0; });
  var coNames = Object.keys(coCount).sort(function(a, b) { return a.toLowerCase() < b.toLowerCase() ? -1 : 1; });
  var coMenu = document.createElement('details');
  coMenu.className = 'chip co-menu';
  coMenu.style.cssText = 'position:relative;display:inline-block';
  coMenu.innerHTML = '<summary style="cursor:pointer">Hide companies</summary><div style="position:absolute;z-index:50;background:#fff;border:1px solid #ccc;border-radius:6px;padding:6px;margin-top:4px;min-width:260px;max-height:320px;overflow:auto;box-shadow:0 2px 8px rgba(0,0,0,.15)"><input type="search" placeholder="Search companies" style="width:100%;box-sizing:border-box;margin-bottom:4px"><div class="co-list"></div></div>';
  var coList = coMenu.querySelector('.co-list'), coSummary = coMenu.querySelector('summary');
  coNames.forEach(function(name) {
    var item = document.createElement('label');
    item.style.cssText = 'display:block;white-space:nowrap;padding:1px 2px';
    item.dataset.name = name.toLowerCase();
    item.innerHTML = '<input type="checkbox"> ' + name.replace(/&/g, '&amp;').replace(/</g, '&lt;') + ' <span style="color:#888">(' + coCount[name] + ')</span>';
    coList.appendChild(item);
    var box = item.querySelector('input');
    var key = name === COMPANIES[0] ? 'jobScoutHideCompany' : 'jobScoutHideCompany:' + name;
    try { box.checked = localStorage.getItem(key) === '1'; } catch (e) {}
    box.addEventListener('change', function() { applyCompany(); updateCoLabel(); });
    hideBoxes.push({name: name, key: key, box: box});
  });
  function updateCoLabel() {
    var n = hideBoxes.filter(function(h) { return h.box.checked; }).length;
    coSummary.textContent = n ? 'Hide companies (' + n + ' hidden)' : 'Hide companies';
  }
  coMenu.querySelector('input[type=search]').addEventListener('input', function() {
    var q = this.value.trim().toLowerCase();
    Array.prototype.forEach.call(coList.children, function(it) { it.style.display = !q || it.dataset.name.indexOf(q) !== -1 ? 'block' : 'none'; });
  });
  document.addEventListener('click', function(e) { if (!coMenu.contains(e.target)) coMenu.open = false; });
  if (toggles) toggles.appendChild(coMenu); else if (bar) bar.appendChild(coMenu);
  label = coMenu;
  updateCoLabel();
  applyCompany();

  // NY metro only: NY/NJ/CT area by location text; upstate NY cities excluded.
  var METRO_RE = /\b(new york|nyc|manhattan|brooklyn|queens|bronx|long island|westchester|white plains|new jersey|nj|jersey city|newark|hoboken|harrison|stamford|greenwich|norwalk|connecticut|ct|ny)\b/;
  var UPSTATE_RE = /\b(buffalo|albany|rochester|syracuse|ithaca|binghamton|utica)\b/;
  var metroLabel = document.createElement('label');
  metroLabel.className = 'chip';
  metroLabel.title = 'NY, NJ and CT locations only';
  metroLabel.innerHTML = '<input type="checkbox" id="metroOnlyBox"> NY metro only';
  label.insertAdjacentElement('afterend', metroLabel);
  var outreachLink = document.createElement('a');
  outreachLink.className = 'chip';
  outreachLink.href = 'https://darkknight6499.github.io/job-scrap/outreach.html';
  outreachLink.target = '_blank';
  outreachLink.rel = 'noopener';
  outreachLink.style.textDecoration = 'none';
  outreachLink.style.color = 'inherit';
  outreachLink.innerHTML = 'Outreach search links &rarr;';
  metroLabel.insertAdjacentElement('afterend', outreachLink);
  metroBox = metroLabel.querySelector('input');
  function applyLocation() {
    rows.forEach(function(tr) {
      var loc = textOf(tr, COL_LOCATION).toLowerCase();
      // Multi-site rows join sites with ';' or '|': one metro site is enough, an upstate site only vetoes its own segment.
      var ok = loc.split(/\s*[;|]\s*/).some(function(part) { return METRO_RE.test(part) && !UPSTATE_RE.test(part); });
      tr.classList.toggle('hidden-by-location', metroBox.checked && !ok);
    });
    recount();
    try { localStorage.setItem('jobScoutMetroOnly', metroBox.checked ? '1' : '0'); } catch (e) {}
  }
  try { metroBox.checked = localStorage.getItem('jobScoutMetroOnly') === '1'; } catch (e) {}
  metroBox.addEventListener('change', applyLocation);
  applyCategory();
  applyCompany();
  applyLocation();
})();
</script>
"""

# Shared by the full-markup page and the compact page: works on whatever rows are in the DOM.
_COPY_JD_SCRIPT = r"""
<script>
function copyText(text) {
  // Clipboard API rejects when the tab lost focus during the fetch; fall back to execCommand.
  return navigator.clipboard.writeText(text).catch(function() {
    var ta = document.createElement('textarea');
    ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    var ok = false;
    try { ok = document.execCommand('copy'); } catch (e) {}
    document.body.removeChild(ta);
    if (!ok) throw new Error('copy blocked, click the page and retry');
  });
}
(function() {
  var JD_COMPANIES = __JD_COMPANIES__;
  var COL_COMPANY = 'company', COL_ROLE = 'role', COL_LOCATION = 'location';
  // Cell lookup by header text, never by position: tables differ (the dedup page adds columns).
  function cellOf(tr, name) {
    var table = tr.closest('table');
    if (!table) return null;
    if (!table._cols) {
      table._cols = {};
      Array.prototype.forEach.call(table.querySelectorAll('thead th'), function(th, i) {
        table._cols[th.textContent.trim().toLowerCase()] = i;
      });
    }
    var i = table._cols[name];
    return i === undefined ? null : (tr.cells[i] || null);
  }
  function textOf(tr, name) { var c = cellOf(tr, name); return c ? c.textContent : ''; }

  // Copy JD: window.JD_PROXY_URL_OVERRIDE lets the local dedup page point at its own server.
  var JD_URL = window.JD_PROXY_URL_OVERRIDE || __JD_URL__;
  document.addEventListener('click', function(ev) {
    var btn = ev.target.closest ? ev.target.closest('button.copy-act') : null;
    if (!btn) return;
    var tr = btn.closest('tr');
    var td = btn.parentElement;
    var old = td.querySelector('.jd-err');
    if (old) old.remove();
    function fail(msg) {
      btn.disabled = false;
      btn.textContent = 'Copy JD';
      var e = document.createElement('span');
      e.className = 'jd-err';
      e.style.cssText = 'color:#c0392b;font-size:0.75rem;display:block';
      e.textContent = msg;
      td.appendChild(e);
    }
    var roleCell = cellOf(tr, COL_ROLE);
    var roleLink = roleCell ? roleCell.querySelector('a') : null;
    var company = textOf(tr, COL_COMPANY).trim();
    var jdKey = tr.getAttribute('data-jdkey') || '';
    var viaProxy = function() {
      if (!JD_URL) throw new Error('JD proxy not configured');
      return fetch(JD_URL, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          company: company,
          role: (roleLink ? roleLink.textContent : textOf(tr, COL_ROLE)).replace(/^Low odds/, '').trim(),  // the Low odds tag is page-only
          link: roleLink ? roleLink.href : '',
          location: textOf(tr, COL_LOCATION).trim(),
          jid: tr.getAttribute('data-jid') || '',
          cfg: JD_COMPANIES[company] || null
        })
      }).then(function(resp) {
        if (!resp.ok) throw new Error('server returned ' + resp.status);
        return resp.json();
      }).then(function(data) {
        if (!data.ok) throw new Error(data.stderr || 'request failed');
        return data.text;
      });
    };
    btn.disabled = true;
    btn.textContent = 'Fetching...';
    var fromCache = jdKey ? fetch('jd/' + jdKey + '.txt', {cache: 'no-cache'}).then(function(resp) {
      if (!resp.ok) throw new Error('not cached');
      return resp.text();
    }) : Promise.reject(new Error('no key'));
    fromCache.catch(viaProxy).then(function(text) {
      return copyText(text).then(function() {
        btn.textContent = 'Copied';
        setTimeout(function() { btn.textContent = 'Copy JD'; btn.disabled = false; }, 2000);
      });
    }).catch(function(err) { fail('Failed: ' + err.message); });
  });
})();
</script>
<style>
tr.hidden-by-category, tr.hidden-by-company, tr.hidden-by-location { display: none; }
.skip-btn { display: inline-block; width: 5.5rem; margin: 0 4px 0 0; padding: 3px 0; font-size: 0.85rem; cursor: pointer; white-space: nowrap; text-align: center; }
td.act { white-space: nowrap; }
</style>
"""


def _jd_company_map():
    """Company -> just the fields a stateless proxy needs to rebuild that ATS's detail URL."""
    out = {}
    link_hosts = {}
    for r in load_json(HOME / "queue.json", []):
        h = urllib.parse.urlparse(r.get("link") or "").hostname
        if h:
            link_hosts.setdefault(r.get("company"), set()).add(h)
    for c in load_json(HOME / "config.json", {}).get("companies", []):
        ats = c.get("ats")
        if ats in ("greenhouse", "lever", "ashby", "smartrecruiters"):
            entry = dict(ats=ats, slug=c["slug"])
            if c.get("region"):
                entry["region"] = c["region"]
        elif ats == "workday":
            sites = c["site"] if isinstance(c["site"], list) else [c["site"]]
            entry = dict(ats=ats, host=c["host"], tenant=c["tenant"], sites=sites)
        elif ats == "oracle":
            entry = dict(ats=ats, host=c["host"])
        else:
            hosts = set(c.get("hosts") or [])
            for k in ("host", "board"):
                if c.get(k):
                    hosts.add(urllib.parse.urlparse(c[k] if "//" in c[k] else "//" + c[k]).hostname)
            hosts |= link_hosts.get(c["name"], set())
            if not hosts:
                continue
            entry = dict(ats="page", hosts=sorted(h for h in hosts if h))  # proxy falls back to reading the posting page
        out[c["name"]] = entry
    return out


def _category_chips():
    cats = [dict(key=f"cat{i}", label=label, terms=terms, exclude=ROLE_CATEGORY_EXCLUDE.get(label, []))
            for i, (label, terms) in enumerate(ROLE_CATEGORIES.items())]
    cats.append(dict(key="other", label="Other (no category)", terms=[], exclude=[]))
    return cats


def _copy_jd_script():
    return (_COPY_JD_SCRIPT
            .replace("__JD_COMPANIES__", json.dumps(_jd_company_map(), separators=(",", ":")))
            .replace("__JD_URL__", json.dumps(JD_PROXY_URL)))


def _extra_script():
    return (_EXTRA_SCRIPT
            .replace("__CATEGORIES__", json.dumps(_category_chips()))
            .replace("__COMPANY__", json.dumps(HIDE_COMPANIES))) + _copy_jd_script()


def _filtered_section(sidecar, rows_as_list=False):
    """Collapsed 'filtered out' section: roles a title exclude rule hides although they pass the include and location
    filters, with the rule that hid each one. Rows ship in a sidecar file fetched on first open (hosted https only)."""
    data = load_json(HOME / "filtered.json", {})
    rows = [(n, r) for n, v in sorted(data.get("companies", {}).items()) for r in v["rows"]]
    total = sum(v["n"] for v in data.get("companies", {}).values())
    if not rows:
        return ""
    by_term = {}
    for _, r in rows:
        by_term[r[5]] = by_term.get(r[5], 0) + 1
    rows.sort(key=lambda x: (-by_term[x[1][5]], x[1][5], x[0]))
    summary = "".join(f"<span class='rule'>{html.escape(t)} <b>{c}</b></span> " for t, c in sorted(by_term.items(), key=lambda kv: -kv[1])[:60])
    body = [
        f"<tr><td>{html.escape(n)}</td><td><a href='{html.escape(r[3] or '#')}' target='_blank' rel='noopener'>{html.escape(r[1])}</a></td>"
        f"<td>{html.escape(r[2] or '')}</td><td>{html.escape(r[4])}: <b>{html.escape(r[5])}</b></td></tr>" for n, r in rows]
    body = body if rows_as_list else "".join(body)  # the compact page appends the list in chunks
    head = "<tr><th>Company</th><th>Role</th><th>Location</th><th>Hidden by</th></tr>"
    Path(sidecar).write_text(json.dumps({"head": head, "summary": summary, "rows": body, "total": total}, separators=(",", ":")), encoding="utf-8")
    return (f'<details id="filteredLazy" data-src="{html.escape(Path(sidecar).name)}"><summary>filtered out by title rules ({len(rows)} shown of {total})</summary>'
            f'<div class="closed-slot">Loading filtered rows...</div></details>')


WORKDAY_NOTICE = ("Most Workday boards are read again, but Workday still refuses about one hourly run in three, so some "
                  "roles there can show up a few hours late.")  # set to "" once no run is refused


# the Platform filter's entries, as on the dedup page; every other source counts as Other
PF_ORDER = ["Workday", "Oracle HCM", "Greenhouse", "Lever / Ashby", "Amazon", "iCIMS", "KPMG", "SuccessFactors", "Jibe",
            "Eightfold", "SmartRecruiters", "Handshake", "Recruiter", "Hirebase", "Added by hand",
            "Other / custom"]
PF_BY_ATS = {"workday": "Workday", "oracle": "Oracle HCM", "greenhouse": "Greenhouse", "lever": "Lever / Ashby",
             "ashby": "Lever / Ashby", "amazon": "Amazon", "icims": "iCIMS", "kpmg": "KPMG",
             "successfactors": "SuccessFactors", "jibe": "Jibe", "eightfold": "Eightfold",
             "smartrecruiters": "SmartRecruiters"}
PF_BY_HOST = (("myworkday", "Workday"), ("oraclecloud", "Oracle HCM"), ("greenhouse", "Greenhouse"), ("icims", "iCIMS"),
              ("smartrecruiters", "SmartRecruiters"), ("ashbyhq", "Lever / Ashby"), ("lever.co", "Lever / Ashby"),
              ("successfactors", "SuccessFactors"), ("eightfold", "Eightfold"))


def platform_of(e, ats_by_company):
    """The Platform filter entry for a row: its company's configured ats, else what the link's host says."""
    if _from_handshake(e):
        return "Handshake"
    if e.get("source") == RECRUITER_SOURCE:
        return "Recruiter"
    if e.get("source") == HIREBASE_SOURCE:
        return "Hirebase"
    if e.get("source") == MANUAL_SOURCE:
        return "Added by hand"
    ats = ats_by_company.get(e.get("company"))
    if ats:
        return PF_BY_ATS.get(ats, "Other / custom")
    link = (e.get("link") or "").lower()
    return next((name for host, name in PF_BY_HOST if host in link), "Other / custom")


POSTED_TITLES = {
    "approx": ("approximate - this source gives only a relative age (Posted N Days Ago) or an update date for "
               "this posting, not the date it was posted"),
    "exact": "exact date from the source",
    "floor": "the source lists this only as Posted 30+ Days Ago",
    "none": "no posting date available from the source - this is when job-scout first discovered it, not when it was actually posted",
}

# Stale rows on the hosted page: a board row the scout has not seen live for STALE_UNSEEN_DAYS (closure detection is
# off for boards it cannot read whole, so such a row can linger), or one posted STALE_POSTED_DAYS ago and still listed
# (evergreen or pipeline requisitions). Both get a tag, and the "Hide stale" chip, on by default, leaves them out.
STALE_UNSEEN_DAYS = 7
STALE_POSTED_DAYS = 365
STALE_CHIP_HTML = ('<label class="chip" id="staleLbl" title="Leave out board rows not seen live for 7+ days and roles '
                   'posted over a year ago that are still listed"><input type="checkbox" id="staleBtn" checked> Hide stale</label>')
NO_JD_TITLE = "The description could not be read, so sponsorship, experience and salary were not checked"
# Best-fit sort: a rough 1-100 score from the title, location, experience, sponsorship and age, so the roles the
# search is for (market and counterparty risk, model validation, valuation, treasury/ALM/FTP, credit risk, stress
# testing, quant risk) in the NY metro rise above the bulk of the queue. Only the order uses it; nothing is hidden.
FIT_CORE_RE = re.compile(
    r"\b(?:market risk|counterparty|ccr|xva|cva|fva|model validation|model risk|valuations?|derivatives? pricing|"
    r"pricing model|treasury|alm|asset[ /-]liability|liquidity risk|liquidity management|funds transfer pricing|ftp|"
    r"interest rate risk|irrbb|stress test(?:ing)?|ccar|credit risk|quantitative risk|risk quant|quantitative analyst|"
    r"quant analyst|value at risk|var|basel|capital (?:planning|management|adequacy)|traded risk|risk analytics|"
    r"derivatives?)\b", re.I)
FIT_NEAR_RE = re.compile(
    r"\b(?:risk|quantitative|quant|fixed income|capital markets|fp&a|financial planning|regulatory reporting|"
    r"balance sheet|rates|credit analyst|portfolio analytics|structured products|securitized)\b", re.I)
FIT_JUNIOR_RE = re.compile(r"\b(?:intern|internship|co-?op|summer analyst)\b", re.I)
FIT_SENIOR_RE = re.compile(r"\b(?:managing director|executive director|director|head of|chief)\b", re.I)
FIT_OFF_TRACK_RE = re.compile(
    r"\b(?:engineer|developer|architect|cyber|information security|technology risk|it risk|audit|auditor|compliance|"
    r"sales|underwriter|underwriting)\b", re.I)
FIT_METRO_RE = re.compile(
    r"\b(?:new york|nyc|manhattan|brooklyn|queens|bronx|long island|westchester|white plains|new jersey|nj|"
    r"jersey city|newark|hoboken|harrison|stamford|greenwich|norwalk|connecticut|ct|ny)\b", re.I)
FIT_UPSTATE_RE = re.compile(r"\b(?:buffalo|albany|rochester|syracuse|ithaca|binghamton|utica)\b", re.I)


def fit_score(e, low_odds=None, today=None):
    """1-100, higher = closer to the target roles. Same NY metro rule as the page's "NY metro only" chip."""
    role = e.get("role") or ""
    score = 40
    if FIT_CORE_RE.search(role):
        score += 30
    elif FIT_NEAR_RE.search(role):
        score += 12
    elif FIT_OFF_TRACK_RE.search(role):
        score -= 10
    if FIT_JUNIOR_RE.search(role):
        score -= 15
    if FIT_SENIOR_RE.search(role):
        score -= 10
    exp = e.get("experience")
    if isinstance(exp, int):
        score += 10 if exp <= 5 else 3 if exp <= 7 else -5 if exp <= 9 else -12
    parts = re.split(r"\s*[;|]\s*", e.get("location") or "")
    if any(FIT_METRO_RE.search(p) and not FIT_UPSTATE_RE.search(p) for p in parts):
        score += 12
    elif re.search(r"\bremote\b", e.get("location") or "", re.I):
        score += 4
    spons = e.get("sponsorship_status")
    score += 4 if spons == "Allowed" else -8 if spons == "OPT Only" else 0
    try:
        age = ((today or date.today()) - date.fromisoformat((e.get("posted") or floor_date(e) or e.get("first_seen") or "")[:10])).days
    except ValueError:
        age = None
    if age is not None:
        score += 8 if age <= 7 else 4 if age <= 30 else -8 if age > 120 else 0
    if low_odds is not None and low_odds_entry(e.get("company"), low_odds):
        score -= 20
    return max(1, min(100, score))


SORT_SELECT_HTML = ('<span class="lbl sep">Sort</span><select id="sortBy" title="Best fit puts market, counterparty and '
                    'model risk, valuation, treasury/ALM and credit risk roles in the NY metro first">'
                    '<option value="new" selected>Newest</option><option value="fit">Best fit</option></select>')
# Compact page row fields: field name -> short JSON key, shared with the page script so both sides use names.
ROW_KEYS = dict(html="h", state="c", jid="i", jdkey="k", exp="x", posted="p", floor="fl", first_seen="f", posted_source="ps",
                opt="o", spons="b", spring="s", low_odds="lo", handshake="hs", platform="pf", fit="ft", last_seen="ls")
# Markup repeated on every row, sent once and swapped back in by the page script (keeps rows.json small).
ROW_FRAGMENTS = [ACTIONS_TD, ' target="_blank" rel="noopener"', '<td class="posted" title="'] + \
                [html.escape(t) + '">' for t in POSTED_TITLES.values()]
_FRAGMENT_TOKENS = [chr(1 + i) for i in range(len(ROW_FRAGMENTS))]
_CONTROL_CHARS_RE = re.compile("[\x00-\x08]")


_COMPACT_SCRIPT = r"""
<script type="application/json" id="rowData">__DATA__</script>
<script>
(function() {
  // Rows live in JSON; only rows that pass the filters and sit near the viewport become DOM nodes.
  var DATA = JSON.parse(document.getElementById('rowData').textContent);
  var K = DATA.keys, FRAGS = DATA.frags;
  var CATEGORIES = __CATEGORIES__;
  var COMPANIES = __COMPANY__;
  var CHUNK = 150, MARGIN_PX = 1500, SEARCH_DEBOUNCE_MS = 200;
  var STALE_UNSEEN_DAYS = __STALE_UNSEEN__, STALE_POSTED_DAYS = __STALE_POSTED__;
  var COL_POSTED = 'posted', COL_COMPANY = 'company', COL_ROLE = 'role', COL_LOCATION = 'location';
  var FRAG_RE = new RegExp('[' + Object.keys(FRAGS).join('') + ']', 'g');
  function expand(h) { return h.replace(FRAG_RE, function(t) { return FRAGS[t]; }); }
  var HEADERS = Array.prototype.map.call(document.querySelectorAll('#q thead th'), function(th) { return th.textContent.trim().toLowerCase(); });
  var ENT = {'&amp;': '&', '&lt;': '<', '&gt;': '>', '&quot;': '"', '&#x27;': "'", '&#39;': "'"};
  function decode(s) { return s.replace(/&(?:amp|lt|gt|quot|#x27|#39);/g, function(m) { return ENT[m]; }); }

  var now = new Date(), TODAY = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  function daysAgo(iso) { return Math.round((TODAY - new Date(iso + 'T00:00:00')) / 86400000); }
  function dateKey(r) { return r[K.posted] || r[K.floor] || r[K.first_seen] || ''; }
  function lagged(iso) { return new Date(Date.parse(iso) - 3 * 864e5).toISOString().slice(0, 10); }  // UNDATED_SORT_LAG_DAYS
  function orderKey(r) { var k = dateKey(r); if (k && !r[K.posted] && !r[K.floor]) k = lagged(k); return k && k + (r[K.posted] ? '1' : '0'); }
  // Same relative label the full-markup page computes per row, against the viewer's own date.
  function prep(r) {
    var p = r[K.posted], n = p ? daysAgo(p) : NaN;
    r._today = false;
    if (p && !isNaN(n)) { r._label = (r[K.posted_source] === 'approx' ? '~' : '') + (n <= 0 ? 'today' : n === 1 ? 'yesterday' : n + 'd ago'); r._today = n <= 0; }
    else if (r[K.floor]) r._label = '30+ days ago';
    else { var fs = r[K.first_seen]; r._label = fs ? 'seen ' + fs.slice(5) : 'unknown'; }
    var k = dateKey(r);
    r._age = k ? daysAgo(k) : null;
    r._unseen = r[K.last_seen] ? daysAgo(r[K.last_seen]) >= STALE_UNSEEN_DAYS : false;
    r._old = p ? n >= STALE_POSTED_DAYS : false;
  }
  // Cell text by header name, as tr.cells[i].textContent would read it; built on first need and kept.
  function text(r) {
    if (r._t !== undefined) return;
    var parts = expand(r[K.html]).split('</td>');
    r._l = {}; r._t = '';
    HEADERS.forEach(function(name, i) {
      var t = name === COL_POSTED ? r._label : decode((parts[i] || '').replace(/<[^>]*>/g, ''));
      if (name === COL_COMPANY) r._company = t.trim();  // the hide-company chips compare the name as written
      r._l[name] = t.toLowerCase(); r._t += r._l[name];
    });
  }
  function byDateDesc(a, b) {
    var ka = orderKey(a), kb = orderKey(b);
    if (ka === kb) return 0;
    if (!ka) return 1;
    if (!kb) return -1;
    return ka < kb ? 1 : -1;
  }
  // Best fit: the generator's fit score first, newest first among equal scores.
  function byFitDesc(a, b) { return ((b[K.fit] || 0) - (a[K.fit] || 0)) || byDateDesc(a, b); }

  // Lazy list: append CHUNK rows whenever the marker after the table comes within MARGIN_PX of the viewport.
  var io = 'IntersectionObserver' in window ? new IntersectionObserver(function(es) {
    es.forEach(function(e) { if (e.isIntersecting) pump(e.target._lazy); });
  }, {rootMargin: MARGIN_PX + 'px 0px'}) : null;
  function lazyList(tbody, toHtml, post) {
    var marker = document.createElement('div');
    marker.className = 'lazy-more';
    tbody.closest('table').insertAdjacentElement('afterend', marker);
    var L = {tbody: tbody, items: [], n: 0, marker: marker, toHtml: toHtml, post: post};
    marker._lazy = L;
    LISTS.push(L);
    if (io) io.observe(marker);
    return L;
  }
  // A list's first chunk always renders; after that it grows only while its end is below the top quarter of the window and no later list is on screen, so
  // jumping past it (Blocked button, End key) does not load it all; its "Show more" button still grows it on demand.
  function near(L) {
    if (!io) return true;
    var rs = L.marker.getClientRects();
    if (!(rs.length > 0 && rs[0].top < window.innerHeight + MARGIN_PX)) return false;
    if (L.n === 0) return true;
    return rs[0].top >= window.innerHeight / 4 && !LISTS.some(function(M) {
      if (M === L || !(L.marker.compareDocumentPosition(M.marker) & Node.DOCUMENT_POSITION_FOLLOWING)) return false;
      var t = M.tbody.closest('table').getClientRects();
      return t.length > 0 && t[0].top < window.innerHeight;
    });
  }
  var LISTS = [], scrollQueued = false;
  function pumpAll() { scrollQueued = false; LISTS.forEach(function(L) { pump(L); }); }
  function onScroll() { if (!scrollQueued) { scrollQueued = true; requestAnimationFrame(pumpAll); } }
  window.addEventListener('scroll', onScroll, {passive: true});
  window.addEventListener('resize', onScroll);
  document.addEventListener('toggle', onScroll, true);  // a <details> opening reveals its list
  function pump(L, force) {
    if (L.n >= L.items.length || !(force || near(L))) return;
    var end = Math.min(L.n + CHUNK, L.items.length), parts = [];
    for (var i = L.n; i < end; i++) parts.push(L.toHtml(L.items[i]));
    L.tbody.insertAdjacentHTML('beforeend', parts.join(''));
    if (L.post) {
      var trs = L.tbody.rows;
      for (var j = trs.length - (end - L.n), k = L.n; j < trs.length; j++, k++) L.post(trs[j], L.items[k]);
    }
    L.n = end;
    status(L);
    requestAnimationFrame(function() { pump(L); });
  }
  function status(L) {
    L.marker.innerHTML = L.n < L.items.length ? 'Showing ' + L.n + ' of ' + L.items.length + ' rows <button type="button" class="lazy-btn">Show more</button>' : '';
  }
  document.addEventListener('click', function(ev) {
    var b = ev.target.closest ? ev.target.closest('button.lazy-btn') : null;
    if (b) pump(b.parentElement._lazy, true);
  });
  function reset(L, items) { L.tbody.textContent = ''; L.items = items; L.n = 0; status(L); pump(L); }

  // Categories (title words), as on the full-markup page
  function escapeRegex(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }
  CATEGORIES.forEach(function(c) {
    c.re = c.terms.length ? new RegExp('\\b(?:' + c.terms.map(function(t) { return escapeRegex(t.toLowerCase()); }).join('|') + ')\\b') : null;
    c.ex = c.exclude.length ? new RegExp('\\b(?:' + c.exclude.map(function(t) { return escapeRegex(t.toLowerCase()); }).join('|') + ')\\b') : null;
  });
  function cats(r) {
    if (r._cats) return r._cats;
    text(r);
    var role = r._l[COL_ROLE] || '', matched = [];
    CATEGORIES.forEach(function(c) { if (c.re && c.re.test(role) && !(c.ex && c.ex.test(role))) matched.push(c.key); });
    if (!matched.length) matched.push('other');
    return (r._cats = matched);
  }
  function attr(s) { return String(s).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
  // Same <tr> attributes, in the same order, as the full-markup page writes.
  function rowHtml(r) {
    return '<tr class="' + attr(r[K.state]) + '" data-exp="' + r[K.exp] + '" data-jid="' + attr(r[K.jid]) + '" data-jdkey="' + r[K.jdkey] +
      '" data-posted="' + attr(r[K.posted] || '') + '" data-first-seen="' + attr(r[K.first_seen] || '') + '" data-floor="' + attr(r[K.floor] || '') +
      '" data-posted-source="' + attr(r[K.posted_source] || '') + '"' + (r[K.opt] ? ' data-opt="1"' : '') + (r[K.spons] ? ' data-spons="Blocked"' : '') +
      (r[K.spring] ? ' data-spring="1"' : '') + (r[K.low_odds] ? ' data-lowodds="1"' : '') + (r[K.handshake] ? ' data-hs="1"' : '') +
      ' data-pf="' + attr(r[K.platform]) + '">' + expand(r[K.html]);
  }
  function postRow(tr, r) {
    var roleCell = tr.cells[2];
    if (roleCell && (r._unseen || r._old)) {
      roleCell.insertAdjacentHTML('afterbegin', (r._unseen ? '<span class="stale" title="The scout has not seen this posting on the board since ' + attr(r[K.last_seen]) + '; it may have closed">Not seen since ' + attr(r[K.last_seen].slice(5)) + '</span>' : '') +
        (r._old ? '<span class="stale" title="Posted over a year ago and still listed: often an evergreen or pipeline requisition">Posted over a year ago</span>' : ''));
    }
    var cell = tr.querySelector('td.posted');
    if (cell) cell.textContent = r._label;
    tr.classList.toggle('today', r._today);
    tr.dataset.cats = cats(r).join(',');
  }

  var SECS = [], TOTAL = 0;
  Object.keys(DATA.sections).forEach(function(name) {
    var tb = document.querySelector('tbody[data-sec="' + name + '"]');
    if (!tb) return;
    var rows = DATA.sections[name];
    rows.forEach(prep);
    rows.sort(byDateDesc);  // stable: same-day rows keep the generator's order
    TOTAL += rows.length;
    var details = tb.closest('details');
    var head = details ? details.querySelector('summary') : tb.closest('table').previousElementSibling;
    var m = head ? head.textContent.match(/^(.*)\((\d+)\)$/) : null;
    SECS.push({rows: rows, details: details, counter: m ? {el: head, label: m[1]} : null, lazy: lazyList(tb, rowHtml, postRow)});
  });
  Object.keys(DATA.static || {}).forEach(function(name) {
    var tb = document.querySelector('tbody[data-static="' + name + '"]');
    if (tb) reset(lazyList(tb, expand), DATA.static[name]);
  });

  var bar = document.getElementById('filterBar');
  var box = document.getElementById('filterBox');
  var searchBtn = document.getElementById('filterSearchBtn');
  var countEl = document.getElementById('filterCount');
  var expMin = document.getElementById('expMin');
  var expMax = document.getElementById('expMax');
  var expIncludeNA = document.getElementById('expIncludeNA');
  var expReset = document.getElementById('expReset');
  var dateMin = document.getElementById('dateMin');
  var dateMax = document.getElementById('dateMax');
  var dateIncludeNA = document.getElementById('dateIncludeNA');
  var optBtn = document.getElementById('optOnlyBtn');
  var springBtn = document.getElementById('springBtn');
  var lowOddsBtn = document.getElementById('lowOddsBtn');
  var pfMain = document.getElementById('pfMain');
  var staleBtn = document.getElementById('staleBtn');
  var sortBy = document.getElementById('sortBy');
  function resort() {
    var cmp = sortBy && sortBy.value === 'new' ? byDateDesc : byFitDesc;
    SECS.forEach(function(sec) { sec.rows.sort(cmp); });
  }
  var optMode = 'all', springMode = 'all';
  function setOpt(mode) { optMode = mode === 'no' ? 'no' : 'all'; optBtn.checked = optMode === 'no'; }
  function setSpring(mode) { springMode = mode === 'only' ? 'only' : 'all'; springBtn.checked = springMode === 'only'; }

  var wrap = document.createElement('div');
  wrap.className = 'fb-row';
  wrap.innerHTML = '<span class="lbl">Categories</span>' + CATEGORIES.map(function(c) {
    return '<label class="chip"><input type="checkbox" data-cat-key="' + c.key + '"> ' + c.label.replace(/&/g, '&amp;') + '</label>';
  }).join('');
  if (bar) bar.appendChild(wrap);
  var checkboxes = Array.prototype.slice.call(wrap.querySelectorAll('input[type=checkbox]'));
  var toggles = document.getElementById('fbToggles');
  var hideBoxes = [], lastChip = null;
  COMPANIES.forEach(function(name, i) {
    var chip = document.createElement('label');
    chip.className = 'chip';
    chip.innerHTML = '<input type="checkbox"> Hide ' + name;
    if (toggles) toggles.appendChild(chip); else if (bar) bar.appendChild(chip);
    var key = i === 0 ? 'jobScoutHideCompany' : 'jobScoutHideCompany:' + name;  // first company keeps the old key so a saved choice survives
    hideBoxes.push({name: name, key: key, box: chip.querySelector('input')});
    lastChip = chip;
  });
  // NY metro only: NY/NJ/CT area by location text; upstate NY cities excluded.
  var METRO_RE = /\b(new york|nyc|manhattan|brooklyn|queens|bronx|long island|westchester|white plains|new jersey|nj|jersey city|newark|hoboken|harrison|stamford|greenwich|norwalk|connecticut|ct|ny)\b/;
  var UPSTATE_RE = /\b(buffalo|albany|rochester|syracuse|ithaca|binghamton|utica)\b/;
  var metroLabel = document.createElement('label');
  metroLabel.className = 'chip';
  metroLabel.title = 'NY, NJ and CT locations only';
  metroLabel.innerHTML = '<input type="checkbox" id="metroOnlyBox"> NY metro only';
  if (lastChip) lastChip.insertAdjacentElement('afterend', metroLabel); else if (toggles) toggles.appendChild(metroLabel);
  var outreachLink = document.createElement('a');
  outreachLink.className = 'chip';
  outreachLink.href = 'https://darkknight6499.github.io/job-scrap/outreach.html';
  outreachLink.target = '_blank';
  outreachLink.rel = 'noopener';
  outreachLink.style.textDecoration = 'none';
  outreachLink.style.color = 'inherit';
  outreachLink.innerHTML = 'Outreach search links &rarr;';
  metroLabel.insertAdjacentElement('afterend', outreachLink);
  var metroBox = metroLabel.querySelector('input');
  function metroOk(r) {
    text(r);
    // Multi-site rows join sites with ';' or '|': one metro site is enough, an upstate site only vetoes its own segment.
    return (r._l[COL_LOCATION] || '').split(/\s*[;|]\s*/).some(function(part) { return METRO_RE.test(part) && !UPSTATE_RE.test(part); });
  }

  // Term syntax: plain word = substring anywhere in the row (3 chars or fewer = whole word); "ey" (quotes) = whole word or phrase;
  // company:ey / title:risk / loc:"new york" = whole word in that column only; a trailing * allows a prefix (title:treas*).
  var FIELD_ALIAS = {company: COL_COMPANY, title: COL_ROLE, role: COL_ROLE, loc: COL_LOCATION, location: COL_LOCATION};
  function parseTerms(g) {
    var out = [], re = /(?:([a-z]+):)?(?:"([^"]*)"|(\S+))/g, m;
    while ((m = re.exec(g)) !== null) {
      var field = m[1] && FIELD_ALIAS[m[1]] ? FIELD_ALIAS[m[1]] : null;
      var body = m[2] !== undefined ? m[2] : m[3];
      var word = (m[1] && !field ? m[1] + ':' + body : body).trim();
      var prefix = word.charAt(word.length - 1) === '*';
      if (prefix) word = word.slice(0, -1);
      if (!word) continue;
      var rx = null;
      if (field || m[2] !== undefined || word.length <= 3) {
        rx = new RegExp('(^|[^a-z0-9])' + word.replace(/[.*+?^$(){}|[\]\\]/g, '\\$&') + (prefix ? '' : '([^a-z0-9]|$)'));
      }
      out.push({word: word, field: field, rx: rx});
    }
    return out;
  }
  function termOk(r, t) {
    if (t.field) { var c = r._l[t.field]; return c !== undefined && t.rx.test(c); }
    if (!t.rx) return r._t.indexOf(t.word) !== -1;
    return HEADERS.some(function(name) { return t.rx.test(r._l[name]); });
  }
  function dateActive() { return dateMin.value !== '0' || (dateMax.value !== 'inf' && !window.__dateIgnoreMax); }

  var forcedOpen = [];
  function apply() {
    var raw = box.value.trim().toLowerCase();
    var lo = parseInt(expMin.value, 10);
    var hi = expMax.value === 'inf' ? Infinity : parseInt(expMax.value, 10);
    var expActive = !(lo === 0 && hi === Infinity);
    var dActive = dateActive();
    var dlo = parseInt(dateMin.value, 10);
    var dhi = (dateMax.value === 'inf' || window.__dateIgnoreMax) ? Infinity : parseInt(dateMax.value, 10);
    var groups = raw ? raw.split(',').map(parseTerms).filter(function(g) { return g.length; }) : null;
    if (groups && !groups.length) groups = null;
    var pf = pfMain ? pfMain.value : '', pfCounts = {}, pfTotal = 0, shown = 0;
    var ticked = checkboxes.filter(function(cb) { return cb.checked; }).map(function(cb) { return cb.dataset.catKey; });
    var hidden = {}, anyHidden = false;
    hideBoxes.forEach(function(h) { if (h.box.checked) { hidden[h.name] = true; anyHidden = true; } });
    var metro = metroBox.checked;
    forcedOpen.forEach(function(d) { d.removeAttribute('open'); });
    forcedOpen = [];
    SECS.forEach(function(sec) {
      var out = [], any = false;
      sec.rows.forEach(function(r) {
        if (groups) {
          text(r);
          if (!groups.some(function(terms) { return terms.every(function(t) { return termOk(r, t); }); })) return;
        }
        // -1 means no years-of-experience language found: kept or dropped only by "include N/A".
        if (expActive && (r[K.exp] === -1 ? !expIncludeNA.checked : !(r[K.exp] >= lo && r[K.exp] <= hi))) return;
        if (dActive && (r._age === null ? !dateIncludeNA.checked : !(r._age >= dlo && r._age <= dhi))) return;
        if (optMode !== 'all' && (r[K.opt] === 1) !== (optMode === 'no')) return;
        if (springMode !== 'all' && (r[K.spring] === 1) !== (springMode === 'only')) return;
        if (lowOddsBtn.checked && r[K.low_odds] === 1) return;
        if (staleBtn && staleBtn.checked && (r._unseen || r._old)) return;
        pfCounts[r[K.platform]] = (pfCounts[r[K.platform]] || 0) + 1; pfTotal++;  // platform counts follow the other filters
        if (pf && r[K.platform] !== pf) return;
        shown++; any = true;
        if (ticked.length && !cats(r).some(function(k) { return ticked.indexOf(k) !== -1; })) return;
        if (anyHidden) { text(r); if (hidden[r._company] === true) return; }
        if (metro && !metroOk(r)) return;
        out.push(r);
      });
      if (any && sec.details && !sec.details.open) { sec.details.open = true; forcedOpen.push(sec.details); }
      if (sec.counter) sec.counter.el.textContent = sec.counter.label + '(' + out.length + ')';
      reset(sec.lazy, out);
    });
    if (pfMain) Array.prototype.forEach.call(pfMain.options, function(o) {
      o.textContent = (o.value || 'all platforms') + ' (' + (o.value ? pfCounts[o.value] || 0 : pfTotal) + ')';
    });
    countEl.textContent = (raw || expActive || dActive || optMode !== 'all' || springMode !== 'all' || lowOddsBtn.checked || pf) ? ('showing ' + shown + ' of ' + TOTAL) : '';
    try {
      localStorage.setItem('jobScoutFilter', box.value);
      localStorage.setItem('jobScoutExpMin', expMin.value);
      localStorage.setItem('jobScoutExpMax', expMax.value);
      localStorage.setItem('jobScoutExpIncludeNA', expIncludeNA.checked ? '1' : '0');
      localStorage.setItem('jobScoutDateMin', dateMin.value);
      localStorage.setItem('jobScoutDateMax', dateMax.value);
      localStorage.setItem('jobScoutDateNA', dateIncludeNA.checked ? '1' : '0');
      localStorage.setItem('jobScoutH1bMode', optMode);
      localStorage.setItem('jobScoutSpring', springMode);
      localStorage.setItem('jobScoutHideLowOdds', lowOddsBtn.checked ? '1' : '0');
      if (pfMain) localStorage.setItem('jobScoutPlatform', pfMain.value);
      if (staleBtn) localStorage.setItem('jobScoutHideStale', staleBtn.checked ? '1' : '0');
      if (sortBy) localStorage.setItem('jobScoutSortV2', sortBy.value);
      localStorage.setItem('jobScoutCategoryTicks', JSON.stringify(ticked));
      hideBoxes.forEach(function(h) { localStorage.setItem(h.key, h.box.checked ? '1' : '0'); });
      localStorage.setItem('jobScoutMetroOnly', metro ? '1' : '0');
    } catch (e) {}
  }

  try {
    var saved = localStorage.getItem('jobScoutFilter');
    if (saved) box.value = saved;
    var savedMin = localStorage.getItem('jobScoutExpMin');
    var savedMax = localStorage.getItem('jobScoutExpMax');
    var savedNA = localStorage.getItem('jobScoutExpIncludeNA');
    if (savedMin !== null) expMin.value = savedMin;
    if (savedMax !== null) expMax.value = savedMax;
    if (savedNA !== null) expIncludeNA.checked = savedNA === '1';
    var sdMin = localStorage.getItem('jobScoutDateMin');
    var sdMax = localStorage.getItem('jobScoutDateMax');
    var sdNA = localStorage.getItem('jobScoutDateNA');
    if (sdMin !== null) dateMin.value = sdMin;
    if (sdMax !== null) dateMax.value = sdMax;
    if (sdNA !== null) dateIncludeNA.checked = sdNA === '1';
    setOpt(localStorage.getItem('jobScoutH1bMode'));
    setSpring(localStorage.getItem('jobScoutSpring') || (localStorage.getItem('jobScoutHideSpring') === '1' ? 'hide' : 'all'));
    lowOddsBtn.checked = localStorage.getItem('jobScoutHideLowOdds') === '1';
    if (pfMain) pfMain.value = localStorage.getItem('jobScoutPlatform') || '';
    if (staleBtn) staleBtn.checked = localStorage.getItem('jobScoutHideStale') !== '0';  // on unless turned off
    if (sortBy && localStorage.getItem('jobScoutSortV2') === 'fit') sortBy.value = 'fit';
    var savedTicks = JSON.parse(localStorage.getItem('jobScoutCategoryTicks') || '[]');
    checkboxes.forEach(function(cb) { cb.checked = savedTicks.indexOf(cb.dataset.catKey) !== -1; });
    hideBoxes.forEach(function(h) { h.box.checked = localStorage.getItem(h.key) === '1'; });
    metroBox.checked = localStorage.getItem('jobScoutMetroOnly') === '1';
  } catch (e) {}

  var timer = null;
  function applyNow() { clearTimeout(timer); timer = null; apply(); }
  expReset.addEventListener('click', function() {
    box.value = '';
    expMin.value = '0';
    expMax.value = 'inf';
    expIncludeNA.checked = true;
    dateMin.value = '0';
    dateMax.value = 'inf';
    dateIncludeNA.checked = true;
    setOpt('all');
    setSpring('all');
    lowOddsBtn.checked = false;
    if (staleBtn) staleBtn.checked = true;  // back to the default
    if (pfMain) pfMain.value = '';
    checkboxes.forEach(function(cb) { cb.checked = false; });
    hideBoxes.forEach(function(h) { h.box.checked = false; });
    metroBox.checked = false;
    applyNow();
  });
  optBtn.addEventListener('change', function() { setOpt(optBtn.checked ? 'no' : 'all'); applyNow(); });
  springBtn.addEventListener('change', function() { setSpring(springBtn.checked ? 'only' : 'all'); applyNow(); });
  [lowOddsBtn, staleBtn, pfMain, expMin, expMax, expIncludeNA, dateMin, dateMax, dateIncludeNA, metroBox].concat(checkboxes, hideBoxes.map(function(h) { return h.box; }))
    .forEach(function(el) { if (el) el.addEventListener('change', applyNow); });
  searchBtn.addEventListener('click', applyNow);
  box.addEventListener('keydown', function(e) { if (e.key === 'Enter') { e.preventDefault(); applyNow(); } });
  // Live search once typing pauses; each pass is a scan of plain strings, not of DOM rows.
  box.addEventListener('input', function() { clearTimeout(timer); timer = setTimeout(applyNow, SEARCH_DEBOUNCE_MS); });
  if (sortBy) sortBy.addEventListener('change', function() { resort(); applyNow(); });
  resort();
  apply();
  // Warm the per-row text and categories in idle slices so the first search or chip click does not pay for it.
  var idle = window.requestIdleCallback || function(fn) { return setTimeout(fn, 50); };
  var warmSec = 0, warmRow = 0;
  idle(function warm() {
    var stop = Date.now() + 12;
    while (warmSec < SECS.length && Date.now() < stop) {
      var rows = SECS[warmSec].rows;
      for (var end = Math.min(warmRow + 200, rows.length); warmRow < end; warmRow++) cats(rows[warmRow]);
      if (warmRow >= rows.length) { warmSec++; warmRow = 0; }
    }
    if (warmSec < SECS.length) idle(warm);
  });

  // Sidecar sections (hosted page only): fetched on first open, appended in chunks like the main tables.
  function sidecar(id, intro, failMsg) {
    var d = document.getElementById(id);
    if (!d) return;
    var done = false;
    d.addEventListener('toggle', function() {
      if (!d.open || done) return;
      done = true;
      var slot = d.querySelector('.closed-slot');
      fetch(d.dataset.src).then(function(r) { if (!r.ok) throw new Error(r.status); return r.json(); }).then(function(j) {
        slot.innerHTML = (intro ? intro(j) : '') + '<table><thead>' + j.head + '</thead><tbody></tbody></table>';
        var rows = typeof j.rows === 'string' ? [j.rows] : j.rows;
        reset(lazyList(slot.querySelector('tbody'), function(h) { return h; }), rows);
      }).catch(function() {
        done = false;
        slot.textContent = failMsg;
      });
    });
  }
  sidecar('closedLazy', null, 'Closed rows load only from the hosted page (closed.json), not from a local file.');
  sidecar('filteredLazy', function(j) {
    return '<p style="font-size:0.85rem">Roles that pass the title include and location filters but a title exclude rule hides. Counts by rule: ' + j.summary + '</p>';
  }, 'Filtered rows load only from the hosted page (filtered.json), not from a local file.');
})();
</script>
<style>
.lazy-more { min-height: 1px; color: #666; font-size: 0.85rem; padding: 0 0 0.5rem; }
html { overflow-anchor: none; }  /* anchoring would hold a list's end in view while it grows and load it all */
</style>
"""


def _compact_script(data):
    script = (_COMPACT_SCRIPT
              .replace("__CATEGORIES__", json.dumps(_category_chips()))
              .replace("__COMPANY__", json.dumps(HIDE_COMPANIES))
              .replace("__STALE_UNSEEN__", str(STALE_UNSEEN_DAYS)).replace("__STALE_POSTED__", str(STALE_POSTED_DAYS)))
    payload = json.dumps(data, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")  # cannot close the script tag
    return script.replace("__DATA__", payload, 1) + _copy_jd_script()


BULK_DATE_MIN_ROWS, BULK_DATE_SHARE = 30, 0.8  # a board dating most of its roles one day has refreshed them


def _mark_bulk_dates(q):
    """Copies of rows with such a shared date, marked estimated for the page; queue.json keeps the source's date."""
    days = {}
    for e in q:
        if e.get("posted") and e.get("state") in HANDSHAKE_OPEN and not e.get("closed_on") and not _is_lead(e):
            days.setdefault(e["company"], collections.Counter())[e["posted"][:10]] += 1
    bulk = {}
    for company, counts in days.items():
        day, n = counts.most_common(1)[0]
        if sum(counts.values()) >= BULK_DATE_MIN_ROWS and n >= BULK_DATE_SHARE * sum(counts.values()):
            bulk[company] = day
    return [{**e, "posted_source": "approx"} if bulk.get(e.get("company")) == (e.get("posted") or "")[:10] != "" else e for e in q]


def _first_seen_attr(e):
    """A repost carries the date the role first appeared, shown in brackets after the posting age."""
    seen = min((d[:10] for d in (e.get("lineage_first_seen"), e.get("first_seen")) if d), default="")
    if not (e.get("reposted_on") and seen and seen < (e.get("posted") or "")[:10]):
        return ""
    return f' data-orig="{html.escape(seen[5:])}"'


def _compact_html(row):
    """Row markup with the repeated fragments swapped for one control character each (invalid in HTML text anyway)."""
    row = _CONTROL_CHARS_RE.sub("", row)
    for frag, tok in zip(ROW_FRAGMENTS, _FRAGMENT_TOKENS):
        row = row.replace(frag, tok)
    # html.escape leaves no raw quote in text or values, so with no ' present every " is a delimiter; ' needs no JSON escape
    return row if "'" in row else row.replace('"', "'")


def write_queue_html(q, path, updated_at=None, closed_json=None, filtered_json=None, search_links=False, compact=False):
    """Static page, no server: q is already sorted newest-posted-first by cmd_queue. Each row is a
    plain <a> to the live posting so double-clicking the file and clicking a link is the whole workflow.
    "new" postings get their own table up top; every other open state (shortlisted, applied, ...)
    collapses into a <details> section; closed/removed entries (any state) go in one final section so
    a growing history doesn't bury what's actionable today.
    compact=True (the hosted page) ships rows as JSON and renders only the matching rows near the viewport; the
    default keeps every row in the markup for callers that read the rows from the HTML (the Resume dedup page)."""
    q = _mark_bulk_dates([e for e in q if not hidden_handshake(e)])
    low_odds = load_low_odds()
    ats_by_company = {c["name"]: c.get("ats") for c in load_json(HOME / "config.json", {}).get("companies", [])}

    def is_spring(e):
        return bool(_SPRING_2027_RE.search(e.get("role") or "") or is_off_cycle_internship(e.get("role")))

    def row_html(e):
        posted = e.get("posted") or ""
        closed = bool(e.get("closed_on"))
        low = low_odds_entry(e.get("company"), low_odds)
        # No relative label ("today", "seen MM-DD") is baked in here: this is a static page with
        # no server, generated once per scheduled run, so any relative-to-now text written at
        # generation time goes stale the moment the viewer's clock moves past that instant (e.g.
        # a posting stays labeled "today" forever if viewed the next day off a page that hasn't
        # regenerated). The raw ISO date (or the id-only fallbacks below) goes in data-posted /
        # data-first-seen instead, and the script at the bottom recomputes the relative label and
        # the "posted today" highlight against the viewer's own current date on every page load.
        kw = ", ".join(e["kw_hits"]) if e["kw_hits"] else "—"
        exp_years = e.get("experience")
        exp_label = f"{exp_years}+ years" if isinstance(exp_years, int) else "N/A"
        exp_evidence = html.escape(e.get("experience_evidence") or "")
        salary = e.get("salary") or "Unclear"
        salary_evidence = html.escape(e.get("salary_evidence") or "")
        salary_label = salary if salary != "Unclear" else "N/A"
        role = html.escape(e["role"])
        if e.get("repost_count"):
            role += f' <span class="repost" title="repost of {html.escape(e.get("repost_of") or "?")}">repost x{e["repost_count"]}</span>'
        if e.get("source") == "job-scout" and e.get("description_status") == "failed" and not closed:
            role += f' <span class="nojd" title="{html.escape(NO_JD_TITLE)}">JD not read</span>'
        if e.get("sponsorship_status") == "OPT Only":
            _ev = html.escape(e.get("sponsorship_evidence") or "")
            role = f'<span class="optbadge" title="{_ev}">No H1B</span>' + role
        if e.get("sponsorship_status") == "Unclear" and POLICY_TAG in (e.get("sponsorship_evidence") or "")[:200]:
            role = f'<span class="polexc" title="{html.escape(e["sponsorship_evidence"])}">H1B group exception</span>' + role
        if low:
            role = f'<span class="lowodds" title="{html.escape(low_odds_title(low))}">Low odds</span>' + role
        opens = ""  # the href stays the row's identity for the page scripts; a click opens the employer's posting
        if _from_handshake(e):
            hs_url, hs_kind = handshake_target(e)
            opens = (f' data-open="{html.escape(hs_url)}" title="opens the {hs_kind}"'
                     ' onclick="window.open(this.dataset.open,\'_blank\',\'noopener\');return false"')
        role_cell = (f'<a href="{html.escape(e["link"])}" target="_blank" rel="noopener"{opens}>{role}</a>'
                     if not closed else role)
        if e.get("career_link") and not closed:  # after the role link: page scripts read the first anchor
            role_cell += (f' <a class="career" href="{html.escape(e["career_link"])}" target="_blank" rel="noopener"'
                          f' title="the same posting on the employer\'s own career site">career site</a>')
        if _from_handshake(e) and not closed:  # the title opens the employer's side (handshake_target); Handshake last
            role_cell += f' <span class="hs-kind">{hs_kind}</span>'
            if hs_kind == "company site":
                q = urllib.parse.quote_plus(f'{e.get("company", "")} careers {e.get("role", "")}'.strip())
                role_cell += (f' <a class="career" href="https://duckduckgo.com/?q={q}" target="_blank" rel="noopener"'
                              f' title="web search for this role on the employer\'s careers page">search</a>')
            role_cell += (f' <a class="career" href="{html.escape(e["link"])}" target="_blank" rel="noopener"'
                          f' title="the same job on Handshake (needs a Handshake login that can see it)">Handshake</a>')
        row_title = ""
        if closed:
            row_title = (f' title="closed {html.escape(e["closed_on"])} ({html.escape(e.get("closed_reason") or "")}); '
                         f'last live {html.escape(e.get("last_seen_live") or "unknown")}"')
        state_cell = f'<td>{html.escape(e["state"])}</td>' if closed else ""
        exp_data = f' data-exp="{exp_years}"' if isinstance(exp_years, int) else ' data-exp="-1"'
        first_seen = e.get("first_seen") or ""
        opt_data = ' data-opt="1"' if e.get("sponsorship_status") == "OPT Only" else ""
        if e.get("sponsorship_status") == "Blocked":
            opt_data += ' data-spons="Blocked"'  # the dedup page tags these rows now that the column is gone
        if is_spring(e):
            opt_data += ' data-spring="1"'
        if low:
            opt_data += ' data-lowodds="1"'
        if _from_handshake(e):
            opt_data += ' data-hs="1"'
        opt_data += f' data-pf="{platform_of(e, ats_by_company)}"'
        row_class = e["state"] + (" closed" if closed else "")
        if e.get("posted_source") == "approx":
            posted_title = POSTED_TITLES["approx"]
        elif posted and e.get("posted_source") == "exact":
            posted_title = POSTED_TITLES["exact"]
        elif floor_date(e):
            posted_title = POSTED_TITLES["floor"]
        else:
            posted_title = POSTED_TITLES["none"]
        return (
            f'<tr class="{row_class}"{row_title}{exp_data} data-jid="{html.escape(e["id"])}"'
            f' data-jdkey="{hashlib.sha1(e["id"].encode("utf-8")).hexdigest()[:20]}"'
            f' data-posted="{html.escape(posted)}" data-first-seen="{html.escape(first_seen)}"'
            f' data-floor="{floor_date(e)}"'
            f' data-posted-source="{html.escape(e.get("posted_source") or "")}"{opt_data}>'
            f'<td class="posted" title="{html.escape(posted_title)}"{_first_seen_attr(e)}>{html.escape(posted_label(e))}</td>'
            f'<td>{html.escape(e["company"])}</td>'
            f'<td>{role_cell}</td>'
            f'{"" if closed else ACTIONS_TD}'
            f'<td>{html.escape(e["location"])}</td>'
            f'<td title="{exp_evidence}">{html.escape(exp_label)}</td>'
            f'<td title="{salary_evidence}" class="salary">{html.escape(salary_label)}</td>'
            f'<td class="kw">{html.escape(kw)}</td>'
            f'{state_cell}'
            f'</tr>'
        )

    head = ("<tr><th>Posted</th><th>Company</th><th>Role</th><th>Actions</th><th>Location</th>"
            "<th>Experience</th><th>Salary</th><th>Keywords</th></tr>")
    closed_head = head.replace("<th>Actions</th>", "").replace("</tr>", "<th>State</th></tr>")

    open_q = [e for e in q if not e.get("closed_on")]
    closed_q = [e for e in q if e.get("closed_on")]
    new_rows = [e for e in open_q if e["state"] in ("new", "opt_only")]  # OPT-only roles sit in the open list, filterable via the OPT only button
    by_state = {}
    for e in open_q:
        if e["state"] not in ("new", "opt_only"):
            by_state.setdefault(e["state"], []).append(e)
    ordered_states = [s for s in _SECONDARY_STATE_ORDER if s in by_state] + \
                      [s for s in by_state if s not in _SECONDARY_STATE_ORDER]

    def tbody(sec, rows, sep=""):
        # compact: an empty body the page script fills from the row data
        return f'<tbody data-sec="{html.escape(sec)}"></tbody>' if compact else f'<tbody>{sep}{"".join(row_html(e) for e in rows)}{sep}</tbody>'

    def row_data(e):
        exp_years = e.get("experience")
        cells = row_html(e).split(">", 1)[1]  # the <tr> tag is rebuilt in the browser from the fields below
        r = {ROW_KEYS["html"]: _compact_html(cells), ROW_KEYS["state"]: e["state"], ROW_KEYS["jid"]: e["id"],
             ROW_KEYS["jdkey"]: hashlib.sha1(e["id"].encode("utf-8")).hexdigest()[:20],
             ROW_KEYS["exp"]: exp_years if isinstance(exp_years, int) else -1, ROW_KEYS["platform"]: platform_of(e, ats_by_company)}
        optional = {"posted": e.get("posted") or "", "floor": floor_date(e), "first_seen": e.get("first_seen") or "",
                    "posted_source": e.get("posted_source") or "",
                    "opt": int(e.get("sponsorship_status") == "OPT Only"), "spons": int(e.get("sponsorship_status") == "Blocked"),
                    "spring": int(is_spring(e)), "low_odds": int(bool(low_odds_entry(e.get("company"), low_odds))),
                    "handshake": int(_from_handshake(e)), "fit": fit_score(e, low_odds),
                    "last_seen": (e.get("last_seen_live") or "")[:10] if e.get("source") == "job-scout" else ""}
        r.update({ROW_KEYS[k]: v for k, v in optional.items() if v})  # falsy fields left out to keep the data small
        return r

    sections = "".join(
        f'<details><summary>{html.escape(_STATE_LABELS.get(state, state))} ({len(by_state[state])})</summary>'
        f'<table><thead>{head}</thead>{tbody(state, by_state[state])}</table>'
        f'</details>'
        for state in ordered_states
    )
    if filtered_json:
        sections += _filtered_section(filtered_json, rows_as_list=compact)
    static_rows = {}  # compact: unfiltered sections (closed rows) rendered in chunks as they scroll into view
    if closed_q and closed_json:
        # Closed rows are a third of the page; ship them in a sidecar file fetched on first open (hosted https only).
        Path(closed_json).write_text(json.dumps({"head": closed_head, "rows": [row_html(e) for e in closed_q]}, separators=(",", ":")), encoding="utf-8")
        sections += (
            f'<details id="closedLazy" data-src="{html.escape(Path(closed_json).name)}"><summary>closed / removed ({len(closed_q)})</summary>'
            f'<div class="closed-slot">Loading closed rows...</div></details>'
        )
    elif closed_q and compact:
        static_rows["closed"] = [_compact_html(row_html(e)) for e in closed_q]
        sections += (
            f'<details><summary>closed / removed ({len(closed_q)})</summary>'
            f'<table><thead>{closed_head}</thead><tbody data-static="closed"></tbody></table>'
            f'</details>'
        )
    elif closed_q:
        sections += (
            f'<details><summary>closed / removed ({len(closed_q)})</summary>'
            f'<table><thead>{closed_head}</thead><tbody>{"".join(row_html(e) for e in closed_q)}</tbody></table>'
            f'</details>'
        )

    updated_label = updated_at.strftime("%Y-%m-%d %H:%M %Z") if updated_at else "unknown"
    updated_iso = updated_at.isoformat(timespec="seconds") if updated_at else ""
    workday_notice_html = (f'<div id="workday-notice" style="background:#fff4e5;color:#663c00;border:1px solid #ffb74d;'
                           f'padding:10px 14px;border-radius:6px;margin:8px 0">{html.escape(WORKDAY_NOTICE)}</div>' if WORKDAY_NOTICE else "")
    # Employers the scout cannot poll yet, from data/unsupported.json; empty file means no dropdown
    uns = [c for c in load_json(HOME / "unsupported.json", {}).get("companies", []) if c.get("name")]
    unsupported_html = ""
    if uns:
        # The full list, with a careers link per employer, search and filters, is its own page (not_covered_page.py)
        unsupported_html = (f'<a id="unsupported" href="not_covered.html" target="_blank" rel="noopener" '
                            f'title="Employers this scout cannot read yet, with a careers link for each">'
                            f'Not covered ({len(uns):,})</a>')

    page = f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Jobs Tracker</title>
<style>
body {{ font-family: system-ui, sans-serif; margin: 2rem; background: #fafafa; color: #111; }}
h1 {{ font-size: 1.2rem; }}
.meta {{ color: #666; font-size: 0.85rem; margin-top: -0.5rem; margin-bottom: 1rem; }}
table {{ border-collapse: collapse; width: 100%; margin-bottom: 1rem; }}
th, td {{ padding: 6px 10px; border-bottom: 1px solid #ddd; text-align: left; font-size: 0.9rem; }}
th {{ position: sticky; top: 0; background: #fafafa; }}
tr.today {{ background: #eaffea; font-weight: 600; }}
tr.closed {{ color: #999; }}
tr.closed a, tr.closed {{ text-decoration: line-through; }}
td.posted {{ white-space: nowrap; }}
td.posted[data-orig]::after {{ content: " (first seen " attr(data-orig) ")"; color: #6b7280; font-size: 0.8rem; }}
.approx-marker {{ font-weight: 700; color: #b45309; }}
td.kw {{ color: #555; font-size: 0.85rem; }}
td.salary {{ white-space: nowrap; }}
span.hs-kind {{ color: #888; font-size: 0.75rem; }}
span.repost {{ color: #b45309; font-weight: 600; font-size: 0.8rem; text-decoration: none; }}
span.nojd, span.stale {{ color: #6b7280; font-weight: 600; font-size: 0.8rem; }}
span.stale {{ margin-right: 4px; }}
details {{ margin-bottom: 0.5rem; }}
summary {{ cursor: pointer; font-weight: 600; padding: 4px 0; }}
#filterBar {{ position: sticky; top: 0; background: #fafafa; padding: 0.6rem 0; margin-bottom: 0.5rem; z-index: 1; border-bottom: 1px solid #e3e3e3; display: flex; flex-direction: column; gap: 8px; }}
#filterBox {{ width: 100%; max-width: 520px; padding: 8px 10px; font-size: 1rem; box-sizing: border-box; }}
#expReset {{ padding: 5px 14px; font-size: 0.9rem; cursor: pointer; border: 1px solid #999; border-radius: 999px; background: #fff; }}
#optOnlyLbl {{ color: #8a5a00; border-color: #cc9a2e; }}
#optOnlyLbl:has(input:checked) {{ background: #f6e3b4; border-color: #b8801a; }}
#springLbl {{ color: #1f5f8b; border-color: #5b9bc8; }}
#springLbl:has(input:checked) {{ background: #cfe4f3; border-color: #2f77ad; }}
#lowOddsLbl {{ color: #92400e; border-color: #f59e0b; }}
#lowOddsLbl:has(input:checked) {{ background: #fde9c4; border-color: #d97706; }}
.lowodds {{ font-size: 0.7rem; color: #3b2600; background: #f59e0b; border-radius: 4px; padding: 1px 5px; margin-right: 5px; font-weight: 600; letter-spacing: 0.02em; white-space: nowrap; }}
.polexc {{ font-size: 0.7rem; color: #fff; background: #15803d; border-radius: 4px; padding: 1px 5px; margin-right: 5px; font-weight: 600; letter-spacing: 0.02em; white-space: nowrap; }}
.optbadge {{ font-size: 0.7rem; color: #fff; background: #c0392b; border-radius: 4px; padding: 1px 5px; margin-right: 5px; font-weight: 600; letter-spacing: 0.02em; white-space: nowrap; }}
#expReset {{ margin-left: auto; color: #555; }}
.fb-row {{ display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }}
.fb-row .lbl {{ font-size: 0.72rem; font-weight: 700; letter-spacing: 0.05em; text-transform: uppercase; color: #666; min-width: 7.5rem; }}
.fb-row .lbl.sep {{ margin-left: 18px; min-width: 0; }}
.fb-row .to {{ color: #888; font-size: 0.85rem; }}
.fb-row select {{ padding: 4px 6px; font-size: 0.9rem; }}
label.chip {{ display: inline-flex; align-items: center; gap: 5px; padding: 3px 10px; border: 1px solid #ccc; border-radius: 999px; background: #fff; font-size: 0.85rem; cursor: pointer; white-space: nowrap; }}
label.chip:has(input:checked) {{ background: #e6f0fb; border-color: #6aa5e0; }}
#filterSearchBtn {{ padding: 8px 14px; font-size: 1rem; cursor: pointer; }}
#filterCount {{ color: #666; font-size: 0.85rem; margin-left: 8px; }}
tr.hidden-by-filter {{ display: none; }}
.exp-filter {{ margin-top: 6px; font-size: 0.85rem; color: #333; }}
.exp-filter select {{ padding: 3px 6px; font-size: 0.85rem; margin: 0 4px; }}
#unsupported {{ margin: 0 0 0 auto; order: 98; padding: 5px 14px; font-size: 0.9rem; border: 1px solid #999; border-radius: 999px; background: #fff; color: #555; text-decoration: none; }}
#unsupported:hover {{ background: #f1f1f1; }}
#expReset {{ order: 99; }}
html {{ scroll-padding-block-start: 9rem; color-scheme: light; }}
#filterBar {{ border: 1px solid #e3e3e3; border-radius: 10px; padding: 0.7rem 0.9rem; box-shadow: 0 1px 2px #0000000d; }}
.fb-actions {{ margin-inline-start: auto; display: flex; flex-wrap: wrap; align-items: center; gap: 6px 8px; }}
.fb-actions #rebuildRow {{ margin-left: 0 !important; order: 0 !important; }}
#filterCount {{ font-variant-numeric: tabular-nums; color: #555; }}
#filterBar button, #filterBar select, #filterBar label.chip {{ touch-action: manipulation; }}
#filterBar :is(button, select, input[type=search]):focus-visible, #filterBar label.chip:has(input:focus-visible), #filterBar a:focus-visible {{ outline: 2px solid #2563eb; outline-offset: 2px; }}
#filterBar button:active, #filterBar label.chip:active {{ transform: translateY(1px); }}
@media (hover: hover) and (pointer: fine) {{
  #filterBar button:hover, #filterBar label.chip:hover {{ border-color: #6aa5e0; background: #f3f8fe; }}
}}
.fb-row + .fb-row {{ padding-block-start: 8px; border-block-start: 1px solid #f0f0f0; }}
#filterBox {{ flex: 1 1 18rem; min-inline-size: 12rem; max-inline-size: 38rem; text-overflow: ellipsis; }}
</style></head>
<body>
<h1>Job Scout Queue - {len(open_q)} open, {len(closed_q)} closed</h1>
<p class="meta">Data last updated {updated_label} &middot; <span class="approx-marker">~</span> before a Posted date means approximate (the site gives only a relative age or an update date) - hover any date for details</p>
<div id="stale-banner" hidden style="background:#b00020;color:#fff;padding:10px 14px;border-radius:6px;margin:8px 0;font-weight:600"></div>
{workday_notice_html}
<script>
(function() {{
  var updated = new Date("{updated_iso}");
  var hours = (Date.now() - updated.getTime()) / 3600000;
  if (!isNaN(hours) && hours > {STALE_ALERT_HOURS}) {{
    var b = document.getElementById("stale-banner");
    b.textContent = "Scout has not updated for " + Math.floor(hours) + " hours (last run " + "{updated_label}" + "). Press Ctrl+F5 first (this may be a cached copy); if it persists the workflow may be stuck, check GitHub Actions.";
    b.hidden = false;
  }}
}})();
</script>
<div id="filterBar">
<div class="fb-row">
<input type="search" id="filterBox" placeholder="Filter: comma = OR, space = AND; &quot;ey&quot; = whole word; company:ey, title:risk, loc:&quot;new york&quot; = that column only…" autocomplete="off" spellcheck="false" name="q" aria-label="Filter roles">
<button type="button" id="filterSearchBtn">Search</button>
<span id="filterCount" role="status" aria-live="polite"></span>
<div class="fb-actions">
{unsupported_html}
<button type="button" id="expReset">Reset all filters</button>
</div>
</div>
<div class="fb-row" id="fbToggles">
<span class="lbl">Show</span>
<label class="chip" id="optOnlyLbl" title="Show only roles that refuse employer sponsorship but do not exclude OPT or STEM OPT"><input type="checkbox" id="optOnlyBtn"> No H1B only</label>
<label class="chip" id="springLbl" title="Filter Spring 2027 programs and spring, winter or off-cycle internships"><input type="checkbox" id="springBtn"> Spring only</label>
<label class="chip" id="lowOddsLbl" title="Hide roles at companies listed in data/low_odds.json"><input type="checkbox" id="lowOddsBtn"> Hide low odds</label>{STALE_CHIP_HTML if compact else ""}
</div>
<div class="fb-row">
<span class="lbl">Experience (years)</span>
<select id="expMin">
{''.join(f'<option value="{n}"{" selected" if n == 0 else ""}>{n}</option>' for n in range(16))}
</select>
<span class="to">to</span>
<select id="expMax">
{''.join(f'<option value="{n}">{n}</option>' for n in range(16))}
<option value="inf" selected>15+</option>
</select>
<label class="chip" title="Keep roles with no years-of-experience found"><input type="checkbox" id="expIncludeNA" checked> include N/A</label>
<span class="lbl sep">Posted (days ago)</span>
<select id="dateMin">
{''.join(f'<option value="{n}"{" selected" if n == 0 else ""}>{n}</option>' for n in DATE_FILTER_DAYS)}
</select>
<span class="to">to</span>
<select id="dateMax">
{''.join(f'<option value="{n}">{n}</option>' for n in DATE_FILTER_DAYS)}
<option value="inf" selected>any</option>
</select>
<label class="chip" title="Keep roles with no posting date"><input type="checkbox" id="dateIncludeNA" checked> include undated</label>
{SORT_SELECT_HTML if compact else ""}<span id="pfMainBox"><span class="lbl sep">Platform</span><select id="pfMain"><option value="">all platforms</option>{''.join(f'<option value="{g}">{g}</option>' for g in PF_ORDER)}</select></span>
</div>
</div>
<h2>New ({len(new_rows)})</h2>
<table id="q">
<thead>{head}</thead>
{tbody("new", new_rows, sep=chr(10))}
</table>
{sections}
"""
    if compact:
        data = {"keys": ROW_KEYS, "frags": dict(zip(_FRAGMENT_TOKENS, ROW_FRAGMENTS)), "static": static_rows,
                "sections": {"new": [row_data(e) for e in new_rows], **{st: [row_data(e) for e in by_state[st]] for st in ordered_states}}}
        page += _compact_script(data)
    else:
        page += f"""<script>
(function() {{
  // Client-side filter, no server: comma-separated groups are OR'd, terms within a group
  // are AND'd (e.g. "python, sql bloomberg" = python OR (sql AND bloomberg)). Lets one shared
  // page/URL serve different people with different interests - each viewer just types their own
  // terms; nothing is sent anywhere and nothing is saved except this browser's own last search.
  // The text box only re-filters on Search-click/Enter, not per keystroke - with several thousand
  // rows, re-scanning tr.textContent on every character typed was visibly laggy. The exp/N-A
  // controls stay live since a dropdown change is a single cheap event, not one per keystroke.
  var box = document.getElementById('filterBox');
  var searchBtn = document.getElementById('filterSearchBtn');
  var countEl = document.getElementById('filterCount');
  var expMin = document.getElementById('expMin');
  var expMax = document.getElementById('expMax');
  var expIncludeNA = document.getElementById('expIncludeNA');
  var expReset = document.getElementById('expReset');
  var dateMin = document.getElementById('dateMin');
  var dateMax = document.getElementById('dateMax');
  var dateIncludeNA = document.getElementById('dateIncludeNA');
  var optBtn = document.getElementById('optOnlyBtn');  // checkbox: show only rows with the OPT Only (no H1B) flag
  var optMode = 'all';
  var springBtn = document.getElementById('springBtn');  // checkbox: show only Spring 2027 rows
  var springMode = 'all';
  var lowOddsBtn = document.getElementById('lowOddsBtn');  // checkbox: hide rows at low-odds companies
  var pfMain = document.getElementById('pfMain');  // null on the local dedup page, which has its own platform filter
  var rows = Array.prototype.slice.call(document.querySelectorAll('table tbody tr'));
  var forcedOpen = [];
  function setOpt(mode) {{ optMode = mode === 'no' ? 'no' : 'all'; optBtn.checked = optMode === 'no'; }}
  function setSpring(mode) {{ springMode = mode === 'only' ? 'only' : 'all'; springBtn.checked = springMode === 'only'; }}

  function ageDays(tr) {{
    var iso = tr.getAttribute('data-posted') || tr.getAttribute('data-floor') || tr.getAttribute('data-first-seen');
    if (!iso) return null;
    var now = new Date(), t0 = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    return Math.round((t0 - new Date(iso + 'T00:00:00')) / 86400000);
  }}
  function dateActive() {{ return dateMin.value !== '0' || (dateMax.value !== 'inf' && !window.__dateIgnoreMax); }}
  function dateOk(tr) {{
    if (!dateActive()) return true;
    var a = ageDays(tr);
    if (a === null) return dateIncludeNA.checked;
    var lo = parseInt(dateMin.value, 10);
    var hi = (dateMax.value === 'inf' || window.__dateIgnoreMax) ? Infinity : parseInt(dateMax.value, 10);
    return a >= lo && a <= hi;
  }}

  // Term syntax: plain word = substring anywhere in the row (3 chars or fewer = whole word, so ey no longer hits money); "ey" (quotes) = whole word or phrase anywhere;
  // company:ey / title:risk / loc:"new york" = whole word in that column only; a trailing * allows a prefix (title:treas*).
  var FIELD_ALIAS = {{company: 'company', title: 'role', role: 'role', loc: 'location', location: 'location'}};
  function parseTerms(g) {{
    var out = [], re = /(?:([a-z]+):)?(?:"([^"]*)"|(\\S+))/g, m;
    while ((m = re.exec(g)) !== null) {{
      var field = m[1] && FIELD_ALIAS[m[1]] ? FIELD_ALIAS[m[1]] : null;
      var body = m[2] !== undefined ? m[2] : m[3];
      var word = (m[1] && !field ? m[1] + ':' + body : body).trim();
      var prefix = word.charAt(word.length - 1) === '*';
      if (prefix) word = word.slice(0, -1);
      if (!word) continue;
      var rx = null;
      if (field || m[2] !== undefined || word.length <= 3) {{
        rx = new RegExp('(^|[^a-z0-9])' + word.replace(/[.*+?^$(){{}}|[\\]\\\\]/g, '\\\\$&') + (prefix ? '' : '([^a-z0-9]|$)'));
      }}
      out.push({{word: word, field: field, rx: rx}});
    }}
    return out;
  }}
  var COLS = null;
  function colIndex(name) {{
    if (!COLS) {{
      COLS = {{}};
      Array.prototype.forEach.call(document.querySelectorAll('table thead th'), function(h, i) {{ COLS[h.textContent.trim().toLowerCase()] = i; }});
    }}
    return COLS[name];
  }}
  function termOk(tr, text, t) {{
    if (t.field) {{
      var i = colIndex(t.field), c = i === undefined ? null : tr.cells[i];
      return !!c && t.rx.test(c.textContent.toLowerCase());
    }}
    if (!t.rx) return text.indexOf(t.word) !== -1;
    return Array.prototype.some.call(tr.cells, function(c) {{ return t.rx.test(c.textContent.toLowerCase()); }});
  }}

  function apply() {{
    var raw = box.value.trim().toLowerCase();
    var lo = parseInt(expMin.value, 10);
    var hi = expMax.value === 'inf' ? Infinity : parseInt(expMax.value, 10);
    forcedOpen.forEach(function(d) {{ d.removeAttribute('open'); }});
    forcedOpen = [];
    var groups = raw ? raw.split(',').map(function(g) {{ return parseTerms(g); }})
                          .filter(function(g) {{ return g.length; }}) : null;
    var expActive = !(lo === 0 && hi === Infinity);
    var shown = 0;
    var pf = pfMain ? pfMain.value : '', pfCounts = {{}}, pfTotal = 0;
    rows.forEach(function(tr) {{
      var textMatch = true;
      if (groups) {{
        var text = tr.textContent.toLowerCase();
        textMatch = groups.some(function(terms) {{ return terms.every(function(t) {{ return termOk(tr, text, t); }}); }});
      }}
      var expMatch = true;
      if (expActive) {{
        var rank = parseInt(tr.getAttribute('data-exp'), 10);
        // -1 means "no years-of-experience language found" - never silently drop those from a
        // numeric range filter (they didn't fail the check, they just have nothing to check).
        expMatch = rank === -1 ? expIncludeNA.checked : (rank >= lo && rank <= hi);
      }}
      var match = textMatch && expMatch && dateOk(tr) && (optMode === 'all' || ((tr.getAttribute('data-opt') === '1') === (optMode === 'no'))) && (springMode === 'all' || ((tr.getAttribute('data-spring') === '1') === (springMode === 'only'))) && !(lowOddsBtn.checked && tr.getAttribute('data-lowodds') === '1');
      if (match) {{ var g = tr.getAttribute('data-pf'); pfCounts[g] = (pfCounts[g] || 0) + 1; pfTotal++; }}
      if (pf && tr.getAttribute('data-pf') !== pf) match = false;
      tr.classList.toggle('hidden-by-filter', !match);
      if (match) {{
        shown++;
        var details = tr.closest('details');
        if (details && !details.open) {{ details.open = true; forcedOpen.push(details); }}
      }}
    }});
    if (pfMain) Array.prototype.forEach.call(pfMain.options, function(o) {{  // counts follow the other filters
      o.textContent = (o.value || 'all platforms') + ' (' + (o.value ? pfCounts[o.value] || 0 : pfTotal) + ')';
    }});
    countEl.textContent = (raw || expActive || dateActive() || optMode !== 'all' || springMode !== 'all' || lowOddsBtn.checked || pf) ? ('showing ' + shown + ' of ' + rows.length) : '';
    try {{
      localStorage.setItem('jobScoutFilter', box.value);
      localStorage.setItem('jobScoutExpMin', expMin.value);
      localStorage.setItem('jobScoutExpMax', expMax.value);
      localStorage.setItem('jobScoutExpIncludeNA', expIncludeNA.checked ? '1' : '0');
      localStorage.setItem('jobScoutDateMin', dateMin.value);
      localStorage.setItem('jobScoutDateMax', dateMax.value);
      localStorage.setItem('jobScoutDateNA', dateIncludeNA.checked ? '1' : '0');
      localStorage.setItem('jobScoutH1bMode', optMode);
      localStorage.setItem('jobScoutSpring', springMode);
      localStorage.setItem('jobScoutHideLowOdds', lowOddsBtn.checked ? '1' : '0');
      if (pfMain) localStorage.setItem('jobScoutPlatform', pfMain.value);
    }} catch (e) {{}}
  }}

  expReset.addEventListener('click', function() {{
    box.value = '';
    expMin.value = '0';
    expMax.value = 'inf';
    expIncludeNA.checked = true;
    dateMin.value = '0';
    dateMax.value = 'inf';
    dateIncludeNA.checked = true;
    setOpt('all');
    setSpring('all');
    lowOddsBtn.checked = false;
    if (pfMain) pfMain.value = '';
    apply();
  }});

  try {{
    var saved = localStorage.getItem('jobScoutFilter');
    if (saved) box.value = saved;
    var savedMin = localStorage.getItem('jobScoutExpMin');
    var savedMax = localStorage.getItem('jobScoutExpMax');
    var savedNA = localStorage.getItem('jobScoutExpIncludeNA');
    if (savedMin !== null) expMin.value = savedMin;
    if (savedMax !== null) expMax.value = savedMax;
    if (savedNA !== null) expIncludeNA.checked = savedNA === '1';
    var sdMin = localStorage.getItem('jobScoutDateMin');
    var sdMax = localStorage.getItem('jobScoutDateMax');
    var sdNA = localStorage.getItem('jobScoutDateNA');
    if (sdMin !== null) dateMin.value = sdMin;
    if (sdMax !== null) dateMax.value = sdMax;
    if (sdNA !== null) dateIncludeNA.checked = sdNA === '1';
    setOpt(localStorage.getItem('jobScoutH1bMode'));
    setSpring(localStorage.getItem('jobScoutSpring') || (localStorage.getItem('jobScoutHideSpring') === '1' ? 'hide' : 'all'));
    lowOddsBtn.checked = localStorage.getItem('jobScoutHideLowOdds') === '1';
    if (pfMain) pfMain.value = localStorage.getItem('jobScoutPlatform') || '';
  }} catch (e) {{}}
  optBtn.addEventListener('change', function() {{ setOpt(optBtn.checked ? 'no' : 'all'); apply(); }});
  springBtn.addEventListener('change', function() {{ setSpring(springBtn.checked ? 'only' : 'all'); apply(); }});
  lowOddsBtn.addEventListener('change', apply);
  if (pfMain) pfMain.addEventListener('change', apply);
  searchBtn.addEventListener('click', apply);
  box.addEventListener('keydown', function(e) {{ if (e.key === 'Enter') {{ e.preventDefault(); apply(); }} }});
  expMin.addEventListener('change', apply);
  expMax.addEventListener('change', apply);
  expIncludeNA.addEventListener('change', apply);
  dateMin.addEventListener('change', apply);
  dateMax.addEventListener('change', apply);
  dateIncludeNA.addEventListener('change', apply);
  apply();
}})();
(function() {{
  // Recomputes "today"/"N days ago"/"seen MM-DD" against the viewer's own current date, every
  // page load - the server only ever writes the raw ISO date into data-posted/data-first-seen,
  // never a relative label, so this never goes stale even if the page itself wasn't regenerated
  // since yesterday.
  function daysAgo(iso) {{
    var d = new Date(iso + 'T00:00:00');
    var now = new Date();
    var todayLocal = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    return Math.round((todayLocal - d) / 86400000);
  }}
  document.querySelectorAll('tr[data-posted]').forEach(function(tr) {{
    var posted = tr.getAttribute('data-posted');
    var cell = tr.querySelector('td.posted');
    // "~" marks a date derived from Workday's relative day-count text rather than an exact
    // timestamp (see posted_label()/posted_source server-side) - carried through here so the
    // marker survives the dynamic relabel instead of only appearing on first render.
    var prefix = tr.getAttribute('data-posted-source') === 'approx' ? '~' : '';
    var label;
    if (posted && !isNaN(daysAgo(posted))) {{
      var n = daysAgo(posted);
      label = prefix + (n <= 0 ? 'today' : n === 1 ? 'yesterday' : n + 'd ago');
      tr.classList.toggle('today', n <= 0);
    }} else if (tr.getAttribute('data-floor')) {{
      label = '30+ days ago';
      tr.classList.remove('today');
    }} else {{
      var firstSeen = tr.getAttribute('data-first-seen');
      label = firstSeen ? 'seen ' + firstSeen.slice(5) : 'unknown';
      tr.classList.remove('today');
    }}
    if (cell) cell.textContent = label;
  }});
  // Row order is dynamic too, not just the label - re-sort each table body by the same date every
  // load (today, then yesterday, then further back; undated rows last) so the order self-corrects
  // exactly like the label does, instead of staying frozen at whatever order the last regeneration
  // computed it in.
  document.querySelectorAll('table tbody').forEach(function(tbody) {{
    var trs = Array.prototype.slice.call(tbody.children);
    trs.sort(function(a, b) {{
      var ka = a.getAttribute('data-posted') || a.getAttribute('data-floor') || a.getAttribute('data-first-seen') || '';
      if (ka && !a.getAttribute('data-posted') && !a.getAttribute('data-floor')) ka = new Date(Date.parse(ka) - 3 * 864e5).toISOString().slice(0, 10);
      if (ka) ka += a.getAttribute('data-posted') ? '1' : '0';
      var kb = b.getAttribute('data-posted') || b.getAttribute('data-floor') || b.getAttribute('data-first-seen') || '';
      if (kb && !b.getAttribute('data-posted') && !b.getAttribute('data-floor')) kb = new Date(Date.parse(kb) - 3 * 864e5).toISOString().slice(0, 10);
      if (kb) kb += b.getAttribute('data-posted') ? '1' : '0';
      if (ka === kb) return 0;
      if (!ka) return 1;
      if (!kb) return -1;
      return ka < kb ? 1 : -1;
    }});
    trs.forEach(function(tr) {{ tbody.appendChild(tr); }});
  }});
}})();
</script>
{_extra_script()}
<script>
(function() {{
  var d = document.getElementById('closedLazy');
  if (!d) return;
  var done = false;
  d.addEventListener('toggle', function() {{
    if (!d.open || done) return;
    done = true;
    var slot = d.querySelector('.closed-slot');
    fetch(d.dataset.src).then(function(r) {{ if (!r.ok) throw new Error(r.status); return r.json(); }}).then(function(j) {{
      slot.innerHTML = '<table><thead>' + j.head + '</thead><tbody>' + j.rows.join('') + '</tbody></table>';
    }}).catch(function() {{
      done = false;
      slot.textContent = 'Closed rows load only from the hosted page (closed.json), not from a local file.';
    }});
  }});
}})();
</script>
<script>
(function() {{
  var d = document.getElementById('filteredLazy');
  if (!d) return;
  var done = false;
  d.addEventListener('toggle', function() {{
    if (!d.open || done) return;
    done = true;
    var slot = d.querySelector('.closed-slot');
    fetch(d.dataset.src).then(function(r) {{ if (!r.ok) throw new Error(r.status); return r.json(); }}).then(function(j) {{
      slot.innerHTML = '<p style="font-size:0.85rem">Roles that pass the title include and location filters but a title exclude rule hides. Counts by rule: ' + j.summary + '</p><table><thead>' + j.head + '</thead><tbody>' + j.rows + '</tbody></table>';
    }}).catch(function() {{
      done = false;
      slot.textContent = 'Filtered rows load only from the hosted page (filtered.json), not from a local file.';
    }});
  }});
}})();
</script>
"""
    page += f"""<button type="button" id="blockedJump" title="Jump to the Blocked section (citizenship, clearance or STEM OPT excluded)" style="display:none;position:fixed;right:0;top:45%;z-index:50;background:#7b241c;color:#fff;border:0;border-radius:6px 0 0 6px;padding:8px 6px;font-size:0.75rem;font-weight:600;cursor:pointer;writing-mode:vertical-rl;letter-spacing:0.03em">Blocked &#9662;</button>
<script>
(function() {{
  var btn = document.getElementById('blockedJump');
  var sec = Array.prototype.filter.call(document.querySelectorAll('details'), function(d) {{
    var s = d.querySelector('summary');
    return s && /^Blocked/.test(s.textContent.trim());
  }})[0];
  if (!sec) return;  // no Blocked section on the page, so the button stays hidden
  btn.style.display = 'block';
  btn.addEventListener('click', function() {{
    sec.setAttribute('open', '');
    // instant on the compact page: a smooth scroll passes the New list's end and makes it grow under the jump
    sec.scrollIntoView({{block: 'start', behavior: document.getElementById('rowData') ? 'auto' : 'smooth'}});
  }});
}})();
</script>
</body></html>"""
    if search_links:
        head, tail = page.rsplit("</body>", 1)
        page = head + outreach_links.block() + "</body>" + tail
    Path(path).write_text(page, encoding="utf-8")


def cmd_mark(args):
    q = load_json(HOME / "queue.json", [])
    hit = [e for e in q if e["id"] == args.id]
    if not hit:
        sys.exit(f"no queue entry {args.id}")
    e = hit[0]
    if args.state == "closed":  # manual: for a dead link the scout's own liveness check missed
        e["closed_on"], e["closed_reason"] = date.today().isoformat(), "manual"
    elif args.state == "open":
        e["closed_on"], e["closed_reason"], e["miss_count"] = None, None, 0
    elif args.state in QUEUE_STATES:
        e["state"] = args.state
    else:
        sys.exit(f"state must be one of {QUEUE_STATES + ('closed', 'open')}")
    atomic_json.write(str(HOME / "queue.json"), q)
    print(f"{args.id} -> {args.state}")


FILTERED_ROW_CAP = 1500  # per company; the true count is kept beside the rows


def _filtered_rows(jobs, hits, filters):
    """Roles a title exclude rule hides although they pass the title include and location filters: the candidates
    worth a second look. Returns (rows, total)."""
    hit_ids = {j["id"] for j in hits}
    loc_only = {"title_include": [], "title_exclude": [], "locations_include": filters.get("locations_include", []),
                "locations_exclude": filters.get("locations_exclude", [])}
    rows, total = [], 0
    for j in jobs:
        if j["id"] in hit_ids:
            continue
        why = title_filter_reason(j, filters)
        if not why or not matches({"title": "x", "location": j.get("location", ""), "link": j.get("link", "")}, loc_only):
            continue
        total += 1
        if len(rows) < FILTERED_ROW_CAP:
            rows.append([j["id"], j["title"], j.get("location", ""), j.get("url") or j.get("link", ""), why[0], why[1]])
    return rows, total


def _write_filtered(fresh, unverified):
    """data/filtered.json: per company, the filtered-out rows. A company not cleanly fetched this run keeps its old rows."""
    path = HOME / "filtered.json"
    old = load_json(path, {}).get("companies", {})
    companies = {n: v for n, v in old.items() if n in unverified}
    companies.update({n: {"rows": r, "n": t} for n, (r, t) in fresh.items() if n not in unverified})
    atomic_json.write(str(path), {"updated": date.today().isoformat(), "companies": companies})


def run(args):
    cfg = load_json(HOME / "config.json", None)
    if cfg is None:
        sys.exit(f"No config at {HOME / 'config.json'}. Run: python job_scout.py --init")
    _load_title_terms(cfg)
    _load_rate_limits(cfg)
    filters = cfg.get("filters", {})
    keywords = cfg.get("keywords", [])
    state = seen_state.migrate(load_json(HOME / "state.json", {}))  # old raw lists become hashes here, no manual step
    queue = load_json(HOME / "queue.json", [])
    renames = apply_renames(cfg["companies"], state, queue)
    own_heading_links(queue)
    queued_ids = {e["id"] for e in queue}
    jd_texts = {}  # queue id -> description read this run
    counts = dict(companies=0, errors=0, matched=0, blocked=0, queued=0, alerted=0,
                  closed=0, reopened=0, reposts=0, pruned=0, rotation_skipped=0)
    # per-board title_also lists count as filters too: adding one recalls that board's roles it now matches
    title_also = {c["name"]: c["title_also"] for c in cfg["companies"] if c.get("title_also")}
    filters_sig = _filters_signature(dict(filters, _title_also=title_also) if title_also else filters)
    sig_file = load_json(HOME / "filters_sig.json", {})
    # boards already recalled under today's filters; the global sig needs a run with no errors at all, which has not
    # happened since 2026-10-24, so without this every run recalled (and re-described) the same roles again
    recalled_boards = {n: s for n, s in (sig_file.get("boards") or {}).items() if s == filters_sig}
    if not args.dry_run and not args.check and not getattr(args, "recall", False)             and (HOME / "filters_sig.json").exists()             and sig_file.get("sig") != filters_sig:
        args.recall = True  # filters changed since the last clean run: roles seen under the old filters may match now
        print(f"filters changed since the last clean run: recalling previously seen roles that match now"
              f" ({len(recalled_boards)} boards already done under these filters)")

    if args.from_fetched:
        fetched = load_fetched(args.from_fetched, cfg["companies"])
        if not args.dry_run:
            update_fetch_times(args.from_fetched)
            update_board_freshness(fetched, live=load_live(args.from_fetched))
            down = update_gateway_down(args.from_fetched, cfg["companies"])
            if down:
                print("gateway down this run: " + ", ".join(f"{k} ({v['failed']} of {v['of']} boards, since {v['since']})"
                                                         for k, v in down.items()))
    else:
        fetched, _ = fetch_all(cfg["companies"])

    # One shared pool for every description fetch across every company, not one pool per company -
    # several companies finishing their listing fetch around the same time and each spinning up
    # their own pool caused a brief concurrency spike that tripped Workday's rate limiting (429s).
    describe_pool = ThreadPoolExecutor(max_workers=8)
    filtered_fresh = {}  # company -> (rows, total) of roles a title exclude rule hid this run
    floods = []  # (company, n) for companies held back by the flood guard
    tombstones = {_renamed_id(i, renames) for i in _load_tombstones()} if getattr(args, "recall", False) else set()
    unverified = {c["name"] for c in cfg["companies"]}  # companies not cleanly and completely fetched this run: never prune their entries
    try:
        for c in cfg["companies"]:
            name = c["name"]
            jobs, complete, err = fetched[name]
            if err is None and complete and jobs:
                unverified.discard(name)
            if err == ROTATION_SKIP_ERROR:  # not this run's turn: close nothing, and not an error (errors block recall)
                counts["rotation_skipped"] += 1
                continue
            if err is not None:
                counts["errors"] += 1
                print(f"! {name} ({c['ats']}): {err}", file=sys.stderr)
                continue
            counts["companies"] += 1
            jobs = list({j["id"]: j for j in jobs}.values())  # a fetcher that repeats an id must not double-queue it
            hits = [j for j in jobs if matches(j, company_filters(c, filters))]
            if not args.check:
                hits += _rescue_multi_site(c, jobs, hits, filters)
            hits = [j for j in hits if company_title_ok(c, j["title"])]
            if args.check:
                warn = "  <- 0 jobs, check slug" if not jobs else ""
                trunc = "  [truncated - raise max_per_term or narrow search terms]" if not complete else ""
                print(f"ok {name}: {len(jobs)} jobs, {len(hits)} match{warn}{trunc}")
                continue

            if not args.dry_run:
                filtered_fresh[name] = _filtered_rows(jobs, hits, filters)
            seen = seen_state.SeenIds(state.get(name))
            first_run = name not in state
            fresh = [j for j in (hits if first_run else [j for j in hits if j["id"] not in seen])
                     if f"{name}:{j['id']}" not in queued_ids]
            descriptions = {}
            if fresh:
                futures = {describe_pool.submit(describe, c, j): j for j in fresh}
                for fut in as_completed(futures):
                    j = futures[fut]
                    try:
                        text, posted, posted_source = fut.result()
                        descriptions[j["id"]] = text
                        jd_texts[f"{name}:{j['id']}"] = text
                        if posted:  # refines/replaces the bulk listing's date with the detail page's exact one
                            j["posted"] = posted
                            j["posted_source"] = posted_source
                    except Exception as e:
                        print(f"! {name} description for {j['title']}: {e}", file=sys.stderr)
                        descriptions[j["id"]] = ""
                        j["desc_failed"] = True
            flood = (not first_run and len(fresh) > max(FLOOD_MIN, FLOOD_FRACTION * len(hits)))
            if flood:
                print(f"! {name}: {len(fresh)}/{len(hits)} matches are new at once (id or search-term change?), "
                      f"queueing silently with one summary alert", file=sys.stderr)
                floods.append((name, len(fresh)))
            _process_company(c, name, fresh, descriptions, first_run, jobs, complete, seen, state, queue, queued_ids,
                              keywords, cfg, args, counts, silent=flood)
            if getattr(args, "recall", False) and not first_run and name not in recalled_boards:
                whole = _recall_company(c, name, hits, seen, queued_ids, tombstones, describe_pool, queue, keywords, cfg, args, counts)
                if whole and complete:  # a capped recall or a partial listing comes back next run for the rest
                    recalled_boards[name] = filters_sig
            if not args.dry_run:
                _update_liveness(name, jobs, complete, queue, counts, c)
    finally:
        describe_pool.shutdown()
        if not args.dry_run:
            for e in queue:
                if e["id"] in jd_texts:
                    save_jd_text(e, jd_texts[e["id"]])

    if args.check:
        return
    _retry_pending_alerts(queue, cfg.get("notify", {}), counts, args.dry_run)
    _send_summaries(cfg.get("notify", {}), floods, counts, args.dry_run)
    if not args.dry_run:
        _apply_refreshed_dates()
        _reverify_recent_posted(queue, cfg)  # a real network pass - skip on --dry-run like everything else
        _retry_enrichment(queue, cfg, keywords)
        _fill_dates_from_id(queue, cfg)
        _drop_future_dates(queue)
        _heal_declaration_rows(queue)  # Federal Reserve "sponsorship ... if they sign a declaration of intent" (2026-12-19)
    _merge_handshake(queue, cfg, counts)  # after the boards, so a board row wins over a lead for the same role
    _merge_recruiter(queue, cfg, counts)
    _merge_hirebase(queue, cfg, counts)
    _merge_manual(queue, cfg, counts)
    _classify_ghosts(queue)  # queue-wide, so it must run after every company's entries exist
    _recheck_unclear_sponsorship(queue)  # silent and Allowed rows re-read once per sponsorship rules version
    _apply_sponsor_policies(queue)  # employer-wide sponsorship policies (data/sponsor_policies.json)
    if not args.dry_run:
        _close_unconfigured(queue, {c["name"] for c in cfg["companies"]}, counts)
        _prune_stale(queue, counts, unverified, configured={c["name"] for c in cfg["companies"]})
        _write_tombstones(counts.get("pruned_ids", []), "pruned")
        _drop_location_filtered(queue, cfg.get("filters", {}), counts)
        _drop_company_title_filtered(queue, cfg["companies"], counts)
        _drop_recall_filtered(queue, cfg.get("filters", {}), counts, cfg["companies"])
        _drop_title_filtered(queue, cfg.get("filters", {}), counts, cfg["companies"])
        counts["pwc_reclassified"] = sum(heal_pwc(e) for e in queue)
        HOME.mkdir(parents=True, exist_ok=True)
        # queue first: a crash between the writes must never leave a job marked seen without its queue row
        atomic_json.write(str(HOME / "queue.json"), queue)
        atomic_json.write(str(HOME / "state.json"), state)
        _write_filtered(filtered_fresh, unverified)
        # global sig only after a clean, uncapped recall of every board; each board read cleanly is recorded on its own
        configured = {c["name"] for c in cfg["companies"]}
        all_done = configured <= set(recalled_boards)
        if getattr(args, "recall", False) and ((counts["errors"] == 0 and not counts["rotation_skipped"]
                                                and counts.get("recalled", 0) < RECALL_MAX) or all_done):
            atomic_json.write(str(HOME / "filters_sig.json"), dict(sig=filters_sig, on=date.today().isoformat()))
        elif getattr(args, "recall", False):
            atomic_json.write(str(HOME / "filters_sig.json"), dict(sig_file, boards={n: s for n, s in recalled_boards.items() if n in configured}))
        cleaned = {k: counts.get(k, 0) for k in ("location_dropped", "company_title_dropped", "recall_dropped", "title_dropped", "pruned")}
        if any(cleaned.values()) or counts.get("recalled"):
            kept = sum(1 for e in queue if e.get("origin") == "recall" and e.get("first_seen") == date.today().isoformat())
            print(f"queue cleanup: {cleaned}; recalled rows from today still queued: {kept}")
    print(f"done: {counts['companies']} companies ({counts['errors']} errors), {counts['matched']} new matches, "
          f"{counts['blocked']} auto-blocked on sponsorship, {counts['queued']} queued, {counts['alerted']} alerts, "
          f"{counts['closed']} closed, {counts['reopened']} reopened, {counts['reposts']} reposts, "
          f"{counts['pruned']} pruned (posted > {PRUNE_AFTER_DAYS}d ago).")


HANDSHAKE_SOURCE = "handshake-public"  # leads from handshake_feed.py: no board behind them, so never liveness-checked
HANDSHAKE_OPEN = ("new", "opt_only", "auto_blocked")  # states nobody has acted on
HIDE_HANDSHAKE_ON_PAGE = True  # school accounts get "Not authorized" on these; rows stay in queue.json (2026-12-13)


def _from_handshake(e):
    return e.get("source") == HANDSHAKE_SOURCE


def handshake_target(e):
    """Where a Handshake row's title should open, since Handshake asks a signed-out visitor to sign up and shows a
    signed-in student "not authorized" for jobs their school does not list: (url, label). The employer's posting when
    the description names one, else the careers link it names, else the employer's website, else a web search for the
    employer's careers page."""
    if e.get("job_url"):
        return e["job_url"], "employer posting"
    if e.get("original_url"):
        return e["original_url"], "careers page"
    if e.get("employer_url"):
        return e["employer_url"], "company site"
    q = urllib.parse.quote_plus(f'{e.get("company", "")} careers {e.get("role", "")}'.strip())
    return f"https://duckduckgo.com/?q={q}", "web search"


def hidden_handshake(e):
    """Handshake rows stay off the pages unless their id is in handshake_allowed.json (confirmed openable)."""
    if not (HIDE_HANDSHAKE_ON_PAGE and _from_handshake(e)):
        return False
    return str(e.get("id", "")).rpartition(":")[2] not in load_json(HOME / "handshake_allowed.json", [])


RECRUITER_SOURCE = "recruiter-feed"  # leads from recruiter_feeds.py: no board behind them either
HIREBASE_SOURCE = "hirebase-feed"  # leads from hirebase_feed.py (Hirebase Jobs API): no polled board behind them
MANUAL_SOURCE = "manual-lead"  # roles added by hand to data/manual_leads.json, found on a job site the scout can't poll
LOCATION_UNKNOWN = "location unknown"  # a recruiter row with no place is filtered on its title alone


def _is_lead(e):
    return e.get("source") in (HANDSHAKE_SOURCE, RECRUITER_SOURCE, HIREBASE_SOURCE, MANUAL_SOURCE)


def _known_place(location):
    return "United States" if location == LOCATION_UNKNOWN else location


# a link that names one job; a board's home page or a benefits page does not qualify
JOB_PAGE_RE = re.compile(r"(?i)(/job/|/jobs/[\w-]*\d|/careers?/\d|[?&](rid|jobid|job_id|gh_jid|jid|reqid)=\w|/[0-9a-f]{8}-[0-9a-f]{4}-|"
                         r"/(postings|roles|requisition|jobdetail)s?/([^?#]*/)?\d|/\d{5,}([/?#]|$))")


def _handshake_links(r):
    """job_url is set only when the named link is one job's page. The row's link stays the Handshake page, because
    scores and tracker marks are keyed by it."""
    out = {k: r[k] for k in ("closes", "employer_url", "original_url") if r.get(k)}
    if JOB_PAGE_RE.search(out.get("original_url", "")):
        out["job_url"] = out["original_url"]
    return out


def _loose_title(title):
    """A title's words without bracketed notes, years and requisition numbers."""
    t = re.sub(r"\(.*?\)|\[.*?\]|\b(20\d\d|j?r-?\d{3,}|req\w*\d+)\b", " ", str(title or "").lower())
    return frozenset(w for w in re.findall(r"[a-z0-9]+", t) if w not in ("the", "and", "of", "a"))


def _places(location):
    return set(re.findall(r"[a-z]{3,}", str(location or "").lower())) - {"united", "states", "usa", "remote"}


def _employer_key(name):
    """The whole employer name without legal suffixes, so "Acme, LLC" and "Acme" are one employer."""
    from lca_sponsors import SUFFIX
    low = re.sub(r"\(.*?\)", " ", str(name or "").lower().replace("&", " and ")).strip()
    while True:
        cut = re.sub(r"\s+and$", "", SUFFIX.sub("", low).strip(" ,."))  # "& Co." leaves a bare "and"
        if cut == low:
            return identity_lib.normalize(low)
        low = cut


# Title words that mean the same thing in short and long form, so "Sr. Risk Analyst" and "Senior Risk Analyst" are
# one role when a feed's copy is checked against the queue (2026-12-19)
_TITLE_SAME = {"sr": "senior", "snr": "senior", "jr": "junior", "vp": "vice president", "avp": "assistant vice president",
               "svp": "senior vice president", "evp": "executive vice president", "mgr": "manager", "mngr": "manager",
               "assoc": "associate", "dir": "director", "mgmt": "management", "mkt": "market", "mkts": "markets",
               "quant": "quantitative", "intl": "international", "ops": "operations"}


def lead_title(title):
    """A title reduced to the words that name the role: lowercase, '&' as 'and', short forms spelled out, requisition
    numbers dropped, then only letters and digits."""
    low = _REQ_NUMBER_RE.sub(" ", str(title or "").lower().replace("&", " and "))
    words = [_TITLE_SAME.get(w, w) for w in re.findall(r"[a-z0-9]+", low)]
    return identity_lib.normalize(" ".join(words))


def employer_index(cfg):
    """Every configured name and alias, keyed by _employer_key, mapped to the config name it stands for."""
    out = {}
    for c in cfg.get("companies", []):
        for n in [c["name"], *c.get("aliases", [])]:
            out.setdefault(_employer_key(n), c["name"])
    return out


def lead_key(company, title, employers):
    """One identity for a role across every feed and board: the employer as config names it (aliases and legal
    suffixes folded in) and the title as lead_title reads it. `employers` is employer_index(cfg)."""
    k = _employer_key(company)
    return (_employer_key(employers.get(k, company)), lead_title(title))


HANDSHAKE_FILTERED = "handshake_filtered.json"  # what the rules under watch hid, for filter_audit.py
HANDSHAKE_FILTERED_DAYS = 45


def watched_exclude(title, filters):
    """The title_watch term that hides this title, else None."""
    why = title_filter_reason({"title": title or ""}, filters)
    return why[1] if why and why[1] in {t.lower() for t in filters.get("title_watch", [])} else None


def handshake_noise(row, filters):
    """The rule that hides a Handshake lead whose title matched only broad words and whose description names (almost)
    no finance keyword, else None. Handshake lists every industry, so there "associate" is mostly retail, lab or law."""
    rule = filters.get("handshake_noise")
    if not rule or row.get("description_status") != "ok":  # an unread description has no keywords to count
        return None
    title = " ".join((row.get("title") or "").split())
    if contains_any(title, rule["keep_terms"]):
        return None
    terms = {t.lower() for t in _area_terms(filters.get("title_include", [])) if contains_any(title, [t])}
    hits = len(row.get("kw_hits") or [])
    if terms and terms <= set(rule["single_terms"]) and hits <= rule["single_max_kw"]:
        return f"only {'/'.join(sorted(terms))}, {hits} finance keywords"
    if terms and terms <= set(rule["broad_terms"]) and hits <= rule["broad_max_kw"]:
        return "broad title, 0 finance keywords"
    return None


def _write_handshake_filtered(rows):
    """Adds rows to the record, keeping the day each was first hidden; an old row leaves after HANDSHAKE_FILTERED_DAYS."""
    path = HOME / HANDSHAKE_FILTERED
    old = {r["id"]: r for r in load_json(path, [])}
    today = date.today().isoformat()
    cutoff = (date.today() - timedelta(days=HANDSHAKE_FILTERED_DAYS)).isoformat()
    new = {r["id"]: dict(r, hidden_on=old.get(r["id"], {}).get("hidden_on", today)) for r in rows}
    merged = [r for r in {**old, **new}.values() if r["hidden_on"] >= cutoff]
    if merged != list(old.values()):
        atomic_json.write(str(path), merged)


def _merge_handshake(queue, cfg, counts):
    """Adds data/handshake_jobs.json leads that the queue does not already hold (same employer and title), and
    removes an untouched lead once a board brings in the same role or the filters no longer pass it. No alerts."""
    configured = {}
    for c in cfg["companies"]:
        for n in [c["name"], *c.get("aliases", [])]:
            configured.setdefault(_employer_key(n), c)

    def key(company, role):
        c = configured.get(_employer_key(company))
        return (_employer_key(c["name"] if c else company), lead_title(role))

    def passes(company, title, location, link):
        c = configured.get(_employer_key(company))
        return (matches(dict(title=title, location=location, link=link), cfg.get("filters", {}))
                and (not c or company_title_ok(c, title)))

    filters, hidden = cfg.get("filters", {}), []

    def note(eid, company, title, location, link, rule):
        hidden.append(dict(id=eid, company=company, title=title, location=location or "", link=link or "", rule=rule))

    # a newly added exclude term also cleans the leads already queued
    untouched = len(queue)
    for e in queue:
        if _from_handshake(e) and e.get("state") in HANDSHAKE_OPEN and (term := watched_exclude(e["role"], filters)):
            note(e["id"], e["company"], e["role"], e.get("location"), e.get("link"), f"exclude: {term}")
    queue[:] = [e for e in queue if not (_from_handshake(e) and e.get("state") in HANDSHAKE_OPEN
                                         and not passes(e["company"], e["role"], e.get("location", ""), e.get("link", "")))]
    counts["handshake_filtered"] = untouched - len(queue)
    board, loose, board_links = set(), {}, set()
    for e in queue:
        if not _from_handshake(e):
            k = key(e.get("company"), e.get("role"))
            board.add(k)
            loose.setdefault((k[0], _loose_title(e.get("role"))), []).append(_places(e.get("location")))
            board_links.add(identity_lib.normalize_link(e.get("link")))

    def on_board(company, role, location, link):
        """The same job from a board: the same link, the same title, or the same title words in a matching place."""
        k = key(company, role)
        if k in board or (link and identity_lib.normalize_link(link) in board_links):
            return True
        here = _places(location)
        return any(not here or not there or here & there for there in loose.get((k[0], _loose_title(role)), []))

    keep = [e for e in queue if not (_from_handshake(e) and e.get("state") in HANDSHAKE_OPEN and on_board(
        e.get("company"), e.get("role"), e.get("location"), e.get("job_url")))]
    counts["handshake_dropped"] = len(queue) - len(keep)
    queue[:] = keep

    leads = load_json(HOME / "handshake_jobs.json", []) + load_json(HOME / "handshake_laptop_jobs.json", [])
    today = date.today().isoformat()
    by_id = {f"handshake:{r['id']}": r for r in leads}
    for e in queue:
        if _from_handshake(e) and e["id"] in by_id:
            e.update(_handshake_links(by_id[e["id"]]))
        if e.get("handshake_link"):  # a row an earlier version pointed at the employer's page
            e["link"] = e.pop("handshake_link")
    open_count = len(queue)
    queue[:] = [e for e in queue if not (_from_handshake(e) and e.get("state") in HANDSHAKE_OPEN
                                         and (e.get("closes") or today) < today)]
    counts["handshake_expired"] = open_count - len(queue)

    ids = {e["id"] for e in queue}
    held = {(*key(e.get("company"), e.get("role")), identity_lib.normalize(e.get("location")))
            for e in queue if _from_handshake(e)}
    cutoff = (date.today() - timedelta(days=PRUNE_AFTER_DAYS)).isoformat()
    added = 0
    for r in leads:
        eid = f"handshake:{r['id']}"
        k = key(r["company"], r["title"])
        full = (*k, identity_lib.normalize(r.get("location")))
        c = configured.get(_employer_key(r["company"]))
        if (eid in ids or full in held or (r.get("closes") or today) < today
                or on_board(r["company"], r["title"], r.get("location"), _handshake_links(r).get("job_url"))):
            continue
        if (r.get("posted") or r.get("first_seen") or today)[:10] < cutoff:
            continue  # already past the prune age: adding it would only prune it again
        if not passes(r["company"], r["title"], r.get("location", ""), r.get("link", "")):
            if term := watched_exclude(r["title"], filters):
                note(eid, r["company"], r["title"], r.get("location"), r.get("link"), f"exclude: {term}")
            continue
        if rule := handshake_noise(r, filters):
            note(eid, r["company"], r["title"], r.get("location"), r.get("link"), rule)
            continue
        spons, evidence = r.get("sponsorship_status"), r.get("sponsorship_evidence", "")
        if not spons:
            spons, evidence = classify_sponsorship("", r["title"])
        queue.append(dict(
            id=eid, company=c["name"] if c else r["company"], role=r["title"], location=r.get("location", ""),
            link=r.get("link", ""), posted=r.get("posted", ""), posted_source="exact" if r.get("posted") else "",
            posted_reverified=False, description_status=r.get("description_status", "failed"), site=None,
            source=HANDSHAKE_SOURCE, first_seen=today, sponsorship_status=spons, sponsorship_evidence=evidence,
            experience=r.get("experience"), experience_evidence=r.get("experience_evidence", ""),
            salary=r.get("salary_range") or "Unclear", salary_evidence=r.get("salary_evidence", ""),
            kw_hits=r.get("kw_hits", []),
            state={"Blocked": "auto_blocked", "OPT Only": "opt_only"}.get(spons, "new"), first_run=False,
            last_seen_live=None, miss_count=0, closed_on=None, closed_reason=None, repost_count=0, repost_of=None,
            reposted_on=None, lineage_root=eid, lineage_first_seen=today, ghost_status="Unclear", ghost_evidence="",
            **_handshake_links(r)))
        ids.add(eid)
        held.add(full)
        added += 1
    counts["handshake_added"] = added
    counts["handshake_noise"] = len({r["id"] for r in hidden})
    if hidden:
        _write_handshake_filtered(hidden)
        print(f"handshake: {counts['handshake_noise']} leads hidden by the rules under watch, listed in {HANDSHAKE_FILTERED}")
    if added or counts["handshake_dropped"] or counts["handshake_filtered"] or counts["handshake_expired"]:
        print(f"handshake: {added} leads queued, {counts['handshake_dropped']} dropped as already on a board, "
              f"{counts['handshake_filtered']} dropped by the filters, {counts['handshake_expired']} closed")


def _recruiter_posted_source(r):
    """Madison-Davis RSS pubDate and Oxford Knight's page datePublished are the posting day; a sitemap lastmod
    (Selby Jennings, Oxford Knight when its page could not be read) is the last edit, so it stays an estimate."""
    if not r.get("posted"):
        return ""
    return "exact" if r.get("posted_exact") or r.get("source") == "madisondavis-rss" else "approx"


def _merge_recruiter(queue, cfg, counts):
    """Adds data/recruiter_jobs.json leads (recruiter_feeds.py) not already queued by id or link, and removes an
    untouched one once the filters no longer pass it. The client is unnamed, so there is no employer match. No alerts."""
    def passes(title, location, link):
        return matches(dict(title=title, location=_known_place(location), link=link), cfg.get("filters", {}))

    untouched = len(queue)
    queue[:] = [e for e in queue if not (e.get("source") == RECRUITER_SOURCE and e.get("state") in HANDSHAKE_OPEN
                                         and not passes(e["role"], e.get("location", ""), e.get("link", "")))]
    counts["recruiter_filtered"] = untouched - len(queue)
    for e in queue:  # experience is a number or None; rows queued on 2026-12-13 carry the text "Unclear"
        if isinstance(e.get("experience"), str):
            e["experience"] = None
    ids = {e["id"] for e in queue}
    links = {identity_lib.normalize_link(e.get("link")) for e in queue if e.get("link")}
    today = date.today().isoformat()
    cutoff = (date.today() - timedelta(days=PRUNE_AFTER_DAYS)).isoformat()
    added = 0
    leads = load_json(HOME / "recruiter_jobs.json", [])
    by_id = {f"recruiter:{r['id']}": r for r in leads}
    for e in queue:  # a queued lead takes the exact date once its feed has one (Oxford Knight pages, Dec 2026)
        r = by_id.get(e["id"])
        if r and e.get("source") == RECRUITER_SOURCE:
            _set_exact_date(e, r.get("posted", ""), _recruiter_posted_source(r))
    for r in leads:
        eid = f"recruiter:{r['id']}"
        link = identity_lib.normalize_link(r.get("link"))
        if eid in ids or link in links or (r.get("posted") or r.get("first_seen") or today)[:10] < cutoff:
            continue
        if not passes(r["title"], r.get("location", ""), r.get("link", "")):
            continue
        spons, evidence = classify_sponsorship("", r["title"])
        queue.append(dict(
            id=eid, company=r["company"], role=r["title"], location=r.get("location", ""), link=r.get("link", ""),
            posted=r.get("posted", ""), posted_source=_recruiter_posted_source(r), posted_reverified=False,
            description_status="failed", site=None, source=RECRUITER_SOURCE, first_seen=today,
            sponsorship_status=spons, sponsorship_evidence=evidence, experience=None, experience_evidence="",
            salary=r.get("salary") or "Unclear", salary_evidence="", kw_hits=[],
            state={"Blocked": "auto_blocked", "OPT Only": "opt_only"}.get(spons, "new"), first_run=False,
            last_seen_live=None, miss_count=0, closed_on=None, closed_reason=None, repost_count=0, repost_of=None,
            reposted_on=None, lineage_root=eid, lineage_first_seen=today, ghost_status="Unclear", ghost_evidence=""))
        ids.add(eid)
        links.add(link)
        added += 1
    counts["recruiter_added"] = added
    if added or counts["recruiter_filtered"]:
        print(f"recruiters: {added} leads queued, {counts['recruiter_filtered']} dropped by the filters")


def _merge_hirebase(queue, cfg, counts):
    """Adds data/hirebase_jobs.json leads (hirebase_feed.py) not already queued by id, link, or company and title, and
    removes an untouched one once the filters no longer pass it. Hirebase gives the posting date and the employer, and
    the feed has already read the sponsorship from the description. No alerts."""
    def passes(title, location, link):
        return matches(dict(title=title, location=_known_place(location), link=link), cfg.get("filters", {}))

    employers = employer_index(cfg)

    def key(company, title):
        return lead_key(company, title, employers)

    untouched = len(queue)
    queue[:] = [e for e in queue if not (e.get("source") == HIREBASE_SOURCE and e.get("state") in HANDSHAKE_OPEN
                                         and not passes(e["role"], e.get("location", ""), e.get("link", "")))]
    counts["hirebase_filtered"] = untouched - len(queue)
    ids = {e["id"] for e in queue}
    links = {identity_lib.normalize_link(e.get("link")) for e in queue if e.get("link")}
    roles = {key(e.get("company"), e.get("role")) for e in queue}
    today = date.today().isoformat()
    cutoff = (date.today() - timedelta(days=PRUNE_AFTER_DAYS)).isoformat()
    added = 0
    for r in load_json(HOME / "hirebase_jobs.json", []):
        eid = f"hirebase:{r['id']}"
        link = identity_lib.normalize_link(r.get("link"))
        if eid in ids or (link and link in links) or key(r.get("company"), r.get("title")) in roles:
            continue
        if (r.get("posted") or r.get("first_seen") or today)[:10] < cutoff:
            continue
        if not passes(r["title"], r.get("location", ""), r.get("link", "")):
            continue
        spons = r.get("sponsorship_status") or "Unclear"
        queue.append(dict(
            id=eid, company=r["company"], role=r["title"], location=r.get("location", ""), link=r.get("link", ""),
            posted=r.get("posted", ""), posted_source="exact" if r.get("posted") else "", posted_reverified=False,
            description_status="failed", site=None, source=HIREBASE_SOURCE, first_seen=today,
            sponsorship_status=spons, sponsorship_evidence=r.get("sponsorship_evidence", ""), experience=None,
            experience_evidence="", salary=r.get("salary") or "Unclear", salary_evidence="", kw_hits=[],
            state={"Blocked": "auto_blocked", "OPT Only": "opt_only"}.get(spons, "new"), first_run=False,
            last_seen_live=None, miss_count=0, closed_on=None, closed_reason=None, repost_count=0, repost_of=None,
            reposted_on=None, lineage_root=eid, lineage_first_seen=today, ghost_status="Unclear", ghost_evidence=""))
        ids.add(eid)
        links.add(link)
        roles.add(key(r.get("company"), r.get("title")))
        added += 1
    counts["hirebase_added"] = added
    if added or counts["hirebase_filtered"]:
        print(f"hirebase: {added} leads queued, {counts['hirebase_filtered']} dropped by the filters")


def _merge_manual(queue, cfg, counts):
    """Adds data/manual_leads.json roles (found by hand, for example through a job site's search, at employers whose own
    board the scout cannot read) that the queue does not already hold by id, link, or employer and title (lead_key).
    The person chose each role, so the title filters are not applied; one older than PRUNE_AFTER_DAYS is skipped."""
    employers = employer_index(cfg)
    ids = {e["id"] for e in queue}
    links = {identity_lib.normalize_link(e.get("link")) for e in queue if e.get("link")}
    roles = {lead_key(e.get("company"), e.get("role"), employers) for e in queue}
    today = date.today().isoformat()
    cutoff = (date.today() - timedelta(days=PRUNE_AFTER_DAYS)).isoformat()
    added = 0
    for r in load_json(HOME / "manual_leads.json", {"leads": []}).get("leads", []):
        eid = f"manual:{r['id']}"
        link = identity_lib.normalize_link(r.get("link"))
        k = lead_key(r.get("company"), r.get("title"), employers)
        if eid in ids or (link and link in links) or k in roles or (r.get("posted") or today)[:10] < cutoff:
            continue
        spons, evidence = classify_sponsorship("", r["title"])
        queue.append(dict(
            id=eid, company=r["company"], role=r["title"], location=r.get("location", ""), link=r.get("link", ""),
            posted=r.get("posted", ""), posted_source="approx" if r.get("posted") else "", posted_reverified=False,
            description_status="failed", site=None, source=MANUAL_SOURCE, first_seen=today,
            sponsorship_status=spons, sponsorship_evidence=evidence, experience=None, experience_evidence="",
            salary=r.get("salary") or "Unclear", salary_evidence="", kw_hits=[],
            state={"Blocked": "auto_blocked", "OPT Only": "opt_only"}.get(spons, "new"), first_run=False,
            last_seen_live=None, miss_count=0, closed_on=None, closed_reason=None, repost_count=0, repost_of=None,
            reposted_on=None, lineage_root=eid, lineage_first_seen=today, ghost_status="Unclear", ghost_evidence=""))
        ids.add(eid)
        links.add(link)
        roles.add(k)
        added += 1
    counts["manual_added"] = added
    if added:
        print(f"manual leads: {added} queued")


def _drop_location_filtered(queue, filters, counts):
    """Removes still-new queue rows whose location a newer locations_exclude term (or location regex) rejects, so
    the hosted page matches the config without a hand-edit of queue.json. Location only (never the title lists),
    not tombstoned: if a term is later loosened the row simply comes back on the next fetch."""
    loc_only = {"title_include": [], "title_exclude": [], "locations_include": filters.get("locations_include", []),
                "locations_exclude": filters.get("locations_exclude", [])}
    keep = [e for e in queue if e.get("state") != "new" or matches({"title": e.get("role", "x"), "location": _known_place(e.get("location", "")), "link": e.get("link", "")}, loc_only)]
    counts["location_dropped"] = len(queue) - len(keep)
    queue[:] = keep


RECALL_CLEAN_SINCE = "2026-12-12"  # older rows were already in front of the reader, so they stay


def _drop_recall_filtered(queue, filters, counts, companies=()):
    """Removes still-new recalled rows that a newer exclude term rejects. A recall pulls back old roles in bulk, so
    the excludes added after seeing them must clean them too. Titles only; location has its own pass."""
    titles = dict(filters, locations_include=[], locations_exclude=[])
    by_name = {c["name"]: c for c in companies if c.get("title_also")}  # without this a recalled group-code title is dropped
    keep = [e for e in queue if e.get("state") != "new" or e.get("origin") != "recall"
            or e.get("first_seen", "") < RECALL_CLEAN_SINCE
            or matches({"title": e.get("role", ""), "location": "", "link": ""}, company_filters(by_name.get(e.get("company")), titles))]
    counts["recall_dropped"] = len(queue) - len(keep)
    queue[:] = keep


def _drop_title_filtered(queue, filters, counts, companies=()):
    """Removes open board rows (new or No H1B) that today's title lists reject, whatever their age or origin, so a
    term added to title_exclude also clears the rows it would have stopped. Board rows only: Handshake and recruiter
    leads keep their own rules. Not tombstoned, like the location pass: loosen the term and the row comes back on
    the next fetch."""
    titles = dict(filters, locations_include=[], locations_exclude=[])
    by_name = {c["name"]: c for c in companies if c.get("title_also")}
    keep = [e for e in queue if e.get("state") not in ("new", "opt_only") or e.get("closed_on")
            or e.get("source") != "job-scout"
            or matches({"title": e.get("role", ""), "location": "", "link": ""},
                       company_filters(by_name.get(e.get("company")), titles))]
    counts["title_dropped"] = len(queue) - len(keep)
    queue[:] = keep


def _drop_company_title_filtered(queue, companies, counts):
    """Removes still-new rows a company's title_require list rejects, so a newly added rule also cleans the old queue."""
    rules = {c["name"]: c for c in companies if c.get("title_require")}
    keep = [e for e in queue if e.get("state") != "new" or e.get("company") not in rules
            or company_title_ok(rules[e["company"]], e.get("role", ""))]
    counts["company_title_dropped"] = len(queue) - len(keep)
    queue[:] = keep


def _find_repost_source(queue, name, fp, live_ids, eid, claimed):
    """A prior queue entry is this job's repost source if: same company, same role fingerprint,
    its own id is no longer in the live listing (so it's not just a second concurrent opening for
    the same role), not already claimed by another fresh match this same run (two different new
    postings can share a fingerprint - the second one to process must not steal the first one's
    source), and it went quiet recently enough that the match isn't just coincidence.

    The recency check is keyed on when the prior posting was last known live (closed_on, falling
    back to last_seen_live), not on when it was first_seen - a role that stayed posted for months
    before finally closing has an old first_seen even if it just went quiet last week, and gating
    on first_seen would wrongly treat that as "too stale to be a repost". This matters most for
    exactly the long-lived/evergreen postings a repost check should be catching."""
    cutoff = (date.today() - timedelta(days=REPOST_WINDOW_DAYS)).isoformat()
    candidates = [e for e in queue if e["company"] == name and e["id"] != eid and not _is_lead(e)
                  and role_fingerprint(e["role"], e["location"]) == fp
                  and e["id"].split(":", 1)[1] not in live_ids
                  and e["id"] not in claimed
                  and (e.get("closed_on") or e.get("last_seen_live") or e.get("first_seen") or "") >= cutoff]
    return max(candidates, key=lambda e: e.get("first_seen", "")) if candidates else None


def _process_company(c, name, fresh, descriptions, first_run, jobs, complete, seen, state, queue, queued_ids,
                      keywords, cfg, args, counts, silent=False):
    live_ids = {jj["id"] for jj in jobs}
    today = date.today().isoformat()
    claimed = set()  # prior entries already matched to a fresh posting earlier in this same loop -
                      # without this, two different fresh postings that share a fingerprint could
                      # both claim the same prior as their repost source
    for j in fresh:
        counts["matched"] += 1
        eid = f"{name}:{j['id']}"
        text = descriptions.get(j["id"], "")
        spons, evidence = classify_sponsorship(text, j["title"])
        experience, experience_evidence = classify_experience(j["title"], text)
        salary, salary_evidence = classify_salary(text)
        fp = role_fingerprint(j["title"], j["location"])
        # a capped/paginated listing can't prove a prior id is gone - it may just be outside the
        # window - so only trust absence as repost evidence when this run's listing was complete
        prior = None if (first_run or not complete) else _find_repost_source(queue, name, fp, live_ids, eid, claimed)

        entry_state = {"Blocked": "auto_blocked", "OPT Only": "opt_only"}.get(spons, "new")
        repost_count, repost_of, reposted_on = 0, None, None
        lineage_root, lineage_first_seen = eid, today
        if prior:
            claimed.add(prior["id"])
            repost_count = prior.get("repost_count", 0) + 1
            # prefer the new posting's own exact date over "the day we happened to scrape it" -
            # they only diverge when a run is missed or errors out, but when they do, the actual
            # date is the more honest one to keep permanently in the record
            repost_of, reposted_on = prior["id"], (j.get("posted") or today)
            # walk-free lineage tracking: inherit the root/earliest-date from the prior entry so a
            # long repost chain never needs to be re-walked to answer "how old is this role really"
            lineage_root = prior.get("lineage_root") or prior["id"]
            lineage_first_seen = prior.get("lineage_first_seen") or prior.get("first_seen") or today
            if spons != "Blocked" and prior.get("state") in ("dismissed", "applied", "shortlisted"):
                entry_state = prior["state"]  # a repost of a role Yazad already acted on inherits that decision
            if not prior.get("closed_on"):
                prior["closed_on"], prior["closed_reason"] = today, "reposted"

        posted = sane_posted(j.get("posted") or "")
        # provenance for the date, surfaced on the tracker page so a date never looks more certain
        # than it is: every non-Workday ATS returns an exact native timestamp from its list call
        # (see the per-fetcher functions above), so a posted value there is always "exact". Workday
        # sets posted_source itself via describe()/_workday_detail_posted (exact startDate vs the
        # approx relative-text fallback) - if describe() never got that far (threw, or this entry
        # skipped it), fall back to "approx" since workday()'s own bulk-listing value is always the
        # relative-text parse.
        posted_source = j.get("posted_source") or (("exact" if c["ats"] != "workday" else "approx") if posted else "")
        entry = dict(id=eid, company=name, role=j["title"], location=j["location"], link=j["url"],
                     posted=posted, posted_source=posted_source, posted_reverified=False,
                     description_status="failed" if j.get("desc_failed") or not text else "ok",  # an empty reply is unchecked too
                     site=j.get("site"),  # which Workday site this came from, for multi-site companies
                     **({"career_link": j["career_url"]} if j.get("career_url") else {}),
                     **({"closes": j["closes"]} if j.get("closes") else {}),
                     source="job-scout", first_seen=today,
                     sponsorship_status=spons, sponsorship_evidence=evidence,
                     experience=experience, experience_evidence=experience_evidence,
                     salary=salary, salary_evidence=salary_evidence,
                     kw_hits=keyword_hits(j["title"], text, keywords),
                     state=entry_state, first_run=first_run,
                     last_seen_live=today, miss_count=0, closed_on=None, closed_reason=None,
                     repost_count=repost_count, repost_of=repost_of, reposted_on=reposted_on,
                     lineage_root=lineage_root, lineage_first_seen=lineage_first_seen,
                     ghost_status="Unclear", ghost_evidence="")  # refreshed queue-wide by _classify_ghosts()
        queue.append(entry)
        queued_ids.add(eid)
        if prior:
            counts["reposts"] += 1
        if spons == "Blocked":
            counts["blocked"] += 1
            continue
        if spons == "OPT Only":
            counts["opt_only"] = counts.get("opt_only", 0) + 1  # listed in its own section, no alert
            continue
        counts["queued"] += 1
        # first run seeds the queue silently; a repost only alerts if it flips from blocked to open -
        # otherwise it's the same decision Yazad already made, just resurfacing under a new id
        if not first_run and not silent and (not prior or prior.get("state") == "auto_blocked"):
            if _alert_cap_reached(counts):
                counts["alert_capped"] = counts.get("alert_capped", 0) + 1
            else:
                counts["alert_tries"] = counts.get("alert_tries", 0) + 1
                if notify(cfg.get("notify", {}), entry, args.dry_run):
                    counts["alerted"] += 1
                elif not args.dry_run:
                    entry["alert_pending"], entry["alert_attempts"] = True, 1  # retried next run by _retry_pending_alerts()
                    counts.setdefault("failed_now", set()).add(eid)  # not retried again within this same run
    if not args.dry_run and (jobs or not first_run):
        # a first fetch that returned nothing must not seed state: once the config is fixed, every match would alert
        state[name] = seen.encode(name, (j["id"] for j in jobs))  # union: a capped search must not re-alert on drift
    elif first_run and args.dry_run:
        print(f"[dry-run] {name}: first run, would queue {len(fresh)} current matches silently")
    elif first_run and not jobs and not silent:  # a recall passes no listing and is silent: nothing to say
        print(f"{name}: empty first read, nothing seeded yet (the board's first jobs will queue silently)")


def _alert_cap_reached(counts):
    """The cap budgets delivery attempts (successful or not); a delivered alert always counts as an attempt too."""
    return max(counts.get("alerted", 0), counts.get("alert_tries", 0)) >= ALERT_CAP_PER_RUN


def _retry_pending_alerts(queue, notify_cfg, counts, dry):
    """Re-sends alerts that failed earlier, under the per-run cap; gives up after ALERT_MAX_ATTEMPTS so a
    dead ntfy topic cannot retry forever. Closed or acted-on entries are dropped from the retry list."""
    for e in queue:
        if not e.get("alert_pending") or e["id"] in counts.get("failed_now", ()):
            continue
        if e.get("closed_on") or e.get("state") != "new" or e.get("alert_attempts", 1) >= ALERT_MAX_ATTEMPTS:
            e["alert_pending"] = False
            continue
        if _alert_cap_reached(counts):
            continue  # keep walking: later rows may still need their stale flag cleared
        counts["alert_tries"] = counts.get("alert_tries", 0) + 1
        if notify(notify_cfg, e, dry):
            e["alert_pending"] = False
            counts["alerted"] += 1
        elif not dry:
            e["alert_attempts"] = e.get("alert_attempts", 1) + 1


def _recall_company(c, name, hits, seen, queued_ids, tombstones, pool, queue, keywords, cfg, args, counts):
    """--recall only: queue roles that match the filters now, were fetched before (so are in `seen`) yet never
    reached the queue, e.g. because the filters were narrower then. Silent, tagged origin=recall, capped, and it
    skips tombstoned ids. Old postings still on the board are queued: the prune keeps live entries."""
    todo = []
    for j in hits:
        eid = f"{name}:{j['id']}"
        if j["id"] not in seen or eid in queued_ids or eid in tombstones:
            continue
        todo.append(j)  # hits are on the employer's board today, so an old posting is live; the prune keeps live entries
    room = RECALL_MAX - counts.get("recalled", 0)
    whole = len(todo) <= max(room, 0)
    todo = todo[:max(room, 0)]
    if not todo:
        return whole
    counts["recalled"] = counts.get("recalled", 0) + len(todo)
    print(f"[recall{' dry-run' if args.dry_run else ''}] {name}: {len(todo)} matching roles never queued")
    if args.dry_run:
        return whole
    descs = {}
    for j, fut in [(j, pool.submit(describe, c, j)) for j in todo]:
        try:
            text, posted, posted_source = fut.result()
            descs[j["id"]] = text
            if posted:
                j["posted"], j["posted_source"] = posted, posted_source
        except Exception as e:  # noqa: BLE001
            print(f"! {name} description for {j['title']}: {e}", file=sys.stderr)
            descs[j["id"]] = ""
    before = len(queue)
    _process_company(c, name, todo, descs, True, [], True, seen, {}, queue, queued_ids, keywords, cfg, args, counts, silent=True)
    for e in queue[before:]:
        e["origin"] = "recall"
    return whole


def _send_summaries(notify_cfg, floods, counts, dry):
    """One alert per flooded company, plus one for roles past the per-run alert cap."""
    lines = [f"{name}: {n} roles appeared at once, queued silently (flood guard)" for name, n in floods]
    if counts.get("alert_capped"):
        lines.append(f"{counts['alert_capped']} more new roles queued without individual alerts (cap {ALERT_CAP_PER_RUN})")
    path = HOME / "pending_summaries.json"
    pending = [] if dry else load_json(path, [])
    todo = pending + [dict(line=line, attempts=0) for line in lines]
    still = []
    for item in todo:
        ok = notify(notify_cfg, dict(company="Summary", role=item["line"], location="", sponsorship_status="n/a", kw_hits=[],
                                     link=notify_cfg.get("tracker_url") or "https://ntfy.sh"), dry)
        if not ok and not dry and item["attempts"] + 1 < ALERT_MAX_ATTEMPTS:
            still.append(dict(line=item["line"], attempts=item["attempts"] + 1))
    if not dry and (still or pending):
        HOME.mkdir(parents=True, exist_ok=True)
        atomic_json.write(str(path), still)


def _still_listed(c, e):
    """Closure double-check for term-search boards (Workday, Oracle, Eightfold): True unless the posting's own
    detail lookup definitively says it is gone. A list miss alone must not close it, because a keyword
    search can drop a live posting. Any failure answers True so an unverifiable posting stays open."""
    ats = c.get("ats")
    if ats == "workday":
        return _workday_still_listed(c, e)
    pid = e["id"].split(":", 1)[1]
    try:
        if ats == "oracle":
            d = http(f"https://{c['host']}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?"
                     + urllib.parse.urlencode({"onlyData": "true", "finder": f"ById;Id={pid}"}))
            return bool(d.get("items"))
        if ats == "eightfold":
            _eightfold_detail(c, pid)
            return True
        if ats == "smartrecruiters":
            http(f"https://api.smartrecruiters.com/v1/companies/{c['slug']}/postings/{pid}")
            return True
        if ats == "amazon" and (e.get("link") or "").startswith("https://www.amazon.jobs/"):
            http(e["link"], raw=True, headers={"Accept": "text/html"})  # a removed posting answers 404
            return True
    except urllib.error.HTTPError as ex:
        return ex.code not in (404, 410)
    except Exception:
        return True
    return True


def _workday_still_listed(c, e):
    """True when a requisition the list diff missed is still on the Workday board (searched by its req id).
    Keyword-term searches occasionally drop a live posting, so a miss alone must not close it. Any
    failure answers True: an unverifiable posting stays open rather than being closed on a guess."""
    path = e["id"].split(":", 1)[1]
    tok = re.search(r"_([A-Za-z0-9\-]+)$", path)
    if not tok:
        return True
    req = tok.group(1)
    if re.match(r"^[A-Za-z]*-?\d+-\d+$", req):
        req = req.rsplit("-", 1)[0]  # a trailing -N is a repost suffix, the search index holds the base req id
    site = e.get("site") or (c["site"][0] if isinstance(c.get("site"), list) else c.get("site"))
    try:
        d = http(f"https://{c['host']}/wday/cxs/{c['tenant']}/{site}/jobs",
                 data={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": req})
        return any(req in (p.get("externalPath") or "") for p in d.get("jobPostings", []))
    except Exception:
        return True


LIVENESS_WORKERS = 8
PROBE_ATS = ("workday", "oracle", "eightfold", "smartrecruiters", "amazon")  # _still_listed can say "gone" for these
INCOMPLETE_PROBE_DAYS = 14  # an incomplete board's row unseen this long is asked about directly
INCOMPLETE_PROBE_MAX = 20   # rows asked about per board and run, oldest sighting first


def _probe_unseen(c, missing, counts, now=None):
    """Closes rows of an incomplete listing that went unseen for INCOMPLETE_PROBE_DAYS when the posting's own page
    says it is gone (404/410); a live answer marks the row seen today. At most INCOMPLETE_PROBE_MAX a run."""
    today = (now or date.today()).isoformat()
    cut = ((now or date.today()) - timedelta(days=INCOMPLETE_PROBE_DAYS)).isoformat()
    old = sorted((e for e in missing if (e.get("last_seen_live") or e.get("first_seen") or today) < cut),
                 key=lambda e: e.get("last_seen_live") or e.get("first_seen") or "")[:INCOMPLETE_PROBE_MAX]
    if not old:
        return
    with ThreadPoolExecutor(LIVENESS_WORKERS) as ex:
        verdicts = list(ex.map(lambda e: _still_listed_budgeted(c, e), old))
    for e, live in zip(old, verdicts):
        if live is None:  # probe budget spent: next run
            continue
        if live:
            e["last_seen_live"], e["miss_count"] = today, 0
        else:
            e["closed_on"], e["closed_reason"] = today, "removed"
            counts["closed"] += 1
LIVENESS_BUDGET_SECONDS = 420
_liveness_started = []


def _still_listed_budgeted(c, e):
    """_still_listed, or None once the run's probe time budget is spent (caller keeps the row open)."""
    if not _liveness_started:
        _liveness_started.append(time.monotonic())
    if time.monotonic() - _liveness_started[0] > LIVENESS_BUDGET_SECONDS:
        return None
    return _still_listed(c, e)


def _update_liveness(name, jobs, complete, queue, counts, c=None):
    """Detects closed/reopened postings for one company's queue entries by diffing against the FULL
    current listing (`jobs`, not the title/location-filtered `hits`) - so editing filters never closes
    an entry. Closing requires CLOSE_AFTER_MISSES consecutive complete (unpaginated-cap) runs without
    the id showing up, since a single miss on a paginated/capped board just means it fell outside the
    search window, not that the posting is gone."""
    if not jobs:
        print(f"! {name}: empty listing, skipping close/reopen check (broken slug or API?)", file=sys.stderr)
        return
    live_ids = {j["id"] for j in jobs}
    listed_posted = {j["id"]: j.get("posted") or "" for j in jobs}
    # same rule as intake: a listing date with no stated source is exact for every ATS but Workday (relative text)
    workday_list = bool(c and c.get("ats") == "workday")
    listed_source = {j["id"]: j.get("posted_source") or ("approx" if workday_list else "exact") for j in jobs if j.get("posted")}
    career = {j["id"]: j["career_url"] for j in jobs if j.get("career_url")}
    floored = {j["id"] for j in jobs if j.get("posted_floor")}
    closing = {j["id"]: j["closes"] for j in jobs if "closes" in j}
    today = date.today().isoformat()
    mine = [e for e in queue if e["company"] == name and not _is_lead(e)]
    if c and c.get("ats") in ("adp_wfn", "ukg_ready"):  # rows queued with a link that does not open get the one that does
        urls = {j["id"]: j.get("url") for j in jobs}
        for e in mine:
            url = urls.get(e["id"].split(":", 1)[1])
            if url and identity_lib.normalize_link(url) == identity_lib.normalize_link(e.get("link")):
                e["link"] = url
    open_mine = [e for e in mine if not e.get("closed_on")]
    missing = [e for e in open_mine if e["id"].split(":", 1)[1] not in live_ids]

    for e in mine:
        if e["id"].split(":", 1)[1] not in live_ids:
            continue
        e["last_seen_live"] = today
        e["miss_count"] = 0
        jid = e["id"].split(":", 1)[1]
        if jid in closing and (closing[jid] or "closes" in e):  # the list states the closing date, so an extension or removal is followed
            e["closes"] = closing[jid]
        got = listed_posted.get(jid, "")
        career_site = workday_list and listed_source.get(jid) == "exact"  # a Workday row's exact date is a career site's
        if career_site and not _mirror_date_agrees(got, e.get("posted", "") if e.get("posted_source") == "approx" else "",
                                                   bool(e.get("posted_floor_on"))):
            pass
        elif got <= (e.get("first_seen") or got):  # a day after the row was first seen can only be a refresh
            _set_exact_date(e, got, listed_source.get(jid, ""))  # undated or estimated row, exact listing date
        if jid in floored and not e.get("posted"):
            e.setdefault("posted_floor_on", today)  # the first day it was seen as 30+, the tightest bound
        if e["id"].split(":", 1)[1] in career:
            e["career_link"] = career[e["id"].split(":", 1)[1]]
        if c and c.get("ats") == "workday":
            _note_possible_refresh(e, c, listed_posted.get(e["id"].split(":", 1)[1], ""))
        if e.get("closed_on") and e.get("closed_reason") == UNCONFIGURED_REASON:  # its board is back in config
            e["closed_on"], e["closed_reason"] = None, None
        elif e.get("closed_on") and e.get("closed_reason") != "manual":  # same id came back: a real reopen
            e["closed_on"], e["closed_reason"] = None, None
            e["repost_count"] = e.get("repost_count", 0) + 1
            e["reposted_on"] = today
            counts["reopened"] += 1

    # A mass vanish (likely a broken fetch, bad slug, API change) needs stronger evidence before
    # closing anything - but must not block closure forever: raising the bar rather than returning
    # early still lets miss_count climb, so a genuine mass closure eventually goes through instead of
    # permanently freezing every entry the moment the ratio is first crossed.
    mass_vanish = len(open_mine) >= 3 and len(missing) / len(open_mine) > MASS_VANISH_GUARD
    if mass_vanish:
        print(f"! {name}: {len(missing)}/{len(open_mine)} open queue entries vanished at once, "
              f"requiring stronger evidence before closing (possible broken fetch)", file=sys.stderr)
    if not complete:
        # a truncated/capped listing can't prove absence - a job outside the window isn't closed - but a row unseen for
        # INCOMPLETE_PROBE_DAYS on a board whose posting page can say "gone" is asked directly (Amazon, Microsoft and
        # Turner & Townsend held 68 such rows open for 14 days or more on 2026-12-19)
        if c and c.get("ats") in PROBE_ATS and not mass_vanish:
            _probe_unseen(c, missing, counts)
        return
    close_after = CLOSE_AFTER_MISSES * 3 if mass_vanish else CLOSE_AFTER_MISSES
    checkable = bool(c and c.get("ats") in PROBE_ATS)
    due = [e for e in missing if e.get("miss_count", 0) + 1 >= close_after and (e.get("last_seen_live") or "") < today]
    listed = {}
    if checkable and due:
        # sequential probes across thousands of vanished rows ran past the job timeout and cancelled every run
        with ThreadPoolExecutor(LIVENESS_WORKERS) as ex:
            futs = {e["id"]: ex.submit(_still_listed_budgeted, c, e) for e in due}
            listed = {k: f.result() for k, f in futs.items()}
    for e in missing:
        e["miss_count"] = e.get("miss_count", 0) + 1
        # hourly runs make two misses only two hours: also require the last confirmed sighting to be before today
        if e["miss_count"] >= close_after and (e.get("last_seen_live") or "") < today:
            verdict = listed.get(e["id"], False)
            if verdict is None:  # probe budget spent: leave it open and retry next run
                e["miss_count"] = close_after - 1
                continue
            if verdict:
                e["last_seen_live"], e["miss_count"] = today, 0  # live but dropped out of the keyword searches
                continue
            e["closed_on"], e["closed_reason"] = today, "removed"
            counts["closed"] += 1


# data/filters_sig.json: 


def _filters_signature(filters):
    return hashlib.sha1(json.dumps(filters, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def apply_renames(companies, state, queue):
    """Move seen ids and queue rows to a company's new name ("formerly" in config), so a rename never re-alerts."""
    renames = {c["formerly"]: c["name"] for c in companies if c.get("formerly")}
    for old, new in renames.items():
        if old in state:
            state[new] = seen_state.merge(new, state.pop(old), state.get(new))  # set() of a packed value would split it into characters
    for row in queue:
        new = renames.get(row.get("company"))
        if not new:
            continue
        old_prefix = row["company"] + ":"
        for key in ("id", "lineage_root"):
            if str(row.get(key, "")).startswith(old_prefix):
                row[key] = f"{new}:{row[key][len(old_prefix):]}"
        row["company"] = new
    return renames


def own_heading_links(queue):
    """Rows queued while a careers page heading shared its page's link take their own, page#title, which is already in
    their id. Only the link moves, so the state, dates and seen ids stay. Returns how many rows changed."""
    changed = 0
    for e in queue:
        own = str(e.get("id", ""))[len(str(e.get("company", ""))) + 1:]
        page, mark, _ = own.rpartition("#")
        if mark and page.startswith("http") and e.get("link") == page:
            e["link"] = own
            changed += 1
    if changed:
        print(f"careers page headings: {changed} rows moved to their own link")
    return changed


def _renamed_id(i, renames):
    name, sep, rest = i.partition(":")
    return f"{renames.get(name, name)}{sep}{rest}"


def _load_tombstones():
    path = HOME / "removed.jsonl"
    if not path.exists():
        return set()
    out = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.add(json.loads(line)["id"])
        except (ValueError, KeyError):
            continue
    return out


def _write_tombstones(ids, reason):
    """Append-only record of queue entries removed on purpose, so --recall never resurrects them."""
    if not ids:
        return
    HOME.mkdir(parents=True, exist_ok=True)
    today = date.today().isoformat()
    with open(HOME / "removed.jsonl", "a", encoding="utf-8", newline="\n") as f:
        for i in sorted(ids):
            f.write(json.dumps(dict(id=i, reason=reason, on=today)) + "\n")


UNCONFIGURED_REASON = "board removed from config"


def _close_unconfigured(queue, configured, counts):
    """Closes open board rows whose company is no longer in config (removed, moved to Not covered, or a
    duplicate board dropped): nothing reads that board any more, so nothing would ever close them and they
    sat open as live roles. Runs after renames, so a renamed board's rows are already under the new name.
    Leads come from feeds, not boards, and are left alone. A row comes back on its own if the board returns."""
    if not configured:
        return  # an empty config means a broken load, not every board removed
    today = date.today().isoformat()
    n = 0
    for e in queue:
        if _is_lead(e) or e.get("closed_on") or e["company"] in configured:
            continue
        e["closed_on"], e["closed_reason"] = today, UNCONFIGURED_REASON
        n += 1
    counts["closed_unconfigured"] = n


def _prune_stale(queue, counts, unverified=frozenset(), configured=None):
    """Drops "new"/"auto_blocked" entries whose employer-posted date is older than
    PRUNE_AFTER_DAYS, so queue.json (and the HTML page rendering it) doesn't grow forever. Never
    touches shortlisted/applied/dismissed - those came from an explicit `--mark`, a human decision
    the scout has no business overriding just because time passed. An entry with no cleanly-parsed
    posted date is kept rather than guessed at. Entries of `unverified` companies (fetch failed, shard
    missing, truncated or empty listing this run) are kept too: absence from a bad fetch proves nothing."""
    cutoff = (date.today() - timedelta(days=PRUNE_AFTER_DAYS)).isoformat()
    kept = []
    pruned = 0
    for e in queue:
        lead = _is_lead(e)
        # null dates exist in the queue; len(None) would crash the prune
        posted = e.get("posted") or (e.get("first_seen") if lead else "") or ""
        # an old posting still on the employer's board today is live (employers bump/relist), so keep it
        still_live = e.get("last_seen_live") == date.today().isoformat() and not e.get("closed_on")
        is_stale = (e["state"] in ("new", "opt_only", "auto_blocked") and len(posted) >= 10 and posted[:10] < cutoff
                    and not still_live and (lead or e["company"] not in unverified)
                    and (lead or e.get("closed_on") or (configured is not None and e["company"] not in configured)))
        if is_stale:
            pruned += 1
            counts.setdefault("pruned_ids", []).append(e["id"])
        else:
            kept.append(e)
    counts["pruned"] = pruned
    queue[:] = kept


def main():
    ap = argparse.ArgumentParser(description="Free ATS job discovery, standalone (no tracker dedup).")
    ap.add_argument("--init", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--recall", action="store_true", help="also queue matching roles that were fetched before but never queued (silent, capped, manual)")
    ap.add_argument("--queue", action="store_true")
    ap.add_argument("--all", action="store_true", help="with --queue: include every state")
    ap.add_argument("--json", action="store_true", help="with --queue: JSON output")
    ap.add_argument("--days", type=int, help="with --queue: only postings posted within the last N days")
    ap.add_argument("--html", metavar="PATH", help="with --queue: write a clickable HTML page instead of stdout")
    ap.add_argument("--closed-json", metavar="PATH", help="with --html: move closed rows to this sidecar file, loaded on first open")
    ap.add_argument("--filtered-json", metavar="PATH", help="with --html: add a 'filtered out' section whose rows ship in this sidecar file (from data/filtered.json)")
    ap.add_argument("--mark", nargs=2, metavar=("ID", "STATE"))
    ap.add_argument("--fetch-shard", metavar="I/N", help="fetch only shard I of N and write --out, no state changes")
    ap.add_argument("--out", metavar="PATH", help="with --fetch-shard: result file")
    ap.add_argument("--from-fetched", metavar="DIR", help="run using shard result files instead of fetching")
    ap.add_argument("--merge-local-workday", metavar="SNAPSHOT", help="fill unread Workday boards in --into from a workday_local.py snapshot")
    ap.add_argument("--into", metavar="DIR", help="with --merge-local-workday: the shard result directory")
    ap.add_argument("--skip-shards", metavar="DIR", help="write a shard file marking every board unread (laptop-only merge run)")
    args = ap.parse_args()
    if args.fetch_shard:
        return cmd_fetch_shard(args)
    if args.skip_shards:
        return write_skip_shards(args.skip_shards)
    if args.merge_local_workday:
        print(merge_local_workday(args.merge_local_workday, args.into))
        return None
    if args.init:
        return cmd_init()
    if args.queue:
        return cmd_queue(args)
    if args.mark:
        args.id, args.state = args.mark
        return cmd_mark(args)
    run(args)


if __name__ == "__main__":
    main()
