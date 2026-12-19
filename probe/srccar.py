import re, job_scout
for name, cfg in [("First BanCorp", {"ats": "csod", "corp": "firstbankpr", "site": 3}),
                  ("First BanCorp 2", {"ats": "csod", "corp": "firstbankpr", "site": 2}),
                  ("First BanCorp 4", {"ats": "csod", "corp": "firstbankpr", "site": 4})]:
    try:
        jobs, ok = job_scout.FETCH[cfg["ats"]]({"name": name, **cfg})
        print("PROVE", name, ok, len(jobs), [(j["title"], j.get("location")) for j in jobs[:8]])
    except Exception as e:
        print("PROVEERR", name, repr(e)[:200])
for u in ["https://www.kclife.com/Careers.aspx", "https://www.kclife.com/Careers/Positions.aspx"]:
    try:
        p = job_scout.http(u, raw=True, timeout=30, headers={"User-Agent": job_scout.BROWSER_UA}).decode("utf-8", "ignore")
    except Exception as e:
        print("ERR", u, repr(e)[:120]); continue
    for href, text in re.findall(r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', p, re.I | re.S):
        t = " ".join(job_scout.strip_html(text).split())
        if "areer" in href or "osition" in href.lower() or "osition" in t:
            print("KCL", u, href, "|", t)
