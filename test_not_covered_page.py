import json

import not_covered_page as ncp

UNS = [{"name": "Known", "reason": "H-1B LCA sponsor (3 quant, risk or finance LCAs FY2024-26, New York, NY); no board"},
       {"name": "Home", "reason": "Custom careers site with no supported ATS (checked 2026-11-20); check the site directly"},
       {"name": "Listed", "reason": "Akamai blocks the job list", "url": "https://listed.com/careers"},
       {"name": "Nothing", "reason": "H-1B cap-exempt employer (confirmed (university)); PageUp"}]
LINKS = {"Known": {"url": "https://known.com/careers", "kind": "careers", "from": "sec_ia"},
         "Home": {"url": "https://home.com/", "kind": "site", "from": "lca_email"}}
LCA = {"Known": {"legal_name": "Known Capital LLC", "matching_lcas": 3, "fy_latest_matching": 1, "region": "nyc",
                 "worksites": ["New York, NY", "Stamford, CT"], "titles": ["Risk Analyst"], "perm_matching": 1,
                 "median_wage": 120000, "entities": [{"entry_level": 2}]}}


def test_every_row_has_a_link_and_kind():
    rows = {r["n"]: r for r in ncp.rows(UNS, LINKS, LCA)}
    assert (rows["Known"]["u"], rows["Known"]["k"]) == ("https://known.com/careers", "careers")
    assert (rows["Home"]["u"], rows["Home"]["k"]) == ("https://home.com/", "site")
    assert (rows["Listed"]["u"], rows["Listed"]["k"]) == ("https://listed.com/careers", "careers")
    assert rows["Nothing"]["k"] == "search" and rows["Nothing"]["u"].startswith("https://www.google.com/search?q=")
    assert all(r["u"].startswith("https://") for r in rows.values())


def test_sponsor_facts_and_groups():
    r = {r["n"]: r for r in ncp.rows(UNS, LINKS, LCA)}
    k = r["Known"]
    assert (k["lca"], k["fy"], k["entry"], k["perm"], k["nyc"], k["st"], k["q"]) == \
        (3, 1, 2, 1, True, ["NY", "CT"], "Known Capital LLC")
    assert k["why"] == "" and k["g"] == "H-1B sponsor"
    assert r["Home"]["g"] == "Custom careers site" and r["Nothing"]["g"] == "Cap-exempt"
    assert r["Listed"]["g"] == "Blocked or special" and r["Listed"]["why"] == "Akamai blocks the job list"


def test_page_embeds_data_safely():
    uns = UNS + [{"name": "Evil </script><b>", "reason": "x"}]
    page = ncp.build(uns, LINKS, LCA, "2026-12-13")
    assert "Not covered employers (5)" in page
    blob = page.split("const DATA = ", 1)[1].split(";\n", 1)[0]
    assert "</script>" not in blob
    assert len(json.loads(blob.replace("<\\/", "</"))) == 5
