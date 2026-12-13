import json

import adzuna_feed as af
import job_scout


def _ad(i, company, title="Market Risk Analyst", loc="New York, NY"):
    return {"id": str(i), "title": title, "company": {"display_name": company}, "location": {"display_name": loc},
            "created": "2026-12-12T10:00:00Z", "redirect_url": f"https://www.adzuna.com/details/{i}"}


def test_collect_keeps_not_covered_employers_and_stops_on_short_page(monkeypatch):
    monkeypatch.setattr(af, "QUERIES", ["risk analyst", "credit risk"])
    calls = []

    def fetch(url):
        calls.append(url)
        if "credit" in url:
            return {"results": [_ad(3, "Acme Capital Management LLC")]}
        return {"results": [_ad(1, "ACME CAPITAL MANAGEMENT"), _ad(2, "Big Bank")]}
    rows, ads, n, failed = af.collect("id", "key", {af.core("Acme Capital"): "Acme Capital"}, fetch=fetch, sleep=lambda s: None)
    assert n == 2 and failed == 0 and ads == 3
    assert sorted(r["id"] for r in rows) == ["adzuna-1", "adzuna-3"]
    r = rows[0]
    assert r["company"] == "Acme Capital" and r["source"] == "adzuna-api" and r["posted"] == "2026-12-12"
    assert r["link"].startswith("https://www.adzuna.com/")


def test_collect_never_prints_the_key(monkeypatch, capsys):
    monkeypatch.setattr(af, "QUERIES", ["risk analyst"])

    def fetch(url):
        raise OSError("boom " + url)
    rows, _, n, failed = af.collect("ID123", "SECRETKEY", {}, fetch=fetch, sleep=lambda s: None)
    assert rows == [] and failed == 1
    assert "SECRETKEY" not in capsys.readouterr().err


def test_run_without_key_writes_nothing(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("ADZUNA_APP_ID", raising=False)
    monkeypatch.delenv("ADZUNA_APP_KEY", raising=False)
    monkeypatch.setattr(af, "JOBS_OUT", tmp_path / "adzuna_jobs.json")
    assert af.main([]) == 0
    assert not (tmp_path / "adzuna_jobs.json").exists() and "no ADZUNA_APP_ID" in capsys.readouterr().out


def test_scout_merges_adzuna_leads(monkeypatch, tmp_path):
    lead = dict(id="adzuna-9", company="Acme Capital", title="Market Risk Analyst", location="New York, NY",
                link="https://www.adzuna.com/details/9", posted="2026-12-12", posted_exact=True, salary="",
                recruiter="Adzuna", source="adzuna-api", first_seen="2026-12-13")
    (tmp_path / "adzuna_jobs.json").write_text(json.dumps([lead]))
    monkeypatch.setattr(job_scout, "HOME", tmp_path)
    monkeypatch.setattr(job_scout, "matches", lambda job, f: True)
    queue, counts = [], {}
    job_scout._merge_recruiter(queue, {"filters": {}}, counts, feed="adzuna_jobs.json", prefix="adzuna",
                               source=job_scout.ADZUNA_SOURCE)
    assert counts["adzuna_added"] == 1 and queue[0]["id"] == "adzuna:adzuna-9"
    assert job_scout._is_lead(queue[0]) and job_scout.platform_of(queue[0], {}) == "Adzuna"
