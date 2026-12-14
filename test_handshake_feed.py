"""Offline tests for handshake_feed.py: page parsing, the watermark, sponsor matching and one full run (no network)."""
import collections
import json
from datetime import date, timedelta

import handshake_feed as hf
import job_scout

JSONLD_PAGE = """<html><head><title>Liquidity Risk Analyst | Arena Investors | Handshake</title>
<meta property="og:title" content="Liquidity Risk Analyst at Arena Investors">
<script type="application/ld+json">{"@context":"https://schema.org","@type":"JobPosting","title":"Liquidity Risk Analyst",
"datePosted":"2026-12-10T14:00:00Z","validThrough":"2099-01-31","employmentType":"FULL_TIME",
"hiringOrganization":{"@type":"Organization","name":"Arena Investors","sameAs":"https://arenaco.com"},
"jobLocation":{"@type":"Place","address":{"@type":"PostalAddress","addressLocality":"New York","addressRegion":"NY","addressCountry":"US"}},
"baseSalary":{"@type":"MonetaryAmount","currency":"USD","value":{"@type":"QuantitativeValue","minValue":110000,"maxValue":130000,"unitText":"YEAR"}}}
</script></head><body></body></html>"""

HEAD_ONLY_PAGE = """<html><head><title>Treasury Analyst | Lakeview &amp; Co | Handshake</title>
<meta property="og:title" content="Treasury Analyst at Lakeview &amp; Co">
<meta property="og:description" content="Lakeview &amp; Co is looking for Treasury Analyst in Jersey City, NJ, United States.">
</head><body></body></html>"""

TITLE_ONLY_PAGE = """<html><head><title>Analyst | Risk at Scale | Acme Capital | Handshake</title></head></html>"""

OG_ONLY_PAGE = """<html><head><meta content="Market Risk Analyst at Work at Home Bank" property="og:title"></head></html>"""

EXPIRED_PAGE = JSONLD_PAGE.replace("2099-01-31", "2020-01-31")


def test_jsonld_page_gives_title_employer_place_date_and_pay():
    r = hf.parse_job_page(JSONLD_PAGE, 123)
    assert r["title"] == "Liquidity Risk Analyst" and r["company"] == "Arena Investors"
    assert r["location"] == "New York, NY"
    assert r["posted"] == "2026-12-10"
    assert "110" in r["salary"] and "130" in r["salary"]
    assert r["link"] == "https://app.joinhandshake.com/public/jobs/123"
    assert r["source"] == "handshake-public"


def test_head_only_page_uses_og_description():
    r = hf.parse_job_page(HEAD_ONLY_PAGE, 5)
    assert (r["company"], r["title"], r["location"]) == ("Lakeview & Co", "Treasury Analyst", "Jersey City, NJ, United States")
    assert r["posted"] == ""


def test_title_tag_keeps_pipes_inside_the_job_title():
    r = hf.parse_job_page(TITLE_ONLY_PAGE, 6)
    assert r["company"] == "Acme Capital" and r["title"] == "Analyst | Risk at Scale"


def test_og_title_splits_on_the_last_at():
    r = hf.parse_job_page(OG_ONLY_PAGE, 7)  # the employer name follows the last " at "; a title with " at " stays whole
    assert (r["title"], r["company"]) == ("Market Risk Analyst at Work", "Home Bank")


def test_empty_and_expired_pages_give_nothing():
    assert hf.parse_job_page("<html><head><title>Handshake</title></head></html>", 1) is None
    assert hf.parse_job_page(EXPIRED_PAGE, 1) is None


def test_ids_to_read_backfill_then_watermark():
    ids = list(range(100, 200, 10))
    assert hf.ids_to_read(ids, None, 50, 3) == [170, 180, 190]
    assert hf.ids_to_read(ids, 150, 2, 3) == [160, 170]  # oldest first, capped; the next run carries on from 170
    assert hf.ids_to_read(ids, 190, 50, 3) == []
    assert hf.ids_to_read([], None, 50, 3) == []


def test_sitemap_index_and_children(monkeypatch):
    index = b"""<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>https://joinhandshake.com/api/handshake-public-jobs/1/</loc></sitemap>
<sitemap><loc>https://joinhandshake.com/api/handshake-public-jobs/2/</loc></sitemap></sitemapindex>"""
    child1 = b"""<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://app.joinhandshake.com/public/jobs/10011008</loc></url>
<url><loc>https://app.joinhandshake.com/public/jobs/10011082</loc></url></urlset>"""

    def fake_http(url, **kw):
        if url.endswith(".xml"):
            return index
        if url.endswith("/1/"):
            return child1
        raise OSError("refused")
    monkeypatch.setattr(job_scout, "http", fake_http)
    ids, failed = hf.sitemap_ids()
    assert ids == [10011008, 10011082] and failed == 1


def test_sponsor_match_is_exact_on_core_name():
    sponsors = {hf.core("Arena Investors"): "Arena Investors"}
    assert hf.match_sponsor("Arena Investors, LP", sponsors) == "Arena Investors"
    assert hf.match_sponsor("Arena Pharmaceuticals", sponsors) is None


def _setup(tmp_path, monkeypatch, pages, state=None):
    cfg = {"companies": [{"name": "Lakeview", "ats": "greenhouse", "slug": "lakeview"}],
           "filters": {"title_include": ["risk", "treasury"], "title_exclude": [], "locations_include": ["ny", "nj"]}}
    uns = {"companies": [{"name": "Arena Investors", "reason": "H-1B LCA sponsor (5 quant, risk or finance LCAs FY2024-26, New York, NY); no public ATS board found"},
                         {"name": "Old Custom Firm", "reason": "Custom careers site with no supported ATS"}]}
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    (tmp_path / "unsupported.json").write_text(json.dumps(uns))
    (tmp_path / "queue.json").write_text(json.dumps([{"company": "Lakeview & Co", "role": "Treasury Analyst"}]))
    for name in ("CONFIG", "UNSUPPORTED", "QUEUE"):
        monkeypatch.setattr(hf, name, tmp_path / {"CONFIG": "config.json", "UNSUPPORTED": "unsupported.json", "QUEUE": "queue.json"}[name])
    monkeypatch.setattr(hf, "STATE", tmp_path / "handshake_state.json")
    monkeypatch.setattr(hf, "LAPTOP_STATE", tmp_path / "handshake_laptop_state.json")
    monkeypatch.setattr(hf, "LAPTOP_JOBS", tmp_path / "handshake_laptop_jobs.json")
    monkeypatch.setattr(hf, "JOBS_OUT", tmp_path / "handshake_jobs.json")
    monkeypatch.setattr(hf, "CANDIDATES_OUT", tmp_path / "handshake_candidates.json")
    monkeypatch.setattr(hf, "PAUSE_S", 0)
    if state is not None:
        (tmp_path / "handshake_state.json").write_text(json.dumps(state))
    monkeypatch.setattr(hf, "sitemap_ids", lambda: (sorted(pages), 0))

    def fake_http(url, **kw):
        jid = int(url.rsplit("/", 1)[-1])
        if pages[jid] is None:
            raise OSError("403")
        return pages[jid].encode()
    monkeypatch.setattr(job_scout, "http", fake_http)


def test_full_run_writes_leads_candidates_and_state(tmp_path, monkeypatch, capsys):
    pages = {1: JSONLD_PAGE, 2: HEAD_ONLY_PAGE, 3: "<html></html>", 4: None,
             5: HEAD_ONLY_PAGE.replace("Lakeview &amp; Co", "Quiet Hill Partners").replace("Treasury Analyst", "Interest Rate Risk Analyst")}
    _setup(tmp_path, monkeypatch, pages)
    assert hf.main(["--backfill", "10"]) == 0
    jobs = json.loads((tmp_path / "handshake_jobs.json").read_text())
    by_co = {r["company"]: r for r in jobs}
    assert set(by_co) == {"Arena Investors", "Quiet Hill Partners"}  # Lakeview's role is already queued
    assert by_co["Arena Investors"]["sponsor"] and by_co["Arena Investors"]["sponsor_name"] == "Arena Investors"
    assert not by_co["Quiet Hill Partners"]["sponsor"] and by_co["Arena Investors"]["first_seen"] == date.today().isoformat()
    assert json.loads((tmp_path / "handshake_candidates.json").read_text()) == [  # sponsors first, with the real domain
        dict(name="Arena Investors", domain="arenaco.com", sponsor=True, leads=1),
        dict(name="Quiet Hill Partners", domain="", sponsor=False, leads=1)]
    st = json.loads((tmp_path / "handshake_state.json").read_text())
    assert st["read_at"].endswith("Z")
    assert st["watermark"] == 5 and st["pages_read_total"] == 4
    assert st["sponsors_seen"]["Arena Investors"]["jobs"] == 1
    assert "SPONSOR Arena Investors" in capsys.readouterr().out


def test_second_run_reads_only_new_ids_and_drops_old_rows(tmp_path, monkeypatch):
    old_row = dict(id="1", company="Gone Co", title="Risk Analyst", first_seen=(date.today() - timedelta(days=90)).isoformat())
    pages = {1: JSONLD_PAGE, 9: HEAD_ONLY_PAGE.replace("Lakeview &amp; Co", "Fresh Co")}
    _setup(tmp_path, monkeypatch, pages, state={"watermark": 1, "pages_read_total": 1, "sponsors_seen": {}})
    (tmp_path / "handshake_jobs.json").write_text(json.dumps([old_row]))
    hf.main([])
    jobs = json.loads((tmp_path / "handshake_jobs.json").read_text())
    assert [r["company"] for r in jobs] == ["Fresh Co"]
    assert json.loads((tmp_path / "handshake_state.json").read_text())["watermark"] == 9


def test_failed_batch_stops_without_moving_the_watermark_past_unread_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(hf, "ERROR_STOP", 2)
    monkeypatch.setattr(hf, "BATCH", 2)
    pages = {1: JSONLD_PAGE, 2: JSONLD_PAGE, 3: None, 4: None, 5: HEAD_ONLY_PAGE}
    _setup(tmp_path, monkeypatch, pages, state={"watermark": 0, "backlog_done": True})
    hf.main(["--workers", "3"])
    st = json.loads((tmp_path / "handshake_state.json").read_text())
    assert st["watermark"] == 2 and st["pages_read_total"] == 2


def test_dry_run_writes_nothing(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, {1: JSONLD_PAGE})
    hf.main(["--dry-run"])
    assert not (tmp_path / "handshake_state.json").exists() and not (tmp_path / "handshake_jobs.json").exists()


def test_meta_value_stops_at_its_own_quote():
    page = ("""<meta property="og:description" content="Children's Home is looking for Coach in Ithaca, NY.">"""
            """<meta name='description' content='Sunbelt Rentals is looking for Financial Analyst in United States. """
            """See this and similar jobs on Handshake'><link rel="preconnect" href="https://cdn.example">""")
    assert hf._meta(page, "og:description") == "Children's Home is looking for Coach in Ithaca, NY."
    row = hf.parse_job_page(page.replace('property="og:description"', 'property="og:other"').replace("name='description'",
                                                                                                     "property='og:description'"), 7)
    assert (row["company"], row["title"], row["location"]) == ("Sunbelt Rentals", "Financial Analyst", "United States")


def test_sponsor_match_needs_the_whole_name():
    sponsors = {hf.core(n): n for n in ("Aristotle Capital Management", "Ballentine Partners")}
    assert hf.core("Aristotle") in sponsors and hf.match_sponsor("Aristotle", sponsors) is None
    assert hf.match_sponsor("Ballentine Partners, LLC", sponsors) == "Ballentine Partners"



def _dated(days_ago):
    day = (date.today() - timedelta(days=days_ago)).isoformat()
    return JSONLD_PAGE.replace("2026-12-10T14:00:00Z", day + "T14:00:00Z")


def _state(tmp_path):
    return json.loads((tmp_path / "handshake_state.json").read_text())


def test_first_run_catches_up_newest_first_and_stops_at_the_cutoff(tmp_path, monkeypatch):
    monkeypatch.setattr(hf, "BATCH", 2)
    pages = {1: _dated(60), 2: _dated(50), 3: _dated(45), 4: _dated(40), 5: _dated(20), 6: _dated(10), 7: _dated(1)}
    _setup(tmp_path, monkeypatch, pages)
    reads = []
    real = job_scout.http
    monkeypatch.setattr(job_scout, "http", lambda url, **kw: (reads.append(int(url.rsplit("/", 1)[-1])), real(url, **kw))[1])
    hf.main(["--catchup-days", "30"])
    st = _state(tmp_path)
    # 7,6 then 5,4 (5 is inside the window) then 3,2: both older than 30 days, so the catch-up ends there; 1 is never read
    assert sorted(reads) == [2, 3, 4, 5, 6, 7]
    assert st["watermark"] == 7 and st["backlog_done"] and st["backlog_done_on"] == date.today().isoformat()


def test_catch_up_resumes_below_its_cursor_after_reading_new_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(hf, "BATCH", 2)
    pages = {i: _dated(5) for i in range(1, 10)}
    _setup(tmp_path, monkeypatch, pages, state={"watermark": 7, "backlog_below": 5, "backlog_done": False})
    hf.main(["--max-pages", "4"])
    st = _state(tmp_path)
    assert st["watermark"] == 9 and st["backlog_below"] == 3 and not st["backlog_done"]
    hf.main(["--max-pages", "4"])
    st = _state(tmp_path)
    assert st["backlog_done"] and st["pages_read_total"] == 6  # 8, 9, 4, 3, then 2, 1


def test_catch_up_keeps_its_cursor_when_a_batch_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(hf, "BATCH", 2)
    monkeypatch.setattr(hf, "ERROR_STOP", 2)
    pages = {1: _dated(5), 2: None, 3: None, 4: _dated(5), 5: _dated(5)}
    _setup(tmp_path, monkeypatch, pages)
    hf.main([])
    st = _state(tmp_path)
    assert st["watermark"] == 5 and st["backlog_below"] == 4 and not st["backlog_done"]


def test_removed_page_counts_as_read_not_as_an_error(tmp_path, monkeypatch, capsys):
    import urllib.error
    pages = {1: _dated(5), 2: _dated(5)}
    _setup(tmp_path, monkeypatch, pages, state={"watermark": 0, "backlog_done": True})
    real = job_scout.http

    def gone(url, **kw):
        if url.endswith("/2"):
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return real(url, **kw)
    monkeypatch.setattr(job_scout, "http", gone)
    hf.main([])
    assert "(1 removed, 0 errors)" in capsys.readouterr().out and _state(tmp_path)["watermark"] == 2


def test_no_backlog_first_run_reads_only_the_newest_backfill(tmp_path, monkeypatch):
    pages = {i: _dated(5) for i in range(1, 8)}
    _setup(tmp_path, monkeypatch, pages)
    hf.main(["--no-backlog", "--backfill", "3"])
    st = _state(tmp_path)
    assert st["watermark"] == 7 and st["pages_read_total"] == 3 and st["backlog_done"]


def _lead(jid, company, title, location="New York, NY", **kw):
    return dict(id=jid, company=company, title=title, location=location, link=f"https://app.joinhandshake.com/public/jobs/{jid}",
                posted=date.today().isoformat(), first_seen=date.today().isoformat(), **kw)


def _board_row(company, role):
    return dict(id=f"{company}:{role}", company=company, role=role, location="New York, NY", state="new", source="job-scout")


def test_scout_queues_leads_not_already_held(tmp_path, monkeypatch):
    cfg = {"companies": [{"name": "Lakeview", "ats": "greenhouse", "slug": "lakeview", "aliases": ["Lakeview Bank"]}],
           "filters": {"title_include": ["risk", "treasury"], "title_exclude": [], "locations_include": ["ny", "nj"]}}
    leads = [_lead("1", "Lakeview Bank, N.A.", "Treasury Analyst"), _lead("2", "Lakeview", "Risk Analyst"),
             _lead("3", "Quiet Hill, LLC", "Risk Analyst"), _lead("4", "Quiet Hill", "Risk Analyst"),
             _lead("5", "Far Co", "Risk Analyst", "London, UK"), _lead("6", "Old Co", "Risk Analyst"),
             _lead("7", "No Visa Co", "Risk Analyst", sponsorship_status="Blocked")]
    leads[5]["posted"] = (date.today() - timedelta(days=job_scout.PRUNE_AFTER_DAYS + 1)).isoformat()
    (tmp_path / "handshake_jobs.json").write_text(json.dumps(leads))
    monkeypatch.setattr(job_scout, "HOME", tmp_path)
    queue, counts = [_board_row("Lakeview", "Treasury Analyst")], {}
    job_scout._merge_handshake(queue, cfg, counts)
    got = {e["id"]: e for e in queue if e["source"] == job_scout.HANDSHAKE_SOURCE}
    assert set(got) == {"handshake:2", "handshake:3", "handshake:7"}
    assert got["handshake:2"]["company"] == "Lakeview" and got["handshake:7"]["state"] == "auto_blocked"
    job_scout._merge_handshake(queue, cfg, counts)  # a second run adds nothing
    assert counts["handshake_added"] == 0 and len(queue) == 4
    queue.append(_board_row("Lakeview", "Risk Analyst"))  # the board now lists it: the untouched lead goes
    job_scout._merge_handshake(queue, cfg, counts)
    assert counts["handshake_dropped"] == 1 and "handshake:2" not in {e["id"] for e in queue}


def test_new_exclude_term_cleans_queued_leads(tmp_path, monkeypatch):
    cfg = {"companies": [], "filters": {"title_include": ["associate"], "title_exclude": [], "locations_include": ["ny"]}}
    (tmp_path / "handshake_jobs.json").write_text(json.dumps([_lead("1", "A Co", "Chiropractic Associate"),
                                                              _lead("2", "B Co", "Chiropractic Associate"),
                                                              _lead("3", "C Co", "Risk Associate")]))
    monkeypatch.setattr(job_scout, "HOME", tmp_path)
    queue, counts = [], {}
    job_scout._merge_handshake(queue, cfg, counts)
    queue[1]["state"] = "applied"  # a row already acted on stays
    cfg["filters"]["title_exclude"] = ["chiropractic"]
    job_scout._merge_handshake(queue, cfg, counts)
    assert [e["id"] for e in queue] == ["handshake:2", "handshake:3"] and counts["handshake_filtered"] == 1


def test_board_checks_leave_leads_alone():
    lead = dict(id="handshake:9", company="Lakeview", role="Risk Analyst", location="", state="new",
                source=job_scout.HANDSHAKE_SOURCE, posted="", first_seen=date.today().isoformat(), miss_count=0,
                closed_on=None, last_seen_live=None)
    queue, counts = [lead], dict(closed=0, reopened=0)
    job_scout._update_liveness("Lakeview", [{"id": "1"}], True, queue, counts, {"ats": "greenhouse"})
    assert lead["miss_count"] == 0 and not lead["closed_on"]
    lead["first_seen"] = (date.today() - timedelta(days=job_scout.PRUNE_AFTER_DAYS + 1)).isoformat()
    job_scout._prune_stale(queue, counts, unverified={"Lakeview"}, configured={"Lakeview"})
    assert queue == []


def test_description_sets_sponsorship():
    page = JSONLD_PAGE.replace('"employmentType"', '"description":"<p>We will not sponsor visas for this role.</p>","employmentType"')
    r = hf.parse_job_page(page, 8)
    assert r["description_status"] == "ok" and r["sponsorship_status"] == "OPT Only"


def test_a_run_that_dies_partway_keeps_the_finished_batches(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(hf, "BATCH", 1)
    _setup(tmp_path, monkeypatch, {1: JSONLD_PAGE, 2: HEAD_ONLY_PAGE}, state={"watermark": 0, "backlog_done": True})
    real = hf.parse_job_page

    def dies_on_two(page, job_id, keywords=()):
        if job_id == 2:
            raise RuntimeError("boom")
        return real(page, job_id, keywords)
    monkeypatch.setattr(hf, "parse_job_page", dies_on_two)
    try:
        hf.main([])
    except RuntimeError:
        pass
    assert [r["company"] for r in json.loads((tmp_path / "handshake_jobs.json").read_text())] == ["Arena Investors"]
    assert _state(tmp_path)["watermark"] == 1
    assert "new: 1/2 pages tried" in capsys.readouterr().out


def test_laptop_reads_upward_and_stops_where_the_cloud_is(tmp_path, monkeypatch):
    monkeypatch.setattr(hf, "BATCH", 2)
    pages = {1: _dated(60), 2: _dated(50), 3: _dated(20), 4: _dated(10), 5: _dated(5), 6: _dated(1)}
    _setup(tmp_path, monkeypatch, pages)
    monkeypatch.setattr(hf, "sync", lambda: {"backlog_below": 5, "backlog_done": False})
    hf.main(["--laptop", "--catchup-days", "30"])
    st = json.loads((tmp_path / "handshake_laptop_state.json").read_text())
    assert st["upto"] == 4 and st["lo"] <= 3  # 5 and 6 are the cloud's
    assert json.loads((tmp_path / "handshake_laptop_jobs.json").read_text())
    assert hf.backlog_to_read([1, 2, 3, 4, 5, 6], 6, 10, hf.laptop_range()) == [i for i in (5, 4, 3, 2, 1) if not st["lo"] <= i <= 4]


def test_newer_excludes_clean_recalled_rows_only():
    f = {"title_include": ["analyst"], "title_exclude": ["apps support"], "locations_include": ["ny"]}
    row = dict(role="Apps Support Analyst", location="Pune", state="new", origin="recall", first_seen="2026-12-12")
    queue = [row, dict(row, state="applied"), dict(row, origin=None), dict(row, role="Credit Analyst"),
             dict(row, first_seen="2026-12-01")]
    counts = {}
    job_scout._drop_recall_filtered(queue, f, counts)
    assert counts["recall_dropped"] == 1 and len(queue) == 4


def test_laptop_reads_the_newest_first_while_the_cloud_has_not_run(tmp_path, monkeypatch):
    monkeypatch.setattr(hf, "BATCH", 2)
    pages = {1: _dated(60), 2: _dated(50), 3: _dated(20), 4: _dated(10), 5: _dated(5), 6: _dated(1)}
    _setup(tmp_path, monkeypatch, pages)
    monkeypatch.setattr(hf, "sync", lambda: {})
    hf.main(["--laptop", "--catchup-days", "30"])
    ids = [r["id"] for r in json.loads((tmp_path / "handshake_laptop_jobs.json").read_text())]
    assert ids[:2] == ["6", "5"]
    assert len(ids) == len(set(ids)) and {"6", "5", "4", "3"} <= set(ids)


def test_links_prefers_the_posting_url_and_keeps_the_website():
    got = hf.links({"hiringOrganization": {"sameAs": "https://acme.com"},
                                "description": '<a href="https://acme.bamboohr.com/careers/21">Apply</a>.'})
    assert got == {"employer_url": "https://acme.com", "original_url": "https://acme.bamboohr.com/careers/21"}
    assert hf.links({"description": "see https://acme.com/about"})["original_url"] == ""


def test_scout_drops_closed_leads_and_links_queued_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(job_scout, "HOME", tmp_path)
    leads = [_lead(1, "Acme", "Financial Analyst", closes="2000-01-01"),
             _lead(2, "Beta", "Financial Analyst", closes="2099-01-01",
                   employer_url="https://beta.com")]
    (tmp_path / "handshake_jobs.json").write_text(json.dumps(leads), encoding="utf-8")
    old = dict(id="handshake:9", source=job_scout.HANDSHAKE_SOURCE, state="new", company="Gone",
               role="Financial Analyst", location="New York, NY", link="", closes="2000-01-01")
    queue, counts = [old], collections.Counter()
    job_scout._merge_handshake(queue, {"companies": [], "filters": {}}, counts)
    assert [e["id"] for e in queue] == ["handshake:2"] and counts["handshake_expired"] == 1
    assert queue[0]["employer_url"] == "https://beta.com"


def test_platform_of_uses_the_company_ats_then_the_link_host():
    ats = {"Acme": "workday", "Beta": "phenom"}
    assert job_scout.platform_of({"company": "Acme"}, ats) == "Workday"
    assert job_scout.platform_of({"company": "Beta"}, ats) == "Other / custom"
    assert job_scout.platform_of({"company": "Gone", "link": "https://jobs.lever.co/x"}, ats) == "Lever / Ashby"
    assert job_scout.platform_of({"company": "Acme", "source": job_scout.HANDSHAKE_SOURCE}, ats) == "Handshake"


def test_only_a_link_naming_one_job_is_opened_and_the_row_link_stays():
    for url in ("https://ghr.wd1.myworkdayjobs.com/Lateral-US/job/Phoenix/Analyst_26026502",
                "https://jobs.smartrecruiters.com/AECOM2/744000151116840", "https://higher.gs.com/roles/183255",
                "https://jobs.ashbyhq.com/cheiron/7b17db14-aeb6-4dbe-a731-990e5a6c7fda"):
        assert job_scout._handshake_links({"original_url": url})["job_url"] == url
    for url in ("https://rb.wd5.myworkdayjobs.com/FRS", "https://jobs.jobvite.com/carfax/p/benefits",
                "http://employees-virginiahousing.icims.com/"):
        assert "job_url" not in job_scout._handshake_links({"original_url": url})


def test_lead_matching_a_board_row_by_loose_title_or_link_is_not_queued(tmp_path, monkeypatch):
    monkeypatch.setattr(job_scout, "HOME", tmp_path)
    leads = [_lead(1, "Acme", "Ratings Senior Analyst (NY) 2027"),
             _lead(2, "Acme", "Credit Officer", original_url="https://acme.com/job/77"),
             _lead(3, "Acme", "Risk Analyst", location="Boston, MA"),
             _lead(4, "Acme", "Treasury Analyst", handshake_link="x")]
    (tmp_path / "handshake_jobs.json").write_text(json.dumps(leads), encoding="utf-8")
    board = [dict(id="Acme:1", company="Acme", role="Ratings Senior Analyst", location="New York, NY", state="new", link="a"),
             dict(id="Acme:2", company="Acme", role="Officer, Lending", location="New York, NY", state="new",
                  link="https://acme.com/job/77"),
             dict(id="Acme:3", company="Acme", role="Risk Analyst (Hybrid)", location="Austin, TX", state="new", link="c")]
    queue = list(board)
    job_scout._merge_handshake(queue, {"companies": [], "filters": {}}, collections.Counter())
    assert [e["id"] for e in queue if e["id"].startswith("handshake:")] == ["handshake:3", "handshake:4"]


def test_descriptions_read_once_are_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(job_scout, "HOME", tmp_path / "data")
    entry = dict(id="Acme:1", role="Analyst", company="Acme", location="NY", link="u")
    job_scout.save_jd_text(entry, "short")
    job_scout.save_jd_text(entry, "Duties. " * 40)
    saved = tmp_path / "docs" / "jd" / f"{job_scout.jd_key('Acme:1')}.txt"
    assert saved.read_text(encoding="utf-8").startswith("Analyst\nAcme\nLocation: NY")

    monkeypatch.setattr(hf, "JD_DIR", tmp_path / "hs")
    hf.save_text({"id": "7"}, '<script type="application/ld+json">{"@type":"JobPosting","description":"<p>Do risk work</p>"}</script>')
    assert "Do risk work" in (tmp_path / "hs" / "7.txt").read_text(encoding="utf-8")


def test_candidates_skip_boards_and_job_sites_and_put_sponsors_first():
    rows = [dict(company="Big Co", has_board=True, employer_url="https://big.com"),
            dict(company="Small Co", employer_url="https://www.smallco.com/about"),
            dict(company="Small Co", employer_url=""),
            dict(company="Sponsor Co", sponsor=True, employer_url="https://www.linkedin.com/company/sponsor")]
    assert hf.candidates(rows) == [dict(name="Sponsor Co", domain="", sponsor=True, leads=1),
                                   dict(name="Small Co", domain="smallco.com", sponsor=False, leads=2)]


def test_discover_boards_reads_handshake_candidates(tmp_path):
    import discover_boards
    p = tmp_path / "c.json"
    p.write_text(json.dumps([dict(name="S", domain="s.com", sponsor=True), dict(name="T", domain="", sponsor=False), "Old"]))
    assert discover_boards.handshake_names(p) == [("S", "s.com"), ("T", ""), ("Old", "")]
    assert discover_boards.handshake_names(p, sponsors_only=True) == [("S", "s.com")]


def test_handshake_title_opens_the_employer_side_not_handshake():
    base = dict(company="Acme Capital", role="Risk Analyst", link="https://app.joinhandshake.com/public/jobs/9")
    assert job_scout.handshake_target(dict(base, job_url="https://acme.wd1.myworkdayjobs.com/x/job/1")) == (
        "https://acme.wd1.myworkdayjobs.com/x/job/1", "employer posting")
    assert job_scout.handshake_target(dict(base, original_url="https://acme.com/careers"))[1] == "careers page"
    assert job_scout.handshake_target(dict(base, employer_url="https://acme.com")) == ("https://acme.com", "company site")
    url, kind = job_scout.handshake_target(base)
    assert kind == "web search" and "Acme+Capital+careers" in url and "joinhandshake" not in url


def test_handshake_row_links_handshake_last(tmp_path, monkeypatch):
    monkeypatch.setattr(job_scout, "HIDE_HANDSHAKE_ON_PAGE", False)
    row = dict(id="handshake:9", company="Acme Capital", role="Risk Analyst", location="New York, NY", state="new",
               link="https://app.joinhandshake.com/public/jobs/9", posted="2026-12-01", posted_source="exact",
               first_seen="2026-12-01", kw_hits=[], source=job_scout.HANDSHAKE_SOURCE, employer_url="https://acme.com")
    out = tmp_path / "page.html"
    job_scout.write_queue_html([row], str(out))
    page = out.read_text(encoding="utf-8")
    assert 'data-open="https://acme.com"' in page and "company site" in page
    assert page.index("duckduckgo.com") < page.index('>Handshake</a>')


def test_page_hides_handshake_rows_while_the_switch_is_on(tmp_path, monkeypatch):
    from test_compact_page import rows
    q = rows()
    q[0].update(source=job_scout.HANDSHAKE_SOURCE, company="Hidden Lead Co")
    q[0]["state"] = "new"
    out = tmp_path / "page.html"
    job_scout.write_queue_html(q, str(out))
    assert "Hidden Lead Co" not in out.read_text(encoding="utf-8") and len(q) == len(rows())
    monkeypatch.setattr(job_scout, "HIDE_HANDSHAKE_ON_PAGE", False)
    job_scout.write_queue_html(q, str(out))
    assert "Hidden Lead Co" in out.read_text(encoding="utf-8")


def test_an_allowed_handshake_id_stays_on_the_page(monkeypatch):
    monkeypatch.setattr(job_scout, "load_json", lambda path, default: ["7"])
    lead = {"source": job_scout.HANDSHAKE_SOURCE, "id": "handshake:7"}
    assert not job_scout.hidden_handshake(lead) and job_scout.hidden_handshake({**lead, "id": "handshake:8"})
