"""Scratch (removed before the PR): run the jsonld_page and sitemap readers on candidate Not covered sites."""
import json, collections
import job_scout as js
for c in json.load(open("jsonld_candidates.json")):
    try:
        jobs, complete = js.FETCH[c["ats"]](dict(c))
        print("PROVE\t" + json.dumps({"name": c["name"], "ats": c["ats"], "n": len(jobs), "complete": complete,
              "fields": {k: v for k, v in c.items() if k not in ("name",)},
              "urls_sample": [], "sample": [(j["title"], j["location"], j["url"][:90], j.get("posted")) for j in jobs[:6]]}), flush=True)
    except Exception as e:
        print("FAIL\t" + json.dumps({"name": c["name"], "ats": c["ats"], "err": f"{type(e).__name__} {str(e)[:120]}"}), flush=True)
