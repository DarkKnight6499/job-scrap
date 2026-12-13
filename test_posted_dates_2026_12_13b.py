"""Fewer estimated and missing dates (Dec 13 2026). A Workday company's career site (Phenom list postedDate, or the job
page's JSON-LD datePosted on sitemap sites checked against Workday) gives the exact posting day, taken only when
Workday's own estimate agrees. Oxford Knight's job page states datePublished; its sitemap lastmod is an edit date."""
import json
from datetime import date, datetime, timezone

import job_scout as js
import recruiter_feeds as rf

TODAY = date(2026, 12, 13)
C = {"name": "Acme", "ats": "workday", "host": "acme.wd5.myworkdayjobs.com", "tenant": "acme", "site": "Careers"}


def _wd(i, **k):
    return dict(id=f"/job/NY/Analyst_{i}", title="Treasury Analyst", location="New York", site="Careers",
                url=f"https://acme.wd5.myworkdayjobs.com/Careers/job/NY/Analyst_{i}", **k)


def test_a_career_site_date_needs_workdays_estimate_to_agree():
    assert js._mirror_date_agrees("2026-12-01", "2026-12-02")
    assert not js._mirror_date_agrees("2026-12-10", "2026-12-01")  # a refreshed posting shows a newer day
    assert js._mirror_date_agrees("2026-11-01", floored=True, today=TODAY)  # "30+ Days Ago" and old enough
    assert not js._mirror_date_agrees("2026-12-05", floored=True, today=TODAY)
    assert js._mirror_date_agrees("2026-12-05")  # nothing from Workday to compare with
    assert not js._mirror_date_agrees("12/05/2026") and not js._mirror_date_agrees("")


def test_phenom_rows_carry_an_exact_date():
    row = js._mirror_row(C, ("Careers", "/job/NY/Analyst_R1"), "Analyst", "NY", "https://careers.acme.com/1", "2026-12-01", "exact")
    assert row["posted_source"] == "exact"
    assert "posted_source" not in js._mirror_row(C, ("Careers", "/job/NY/Analyst_R2"), "Analyst", "NY", "u", "", "exact")


def test_the_laptop_listing_takes_the_career_sites_date_only_when_it_agrees(tmp_path):
    d = tmp_path / "shards"
    d.mkdir()
    site = [_wd("R1", career_url="https://c/1", posted="2026-12-01", posted_source="exact"),
            _wd("R2", career_url="https://c/2", posted="2026-12-10", posted_source="exact"),
            _wd("R3", career_url="https://c/3", posted="2026-10-20", posted_source="exact"),
            _wd("R4", career_url="https://c/4", posted="2026-12-02")]  # a sitemap lastmod: no source, stays an estimate
    (d / "shard_0.json").write_text(json.dumps({"Acme": dict(jobs=site, complete=False, err=None, secs=1.0, mirror=True)}))
    snap = tmp_path / "snap.json"
    snap.write_text(json.dumps({"boards": {"Acme": dict(jobs=[
        _wd("R1", posted="2026-12-02"), _wd("R2", posted="2026-12-01"), _wd("R3", posted="2026-11-12", posted_floor=True),
        _wd("R4", posted="2026-12-03")], complete=True, err=None, read_at="2026-12-13T11:00:00Z")}}))
    js.merge_local_workday(snap, d, tmp_path / "u.json", now=datetime(2026, 12, 13, 12, tzinfo=timezone.utc))
    jobs = {j["id"][-2:]: j for j in js.load_fetched(d, [C])["Acme"][0]}
    assert (jobs["R1"]["posted"], jobs["R1"].get("posted_source")) == ("2026-12-01", "exact")
    assert (jobs["R2"]["posted"], jobs["R2"].get("posted_source")) == ("2026-12-01", None)  # disagrees: estimate kept
    assert (jobs["R3"]["posted"], jobs["R3"].get("posted_source"), jobs["R3"]["posted_floor"]) == ("2026-10-20", "exact", False)
    assert (jobs["R4"]["posted"], jobs["R4"].get("posted_source")) == ("2026-12-03", None)


def _row(i, **k):
    e = dict(id=f"Acme:/job/NY/Analyst_{i}", company="Acme", role="Treasury Analyst", location="NY", state="new",
             first_seen="2026-12-12", last_seen_live="2026-12-12", miss_count=0, closed_on=None, closed_reason=None,
             repost_count=0, repost_of=None, reposted_on=None, posted="", posted_source="")
    e.update(k)
    return e


def test_a_queued_workday_row_takes_the_career_site_date_when_it_fits():
    queue = [_row("R1", posted="2026-12-02", posted_source="approx"), _row("R2", posted="2026-12-01", posted_source="approx"),
             _row("R3"), _row("R4", posted_floor_on="2026-12-01")]
    jobs = [_wd(i, posted=p, posted_source="exact", career_url="u") for i, p in
            (("R1", "2026-12-01"), ("R2", "2026-12-09"), ("R3", "2026-12-05"), ("R4", "2026-12-10"))]
    js._update_liveness("Acme", jobs, False, queue, dict(closed=0, reopened=0, reposts=0), C)
    got = {e["id"][-2:]: (e["posted"], e["posted_source"]) for e in queue}
    assert got == {"R1": ("2026-12-01", "exact"), "R2": ("2026-12-01", "approx"), "R3": ("2026-12-05", "exact"),
                   "R4": ("", "")}  # R4 was "30+ days" on Dec 1, so Dec 10 cannot be its first day


def test_sitemap_page_dates_count_only_for_checked_employers(tmp_path, monkeypatch):
    monkeypatch.setattr(js, "HOME", tmp_path)
    monkeypatch.setattr(js, "_UNDATED_IDS", {})
    (tmp_path / "config.json").write_text(json.dumps({"filters": {"title_include": ["treasury"]}}))
    (tmp_path / "queue.json").write_text(json.dumps([_row("R1", company="Citi", id="Citi:/job/NY/Analyst_R1", posted="2026-12-02",
                                                          posted_source="approx")]))
    base = "https://jobs.acme.com"
    posting = json.dumps({"@type": "JobPosting", "title": "Treasury Analyst", "datePosted": "2026-12-01"})
    pages = {f"{base}/robots.txt": "User-agent: *\n",
             f"{base}/sitemap.xml": f"<url><loc>{base}/job/treasury-analyst/1</loc><lastmod>2026-12-11</lastmod></url>",
             f"{base}/job/treasury-analyst/1": '<script type="application/ld+json">%s</script>'
             '<a href="https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/NY/Analyst_R1/apply">Apply</a>' % posting}
    asked = []

    def http(url, **k):
        asked.append(url)
        return pages[url].encode()
    monkeypatch.setattr(js, "http", http)
    for name, source in (("Acme", None), ("Citi", "exact")):
        jobs, _ = js.workday_mirror(dict(C, name=name, mirror={"ats": "sitemap", "sitemap": f"{base}/sitemap.xml"}))
        assert (jobs[0]["posted"], jobs[0].get("posted_source")) == ("2026-12-01", source)

    # a page stored before the date's origin was kept is opened once more while its row still lacks an exact date
    store = tmp_path / "mirror_pages" / "citi.json"
    store.write_text(json.dumps({f"{base}/job/treasury-analyst/1": ["Careers", "/job/NY/Analyst_R1", "Treasury Analyst", "", "2026-12-01"]}))
    asked.clear()
    jobs, _ = js.workday_mirror(dict(C, name="Citi", mirror={"ats": "sitemap", "sitemap": f"{base}/sitemap.xml"}))
    assert asked.count(f"{base}/job/treasury-analyst/1") == 1 and jobs[0]["posted_source"] == "exact"
    assert json.loads(store.read_text())[f"{base}/job/treasury-analyst/1"][5] == "page"


def test_oxford_pages_give_the_publish_day():
    page = '<script type="application/ld+json">{"@graph":[{"@type":"WebPage","datePublished":"2026-12-02T15:45:10+00:00",' \
           '"dateModified":"2026-12-09T10:00:00+00:00"}]}</script>'
    assert rf.oxford_published(page) == "2026-12-02" and rf.oxford_published("<html></html>") == ""


def test_queued_recruiter_rows_take_an_exact_date_later(monkeypatch, tmp_path):
    monkeypatch.setattr(js, "HOME", tmp_path)
    lead = dict(id="oxford-1", company="Oxford Knight (client undisclosed)", title="Quant Risk Analyst", location="New York",
                posted="2026-12-02", posted_exact=True, link="https://oxfordknight.co.uk/jobs/1", salary="",
                source="oxfordknight-sitemap", first_seen="2026-12-09")
    (tmp_path / "recruiter_jobs.json").write_text(json.dumps([lead]))
    queue = [dict(id="recruiter:oxford-1", company=lead["company"], role=lead["title"], location="New York", state="new",
                  source=js.RECRUITER_SOURCE, link=lead["link"], posted="2026-12-09", posted_source="approx")]
    js._merge_recruiter(queue, {"companies": [], "filters": {}}, {})
    assert (queue[0]["posted"], queue[0]["posted_source"], queue[0]["posted_estimate"]) == ("2026-12-02", "exact", "2026-12-09")
    assert js._recruiter_posted_source(dict(lead, posted_exact=False)) == "approx"
    assert js._recruiter_posted_source(dict(lead, posted="")) == ""


def test_a_career_site_date_after_the_row_was_first_seen_is_a_refresh():
    queue = [_row("R1", first_seen="2026-12-03"), _row("R2", first_seen="2026-12-08")]
    jobs = [_wd("R1", posted="2026-12-06", posted_source="exact"), _wd("R2", posted="2026-12-06", posted_source="exact")]
    js._update_liveness("Acme", jobs, False, queue, dict(closed=0, reopened=0, reposts=0), C)
    assert [(e["posted"], e["posted_source"]) for e in queue] == [("", ""), ("2026-12-06", "exact")]


def test_icims_rows_take_the_jibe_sites_posted_date(monkeypatch):
    from test_fetchers import fake_http
    card = ('<div class="iCIMS_JobCardItem"><a href="https://staff-x.icims.com/jobs/%s/analyst/job"><h3>Analyst</h3></a>'
            '<span>Job Locations</span><span>US-GA-Atlanta</span></div>')
    page = (card % "101") + (card % "102") + (card % "103") + (card % "104")
    jibe = {"jobs": [{"data": {"apply_url": f"https://clinical-x.icims.com/jobs/{i}/login", "posted_date": p}}
                     for i, p in (("101", "2026-12-01T03:38:00+0000"), ("102", "2026-12-09T00:00:00+0000"), ("103", "bad"))]}
    sitemap = ("<url><loc>https://staff-x.icims.com/jobs/101/analyst/job</loc><lastmod>2026-12-05</lastmod></url>"
               "<url><loc>https://staff-x.icims.com/jobs/102/analyst/job</loc><lastmod>2026-12-05</lastmod></url>")
    monkeypatch.setattr(js, "_ICIMS_SITEMAPS", {})
    pages = iter([page, ""])
    monkeypatch.setattr(js, "http", fake_http({"jobs/search": lambda d: None, "/api/jobs": jibe, "sitemap.xml": sitemap}))
    monkeypatch.setattr(js, "http", (lambda h: (lambda url, **k: next(pages).encode() if "jobs/search" in url else h(url, **k)))(js.http))
    jobs, _ = js.icims(dict(name="X", ats="icims", hosts=["staff-x.icims.com"], jibe_host="careers.x.edu"))
    got = {j["id"]: (j["posted"], j.get("posted_source")) for j in jobs}
    assert got == {"101": ("2026-12-01", "exact"), "102": ("", None),  # later than its last edit: a repost
                   "103": ("", None), "104": ("", None)}


def test_an_exact_listed_date_after_first_seen_is_never_taken():
    queue = [_row("R1", company="Lakeview", id="Lakeview:9", first_seen="2026-12-03")]
    js._update_liveness("Lakeview", [{"id": "9", "posted": "2026-12-10"}], False, queue,
                        dict(closed=0, reopened=0, reposts=0), {"ats": "greenhouse"})
    assert (queue[0]["posted"], queue[0]["posted_source"]) == ("", "")
