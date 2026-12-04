"""A Workday board's career site stands in for it: same ids, never complete, both links kept."""
import json
from datetime import datetime, timezone

import job_scout as js

C = {"name": "Acme", "ats": "workday", "host": "acme.wd5.myworkdayjobs.com", "tenant": "acme", "site": "Careers",
     "mirror": {"ats": "phenom", "host": "careers.acme.com", "path": "/us/en/search-results"}}


def _job(i, **k):
    return dict(id=f"/job/NY/Analyst_{i}", title="Treasury Analyst", location="New York, United States",
                url=f"https://acme.wd5.myworkdayjobs.com/Careers/job/NY/Analyst_{i}", site="Careers", **k)


def test_apply_links_give_the_workday_id():
    for url in ("https://acme.wd5.myworkdayjobs.com/Careers/job/NY/Analyst_R1/apply",
                "https://acme.wd5.myworkdayjobs.com/en-US/careers/job/NY/Analyst_R1"):
        assert js._workday_id(C, url) == ("Careers", "/job/NY/Analyst_R1")
    assert js._workday_id(C, "https://other.wd5.myworkdayjobs.com/Careers/job/NY/Analyst_R1") is None
    assert js._workday_id(C, "https://acme.wd5.myworkdayjobs.com/Campus/job/NY/Analyst_R1") is None


def test_the_career_site_is_read_first_and_is_never_complete(monkeypatch):
    monkeypatch.setattr(js, "MIRRORED", set())
    monkeypatch.setattr(js, "_phenom_mirror", lambda c: [_job("R1")])
    monkeypatch.setitem(js.FETCH, "workday", lambda c: (_ for _ in ()).throw(AssertionError("Workday asked")))
    name, jobs, complete, err = js.fetch_company(C)
    assert (len(jobs), complete, err) == (1, False, None) and js.MIRRORED == {"Acme"}


def test_an_empty_career_site_falls_back_to_workday(monkeypatch):
    monkeypatch.setattr(js, "MIRRORED", set())
    monkeypatch.setattr(js, "_phenom_mirror", lambda c: [])
    monkeypatch.setitem(js.FETCH, "workday", lambda c: ([_job("R2")], True))
    assert js.fetch_company(C)[2] is True and js.MIRRORED == set()


def test_a_laptop_read_takes_over_closures_and_keeps_both_links(tmp_path):
    d = tmp_path / "shards"
    d.mkdir()
    mirror = [_job("R1", career_url="https://careers.acme.com/1"), _job("R3", career_url="https://careers.acme.com/3")]
    (d / "shard_0.json").write_text(json.dumps({"Acme": dict(jobs=mirror, complete=False, err=None, secs=1.0, mirror=True)}))
    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps({"boards": {"Acme": dict(jobs=[_job("R1"), _job("R2")], complete=True, err=None,
                                                        read_at="2026-12-04T11:00:00Z")}}))
    js.merge_local_workday(snap, d, tmp_path / "u.json", now=datetime(2026, 12, 4, 12, tzinfo=timezone.utc))
    jobs, complete, err = js.load_fetched(d, [C])["Acme"]
    got = {j["id"][-2:]: j.get("career_url") for j in jobs}
    assert complete and got == {"R1": "https://careers.acme.com/1", "R2": None, "R3": "https://careers.acme.com/3"}


def test_mirrored_boards_are_read_every_run():
    big = sorted(js._workday_lanes()[1] - set(js.WORKDAY_PINNED))
    companies = [dict(name=n, ats="workday") for n in big[:60]] + [dict(C, name=big[60])]
    for slot in range(4):
        assert big[60] in [c["name"] for c in js.rotation_split(companies, slot)[0]]


def test_both_links_show_on_the_page(tmp_path):
    row = dict(id="Acme:/job/NY/Analyst_R1", company="Acme", role="Treasury Analyst", location="New York",
               link="https://acme.wd5.myworkdayjobs.com/Careers/job/NY/Analyst_R1", career_link="https://careers.acme.com/1",
               state="new", first_seen="2026-12-04", kw_hits=[])
    page = tmp_path / "q.html"
    js.write_queue_html([row], str(page))
    text = page.read_text(encoding="utf-8")
    assert text.index(row["link"]) < text.index(row["career_link"])


def test_found_mirrors_are_added_to_the_config_without_rewriting_it(tmp_path):
    import find_career_mirrors as finder
    assert "careers.acme.com" in finder.candidates(dict(C, name="Acme Financial Group"))
    cfg = tmp_path / "config.json"
    cfg.write_bytes(b'{"companies": [\r\n {\r\n  "name": "Acme",\r\n  "ats": "workday",\r\n  "host": "h"\r\n }\r\n]}\r\n')
    finder.add_to_config({"Acme": {"ats": "talentbrew", "host": "careers.acme.com"}}, cfg)
    out = cfg.read_bytes()
    assert json.loads(out)["companies"][0]["mirror"]["host"] == "careers.acme.com" and out.count(b"\r\n") == 8
