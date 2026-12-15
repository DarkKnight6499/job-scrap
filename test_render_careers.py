import render_careers as rc
import resolve_hidden_ats as rh


def test_targets_keeps_linked_not_covered_and_skips_job_sites():
    links = {"A": {"url": "https://a.com/careers", "kind": "careers"},
             "B": {"url": "https://www.linkedin.com/company/b/jobs", "kind": "careers"},
             "C": {"url": "https://c.com", "kind": "site"}}
    got = rc.targets([{"name": "A"}, {"name": "B"}, "C", {"name": "D"}], links)
    assert got == [("A", "https://a.com/careers", "careers"), ("C", "https://c.com", "site")]
    assert rc.targets([{"name": "A"}, "C"], links, {"C"}) == [("C", "https://c.com", "site")]


def test_careers_link_picks_first_careers_link():
    hrefs = [("/about", "About"), ("https://linkedin.com/company/x", "Careers"), ("/join-us", "Join us"), ("/careers", "")]
    assert rc.careers_link("https://x.com/", hrefs) == "https://x.com/join-us"
    assert rc.careers_link("https://x.com/", [("/about", "About")]) is None


def test_evidence_text_lets_from_page_see_requested_boards():
    reqs = ["https://x.com/logo.png", "https://boards-api.greenhouse.io/v1/boards/acmecap/jobs?content=true",
            "https://www.google-analytics.com/collect"]
    text = rc.evidence_text("<html></html>", reqs, ["https://acme.wd5.myworkdayjobs.com/en-US/External"])
    assert "logo.png" not in text and "google-analytics" not in text
    found = rh.from_page("https://acme.com/careers", text)
    assert any(c["ats"] == "workday" for c in found)


def test_evidence_text_turns_embedded_api_calls_into_boards():
    reqs = ["https://boards-api.greenhouse.io/v1/boards/acmecap/jobs?content=true",
            "https://api.lever.co/v0/postings/acmelev?mode=json"]
    found = rh.from_page("https://acme.com/careers", rc.evidence_text("", reqs, []))
    assert {"ats": "greenhouse", "slug": "acmecap"} in found
    assert {"ats": "lever", "slug": "acmelev"} in found
