import json

import job_scout as js

CFG = json.load(open("data/config.json", encoding="utf-8"))
F = CFG["filters"]
BY_NAME = {c["name"]: c for c in CFG["companies"]}


def keep(title):
    return js.matches({"title": title, "location": "New York, NY"}, F)


def test_citi_frm_data_scientist_kept():
    assert keep("Global Rates, Data Scientist - Financial Resource Management, Vice President")


def test_plain_data_scientist_still_dropped():
    assert not keep("Data Scientist, Marketing Analytics")


def test_agfirst_reads_its_own_site_and_agcarolina_gets_cx_11():
    agfirst = BY_NAME["AgFirst Farm Credit Bank"]
    assert agfirst["site"] == "CX_1" and agfirst["formerly"] == "AgCarolina Farm Credit"
    assert BY_NAME["AgCarolina"]["site"] == "CX_11"


def test_rename_moves_old_agcarolina_rows_to_agfirst():
    queue = [{"id": "AgCarolina Farm Credit:5091", "lineage_root": "AgCarolina Farm Credit:5091", "company": "AgCarolina Farm Credit"}]
    js.apply_renames(CFG["companies"], {}, queue)
    assert queue[0]["company"] == "AgFirst Farm Credit Bank"
    assert queue[0]["id"] == "AgFirst Farm Credit Bank:5091"


def test_new_boards_present():
    assert BY_NAME["First Technology Federal Credit Union"]["company"] == "firsttechfed"
    assert BY_NAME["Abrigo"]["company"] == "bankerstoolbox"
    assert "06a768d1-cd90-4bea-8a3c-534deed5eede" in BY_NAME["Darling Consulting Group"]["board"]


def test_first_tech_left_not_covered():
    names = {c["name"] for c in json.load(open("data/unsupported.json", encoding="utf-8"))["companies"]}
    assert "First Technology Federal Credit Union" not in names
