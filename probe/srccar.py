import json, job_scout
H = {"User-Agent": job_scout.BROWSER_UA, "Accept": "application/json, text/plain, */*"}
def get(u, data=None):
    try:
        b = job_scout.http(u, raw=True, timeout=30, headers=H, data=data).decode("utf-8", "ignore")
        print("OK", u, len(b), b[:600].replace("\n", " ")); return b
    except Exception as e:
        print("ERR", u, repr(e)[:160]); return ""
c = "1145507"
import urllib.error
def show(u, data=None, extra=None):
    h = dict(H, **(extra or {}))
    try:
        b = job_scout.http(u, raw=True, timeout=30, headers=h, data=data).decode("utf-8", "ignore")
        print("OK", u, len(b), b[:700].replace("\n", " "))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")[:400] if hasattr(e, "read") else ""
        print("ERR", u, e.code, body.replace("\n", " "))
    except Exception as e:
        print("ERR", u, repr(e)[:160])
for dom in ["wesbancoexternal", "wesbancocareers"]:
    try:
        jobs, ok = job_scout.adp_rm({"name": "WesBanco", "ats": "adp_rm", "domain": dom})
        print("PROVE", dom, ok, len(jobs), [(j["title"], j.get("location")) for j in jobs[:6]])
    except Exception as e:
        print("PROVEERR", dom, repr(e)[:200])
