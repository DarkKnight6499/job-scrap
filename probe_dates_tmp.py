"""Temporary read-only probe, round 2: Workday detail reach per tenant, Paycom page dates, SilkRoad and ClearCompany page markup."""
import json, re, time, traceback
import job_scout as js

T = json.load(open("probe_targets_tmp.json"))
cfg = json.load(open("data/config.json"))
C = {c["name"]: c for c in cfg["companies"]}

def section(name, fn):
    print(f"\n===== {name}", flush=True)
    try:
        fn()
    except Exception:
        traceback.print_exc()

def workday():
    for t in T["workday"]:
        c = C[t["company"]]
        site = t["site"] or (c["site"][0] if isinstance(c["site"], list) else c["site"])
        url = f"https://{c['host']}/wday/cxs/{c['tenant']}/{site}{t['id']}"
        try:
            d = js.http(url, timeout=30)
            info = d.get("jobPostingInfo") or {}
            p, src = js._workday_detail_posted(info)
            print(f"OK   {t['company']} ({t['n']} rows) host={c['host']} start={info.get('startDate')} stored={t['posted']} seen={t['first_seen']} -> {p} {src}", flush=True)
        except Exception as e:
            print(f"FAIL {t['company']} ({t['n']} rows) host={c['host']} {type(e).__name__} {str(e)[:90]}", flush=True)
        time.sleep(3)

def paycom():
    for t in T["paycom"]:
        try:
            raw = js.http(t["url"], raw=True, timeout=40, headers={"User-Agent": js.BROWSER_UA, "Accept": "text/html"}).decode("utf-8", "ignore")
            print(t["company"], "seen", t["first_seen"], "datePosted", js._page_date(raw), "text", len(js._jsonld_text(raw)), flush=True)
        except Exception as e:
            print(t["company"], "ERR", type(e).__name__, str(e)[:90])
        time.sleep(1)

def silkroad():
    for u in T["bu"]:
        raw = js.http(u, raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
        for m in re.finditer(r"PostingDate|Posted Date", raw):
            print(u, "ctx:", re.sub(r"\s+", " ", raw[max(0, m.start() - 200): m.end() + 250]))
        time.sleep(1)

def clearcompany():
    for t in T["clearcompany"]:
        raw = js.http(t["url"], raw=True, timeout=40, headers={"User-Agent": js.BROWSER_UA, "Accept": "text/html"}).decode("utf-8", "ignore")
        print(t["url"], "len", len(raw), "datePosted", re.findall(r'"datePosted"\s*:\s*"[^"]*"', raw)[:2],
              "date words", [re.sub(r"\s+", " ", m.group(0)) for m in re.finditer(r"(?i)(posted|post date|date posted)[^<]{0,50}", raw)][:4])
        time.sleep(1)

section("paycom", paycom)
section("silkroad", silkroad)
section("clearcompany", clearcompany)
section("workday", workday)
