"""Temporary, read-only probe (3): Jibe posted_date against known exact dates. Never requests a Workday host."""
import collections, json, re
from datetime import date
import job_scout as js

Q = json.load(open("data/queue.json"))
C = {c["name"]: c for c in json.load(open("data/config.json"))["companies"]}
def is_open(r): return r.get("state") in ("new", "opt_only") and not r.get("closed_on")
def days(a, b): return max(-9, min(9, (date.fromisoformat(a[:10]) - date.fromisoformat(b[:10])).days))

for name, host in (("Rivian", "careers.rivian.com"), ("Emory University", "careers.emory.edu"), ("S&P Global", "careers.spglobal.com")):
    mine = {r["id"].split(":", 1)[1]: r for r in Q if r["company"] == name}
    got, page = {}, 1
    while page <= 25:
        try:
            d = js.http(f"https://{host}/api/jobs?page={page}&limit=100", headers={"Accept": "application/json"}, timeout=40)
        except Exception as e:
            print(f"   page {page} failed {e}"); break
        rows = [r.get("data") or {} for r in d.get("jobs") or []]
        for j in rows:
            u = j.get("apply_url") or ""
            m = re.search(r"/jobs/(\d+)/", u) if "icims" in u else re.search(r"myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?[^/]+(/job/[^?]+?)(?:/apply)?(?:\?|$)", u)
            if m:
                got[m.group(1)] = j
        if len(rows) < 100:
            break
        page += 1
    vs, gain, lists = collections.Counter(), collections.Counter(), collections.Counter()
    for jid, j in got.items():
        e = mine.get(jid)
        p = str(j.get("posted_date") or "")[:10]
        if not e or not p:
            continue
        if e.get("posted") and e.get("posted_source") == "exact":
            vs[days(p, e["posted"])] += 1
            if days(p, e["posted"]) != 0 and vs["shown"] < 4:
                vs["shown"] += 1; print(f"   differ {jid}: jibe {j.get('posted_date')} create {j.get('create_date')} stored {e['posted']}")
        elif is_open(e):
            gain["undated" if not e.get("posted") else "approx"] += 1
            if e.get("posted"): gain[f"approx_diff_{days(p, e['posted'])}"] += 1
            if p > (e.get("first_seen") or p): gain["after_first_seen"] += 1
    miss = sum(1 for k, e in mine.items() if is_open(e) and not (e.get("posted_source") == "exact") and k not in got)
    print(f"== {name} {host}: jibe jobs {len(got)} mapped; vs exact {dict(sorted((k, v) for k, v in vs.items() if k != 'shown'))}; "
          f"fallback gains {dict(gain)}; open fallback rows not on jibe {miss}", flush=True)
    print("   sample apply urls", [j.get("apply_url") for j in list(got.values())[:2]], flush=True)
