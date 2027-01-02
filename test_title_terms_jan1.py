import json

import job_scout as js

F = json.load(open("data/config.json", encoding="utf-8"))["filters"]


def keep(title, loc="New York, NY"):
    return js.matches({"title": title, "location": loc}, F)


def test_lseg_regulatory_change_kept():
    assert keep("Assistant Manager, Business Compliance & Regulatory Change", "Charlotte, NC")


def test_sompo_cat_modeling_kept():
    assert keep("CAT Modeling Trainee", "Alpharetta, GA")
    assert keep("Senior Cat Modelling Analyst")


def test_unrelated_trainee_still_dropped():
    assert not keep("Claims Trainee", "Charlotte, NC")
    assert not keep("Insurance Operations Trainee", "Morristown, NJ")
