import json, job_scout
H = {"User-Agent": job_scout.BROWSER_UA, "Accept": "application/json, text/plain, */*"}
def get(u, data=None):
    try:
        b = job_scout.http(u, raw=True, timeout=30, headers=H, data=data).decode("utf-8", "ignore")
        print("OK", u, len(b), b[:600].replace("\n", " ")); return b
    except Exception as e:
        print("ERR", u, repr(e)[:160]); return ""
c = "1145507"
for u in [f"https://recruiting.adp.com/srccar/public/rest/1/{c}/search/",
          f"https://recruiting.adp.com/srccar/public/rest/1/{c}/search/?isResultsPage=Y",
          f"https://recruiting.adp.com/srccar/public/rest/1/{c}/job/list",
          f"https://recruiting.adp.com/srccar/public/RTI.home?c={c}&d=ExternalCareerSite&r=1",
          f"https://recruiting.adp.com/srccar/public/nghome.guid?c={c}",
          f"https://recruiting.adp.com/srccar/public/rest/1/{c}/config"]:
    get(u)
