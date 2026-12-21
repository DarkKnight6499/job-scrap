import re, urllib.parse
import job_scout as js
for host in ("jobs.newyorklife.com", "jobs.newyorklife.com/apogemcapital"):
    for kw in ("", "(valuation)", "(valuations)"):
        q = {"locale": "en_US", "startrow": 0}
        if kw: q["keywords"] = kw
        try:
            raw = js.http(f"https://{host}/services/rss/job/?" + urllib.parse.urlencode(q), raw=True, timeout=40, headers={"Accept": "application/rss+xml, */*"}).decode("utf-8", "ignore")
            titles = re.findall(r"<title>(.*?)</title>", raw)[1:]
            print(host, kw or "-", len(titles), titles[:8])
        except Exception as e:
            print(host, kw, "ERR", e)
c = {"name": "Apogem", "ats": "successfactors", "host": "jobs.newyorklife.com", "locale": "en_US"}
jobs, ok = js.successfactors(c)
print("adapter", len(jobs), [j["title"] for j in jobs if "aluation" in j["title"]])
