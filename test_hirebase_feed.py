"""Offline tests for hirebase_feed.py and the scout's _merge_hirebase (no network, no key)."""
import json
from datetime import date

import hirebase_feed as hf
import job_scout

TODAY = date.today().isoformat()
FILTERS = {"title_include": ["risk", "treasury", "quantitative"], "title_exclude": ["engineer"],
           "locations_include": ["united states", "new york", ", ny", ", nj"], "locations_exclude": ["london"]}

JOB = {"_id": "abc123", "job_title": "market risk analyst", "job_title_raw": "Market Risk Analyst",
       "company_name": "Example Bank", "locations": [{"city": "New York", "region": "NY", "country": "United States"}],
       "application_link": "https://boards.greenhouse.io/examplebank/jobs/1", "date_posted": TODAY,
       "salary_range": {"min": 120000, "max": 150000, "currency": "USD", "period": "year"},
       "visa_sponsored": True, "recruiter_agency": False, "description": "Build VaR models.", "job_board": "Greenhouse"}


def test_query_asks_for_capped_visa_jobs_in_the_us():
    q = hf.query(30, 1)
    assert q["visa"] == "true" and q["days_ago"] == 1 and q["limit"] == 30
    assert q["geo_locations"] == [{"country": "United States"}]
    assert '"market risk"' in q["job_titles"] and "-intern" in q["job_titles"]
    assert q["limit"] <= 100


def test_row_from_job():
    r = hf.to_row(JOB, TODAY)
    assert r["id"] == "hirebase-abc123" and r["company"] == "Example Bank" and r["title"] == "Market Risk Analyst"
    assert r["location"] == "New York, NY" and r["posted"] == TODAY
    assert r["salary"] == "$120,000-$150,000 per year"
    assert r["sponsorship_status"] == "Unclear" and "Hirebase" in r["sponsorship_evidence"]
    assert r["visa_sponsored"] is True
    assert "description" not in r


def test_description_language_beats_the_visa_flag():
    job = dict(JOB, description="Applicants must be authorized to work in the US without sponsorship now or in the future.")
    assert hf.to_row(job, TODAY)["sponsorship_status"] in ("OPT Only", "Blocked")


def test_status_is_the_scout_classifiers_whatever_the_visa_flag(monkeypatch):
    for status in ("Allowed", "Unclear", "OPT Only", "Blocked"):
        monkeypatch.setattr(job_scout, "classify_sponsorship", lambda text, title, s=status: (s, ""))
        assert hf.to_row(JOB, TODAY)["sponsorship_status"] == status


def test_month_cap():
    month = date.today().strftime("%Y-%m")
    assert hf.units_left({"month": month, "units_used": 940}, month) == (940, hf.MONTH_CAP - 940)
    assert hf.units_left({"month": "2000-01", "units_used": 940}, month) == (0, hf.MONTH_CAP)
    assert hf.DAILY_CAP * 31 <= hf.MONTH_CAP < 1000  # a full month of daily runs stays under the free plan


def test_no_key_skips_cleanly(monkeypatch, capsys):
    monkeypatch.delenv(hf.KEY_ENV, raising=False)
    called = []
    monkeypatch.setattr(hf, "search", lambda *a, **k: called.append(1))
    assert hf.main([]) == 0
    assert not called and "skipping" in capsys.readouterr().out


def _point(monkeypatch, tmp_path, queue):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"filters": FILTERS}))
    q = tmp_path / "queue.json"
    q.write_text(json.dumps(queue))
    monkeypatch.setattr(hf, "CONFIG", cfg)
    monkeypatch.setattr(hf, "QUEUE", q)
    monkeypatch.setattr(hf, "JOBS_OUT", tmp_path / "hirebase_jobs.json")
    monkeypatch.setattr(hf, "STATE", tmp_path / "hirebase_state.json")


def test_run_filters_dedups_and_counts_units(monkeypatch, tmp_path):
    queued = {"company": "Other Bank", "role": "Treasury Analyst", "link": "https://x.example/1"}
    _point(monkeypatch, tmp_path, [queued])
    jobs = [JOB,
            dict(JOB, _id="dup", company_name="Other Bank", job_title_raw="Treasury Analyst", application_link="https://y/2"),
            dict(JOB, _id="eng", job_title_raw="Risk Platform Engineer"),
            dict(JOB, _id="ldn", locations=[{"city": "London", "region": None, "country": "United Kingdom"}])]
    seen = {}
    monkeypatch.setenv(hf.KEY_ENV, "test-key")
    monkeypatch.setattr(hf, "search", lambda key, body: seen.update(body=body) or {"jobs": jobs, "total_count": 4})
    assert hf.main(["--limit", "30"]) == 0
    rows = json.loads((tmp_path / "hirebase_jobs.json").read_text())
    assert [r["id"] for r in rows] == ["hirebase-abc123"]
    state = json.loads((tmp_path / "hirebase_state.json").read_text())
    assert state["units_used"] == 4 and state["month"] == date.today().strftime("%Y-%m")
    assert "test-key" not in (tmp_path / "hirebase_state.json").read_text()


def test_run_stops_at_month_cap(monkeypatch, tmp_path):
    _point(monkeypatch, tmp_path, [])
    (tmp_path / "hirebase_state.json").write_text(json.dumps({"month": date.today().strftime("%Y-%m"),
                                                              "units_used": hf.MONTH_CAP}))
    monkeypatch.setenv(hf.KEY_ENV, "test-key")
    monkeypatch.setattr(hf, "search", lambda *a, **k: (_ for _ in ()).throw(AssertionError("called")))
    assert hf.main([]) == 0


def test_scout_merges_hirebase_leads(monkeypatch, tmp_path):
    lead = hf.to_row(JOB, TODAY)
    (tmp_path / "hirebase_jobs.json").write_text(json.dumps([lead, dict(lead, id="hirebase-x", title="Software Engineer")]))
    monkeypatch.setattr(job_scout, "HOME", tmp_path)
    queue, counts = [], {}
    job_scout._merge_hirebase(queue, {"filters": FILTERS}, counts)
    assert counts["hirebase_added"] == 1
    e = queue[0]
    assert e["id"] == "hirebase:hirebase-abc123" and e["source"] == job_scout.HIREBASE_SOURCE
    assert e["state"] == "new" and e["posted_source"] == "exact" and job_scout._is_lead(e)
    assert job_scout.platform_of(e, {}) == "Hirebase"
    job_scout._merge_hirebase(queue, {"filters": FILTERS}, counts)  # a second run adds nothing
    assert len(queue) == 1


def test_scout_skips_a_role_already_on_a_board(monkeypatch, tmp_path):
    (tmp_path / "hirebase_jobs.json").write_text(json.dumps([hf.to_row(JOB, TODAY)]))
    monkeypatch.setattr(job_scout, "HOME", tmp_path)
    queue = [{"id": "example:1", "company": "Example Bank", "role": "Market Risk Analyst", "link": "https://other/1"}]
    counts = {}
    job_scout._merge_hirebase(queue, {"filters": FILTERS}, counts)
    assert counts["hirebase_added"] == 0 and len(queue) == 1


def test_salary_period_reads_as_a_noun():
    job = {"salary_range": {"min": 300000, "max": 500000, "currency": "USD", "period": "yearly"}}
    assert hf._salary(job) == "$300,000-$500,000 per year"
    job["salary_range"]["period"] = "hourly"
    assert hf._salary(job) == "$300,000-$500,000 per hour"
