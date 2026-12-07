"""Offline tests for resolve_hidden_ats.py: canned pages and DNS answers stand in for the network."""
import resolve_hidden_ats as r


def test_jobs2web_cname_is_a_successfactors_board():
    assert r.from_cname("careers.kofc.org", "190600.jobs2web.com") == {"ats": "successfactors", "host": "careers.kofc.org", "locale": "en_US"}
    assert r.from_cname("careers.example.com", "lb.ttcportals.com") is None
    assert r.from_cname("careers.example.com", "") is None


def test_phenom_cname_needs_a_person():
    c = r.from_cname("careers.example.com", "example.phenompeople.com")
    assert c["ats"] == "phenom" and "manual" in c


def test_page_links_the_older_regexes_missed():
    page = ('<a href="https://secure6.saashr.com/ta/6081304.careers?CareersSearch=&lang=EN">Search All Jobs</a>'
            '<a href="https://www.governmentjobs.com/careers/pabureau?keywords=Health">Health</a>'
            '<a href="https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?cid=009d7dae-06f5-4976-bb97-c97601e32efe&ccId=1">Jobs</a>'
            '<a href="https://jobs.dayforcehcm.com/en-US/ibgllc/CANDIDATEPORTAL">Jobs</a>')
    got = r.from_page("https://www.example.org/careers", page)
    assert {"ats": "ukg_ready", "board": "https://secure6.saashr.com/ta/6081304.careers?CareersSearch=&lang=en-US"} in got
    assert {"ats": "neogov", "agency": "pabureau"} in got
    assert {"ats": "adp_wfn", "cid": "009d7dae-06f5-4976-bb97-c97601e32efe"} in got
    assert {"ats": "dayforce", "namespace": "ibgllc", "board": "CANDIDATEPORTAL"} in got


def test_career_site_builder_page_is_its_own_host():
    page = '<img src="https://rmkcdn.successfactors.com/d87d9265/logo.png">'
    assert r.from_page("https://careers.odysseygroup.com/", page) == [{"ats": "successfactors", "host": "careers.odysseygroup.com", "locale": "en_US"}]


def test_openings_links_follow_buttons_not_navigation():
    page = ('<a href="/about">About us</a><a href="/careers/benefits">Benefits</a>'
            '<a href="https://jobs.example.com/search">View <b>Open Positions</b></a><a href="current.html">Current Openings</a>')
    assert r.openings_links("https://www.example.com/careers/", page) == ["https://jobs.example.com/search", "https://www.example.com/careers/current.html"]


def test_resolve_combines_dns_page_and_one_click():
    pages = {"https://www.bank.com/careers": '<a href="https://www.bank.com/careers/openings">See all jobs</a>',
             "https://www.bank.com/careers/openings": '<iframe src="https://boards.greenhouse.io/embed/job_board?for=bankco"></iframe>'}
    dns = {"careers.bank.com": "123.jobs2web.com"}
    got = r.resolve({"name": "Bank", "url": "https://www.bank.com/careers"}, fetch_page=lambda u: (u, pages.get(u, "")), lookup=dns.get)
    fields = [c for c, _ in got]
    assert {"ats": "successfactors", "host": "careers.bank.com", "locale": "en_US"} in fields
    assert {"ats": "greenhouse", "slug": "bankco"} in fields


def test_prove_uses_the_scout_fetcher_and_skips_manual():
    fetch = {"neogov": lambda c: ([{"title": "Investment Analyst"}], True), "bamboohr": lambda c: (_ for _ in ()).throw(ValueError())}
    assert r.prove("PA", {"ats": "neogov", "agency": "pabureau"}, fetch) == (1, ["Investment Analyst"])
    assert r.prove("X", {"ats": "bamboohr", "slug": "x"}, fetch) == (0, "fetch failed: ValueError")
    assert r.prove("Y", {"ats": "phenom", "host": "h", "manual": "read it"}, fetch) == (None, "read it")
