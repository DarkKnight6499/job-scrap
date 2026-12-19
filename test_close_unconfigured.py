"""Rows of a board that is no longer in config close, since nothing reads that board any more."""
from datetime import date

import job_scout as js


def _row(company, source="job-scout", **kw):
    return dict(id=f"{company}:1", company=company, source=source, state="new", closed_on=None, closed_reason=None, **kw)


def test_rows_of_a_removed_board_close_and_leads_stay_open():
    q = [_row("RGA"), _row("RGA (Reinsurance Group of America)"), _row("Some Firm", source=js.HANDSHAKE_SOURCE)]
    counts = {}
    js._close_unconfigured(q, {"RGA"}, counts)
    assert q[0]["closed_on"] is None
    assert q[1]["closed_on"] == date.today().isoformat() and q[1]["closed_reason"] == js.UNCONFIGURED_REASON
    assert q[2]["closed_on"] is None
    assert counts["closed_unconfigured"] == 1


def test_an_empty_config_closes_nothing():
    q = [_row("RGA")]
    counts = {}
    js._close_unconfigured(q, set(), counts)
    assert q[0]["closed_on"] is None


def test_already_closed_rows_keep_their_reason():
    q = [_row("Gone Co")]
    q[0]["closed_on"], q[0]["closed_reason"] = "2026-12-01", "removed"
    js._close_unconfigured(q, {"RGA"}, {})
    assert q[0]["closed_reason"] == "removed"


def test_a_board_back_in_config_reopens_its_rows_without_counting_a_repost():
    e = _row("Back Co", first_seen="2026-12-01")
    e["closed_on"], e["closed_reason"] = "2026-12-10", js.UNCONFIGURED_REASON
    counts = dict(reopened=0, closed=0)
    js._update_liveness("Back Co", [dict(id="1", title="Analyst")], True, [e], counts, dict(name="Back Co", ats="greenhouse"))
    assert e["closed_on"] is None and counts["reopened"] == 0 and not e.get("repost_count")


def test_config_has_one_board_per_rga_site():
    import json, pathlib
    names = [c["name"] for c in json.loads((pathlib.Path(js.__file__).parent / "data" / "config.json").read_text())["companies"]]
    assert "RGA" in names and "RGA (Reinsurance Group of America)" not in names
