import job_scout as js
for c in ({"name": "Mitsubishi HC Capital America", "ats": "adp_wfn", "cid": "2c4134ac-0d02-4861-8e4b-a28f095f23fe", "ccId": "9200128486213_2"},):
    jobs, ok = js.adp_wfn(c)
    print(c["name"], len(jobs), ok)
    for j in jobs[:40]:
        print("  ", j["title"], "|", j["location"], "|", j["posted"])
