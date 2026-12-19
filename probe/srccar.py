import re, html, job_scout
for name, cfg in [("First BanCorp", {"ats": "csod", "corp": "firstbankpr"})]:
    try:
        jobs, ok = job_scout.FETCH[cfg["ats"]]({"name": name, **cfg})
        print("PROVE", name, ok, len(jobs), [(j["title"], j.get("location")) for j in jobs[:8]])
    except Exception as e:
        print("PROVEERR", name, repr(e)[:200])
p = job_scout.http("https://kclife.com/Careers.aspx", raw=True, timeout=30, headers={"User-Agent": job_scout.BROWSER_UA}).decode("utf-8", "ignore")
for href, text in re.findall(r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', p, re.I | re.S):
    t = " ".join(job_scout.strip_html(text).split())
    if "areer" in href or "osition" in href or "osition" in t:
        print("KCL", href, "|", t)
