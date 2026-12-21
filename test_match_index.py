"""match_index.py: the compact index the n8n mail flow matches mail against."""
import json

import match_index


def test_req_tokens_cover_workday_reposts_and_skip_short_numbers():
    toks = match_index.req_tokens("/job/NY/ALM-Risk-Manager_R-0000180224-1")
    assert {"R0000180224", "0000180224", "R00001802241"} <= set(toks)
    assert match_index.req_tokens("/job/NY/Analyst_R94687-2")[:2] == ["94687", "946872"]
    assert match_index.req_tokens("https://x.icims.com/jobs/5952/analyst/job") == []
    assert "210779693" in match_index.req_tokens("https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/job/210779693")


def test_build_maps_tenants_from_config_and_links(tmp_path):
    cfg = {"companies": [{"name": "Acme Bank", "ats": "workday", "host": "acmebank.wd1.myworkdayjobs.com", "tenant": "acmebank"},
                         {"name": "Borealis", "ats": "greenhouse", "slug": "borealis"}]}
    queue = [
        {"id": "Acme Bank:/job/NY/Treasury-Analyst_R-0004521", "company": "Acme Bank", "role": "Treasury Analyst",
         "link": "https://acmebank.wd1.myworkdayjobs.com/External/job/NY/Treasury-Analyst_R-0004521", "state": "new"},
        {"id": "Cobalt:99120011", "company": "Cobalt", "role": "Risk Analyst",
         "link": "https://cobalt.wd5.myworkdayjobs.com/Careers/job/X_99120011", "state": "applied"},
    ]
    idx = match_index.build(queue, cfg)
    assert idx["tenants"] == {"acmebank": ["Acme Bank"], "cobalt": ["Cobalt"]}
    assert idx["companies"] == ["Acme Bank", "Borealis", "Cobalt"]
    assert idx["rows"][0][:4] == ["Acme Bank:/job/NY/Treasury-Analyst_R-0004521", "Acme Bank", "Treasury Analyst", "acmebank"]
    assert "R0004521" in idx["rows"][0][4] and idx["rows"][1][5] == "applied"
    q, c, out = tmp_path / "q.json", tmp_path / "c.json", tmp_path / "docs" / "match_index.json"
    q.write_text(json.dumps(queue)), c.write_text(json.dumps(cfg))
    match_index.main(["--queue", str(q), "--config", str(c), "--out", str(out)])
    assert json.loads(out.read_text())["version"] == 1
