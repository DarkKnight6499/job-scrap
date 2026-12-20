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


def test_more_ats_links_found_on_custom_pages():
    page = """<a href="https://firstbankpr.csod.com/ux/ats/careersite/3/home?c=firstbankpr">Jobs</a>
    <a href="https://needhamandco.tal.net/vx/lang-en-GB/mobile-0/appcentre-ext/brand-4/candidate/jobboard/vacancy/3/adv/">x</a>
    <iframe src="https://abcd.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/requisitions"></iframe>
    <a href="https://recruitingbypaycor.com/career/CareerHome.action?clientId=8a7883c69520a6c80195806fb5361f35">p</a>
    <a href="https://www.paycomonline.net/v4/ats/web.php/portal/2D0660F048D1577553C84DA2E7E542E0/career-page">q</a>
    <a href="https://www.appone.com/MainInfoReq.asp?R_ID=1&SearchScreenID=13278">a</a>
    https://acme.recruitee.com/o/x https://www.recruitee.com https://ats.rippling.com/acme/jobs"""
    found = r.from_page("https://example.com/careers", page)
    for c in ({"ats": "csod", "corp": "firstbankpr", "site": 3},
              {"ats": "tal", "host": "needhamandco.tal.net", "vacancies": [3]},
              {"ats": "oracle", "host": "abcd.fa.us2.oraclecloud.com", "site": "CX_1"},
              {"ats": "paycor", "client_id": "8a7883c69520a6c80195806fb5361f35"},
              {"ats": "paycom", "portal": "2d0660f048d1577553c84da2e7e542e0"},
              {"ats": "appone", "portal": "13278"},
              {"ats": "recruitee", "slug": "acme"},
              {"ats": "rippling", "slug": "acme"}):
        assert c in found
    assert {"ats": "recruitee", "slug": "www"} not in found


def test_with_links_adds_employers_without_url(tmp_path):
    links = tmp_path / "links.json"
    links.write_text('{"links": {"B": {"url": "https://b.com/", "kind": "site"}, "C": {"url": "https://c.com/careers", "kind": "careers"}}}')
    companies = [{"name": "A", "url": "https://a.com/careers"}, {"name": "B"}, {"name": "C"}, {"name": "D"}]
    assert [c["name"] for c in r.with_links(companies, False, links)] == ["A"]
    rows = r.with_links(companies, True, links)
    assert [(c["name"], c["url"]) for c in rows] == [("A", "https://a.com/careers"), ("C", "https://c.com/careers"), ("B", "https://b.com/")]


def test_home_page_steps_to_careers_page():
    pages = {
        "https://acme.com/": '<a href="/about">About</a> <a href="/careers/"> Careers </a> <a href="https://other.com/careers">Careers</a>',
        "https://acme.com/careers/": '<a href="https://boards.greenhouse.io/acmecap">Open roles</a>',
    }
    assert r.careers_links("https://acme.com/", pages["https://acme.com/"]) == ["https://acme.com/careers/"]
    cands = r.resolve({"name": "Acme", "url": "https://acme.com/"}, fetch_page=lambda u: (u, pages.get(u, "")), lookup=lambda h: "")
    assert any(c.get("slug") == "acmecap" for c, _ in cands)
