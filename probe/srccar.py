# Scratch probe: Fortress Avature, MetLife page size, Mitsubishi HC Capital America ADP, SuMi Trust boards.
import re
import job_scout as js
def show(c, n=8):
    try:
        jobs, ok = js.FETCH[c["ats"]](c)
        print("==", c["name"], c["ats"], "jobs", len(jobs), ok)
        for j in jobs[:n]:
            print("   ", j["title"], "|", j.get("location"))
        return jobs
    except Exception as e:
        print("==", c["name"], "ERR", type(e).__name__, str(e)[:200]); return []
for lp in ():
    raw = js.http(f"https://careers.fortress.com/{lp}", raw=True, timeout=40, headers={"Accept": "text/html"}).decode("utf-8", "ignore")
    ids = set(re.findall(r"/JobDetail/[^\"']+/(\d+)", raw))
    print("fortress", lp, "ids", len(ids), "articles", raw.count("article--result"), re.findall(r"(\d+)\s+results", raw)[:1])
for host, lp in (("careers.fortress.com", "ExternalCareers/SearchJobs"), ("fortress.avature.net", "ExternalCareers/SearchJobs"), ("fortress.avature.net", "careers/SearchJobs")):
    jobs = show({"name": "Fortress Investment Group", "ats": "avature", "host": host, "list_path": lp}, 40)
    print("   valuation rows:", [j["title"] for j in jobs if "aluation" in j["title"]])
for ps in (6, 10):
    jobs = show({"name": "MetLife", "ats": "avature", "host": "www.metlifecareers.com", "list_path": "en_US/ml/SearchJobs", "page_size": ps}, 3)
    print("   US rows:", sum(1 for j in jobs if "United States" in (j.get("location") or "") or re.search(r", [A-Z]{2}\b", j.get("location") or "")))
show({"name": "Mitsubishi HC Capital America", "ats": "adp_wfn", "cid": "2c4134ac-0d02-4861-8e4b-a28f095f23fe"}, 30)
show({"name": "Sumitomo Mitsui Trust Bank (U.S.A.) Limited", "ats": "smartrecruiters", "slug": "sumitomomitsuitrustbankusalimited"})
show({"name": "Fortress Workday", "ats": "workday", "host": "fortress.wd503.myworkdayjobs.com", "tenant": "fortress", "site": "Careers"})
