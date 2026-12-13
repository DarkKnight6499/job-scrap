import job_scout
import validate_config as vc

PAGE = """<html><nav><a href="/about">About</a><a href="/careers/openings">View all openings</a></nav>
<h2>Our culture</h2><h3>Quantitative Risk Analyst</h3><p>We are hiring.</p>
<a href="/careers/jobs/123">Senior Market Risk Associate</a><a href="/team">Our team</a>
<a href="/files/treasury-analyst.pdf">Treasury Analyst - Job Description</a>
<footer><a href="/privacy">Privacy policy</a><h4>Contact Us Today</h4></footer></html>"""
OPENINGS = """<script type="application/ld+json">{"@type": "JobPosting", "title": "Model Validation Analyst",
"url": "https://acme.com/careers/jobs/9", "jobLocation": {"address": {"addressLocality": "New York", "addressRegion": "NY"}}}
</script><a href="https://acme.com/careers/jobs/123">Senior Market Risk Associate</a>"""


def fake_http(pages, fail=()):
    def http(url, raw=False, **kw):
        if url in fail:
            raise OSError("down")
        return pages[url].encode()
    return http


def test_reads_links_headings_jsonld_and_one_hop(monkeypatch):
    monkeypatch.setattr(job_scout, "http", fake_http({"https://acme.com/careers": PAGE,
                                                      "https://acme.com/careers/openings": OPENINGS}))
    jobs, complete = job_scout.careers_page({"pages": ["https://acme.com/careers"], "location": "New York, NY"})
    titles = {j["title"]: j for j in jobs}
    assert complete
    assert {"Quantitative Risk Analyst", "Senior Market Risk Associate", "Treasury Analyst - Job Description",
            "Model Validation Analyst"} <= set(titles)
    assert "Our culture" not in titles and "Our team" not in titles and "Privacy policy" not in titles and "Contact Us Today" not in titles
    assert titles["Senior Market Risk Associate"]["url"] == "https://acme.com/careers/jobs/123"
    assert titles["Quantitative Risk Analyst"]["url"] == "https://acme.com/careers"
    assert titles["Quantitative Risk Analyst"]["location"] == "New York, NY"
    assert titles["Model Validation Analyst"]["location"] == "New York, NY"
    assert len([j for j in jobs if j["title"] == "Senior Market Risk Associate"]) == 1


def test_failed_hop_marks_incomplete(monkeypatch):
    monkeypatch.setattr(job_scout, "http", fake_http({"https://acme.com/careers": PAGE},
                                                     fail={"https://acme.com/careers/openings"}))
    jobs, complete = job_scout.careers_page({"pages": ["https://acme.com/careers"]})
    assert not complete and any(j["title"] == "Quantitative Risk Analyst" for j in jobs)


def test_registered_and_validated():
    assert job_scout.FETCH["careers_page"] is job_scout.careers_page
    ok = {"companies": [{"name": "Acme", "ats": "careers_page", "pages": ["http://acme.com/careers"]}]}
    assert vc.validate(ok, []) == ([], [])
    bad = {"companies": [{"name": "Acme", "ats": "careers_page", "pages": "acme.com/careers"}]}
    assert vc.validate(bad, [])[0]
