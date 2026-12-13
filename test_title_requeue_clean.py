"""A term added to title_exclude also clears the open board rows it would have stopped, not only recalled ones."""
import job_scout as js

FILTERS = {"title_include": ["analyst", "risk", "treasury"], "title_exclude": ["temporary associate", "sales"],
           "locations_include": [], "locations_exclude": ["London"]}


def row(i, role, **kw):
    e = dict(id=f"Acme:{i}", company="Acme", role=role, location="London", state="new", source="job-scout",
             closed_on=None, first_seen="2026-10-01")
    e.update(kw)
    return e


def test_old_board_rows_that_the_title_lists_reject_are_dropped():
    queue = [row(1, "Market Risk Analyst"), row(2, "Temporary Associate"), row(3, "Treasury Sales Associate", state="opt_only"),
             row(4, "Store Manager")]
    counts = {}
    js._drop_title_filtered(queue, FILTERS, counts)
    assert [e["id"] for e in queue] == ["Acme:1"] and counts["title_dropped"] == 3


def test_decisions_closed_rows_and_leads_are_left_alone():
    queue = [row(1, "Temporary Associate", state="applied"), row(2, "Temporary Associate", state="dismissed"),
             row(3, "Temporary Associate", state="auto_blocked"), row(4, "Temporary Associate", closed_on="2026-11-01"),
             row(5, "Temporary Associate", source="handshake-public"), row(6, "Temporary Associate", source="recruiter-feed")]
    counts = {}
    js._drop_title_filtered(queue, FILTERS, counts)
    assert len(queue) == 6 and counts["title_dropped"] == 0


def test_location_lists_play_no_part():
    queue = [row(1, "Credit Risk Analyst", location="London")]  # London is excluded by location, not by title
    js._drop_title_filtered(queue, FILTERS, {})
    assert len(queue) == 1
