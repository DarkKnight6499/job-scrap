import re, urllib.request, job_scout
def prove(name, cfg):
    try:
        jobs, ok = job_scout.FETCH[cfg["ats"]]({"name": name, **cfg})
        print("PROVE", name, cfg, ok, len(jobs), [(j["title"], j.get("location")) for j in jobs[:6]])
    except Exception as e:
        print("PROVEERR", name, cfg, repr(e)[:200])
prove("Varo Bank", {"ats": "lever", "slug": "varomoney"})
for h in ("needhamco.tal.net", "needhamandco.tal.net", "needhamandcompany.tal.net"):
    prove("Needham & Company", {"ats": "tal", "host": h, "vacancies": [3]})
    prove("Needham & Company", {"ats": "tal", "host": h, "vacancies": [3], "board_path": "vx/lang-en-GB/mobile-0/appcentre-ext/brand-4/xf-a663c72430c1/candidate/jobboard/vacancy/{n}/adv/"})
try:
    r = urllib.request.urlopen(urllib.request.Request("https://www.capecodfive.com/ultipro", headers={"User-Agent": job_scout.BROWSER_UA}), timeout=30)
    print("CC5", r.geturl())
except Exception as e:
    print("CC5ERR", repr(e)[:200])
