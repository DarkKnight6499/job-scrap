"""A career page's req id gives the exact known Workday id or nothing, never a guessed path."""
import json

import pytest

import career_req_map as m

IDS = ["/job/CHARLOTTE-NC/Senior-Analyst_R-584229",
       "/job/NEW-YORK-NY/Treasury-AVP_R-570407-1",
       "/job/CHARLOTTE-NC/Teller_R-500001",
       "/job/DALLAS-TX/Teller_R-500001-1"]


def test_paths_split_into_location_title_req_and_repost_counter():
    assert m.parse_path(IDS[0]) == ("CHARLOTTE-NC", "Senior-Analyst", "R-584229", None)
    assert m.parse_path(IDS[1]) == ("NEW-YORK-NY", "Treasury-AVP", "R-570407", 1)
    assert m.parse_path("/job/AMD-India/Executive_R-INDINT-017") == ("AMD-India", "Executive", "R-INDINT-017", None)
    assert m.parse_path("/job/----Customs-and-Trade-Services-_765146WD")[2] == "765146WD"
    assert m.parse_path("/job/x/y") is None


def test_one_known_id_per_req_resolves_and_anything_else_is_none():
    index = m.build_index(IDS)
    assert m.resolve("Wells Fargo", "r-584229", index) == IDS[0]
    assert m.resolve("Wells Fargo", "R-570407", index) == IDS[1]  # the repost counter is not part of the req
    assert m.resolve("Wells Fargo", "R-500001", index) is None  # two postings share the req: no row
    assert m.resolve("Wells Fargo", "R-999999", index) is None  # new req: needs a Workday search, never a built path
    assert m.resolve("Wells Fargo", "584229", index) is None  # not this company's req format


def test_only_reqs_in_the_url_path_are_read_from_urls():
    assert m.req_from_url("Wells Fargo", "https://www.wellsfargojobs.com/en/jobs/r-584229/senior-analyst/") == "R-584229"
    assert m.req_from_url("Wells Fargo", "https://www.wellsfargojobs.com/fr-ca/jobs/r-584229/x/") == "R-584229"
    assert m.req_from_url("Cushman & Wakefield",
                          "https://careers.cushmanwakefield.com/en/jobs/r333034/financial-analyst-capital-markets/") == "R333034"
    assert m.req_from_url("Protiviti", "https://careers.roberthalf.com/global/en/job/JR-255992/Analyst") == "JR-255992"
    assert m.req_from_url("Wells Fargo", "https://evil.example/en/jobs/r-584229/") is None
    # Fidelity, Home Depot and Humana career ids are the site's own 8-digit numbers, not Workday reqs
    assert m.req_from_url("Fidelity Investments", "https://jobs.fidelity.com/job-details/21039954/quantitative-analyst") is None


def test_page_text_needs_one_labelled_req_in_the_company_format():
    assert m.req_from_text("Humana", "Location: Remote. Requisition ID: R-434301 Apply") == "R-434301"
    assert m.req_from_text("Home Depot", "Job ID: Req198465") == "Req198465"
    assert m.req_from_text("Humana", "Requisition ID: R-434301 ... Job ID: R-434302") is None  # two reqs: no row
    assert m.req_from_text("Fidelity Investments", "Job ID 21039954") is None  # site id, not a 7-digit req
    assert m.req_from_text("Humana", "R-434301 with no label") is None


@pytest.mark.skipif(not (m.DATA / "state.json").exists() or not (m.DATA / "queue.json").exists(), reason="no data")
def test_the_join_never_gives_a_wrong_id_on_live_data():
    state = json.loads((m.DATA / "state.json").read_text(encoding="utf-8"))
    queue = json.loads((m.DATA / "queue.json").read_text(encoding="utf-8"))
    res = m.check(state, queue)
    assert all(c["wrong"] == 0 for c in res.values()), res
