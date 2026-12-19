import re, urllib.request, job_scout
def prove(name, cfg):
    try:
        jobs, ok = job_scout.FETCH[cfg["ats"]]({"name": name, **cfg})
        print("PROVE", name, cfg, ok, len(jobs), [(j["title"], j.get("location")) for j in jobs[:6]])
    except Exception as e:
        print("PROVEERR", name, cfg, repr(e)[:200])
prove("Cape Cod 5", {"ats": "ukg", "board": "https://recruiting.ultipro.com/CAP1015CCFC/JobBoard/32503453-07ca-4df1-8c90-9a78b291d571"})
