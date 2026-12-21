import json
from pathlib import Path

import job_scout as js

HERE = Path(__file__).parent


def _cfg():
    return json.loads((HERE / "data" / "config.json").read_text(encoding="utf-8"))


def _keeps(title, f):
    return js.contains_any(title, js._area_terms(f["title_include"])) and js.title_filter_reason({"title": title}, f) is None


def test_actuary_model_validation_kept():
    f = _cfg()["filters"]
    assert _keeps("Actuary, Model Validation", f)
    assert js.title_filter_reason({"title": "Actuarial Analyst, Pricing"}, f) == ("title_exclude_unless", "actuarial")


def test_insurance_investment_consultant_kept():
    assert _keeps("Insurance Investment Consultant", _cfg()["filters"])


def test_mitsubishi_hc_capital_america_board():
    c = {x["name"]: x for x in _cfg()["companies"]}["Mitsubishi HC Capital America"]
    assert c == {"name": "Mitsubishi HC Capital America", "ats": "adp_wfn",
                 "cid": "2c4134ac-0d02-4861-8e4b-a28f095f23fe", "ccId": "9200128486213_2"}


def test_metlife_avature_pages_by_six():
    assert {x["name"]: x for x in _cfg()["companies"]}["MetLife"]["page_size"] == 6
