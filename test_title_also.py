"""A board's title_also list adds title terms for that board only (EY group codes, 2026-12-19)."""
import json

import job_scout as js

CFG = json.loads((js.REPO_DIR / "data" / "config.json").read_text(encoding="utf-8"))
F = CFG["filters"]
EY = [c for c in CFG["companies"] if c["name"] == "EY"][0]


def _ok(title, c):
    return js.matches(dict(title=title, location="New York, NY"), js.company_filters(c, F))


def test_ey_group_codes_pass_only_at_ey():
    title = "USA - Consulting - FSO QAS - MLR - Staff - S/F 2027"
    assert _ok(title, EY) and not _ok(title, {"name": "Other"}) and not js.matches(dict(title=title, location="New York, NY"), F)
    assert _ok("USA - Consulting - FSO QAS - MLR - Senior - S/F 2027", EY)


def test_excludes_still_apply_and_other_ey_titles_unchanged():
    assert not _ok("USA - Consulting - FSO QAS - Intern - Summer 2027", EY)
    assert not _ok("FSO - Cloud Architect - Manager", EY)


def test_queue_cleanup_keeps_rows_the_board_list_admits():
    row = dict(company="EY", role="USA - Consulting - FSO QAS - MLR - Staff - S/F 2027", state="new", source="job-scout")
    q = [dict(row), dict(row, company="Other")]
    js._drop_title_filtered(q, F, {}, CFG["companies"])
    assert [r["company"] for r in q] == ["EY"]


def test_search_terms_include_the_board_codes(monkeypatch):
    monkeypatch.setattr(js, "TITLE_TERMS", ["risk", "treasury"])
    assert js._terms(dict(EY))[-1] == "Quant Advisory" and "QAS" in js._terms(dict(EY))
    assert js._terms({"name": "Other", "search": True}) == ["risk", "treasury"]


def test_every_title_also_is_a_list_of_strings():
    for c in CFG["companies"]:
        if "title_also" in c:
            assert isinstance(c["title_also"], list) and all(isinstance(t, str) and t.strip() for t in c["title_also"]), c["name"]


def test_a_recalled_group_code_row_survives_the_recall_cleanup():
    row = dict(company="EY", role="USA - Consulting - FSO QAS - MLR - Staff - S/F 2027", state="new", origin="recall",
               first_seen="2026-12-19", source="job-scout")
    q = [dict(row), dict(row, company="Other")]
    js._drop_recall_filtered(q, F, {}, CFG["companies"])
    assert [r["company"] for r in q] == ["EY"]
