"""Temporary, read-only probe of true posted-date sources. Never requests a Workday host. Prints only."""
import collections, json, re, sys, traceback, urllib.parse
from datetime import date
import job_scout as js
from probe_posted_fields import fields

def guard(url, *a, **k):
    if re.search(r"myworkday(jobs|site)?\.com", url):
        raise RuntimeError("Workday not read in this probe")
    return real(url, *a, **k)
real = js.http
js.http = guard

Q = json.load(open("data/queue.json"))
CFG = json.load(open("data/config.json"))
C = {c["name"]: c for c in CFG["companies"]}
def is_open(r): return r.get("state") in ("new", "opt_only") and not r.get("closed_on")
def fallback(r): return not (r.get("posted") and r.get("posted_source") == "exact")
def get(url):
    return js._career_get(url, None, timeout=30, headers={"Accept": "text/html, */*", "User-Agent": js.BROWSER_UA}).decode("utf-8", "ignore")
def ld_date(page):
    p = js._jsonld_jobposting(page) or {}
    return js.iso_date(str(p.get("datePosted") or "")) or ""
def days(a, b):
    return (date.fromisoformat(a[:10]) - date.fromisoformat(b[:10])).days

def section(name):
    print(f"\n######## {name}", flush=True)

def pages(label, rows, n=3, suffix=""):
    for e in rows[:n]:
        url = e["link"] + suffix
        try:
            page = get(url)
        except Exception as exc:
            print(f"   {url}: fetch failed ({exc})"); continue
        print(f"   {url} (stored {e.get('posted') or 'none'} {e.get('posted_source') or ''}) {len(page)} bytes")
        for k, v in fields(page)[:12] or [("", "no date-looking field")]:
            print(f"      {k}: {v}")
        for m in list(re.finditer(r"(?i)(posted|date posted|posting date|publi\w+)\W{0,40}", page))[:4]:
            print("      ctx:", re.sub(r"\s+", " ", js.strip_html(page[m.start():m.start()+160]))[:140])

def run_recruiters():
    section("recruiter feeds (Selby Jennings, Oxford Knight)")
    for who in ("Selby Jennings", "Oxford Knight"):
        rows = [r for r in Q if r["company"].startswith(who) and is_open(r)]
        print(f"== {who}: {len(rows)} open rows")
        pages(who, rows, 4)

def run_others():
    section("non-Workday ATS job pages")
    by = collections.defaultdict(list)
    for r in Q:
        c = C.get(r["company"])
        if c and c.get("ats") != "workday" and is_open(r) and fallback(r):
            by[r["company"]].append(r)
    for name, rows in sorted(by.items(), key=lambda x: -len(x[1])):
        ats = C[name]["ats"]
        print(f"== {name} ({ats}): {len(rows)} rows")
        pages(name, rows, 2, "?in_iframe=1" if ats == "icims" else "")
        if ats == "icims":
            host = urllib.parse.urlsplit(rows[0]["link"]).netloc
            try:
                raw = get(f"https://{host}/jobs/search?ss=1&in_iframe=1&pr=0")
                cards = raw.split('class="iCIMS_JobCardItem"')[1:]
                print(f"   list page: {len(cards)} cards, {sum(bool(re.search(r'<span title=\"\\d', c)) for c in cards)} with a card date")
                if cards: print("   first card:", re.sub(r"\s+", " ", js.strip_html(cards[0]))[:300])
            except Exception as exc:
                print("   list page failed:", exc)

def run_phenom():
    section("Phenom career-site mirrors vs Workday startDate")
    tot = collections.Counter()
    for name, c in C.items():
        if c.get("ats") != "workday" or (c.get("mirror") or {}).get("ats") != "phenom":
            continue
        mine = {r["id"].split(":", 1)[1]: r for r in Q if r["company"] == name}
        if not any(is_open(r) for r in mine.values()):
            continue
        try:
            rows = js._phenom_mirror(c)
        except Exception as exc:
            print(f"== {name}: mirror failed {exc}"); continue
        agree = collections.Counter(); gain = collections.Counter()
        for j in rows:
            e = mine.get(j["id"])
            if not e or not j.get("posted"):
                continue
            if e.get("posted") and e.get("posted_source") == "exact":
                agree[max(-9, min(9, days(j["posted"], e["posted"])))] += 1
            elif is_open(e):
                gain["undated" if not e.get("posted") else "approx"] += 1
                if e.get("posted"):
                    gain[f"approx_diff_{max(-9, min(9, days(j['posted'], e['posted'])))}"] += 1
        n = sum(agree.values()); same = agree[0]
        tot["pairs"] += n; tot["same"] += same; tot["gain"] += gain["undated"] + gain["approx"]
        print(f"== {name}: {len(rows)} mirror rows; exact pairs {n}, same day {same}, diffs {dict(sorted(agree.items()))}; fallback rows with a mirror date {dict(gain)}", flush=True)
        ex = next((j for j in rows if j["id"] in mine), None)
        if ex:
            try:
                p = get(ex["career_url"])
                print(f"   page {ex['career_url']}: listing postedDate {ex['posted']}, page JSON-LD datePosted {ld_date(p)!r}")
            except Exception as exc:
                print("   page failed", exc)
    print("PHENOM TOTAL", dict(tot))

def run_sitemap():
    section("sitemap career-site mirrors: page JSON-LD datePosted vs Workday startDate")
    tot = collections.Counter()
    for name, c in C.items():
        if c.get("ats") != "workday" or (c.get("mirror") or {}).get("ats") != "sitemap":
            continue
        store = js.HOME / "mirror_pages" / (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") + ".json")
        known = js.load_json(store, {})
        rows = {r["id"].split(":", 1)[1]: r for r in Q if r["company"] == name}
        ex = [(u, rows[v[1]]) for u, v in known.items() if v and v[1] in rows and not fallback(rows[v[1]])][:10]
        fb = [(u, rows[v[1]]) for u, v in known.items() if v and v[1] in rows and fallback(rows[v[1]]) and is_open(rows[v[1]])][:4]
        if not fb:
            continue
        res = collections.Counter()
        for u, e in ex:
            try:
                d = ld_date(get(js._quoted_url(u)))
            except Exception as exc:
                res["fetch_failed"] += 1; continue
            if not d: res["no_ld"] += 1
            else: res[f"diff_{max(-9, min(9, days(d, e['posted'])))}"] += 1
        for u, e in fb:
            try:
                d = ld_date(get(js._quoted_url(u)))
            except Exception:
                res["fb_fetch_failed"] += 1; continue
            res["fb_ld" if d else "fb_no_ld"] += 1
        nfb = sum(1 for v in known.values() if v and v[1] in rows and fallback(rows[v[1]]) and is_open(rows[v[1]]))
        print(f"== {name}: {nfb} open fallback rows with a stored page; exact-row pages {dict(sorted(res.items()))}", flush=True)
        for k, v in res.items(): tot[k] += v
    print("SITEMAP TOTAL", dict(tot))

def run_adm():
    section("ADM BrassRing: page JSON-LD datePosted vs stored lastupdated")
    for e in [r for r in Q if r["company"] == "ADM"][:12]:
        try:
            print(f"   {e['id']} stored {e.get('posted')} {e.get('posted_source')} first_seen {e.get('first_seen')} -> page {ld_date(get(e['link']))!r}", flush=True)
        except Exception as exc:
            print("   failed", exc)

for f in (run_sitemap, run_adm):
    try:
        f()
    except Exception:
        traceback.print_exc()
