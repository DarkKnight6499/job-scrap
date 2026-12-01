import job_scout as js

ROWS = [("1", "NEW YORK"), ("2", "KABUL"), ("3", "PANAMA CITY"), ("4", "GENEVA|NEW YORK")]


def test_uncareers_keeps_only_us_duty_stations(monkeypatch):
    jobs = [dict(jobId=i, postingTitle="Finance Officer", dutyStation=[{"description": d} for d in s.split("|")]) for i, s in ROWS]
    monkeypatch.setattr(js, "http", lambda *a, **k: {"data": {"list": jobs, "count": len(jobs)}})
    out, complete = js.uncareers({"host": "careers.un.org"})
    assert [j["id"] for j in out] == ["1", "4"]
    assert complete


def test_gibraltar_excluded_but_panama_city_florida_kept():
    f = js.load_json(js.Path(__file__).parent / "data" / "config.json", {})["filters"]
    base = dict(id="x", title="Financial Analyst", url="u", posted="2026-12-01")
    assert not js.matches(dict(base, location="Gibraltar"), f)
    assert js.matches(dict(base, location="Panama City, FL"), f)
