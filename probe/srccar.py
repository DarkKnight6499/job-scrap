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
base = f"https://recruiting.adp.com/srccar/public/rest/1/{c}"
show(base + "/search/?d=ExternalCareerSite")
show(base + "/search/", data=b"{}", extra={"Content-Type": "application/json"})
show(base + "/search/?d=ExternalCareerSite", data=json.dumps({"filters": [], "results": {"pageTitle": "Search Results", "zeroResultsMessage": "", "searchFailureMessage": "", "resultsFoundLabel": "", "bookmarkText": "", "pageNumber": 1, "sortOrder": "00001000", "shareText": "", "fields": []}, "pagefilter": {"page": 1}}).encode(), extra={"Content-Type": "application/json"})
show(f"https://recruiting.adp.com/srccar/public/rest/1/{c}/search?d=ExternalCareerSite&isResultsPage=Y")
