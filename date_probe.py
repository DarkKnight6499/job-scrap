"""Temporary, read-only probe (2): Jibe front ends for iCIMS employers, and Selby Jennings job pages at a slow pace."""
import json, re, time, urllib.request
import job_scout as js
from probe_posted_fields import fields

Q = json.load(open("data/queue.json"))
def is_open(r): return r.get("state") in ("new", "opt_only") and not r.get("closed_on")

JIBE = {"Rivian": ["careers.rivian.com"], "Emory University": ["careers.emory.edu", "jobs.emory.edu"],
        "East West Bank": ["careers.eastwestbank.com", "jobs.eastwestbank.com"], "Crum & Forster": ["careers.cfins.com", "jobs.cfins.com"],
        "Western & Southern Financial": ["careers.westernsouthern.com", "jobs.westernsouthern.com"],
        "Affinius Capital": ["careers.affiniuscapital.com"], "Marathon Asset Management": ["careers.marathonfund.com"]}
print("######## Jibe front ends", flush=True)
for name, hosts in JIBE.items():
    mine = {r["role"].lower() for r in Q if r["company"] == name and is_open(r)}
    for h in hosts:
        try:
            d = js.http(f"https://{h}/api/jobs?page=1&limit=100", headers={"Accept": "application/json"}, timeout=30)
            jobs = [r.get("data") or {} for r in d.get("jobs") or []]
            dated = sum(bool(j.get("posted_date")) for j in jobs)
            same = sum((j.get("title") or "").lower() in mine for j in jobs)
            print(f"== {name} {h}: total {d.get('totalCount')} first page {len(jobs)}, posted_date on {dated}, titles in queue {same}; "
                  f"sample {[(j.get('title'), j.get('posted_date'), j.get('create_date'), j.get('update_date'), (j.get('apply_url') or '')[:60]) for j in jobs[:2]]}", flush=True)
        except Exception as e:
            print(f"== {name} {h}: {getattr(e, 'code', '')} {type(e).__name__} {str(e)[:100]}", flush=True)

print("\n######## Selby Jennings, one page every 20 s", flush=True)
rows = [r for r in Q if r["company"].startswith("Selby Jennings") and is_open(r)][:6]
for r in rows:
    for ua in (js.UA["User-Agent"],):
        try:
            req = urllib.request.Request(r["link"], headers={"User-Agent": ua, "Accept": "text/html"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                page = resp.read().decode("utf-8", "ignore")
            print(f"   {r['link']} 200 {len(page)} bytes stored {r.get('posted')}; {fields(page)[:8]}", flush=True)
        except Exception as e:
            print(f"   {r['link']}: {getattr(e, 'code', '')} {getattr(e, 'headers', {}) and dict(e.headers).get('Retry-After')} {type(e).__name__}", flush=True)
    time.sleep(20)
