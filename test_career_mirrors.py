"""A Workday board's career site stands in for it: same ids, never complete, both links kept."""
import json
import threading
import urllib.error
import urllib.robotparser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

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


def test_a_sitemap_mirror_opens_each_page_once(tmp_path, monkeypatch):
    monkeypatch.setattr(js, "HOME", tmp_path)
    (tmp_path / "config.json").write_text(json.dumps({"filters": {"title_include": ["treasury"]}}))
    base = "https://jobs.acme.com"
    posting = json.dumps({"@type": "JobPosting", "title": "Treasury Analyst", "datePosted": "2026-12-01",
                          "jobLocation": [{"address": {"addressLocality": "New York", "addressCountry": "US"}}]})
    pages = {f"{base}/robots.txt": "User-agent: *\nDisallow: /search-jobs/\n",
             f"{base}/sitemap.xml": "".join(f"<url><loc>{base}/job/ny/{s}</loc></url>" for s in ("treasury-analyst/1", "treasury-lead/2", "chef/3")),
             f"{base}/job/ny/treasury-analyst/1": '<script type="application/ld+json">%s</script>'
             '<a href="https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/NY/Analyst_R1/apply">Apply</a>' % posting,
             f"{base}/job/ny/treasury-lead/2": '<a href="https://acme.wd5.myworkdayjobs.com/Careers/login">Sign in</a>'}
    asked = []

    def http(url, **k):
        asked.append(url)
        return pages[url].encode()
    monkeypatch.setattr(js, "http", http)
    c = dict(C, mirror={"ats": "sitemap", "sitemap": f"{base}/sitemap.xml"})
    for _ in range(2):
        jobs, complete = js.workday_mirror(c)
        assert not complete and [(j["id"], j["location"]) for j in jobs] == [("/job/NY/Analyst_R1", "New York, US")]
    assert asked.count(f"{base}/job/ny/treasury-analyst/1") == 1 and asked.count(f"{base}/job/ny/treasury-lead/2") == 1
    assert f"{base}/job/ny/chef/3" not in asked


def test_a_page_linking_several_postings_gives_no_id():
    link = '<a href="https://acme.wd5.myworkdayjobs.com/Careers/job/NY/Analyst_R%d">x</a>'
    assert js._page_workday_id(C, link % 1 + link % 2) is None


def test_pages_without_job_data_use_the_page_title():
    assert js._og_title('<meta content="Analyst, Treasury | Acme Careers" property="og:title"/>') == "Analyst, Treasury"
    place = {"address": [{"addressLocality": "Irving", "addressRegion": "Irving"}]}
    assert js._jsonld_us_location({"jobLocation": [place]}) == "Irving"


def test_a_sitemap_mirror_reads_the_description_from_the_job_page(monkeypatch):
    posting = {"@graph": [{"@type": "JobPosting", "description": "Manage liquidity. " * 20}]}
    page = '<script type="application/ld+json">%s</script>' % json.dumps(posting)
    monkeypatch.setattr(js, "_local_detail", lambda eid: None)
    asked = []

    def http(url, **k):
        asked.append(url)
        return page.encode()
    monkeypatch.setattr(js, "http", http)
    c = dict(C, mirror={"ats": "sitemap", "sitemap": "https://jobs.acme.com/sitemap.xml"})
    text = js.describe(c, _job("R1", career_url="https://jobs.acme.com/job/ny/analyst/1"))[0]
    assert text.startswith("Manage liquidity.") and asked == ["https://jobs.acme.com/job/ny/analyst/1"]


@pytest.mark.parametrize("target", ["https://acme.wd5.myworkdayjobs.com/Careers", "BLOCKED"])
def test_a_redirect_onto_workday_or_a_disallowed_page_is_not_followed(target):
    asked = []

    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            if self.path == "/robots.txt":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"User-agent: *\nDisallow: /private\n")
                return
            self.send_response(302)
            self.send_header("Location", f"http://{self.headers['Host']}/private/1" if target == "BLOCKED" else target)
            self.end_headers()

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        rules = {}
        robots = urllib.robotparser.RobotFileParser()
        robots.parse(["User-agent: *", "Disallow: /private"])
        rules[f"127.0.0.1:{server.server_port}"] = robots
        with pytest.raises(urllib.error.HTTPError, match="not followed|disallowed"):
            js._career_get(f"http://127.0.0.1:{server.server_port}/job/1", rules, timeout=5)
        assert asked == ["/job/1"]
    finally:
        server.shutdown()
        server.server_close()


def test_job_pages_without_a_title_in_the_address_are_still_read(tmp_path, monkeypatch):
    monkeypatch.setattr(js, "HOME", tmp_path)
    (tmp_path / "config.json").write_text(json.dumps({"filters": {"title_include": ["treasury"]}}))
    base = "https://www.acme.com"
    page = f"{base}/us-en/careers/jobdetails?id=R00360012_en"
    pages = {f"{base}/robots.txt": "", f"{base}/map.xml": f"<url><loc>{page}</loc></url>"
             f"<url><loc>{base}/search/jobdetails/treasury-lead/c5f8c7eb-d411</loc></url>",
             page: '<meta property="og:title" content="Treasury Lead"><a href="https://acme.wd5.myworkdayjobs.com/Careers/job/NY/Lead_R9">a</a>',
             f"{base}/search/jobdetails/treasury-lead/c5f8c7eb-d411": "no link"}
    monkeypatch.setattr(js, "http", lambda url, **k: pages[url].encode())
    c = dict(C, mirror={"ats": "sitemap", "sitemap": f"{base}/map.xml", "title_in_url": False})
    assert [j["id"] for j in js.workday_mirror(c)[0]] == ["/job/NY/Lead_R9"]


@pytest.mark.parametrize("link, expected", [
    ("https://wd3.myworkdaysite.com/recruiting/acme/Careers/job/London/Lead_R1/apply", ("Careers", "/job/London/Lead_R1")),
    ("https://wd3.myworkdaysite.com/en-US/recruiting/acme/Careers/job/London/Lead_R1", ("Careers", "/job/London/Lead_R1")),
    ("https://wd3.myworkdaysite.com/recruiting/other/Careers/job/London/Lead_R1", None),
])
def test_shared_workday_host_links_give_ids_only_for_this_employer(link, expected):
    c = {"host": "wd3.myworkdaysite.com", "tenant": "acme", "site": "Careers"}
    assert js._workday_id(c, link) == expected


def test_pages_listed_on_a_test_copy_are_read_from_the_live_host():
    sitemap = "https://careers.acme.com/sitemap.xml"
    assert js._live_host("https://careers-sit1.acme.com/en-us/job-detail/1/x", sitemap) == "https://careers.acme.com/en-us/job-detail/1/x"
    for other in ("https://careers-eu.acme.com/job/1", "https://careers-sit1.evil.com/job/1", "https://jobs.acme.com/job/1"):
        assert js._live_host(other, sitemap) == other
    assert js.MIRROR_JOB_URL.search("https://careers.acme.com/en-us/job-detail/26040468/analyst")
