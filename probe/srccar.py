import re, json, job_scout
UA = {"User-Agent": job_scout.BROWSER_UA, "Accept": "text/html,application/json,*/*"}
def get(u, h=UA):
    try:
        b = job_scout.http(u, raw=True, timeout=30, headers=h).decode("utf-8", "ignore")
        print("OK", u, len(b)); return b
    except Exception as e:
        print("ERR", u, repr(e)[:200]); return ""
page = get("https://recruiting.adp.com/srccar/public/RTI.home?c=1145507")
print("PAGE", re.sub(r"\s+", " ", page))
js = get("https://myjobs.cf.adp.com/main.c683dba0e2175a4b.js")
for kw in ("career-site", "srccar", "RTI.home", "clientId", "/public/staffing"):
    for m in list(re.finditer(re.escape(kw), js))[:6]:
        print("CTX", kw, "|", js[max(0, m.start()-200):m.start()+200].replace("\n", " "))
for u in ["https://myjobs.adp.com/public/staffing/v1/career-site/1145507",
          "https://recruiting.adp.com/srccar/public/staffing/v1/career-site?c=1145507",
          "https://myjobs.adp.com/public/staffing/v1/career-site?cid=1145507"]:
    print("TRY", get(u, {"User-Agent": job_scout.BROWSER_UA, "Accept": "application/json"})[:400])
