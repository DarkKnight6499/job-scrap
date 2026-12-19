import json, job_scout as js
cfg = json.load(open("data/config.json", encoding="utf-8"))
js._load_title_terms(cfg)
cands = [
    {"name": "Capital One Campus", "ats": "talentbrew", "host": "www.capitalonecareers.com", "filter": "2027", "max_pages": 60},
]
for c in cands:
    try:
        jobs, complete = js.FETCH[c["ats"]](c)
    except Exception as e:
        print("PROBE", c["name"], "ERROR", repr(e)); continue
    keep = [j for j in jobs if js.matches(j, cfg["filters"])]
    print("PROBE", c["name"], "jobs", len(jobs), "complete", complete, "pass_filters", len(keep))
    for j in jobs[:40]:
        print("  ALL", j["title"], "|", j.get("location"), "|", j.get("posted"), "|", j["url"])
    for j in keep[:40]:
        print("  KEEP", j["title"], "|", j.get("location"))
    for j in keep[:3]:
        try:
            text = js.describe(c, j)[0]
            print("  DESC", j["title"], len(text), js.classify_sponsorship(text, j["title"]))
        except Exception as e:
            print("  DESC ERR", repr(e))
