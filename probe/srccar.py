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
for dom in ["wesbanco", "wesbancoexternal", "wesbancocareers", "wesbancoexternalcareers", "wesbancobank", "wesbancoext"]:
    show(f"https://myjobs.adp.com/public/staffing/v1/career-site/{dom}")
    show(f"https://recruiting.adp.com/srccar/public/rest/1/{dom}/search/")
