import scan_not_covered as s


def test_embed_boards_reads_script_addresses_and_skips_generic_names():
    page = ('<script src="https://boards.greenhouse.io/embed/job_board/js?for=acmecap"></script>'
            "fetch('https://api.lever.co/v0/postings/acme?mode=json') https://apply.clearcompany.com/js/x.js "
            "https://www.careers.hibob.com/")
    assert s.embed_boards(page) == [{"ats": "greenhouse", "slug": "acmecap"}, {"ats": "lever", "slug": "acme"}]


def test_vendors_names_systems_without_a_reader():
    assert s.vendors('<a href="https://jobs.gusto.com/boards/acme">Open roles</a>') == ["gusto"]
    assert s.vendors("<p>We are not hiring</p>") == []


def test_candidates_adds_embeds_from_pages_read():
    page = '<script src="https://boards.greenhouse.io/embed/job_board/js?for=acmecap"></script>'
    boards, found, pages = s.candidates({"name": "Acme", "url": "https://acme.com/careers"},
                                        fetch_page=lambda u: (u, page), lookup=lambda h: "")
    assert {"ats": "greenhouse", "slug": "acmecap"} in [f for f, _ in boards]
    assert found == [] and pages


def test_polled_as_needs_the_same_board():
    polled = [{"name": "Other", "ats": "greenhouse", "slug": "AcmeCap"}]
    assert s.polled_as({"ats": "greenhouse", "slug": "acmecap"}, polled) == "Other"
    assert s.polled_as({"ats": "greenhouse", "slug": "else"}, polled) is None


def test_why_not_buckets():
    base = {"boards": [], "vendors": [], "read": True, "kind": "careers"}
    assert s.why_not(base) == "custom page"
    assert s.why_not({**base, "kind": "site"}) == "no careers page found"
    assert s.why_not({**base, "read": False}) == "site unreadable (blocked or down)"
    assert s.why_not({**base, "vendors": ["gusto"]}) == "no reader: gusto"
    assert s.why_not({**base, "boards": [{"jobs": 3}]}) == "board found with jobs"
    assert s.why_not({**base, "boards": [{"jobs": 3}, {"jobs": 9}]}) == "portfolio job board (several firms)"
