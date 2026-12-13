"""probe_career_domains.py reads career sites only, keeps robots.txt and refusals, and proves ids against known ones."""
import io
import json
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import probe_career_domains as pcd

C = {"name": "Acme", "ats": "workday", "host": "acme.wd5.myworkdayjobs.com", "tenant": "acme", "site": "Careers"}
KNOWN = {"/job/New-York-NY/Treasury-Analyst_R-1010", "/job/Boston-MA/Risk-Analyst_R-2020", "/job/Boston-MA/Risk-Analyst_R-2020-1"}


class FakeResponse:
    def __init__(self, url, body, status=200, headers=None):
        self.url, self.body, self.status, self.headers = url, body.encode(), status, headers or {}

    def geturl(self):
        return self.url

    def read(self, n=-1):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    """Serves pages from a dict; a value that is an int is that HTTP error. Records every URL asked for."""

    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def open(self, req, timeout=None):
        url = req.full_url
        self.asked.append((url, req.get_header("User-agent")))
        page = self.pages.get(url, 404)
        if isinstance(page, tuple) and page[0] == "302":
            raise urllib.error.HTTPError(url, 302, "x", {"Location": page[1]}, io.BytesIO(b""))
        if isinstance(page, int):
            raise urllib.error.HTTPError(url, page, "x", {}, io.BytesIO(b""))
        if isinstance(page, tuple):
            return FakeResponse(page[0], page[1])
        return FakeResponse(url, page)


def run(pages, starts, known=KNOWN, **k):
    pcd.crm = None  # generic requisition rule unless a test sets career_req_map
    opener = FakeOpener(pages)
    p = pcd.Probe(gap=0, opener=opener)
    return pcd.probe_company(p, C, starts, known, 12, **k), opener, p


PHENOM = ('<script>phApp.ddo = {"jobs":[{"applyUrl":"https:\\/\\/acme.wd5.myworkdayjobs.com\\/Careers\\/job\\/New-York-NY\\/'
          'Treasury-Analyst_R-1010\\/apply"},{"applyUrl":"https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/Boston-MA/'
          'Risk-Analyst_R-2020-1/apply"}]}</script> phenompeople')


def test_phenom_site_with_matching_apply_links_is_proven_with_a_mirror_entry():
    r, opener, _ = run({"https://careers.acme.com/robots.txt": "User-agent: *\nAllow: /\n",
                        "https://careers.acme.com/us/en/search-results": PHENOM}, ["https://careers.acme.com/us/en/search-results"])
    assert r["status"] == "proven" and r["method"] == "apply_link" and r["platform"] == "phenom"
    assert r["known_matched"] == ["/job/Boston-MA/Risk-Analyst_R-2020-1", "/job/New-York-NY/Treasury-Analyst_R-1010"]
    assert r["mirror"] == {"ats": "phenom", "host": "careers.acme.com", "path": "/us/en/search-results"}
    assert r["reader"] == "exists"
    assert all(ua == "job-scout/1.0" for _, ua in opener.asked)


def test_workday_hosts_are_never_requested_even_on_a_redirect():
    pages = {"https://www.acme.com/robots.txt": 404,
             "https://www.acme.com/careers": ("https://acme.wd5.myworkdayjobs.com/Careers", "")}
    r, opener, _ = run(pages, ["https://www.acme.com/careers", "https://acme.wd5.myworkdayjobs.com/Careers/job/X/Y_R-1"])
    assert not any("myworkdayjobs" in u for u, _ in opener.asked)
    assert r["redirected_to_workday"] == ["https://acme.wd5.myworkdayjobs.com/Careers"]
    assert r["status"] == "none" and r["mirror"] is None
    assert r["note"] == "career site links straight to the Workday board"


def test_each_redirect_hop_is_checked_before_it_is_requested():
    pages = {"https://www.acme.com/robots.txt": 404, "https://www.acme.com/a": ("302", "https://acme.wd5.myworkdayjobs.com/Careers"),
             "https://www.acme.com/b": ("302", "https://careers.acme.com/private/1"),
             "https://careers.acme.com/robots.txt": "User-agent: *\nDisallow: /private\n"}
    r, opener, _ = run(pages, ["https://www.acme.com/a", "https://www.acme.com/b"])
    asked = [u for u, _ in opener.asked]
    assert not any("myworkdayjobs" in u or "/private" in u for u in asked)
    assert r["redirected_to_workday"] == ["https://acme.wd5.myworkdayjobs.com/Careers"]
    assert "https://www.acme.com/b: disallowed by robots.txt" in r["refused"]


def test_the_real_opener_does_not_follow_a_redirect_by_itself():
    asked = []

    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(urllib.error.HTTPError) as hit:
            pcd.Probe(gap=0)._open(f"http://127.0.0.1:{server.server_port}/a")
        assert hit.value.code == 302 and asked == ["/a"]
    finally:
        server.shutdown()
        server.server_close()


def test_an_ordinary_page_with_recaptcha_is_not_a_challenge():
    body = '<script src="https://www.google.com/recaptcha/api.js"></script><script src="/cdn-cgi/challenge-platform/x.js"></script>'
    r, _, p = run({"https://careers.acme.com/robots.txt": 404, "https://careers.acme.com/x": body + PHENOM}, ["https://careers.acme.com/x"])
    assert not p.stopped and r["status"] == "proven"


def test_robots_disallow_is_honoured():
    pages = {"https://careers.acme.com/robots.txt": "User-agent: *\nDisallow: /jobs\n",
             "https://careers.acme.com/jobs/1": PHENOM}
    r, opener, _ = run(pages, ["https://careers.acme.com/jobs/1"])
    assert [u for u, _ in opener.asked] == ["https://careers.acme.com/robots.txt"]
    assert r["refused"] == ["https://careers.acme.com/jobs/1: disallowed by robots.txt"]


def test_a_refused_robots_txt_blocks_the_host():
    r, opener, p = run({"https://careers.acme.com/robots.txt": 403}, ["https://careers.acme.com/"])
    assert len(opener.asked) == 1 and "careers.acme.com" in p.stopped and not r["pages_read"]


def test_403_429_and_challenges_stop_the_host_without_retry():
    for page in (403, 429, "<html><title>Just a moment...</title>challenge-platform</html>"):
        pages = {"https://careers.acme.com/robots.txt": 404, "https://careers.acme.com/a": page,
                 "https://careers.acme.com/b": PHENOM}
        r, opener, p = run(pages, ["https://careers.acme.com/a", "https://careers.acme.com/b"])
        assert [u for u, _ in opener.asked] == ["https://careers.acme.com/robots.txt", "https://careers.acme.com/a"]
        assert "careers.acme.com" in p.stopped and r["status"] == "none"


def test_other_site_links_never_count_and_block_proven():
    body = PHENOM + ' https://acme.wd5.myworkdayjobs.com/Campus/job/NY/Intern_R-9 '
    r, _, _ = run({"https://careers.acme.com/robots.txt": 404, "https://careers.acme.com/x": body}, ["https://careers.acme.com/x"])
    assert r["status"] == "partial" and r["mirror"] is None and r["other_site_links"]


def test_matching_ids_that_are_not_known_yet_are_only_partial():
    r, _, _ = run({"https://careers.acme.com/robots.txt": 404, "https://careers.acme.com/x": PHENOM},
                  ["https://careers.acme.com/x"], known=set())
    assert r["status"] == "partial" and r["matched_ids"] and r["mirror"] is None


def test_requisition_only_pages_are_reported_but_never_proposed():
    pages = {"https://careers.acme.com/robots.txt": "User-agent: *\nAllow: /\nSitemap: https://careers.acme.com/sitemap.xml\n",
             "https://careers.acme.com/": '<a href="/job/treasury-analyst-101">x</a>',
             "https://careers.acme.com/job/treasury-analyst-101": "Treasury Analyst Req ID R-1010",
             "https://careers.acme.com/sitemap.xml": '<?xml version="1.0"?><urlset><url><loc>https://careers.acme.com/job/risk-202</loc></url></urlset>',
             "https://careers.acme.com/job/risk-202": "Risk Analyst R-2020"}
    r, _, _ = run(pages, ["https://careers.acme.com/"])
    assert r["method"] == "req_id" and r["status"] == "partial" and r["mirror"] is None
    assert r["req_only"]["R-1010"] == {"page": "https://careers.acme.com/job/treasury-analyst-101", "known": 1,
                                       "id": "/job/New-York-NY/Treasury-Analyst_R-1010"}
    assert r["req_only"]["R-2020"]["known"] == 2 and r["req_only"]["R-2020"]["id"] is None  # R-2020 and its -1 repost: ambiguous
    assert r["sitemap_jobs"] == 1


def test_known_ids_come_from_state_and_queue():
    state = {"Acme": {"/job/A/B_R-1": {}}}
    queue = [{"id": "Acme:/job/A/C_R-2", "company": "Acme"}, {"id": "Other:/job/A/D_R-3", "company": "Other"},
             {"id": "Acme:12345", "company": "Acme"}]
    assert set(pcd.known_ids("Acme", state, queue)) == {"/job/A/B_R-1", "/job/A/C_R-2"}


def test_main_writes_results_and_proposals(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text(json.dumps({"companies": [C, dict(C, name="Done", mirror={"ats": "phenom"})]}))
    (tmp_path / "state.json").write_text(json.dumps({"Acme": {k: {} for k in KNOWN}}))
    (tmp_path / "queue.json").write_text("[]")
    monkeypatch.setattr(pcd.js, "HOME", tmp_path)
    monkeypatch.setattr(pcd, "START", {"Acme": ["https://careers.acme.com/us/en/search-results"]})
    opener = FakeOpener({"https://careers.acme.com/robots.txt": 404, "https://careers.acme.com/us/en/search-results": PHENOM})
    monkeypatch.setattr(pcd.urllib.request, "build_opener", lambda *a: opener)
    out, prop = tmp_path / "out.json", tmp_path / "prop.json"
    pcd.main(["--no-guess", "--gap", "0", "--out", str(out), "--proposals", str(prop)])
    rows = json.loads(out.read_text())
    assert [r["name"] for r in rows] == ["Acme"]  # an already mirrored company is skipped
    assert json.loads(prop.read_text()) == {"Acme": {"ats": "phenom", "host": "careers.acme.com", "path": "/us/en/search-results"}}


def test_career_req_map_is_used_when_it_knows_the_employer(monkeypatch):
    class FakeMap:
        REQ_FORMATS = {"Acme": r"R-\d{4}"}

        @staticmethod
        def req_from_url(name, url):
            return "R-1010" if url.endswith("/jobs/r-1010/") else None

        @staticmethod
        def req_from_text(name, text):
            return None

        @staticmethod
        def build_index(ids):
            return {"R-1010": ["/job/New-York-NY/Treasury-Analyst_R-1010"]}

        @staticmethod
        def resolve(name, req, index):
            paths = index.get(req, [])
            return paths[0] if len(paths) == 1 else None

    pages = {"https://careers.acme.com/robots.txt": 404, "https://careers.acme.com/en/jobs/r-1010/": "no labels here"}
    opener = FakeOpener(pages)
    monkeypatch.setattr(pcd, "crm", FakeMap)
    r = pcd.probe_company(pcd.Probe(gap=0, opener=opener), C, ["https://careers.acme.com/en/jobs/r-1010/"], KNOWN, 12)
    assert r["method"] == "req_id" and r["mirror"] is None
    assert r["req_only"]["R-1010"]["id"] == "/job/New-York-NY/Treasury-Analyst_R-1010"
