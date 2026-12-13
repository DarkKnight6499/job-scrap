"""Live dry run of the page-dated sources (read-only, writes nothing): for each company of the given ATSs that has an
open undated or estimated row, read its board the way a scout run does, apply liveness (which adopts exact listing
dates), then run the enrichment retry. Works on an in-memory copy of data/queue.json; never touches Workday.
Prints per-source counts of open rows before and after."""
import collections, copy, json, sys
import job_scout as js
ATS = set(sys.argv[1:])
js.save_jd_text = lambda e, t: None
def no_workday(url, *a, **k):
    raise RuntimeError("Workday is not read in this dry run")
real_http = js.http
js.http = lambda url, *a, **k: no_workday(url) if "myworkdayjobs" in url else real_http(url, *a, **k)
queue = json.load(open("data/queue.json"))
cfg = json.load(open("data/config.json"))
ats = {c["name"]: c.get("ats") for c in cfg["companies"]}
def is_open(r):
    return r.get("state") in ("new", "opt_only") and not r.get("closed_on")
def counts(q):
    op = [r for r in q if is_open(r) and ats.get(r["company"]) in ATS]
    return (collections.Counter(ats[r["company"]] for r in op if not r.get("posted")),
            collections.Counter(ats[r["company"]] for r in op if r.get("posted") and r.get("posted_source") == "approx"),
            collections.Counter(ats[r["company"]] for r in op if r.get("posted") and r.get("posted_source") == "exact"))
want = {r["company"] for r in queue if is_open(r) and ats.get(r["company"]) in ATS
        and (not r.get("posted") or r.get("posted_source") == "approx")}
companies = [c for c in cfg["companies"] if c["name"] in want]
before = counts(queue)
q = copy.deepcopy(queue)
for c in companies:
    try:
        jobs, complete = js.FETCH[c["ats"]](c)
    except Exception as e:  # noqa: BLE001
        print(f"! {c['name']}: list failed: {e}")
        continue
    print(f"{c['name']} ({c['ats']}): {len(jobs)} listed, {sum(1 for j in jobs if j.get('posted'))} with a date")
    js._update_liveness(c["name"], jobs, complete, q, {}, c)
js._retry_enrichment(q, dict(cfg, companies=companies), cfg.get("keywords", []))
after = counts(q)
for name, (u, a, x) in (("before", before), ("after", after)):
    print(f"{name}: undated {dict(u)} | approx {dict(a)} | exact {dict(x)}")
for r in q:
    if is_open(r) and ats.get(r["company"]) in ATS:
        old = next(o for o in queue if o["id"] == r["id"])
        if (old.get("posted"), old.get("posted_source")) != (r.get("posted"), r.get("posted_source")):
            print(f"  {r['company']}: {old.get('posted') or '-'} ({old.get('posted_source') or 'none'}) -> {r.get('posted')} ({r.get('posted_source')})")
