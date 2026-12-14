import job_scout


def test_a_repost_shows_when_it_was_first_seen():
    e = dict(posted="2026-12-07", first_seen="2026-10-01", lineage_first_seen="2026-09-24", reposted_on="2026-12-07")
    assert job_scout._first_seen_attr(e) == ' data-orig="09-24"'
    assert job_scout._first_seen_attr({**e, "reposted_on": None}) == ""
    assert job_scout._first_seen_attr({**e, "lineage_first_seen": "2026-12-07", "first_seen": "2026-12-07"}) == ""


def test_a_board_dating_nearly_everything_one_day_is_shown_as_estimated():
    row = lambda day: dict(company="Acme", state="new", source="job-scout", posted=day, posted_source="exact")
    q = [row("2026-12-07") for _ in range(35)] + [row("2026-11-01") for _ in range(7)]
    out = job_scout._mark_bulk_dates(q)
    assert [e["posted_source"] for e in out].count("approx") == 35 and q[0]["posted_source"] == "exact"
    assert all(e["posted_source"] == "exact" for e in job_scout._mark_bulk_dates(q[:20]))
