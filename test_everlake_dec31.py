import json

import job_scout as js

CFG = json.load(open("data/config.json", encoding="utf-8"))


def test_everlake_reads_its_brt_rss_feed():
    e = {c["name"]: c for c in CFG["companies"]}["Everlake"]
    assert e["ats"] == "sitemap" and "companyGK=42595" in e["sitemap"] and e["rss_posted"]


def test_oaktree_fund_ops_capital_management_kept():
    job = {"title": "Senior Associate/AVP, Global Private Debt, Fund Operations and Capital Management", "location": "New York, NY"}
    assert js.matches(job, CFG["filters"])
