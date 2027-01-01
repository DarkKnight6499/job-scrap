"""Temporary read-only probe: which date fields do Paycom, ClearCompany, SilkRoad and Workday detail pages carry?"""
import json, re, time, traceback
import job_scout as js

def dates_in(obj, path=""):
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out += dates_in(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:2]):
            out += dates_in(v, f"{path}[{i}]")
    elif isinstance(obj, str) and re.search(r"\d{4}-\d\d-\d\d|\d{1,2}/\d{1,2}/\d{4}", obj):
        out.append((path, obj[:40]))
    elif re.search(r"date|post|creat|publish|open", path.rsplit(".", 1)[-1], re.I):
        out.append((path, repr(obj)[:40]))
    return out

def section(name, fn):
    print(f"\n===== {name}")
    try:
        fn()
    except Exception:
        traceback.print_exc()

cfg = json.load(open("data/config.json"))
C = {c["name"]: c for c in cfg["companies"]}

# Paycom: the preview search response
def paycom():
    orig = js.http
    seen = {}
    def spy(url, *a, **k):
        r = orig(url, *a, **k)
        if "job-posting-previews/search" in str(url) and "p" not in seen:
            seen["p"] = 1
            rows = r.get("jobPostingPreviews") or []
            print("top keys:", sorted(r.keys()))
            if rows:
                print("preview keys:", sorted(rows[0].keys()))
                print("date-like:", dates_in(rows[0]))
        return r
    js.http = spy
    try:
        for n in ("DoubleLine Capital", "Atlanticus Services"):
            jobs, ok = js.paycom(C[n])
            print(n, len(jobs), ok, "posted sample:", [j.get("posted") for j in jobs[:5]])
            seen.clear()
            if jobs:  # the job's own page
                raw = js.http(jobs[0]["url"], raw=True, timeout=40, headers={"User-Agent": js.BROWSER_UA, "Accept": "text/html"}).decode("utf-8", "ignore")
                print(" page datePosted:", re.findall(r'"datePosted"\s*:\s*"[^"]*"', raw)[:2], "len", len(raw))
                for m in re.finditer(r"(?i)(posted|date)[^<>\"]{0,40}", raw):
                    print("  text:", m.group(0)[:60]); break
    finally:
        js.http = orig

def clearcompany():
    for n in ("Oppenheimer", "Stellantis Financial Services"):
        site = C[n]["site"]
        page = js.http(f"https://apply.clearcompany.com/{site}", raw=True, timeout=40, headers={"User-Agent": js.BROWSER_UA, "Accept": "text/html"}).decode("utf-8", "ignore")
        sid = re.search(r"""data-site-id\s*=\s*["']([0-9a-f-]{36})["']""", page, re.I).group(1).lower()
        d = js.http(js.CLEARCOMPANY_API.format(site_id=sid, page=0), headers={"Accept": "application/json"}, timeout=40)
        rows = d.get("results") or []
        print(n, "top keys:", sorted(d.keys()), "rows", len(rows))
        if rows:
            print(" row keys:", sorted(rows[0].keys()))
            print(" date-like:", dates_in(rows[0]))
        time.sleep(1)

def silkroad():
    urls = ["https://jobs.silkroad.com/NYULangone/NYULHCareers/jobs/116117", "https://jobs.silkroad.com/NYULangone/NYULHCareers/jobs/116180",
            "https://jobs.silkroad.com/BU/External/jobs/317304", "https://jobs.silkroad.com/BU/External/jobs/317315"]
    for u in urls:
        raw = js.http(u, raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
        print(u, "len", len(raw), "datePosted:", re.findall(r'"datePosted"\s*:\s*"[^"]*"', raw)[:2])
        for m in re.finditer(r"(?i)(post(ed|ing)?\s*date|date\s*posted|posted on|open(ed|ing)? date)[^<]{0,60}", raw):
            print("   text:", re.sub(r"\s+", " ", m.group(0))[:90])
        for m in re.finditer(r'<script type="application/ld\+json">(.*?)</script>', raw, re.S):
            print("   ld:", re.sub(r"\s+", " ", m.group(1))[:300])
        time.sleep(1)
    # a page that did give a date, for comparison
    raw = js.http("https://jobs.silkroad.com/NYULangone/NYULHCareers", raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
    ids = re.findall(r'Jobs_PagedJobList_Job-(\d+)', raw)[:3]
    print("listing ids", ids)
    for i in ids[:2]:
        u = f"https://jobs.silkroad.com/NYULangone/NYULHCareers/jobs/{i}"
        raw = js.http(u, raw=True, timeout=40, headers={"Accept": "text/html, */*"}).decode("utf-8", "ignore")
        print(u, "datePosted:", re.findall(r'"datePosted"\s*:\s*"[^"]*"', raw)[:2])
        time.sleep(1)

def workday():
    for n, jid in (("Booz Allen Hamilton", "/job/Fayetteville-NC/C-UAS-Analyst_R0254912"), ("Centene", "/job/Remote-MO/Senior-Business-Technical-Analyst_1672956"),
                   ("Guidehouse", None)):
        c = C[n]
        if jid is None:
            continue
        site = c["site"][0] if isinstance(c["site"], list) else c["site"]
        for url, kind in ((f"https://{c['host']}/wday/cxs/{c['tenant']}/{site}{jid}", "cxs"), (f"https://{c['host']}/en-US/{site}{jid}", "html")):
            try:
                raw = js.http(url, raw=True, timeout=30, headers={"Accept": "application/json" if kind == "cxs" else "text/html", "User-Agent": js.BROWSER_UA}).decode("utf-8", "ignore")
                print(n, kind, "OK len", len(raw), re.findall(r'"(?:startDate|datePosted|postedOn)"\s*:\s*"[^"]*"', raw)[:3])
            except Exception as e:
                print(n, kind, "ERR", type(e).__name__, str(e)[:120])
            time.sleep(2)

section("paycom", paycom)
section("clearcompany", clearcompany)
section("silkroad", silkroad)
section("workday", workday)
