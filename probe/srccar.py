# Scratch probe: why does MetLife's Avature board give only 6 jobs?
import re, json
import job_scout as js
c = {"name": "MetLife", "ats": "avature", "host": "www.metlifecareers.com", "list_path": "en_US/ml/SearchJobs"}
jobs, ok = js.avature(c)
print("fetcher jobs", len(jobs), ok)
for j in jobs[:10]:
    print(" ", j["title"], "|", j["location"])
for off in (0, 10, 20):
    raw = js.http(f"https://{c['host']}/{c['list_path']}/?jobOffset={off}", raw=True, timeout=40, headers={"Accept": "text/html"}).decode("utf-8", "ignore")
    print("offset", off, "len", len(raw), "articles", raw.count("article--result"), "JobDetail", len(re.findall(r"/JobDetail/", raw)))
    m = re.search(r"(\d[\d,]*)\s+(?:results|jobs|Jobs|Results)", raw)
    print("  total text:", m.group(0) if m else None)
    print("  listing sizes:", re.findall(r'listing[^>]{0,80}', raw)[:3])
    print("  sample:", re.sub(r"\s+", " ", raw[raw.find("JobDetail")-300: raw.find("JobDetail")+300])[:600] if "JobDetail" in raw else raw[:500])
for alt in ("en_US/ml/SearchJobs/?jobRecordsPerPage=50", "en_US/ml/SearchJobs/?folderRecordsPerPage=50&jobOffset=0"):
    raw = js.http(f"https://{c['host']}/{alt}", raw=True, timeout=40, headers={"Accept": "text/html"}).decode("utf-8", "ignore")
    print(alt, "JobDetail links", len(set(re.findall(r"/JobDetail/[^\"']+/(\d+)", raw))))
