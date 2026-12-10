"""Rows dated by an estimate ("~" on the page) move to the exact date once one is available: Workday rows from the
laptop snapshot's detail read or one detail call, and any row from a listing that carries an exact date."""
import job_scout as js
import workday_local as wl

WD = dict(name="Acme", ats="workday", host="acme.wd1.myworkdayjobs.com", tenant="acme", site="Careers")


def _row(**kw):
    e = dict(id="Acme:/job/NY/Analyst_R1", company="Acme", role="Risk Analyst", location="NY", link="https://x/R1",
             state="new", closed_on=None, first_seen="2026-12-04", posted="2026-12-01", posted_source="approx",
             description_status="ok", sponsorship_status="Unclear", sponsorship_evidence="text", kw_hits=[])
    e.update(kw)
    return e


def test_snapshot_detail_replaces_workday_estimate_at_no_request(monkeypatch):
    monkeypatch.setattr(js, "_local_detail", lambda eid: {"text": "x", "posted": "2026-11-28", "posted_source": "exact"})
    monkeypatch.setattr(js, "_workday_refresh_posted", lambda *a: (_ for _ in ()).throw(AssertionError("no request")))
    e = _row()
    js._retry_enrichment([e], dict(companies=[WD]), [])
    assert (e["posted"], e["posted_source"], e["posted_estimate"]) == ("2026-11-28", "exact", "2026-12-01")
    assert "enrich_attempts" not in e  # free: the daily and total limits do not apply


def test_detail_call_replaces_estimate_and_backs_off_when_refused(monkeypatch):
    monkeypatch.setattr(js.time, "sleep", lambda s: None)
    monkeypatch.setattr(js, "_local_detail", lambda eid: None)
    calls = []

    def refresh(c, job_id, site):
        calls.append((job_id, site))
        return "2026-11-30", "exact"
    monkeypatch.setattr(js, "_workday_refresh_posted", refresh)
    e = _row()
    js._retry_enrichment([e], dict(companies=[WD]), [])
    assert calls == [("/job/NY/Analyst_R1", "Careers")] and (e["posted"], e["posted_source"]) == ("2026-11-30", "exact")

    def refused(c, job_id, site):
        raise js.urllib.error.HTTPError("u", 403, "bot challenge", {}, None)
    monkeypatch.setattr(js, "_workday_refresh_posted", refused)
    e2 = _row()
    js._retry_enrichment([e2], dict(companies=[WD]), [])
    js._retry_enrichment([e2], dict(companies=[WD]), [])  # same day: tried once
    assert (e2["posted"], e2["posted_source"], e2["enrich_attempts"]) == ("2026-12-01", "approx", 1)


def test_estimate_from_detail_is_not_stored_as_an_upgrade(monkeypatch):
    monkeypatch.setattr(js, "_local_detail", lambda eid: {"text": "x", "posted": "2026-11-20", "posted_source": "approx"})
    e = _row()
    js._retry_enrichment([e], dict(companies=[WD]), [])
    assert (e["posted"], e["posted_source"]) == ("2026-12-01", "approx") and "posted_estimate" not in e


def test_approx_upgrades_have_their_own_budget(monkeypatch):
    monkeypatch.setattr(js.time, "sleep", lambda s: None)
    monkeypatch.setattr(js, "_local_detail", lambda eid: None)
    monkeypatch.setattr(js, "APPROX_UPGRADE_BUDGET", 2)
    calls = []
    monkeypatch.setattr(js, "_workday_refresh_posted", lambda c, j, s: calls.append(j) or ("2026-11-30", "exact"))
    rows = [_row(id=f"Acme:/job/R{i}") for i in range(5)]
    js._retry_enrichment(rows, dict(companies=[WD]), [])
    assert len(calls) == 2 and sum(r["posted_source"] == "exact" for r in rows) == 2


def test_failed_description_retry_also_replaces_an_estimate(monkeypatch):
    monkeypatch.setattr(js.time, "sleep", lambda s: None)
    monkeypatch.setattr(js, "describe", lambda c, j: ("We sponsor visas.", "2026-11-29", "exact"))
    e = _row(description_status="failed")
    js._retry_enrichment([e], dict(companies=[WD]), [])
    assert (e["posted"], e["posted_source"], e["description_status"]) == ("2026-11-29", "exact", "ok")


def test_exact_date_is_never_overwritten_by_the_upgrade(monkeypatch):
    monkeypatch.setattr(js, "_local_detail", lambda eid: {"text": "x", "posted": "2026-12-05", "posted_source": "exact"})
    e = _row(posted="2026-12-02", posted_source="exact")
    js._retry_enrichment([e], dict(companies=[WD]), [])
    assert e["posted"] == "2026-12-02"  # moving an exact date is the renewal check's job


def test_liveness_fills_undated_and_estimated_rows_from_an_exact_listing_date():
    queue = [_row(id="Gh:1", company="Gh", posted="", posted_source=""),
             _row(id="Gh:2", company="Gh", posted="2026-11-01", posted_source="approx", posted_est=True),
             _row(id="Gh:3", company="Gh", posted="2026-11-05", posted_source="exact")]
    jobs = [dict(id="1", posted="2026-10-20"), dict(id="2", posted="2026-10-21"), dict(id="3", posted="2026-11-09")]
    js._update_liveness("Gh", jobs, True, queue, dict(closed=0, reopened=0), dict(name="Gh", ats="greenhouse"))
    assert [(e["posted"], e["posted_source"]) for e in queue] == [
        ("2026-10-20", "exact"), ("2026-10-21", "exact"), ("2026-11-05", "exact")]
    assert "posted_est" not in queue[1]


def test_liveness_keeps_workday_listing_estimates_out():
    e = _row(posted="", posted_source="")
    js._update_liveness("Acme", [dict(id="/job/NY/Analyst_R1", posted="2026-12-03")], True, [e], dict(closed=0, reopened=0),
                        dict(WD))
    assert e["posted"] == ""  # "Posted N Days Ago" is not an exact date; the detail read supplies one


def test_laptop_reads_estimated_rows_of_any_age():
    rows = [_row(id="Acme:old", first_seen="2026-11-02"), _row(id="Acme:oldexact", first_seen="2026-11-02", posted_source="exact")]
    got = wl.detail_targets("Acme", [], rows, {}, {})
    assert [j["id"] for j in got] == ["old"]



def test_probe_lists_date_fields_from_a_posting_page():
    import probe_posted_fields as pp
    page = ('<meta itemprop="datePosted" content="2026-11-03"><script type="application/ld+json">{"datePosted": "2026-11-03T04:00:00Z"}'
            '</script><script>var d = {"publishedDate":"2026-11-02","createdAt":1762300800000,"title":"x"}</script>')
    got = pp.fields(page)
    assert ("json-ld datePosted", "2026-11-03T04:00:00Z") in got and ("meta datePosted", "2026-11-03") in got
    assert ("json publishedDate", "2026-11-02") in got and ("json createdAt", "1762300800000") in got
