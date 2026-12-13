"""Temporary, read-only probe: career sites for Workday employers with many estimated dates. Never requests a Workday host."""
import collections, json, re, traceback, urllib.parse, urllib.request
from datetime import date
from http.cookiejar import CookieJar
import job_scout as js
import find_career_mirrors as fm

real = js.http
def guard(url, *a, **k):
    if re.search(r"myworkday(jobs|site)?\.com", url):
        raise RuntimeError("Workday not read in this probe")
    return real(url, *a, **k)
js.http = guard

HOSTS = {
 "Booz Allen Hamilton": ["careers.boozallen.com"], "RTX": ["careers.rtx.com"], "Home Depot": ["careers.homedepot.com"],
 "Guidehouse": ["careers.guidehouse.com"], "Fidelity Investments": ["jobs.fidelity.com"], "Leidos": ["careers.leidos.com"],
 "Boeing": ["jobs.boeing.com"], "CRC Group": ["careers.crcgroup.com", "www.crcgroup.com"], "JLL": ["careers.jll.com", "jobs.jll.com"],
 "TD Bank": ["jobs.td.com", "careers.td.com"], "Danaher": ["jobs.danaher.com", "careers.danaher.com"],
 "Health Care Service Corporation": ["careers.hcsc.com", "jobs.hcsc.com"], "Fifth Third Bank": ["careers.53.com", "jobs.53.com"],
 "F.N.B. Corporation": ["careers.fnb-online.com", "jobs.fnb-online.com"], "MUFG": ["careers.mufgamericas.com", "jobs.mufgamericas.com"],
 "Raymond James": ["careers.raymondjames.com", "jobs.raymondjames.com"], "Morgan Stanley": ["www.morganstanley.com"],
 "T. Rowe Price": ["jobs.troweprice.com", "careers.troweprice.com"], "Regal Rexnord": ["careers.regalrexnord.com", "jobs.regalrexnord.com"],
 "KeyBank": ["jobs.key.com", "careers.key.com"], "Santander": ["careers.santanderus.com", "jobs.santanderus.com"],
 "Moderna": ["careers.modernatx.com", "jobs.modernatx.com"], "CSL": ["careers.csl.com", "jobs.csl.com"],
 "S&P Global": ["careers.spglobal.com", "jobs.spglobal.com"],
}
Q = json.load(open("data/queue.json"))
C = {c["name"]: c for c in json.load(open("data/config.json"))["companies"]}
def is_open(r): return r.get("state") in ("new", "opt_only") and not r.get("closed_on")
def exact(r): return r.get("posted") and r.get("posted_source") == "exact"
def days(a, b): return (date.fromisoformat(a[:10]) - date.fromisoformat(b[:10])).days
MARK = {"phenom": r"phenompeople|phApp\.ddo", "talentbrew": r"talentbrew|tbcdn|radancy", "eightfold": r"eightfold",
        "avature": r"avature", "jibe": r"jibe|icims", "successfactors": r"successfactors|sapsf", "workday": r"myworkdayjobs",
        "oracle": r"oraclecloud", "ld_jobposting": r'"JobPosting"'}

def compare(name, rows):
    mine = {r["id"].split(":", 1)[1]: r for r in Q if r["company"] == name}
    agree, gain = collections.Counter(), collections.Counter()
    for j in rows:
        e = mine.get(j["id"])
        if not e or not j.get("posted"):
            continue
        if exact(e):
            agree[max(-9, min(9, days(j["posted"], e["posted"])))] += 1
        elif is_open(e):
            gain["undated" if not e.get("posted") else ("floored" if e.get("posted_floor_on") else "approx")] += 1
            if e.get("posted") and e.get("posted_source") == "approx":
                gain[f"approx_diff_{max(-9, min(9, days(j['posted'], e['posted'])))}"] += 1
    print(f"   rows {len(rows)}; vs exact {dict(sorted(agree.items()))}; fallback gains {dict(gain)}", flush=True)

for name, hosts in HOSTS.items():
    c = C.get(name)
    if not c or c.get("ats") != "workday":
        print(f"== {name}: not a workday company in config"); continue
    print(f"\n== {name}", flush=True)
    for host in hosts:
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()), js.CareerRedirects({}))
        try:
            url, home = fm.fetch(opener, f"https://{host}/")
        except Exception as e:
            print(f"   {host}: {getattr(e, 'code', '')} {type(e).__name__} {str(e)[:80]}"); continue
        hits = [k for k, rx in MARK.items() if re.search(rx, home, re.I)]
        print(f"   {host} -> {url} {len(home)} bytes markers {hits}", flush=True)
    try:
        fm.candidates = lambda c, h=hosts: h
        _, found, notes = fm.probe(c)
        print(f"   finder: {found} notes {notes}", flush=True)
        if not found:
            continue
        m = found[0]
        cc = dict(c, mirror=m)
        if m["ats"] == "phenom":
            compare(name, js._phenom_mirror(cc))
        elif m["ats"] == "sitemap":
            rules = {}
            listed = sorted(js._sitemap_job_urls(m["sitemap"], rules), reverse=True)
            mine = {r["id"].split(":", 1)[1]: r for r in Q if r["company"] == name}
            res, n = collections.Counter(), 0
            for _, u in listed:
                if n >= 25: break
                try:
                    page = js._career_get(js._quoted_url(u), rules, timeout=30, headers={"Accept": "text/html"}).decode("utf-8", "ignore")
                except Exception:
                    res["fetch_failed"] += 1; continue
                n += 1
                f = js._page_workday_id(cc, page); d = js.iso_date((js._jsonld_jobposting(page) or {}).get("datePosted"))
                e = mine.get(f[1]) if f else None
                if not d: res["no_ld"] += 1
                elif e and exact(e): res[f"diff_{max(-9, min(9, days(d, e['posted'])))}"] += 1
                elif e and is_open(e): res["fallback_with_date"] += 1
                else: res["not_queued"] += 1
            print(f"   sitemap pages: {dict(res)}", flush=True)
        else:
            print("   talentbrew mirror: listing has no dates")
    except Exception:
        traceback.print_exc()
