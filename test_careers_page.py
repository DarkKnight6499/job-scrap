import argparse
import json

import job_scout
import seen_state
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
    assert titles["Quantitative Risk Analyst"]["url"] == "https://acme.com/careers#quantitative-risk-analyst"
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


def test_a_commented_out_role_and_a_repeated_title_are_not_listed():
    page = ("<!-- <h3>Credit Analyst</h3> --><h4>Treasury Consultant - London</h4><h5>Job Title: Treasury Consultant</h5><p>Text</p>"
            "<h5>Job Title: Risk Consultant</h5>")
    assert [r["title"] for r in job_scout.careers_page_rows("https://acme.com/careers", page)] == [
        "Treasury Consultant - London", "Job Title: Risk Consultant"]


def test_a_heading_whose_role_page_is_linked_is_listed_once():
    page = ("<a href='/jobs/1'><h3>Risk Analyst</h3> Boston</a><h3>Credit Analyst</h3><a href='/jobs/2'>Credit Analyst</a>"
            "<h3>Treasury Analyst</h3><a href='/jobs/3'>Read more</a>")
    assert [r["url"].rpartition("/")[2] for r in job_scout.careers_page_rows("https://acme.com/careers", page)] == [
        "1", "2", "careers#treasury-analyst"]


ROLES = "https://acme.com/careers"
TWO_HEADINGS = "<h3>Treasury Analyst</h3><p>Cash.</p><h3>Treasury Risk Analyst</h3><p>Risk.</p><h3>Treasury Associate</h3>"  \
               "<a href='https://acme.com/jobs/77'>Treasury Officer</a>"


def _queued(slug, **over):
    row = dict(id=f"Acme:{ROLES}#{slug}", company="Acme", role=slug.replace("-", " ").title(), location="New York, NY", link=ROLES,
               source="job-scout", state="new", first_seen="2026-12-01", posted="2026-12-20", posted_source="exact",
               last_seen_live="2026-12-01", miss_count=0, closed_on=None, closed_reason=None, sponsorship_status="Unclear",
               sponsorship_evidence="", description_status="failed", enrich_attempts=99)
    return dict(row, **over)


def test_a_run_moves_queued_headings_to_their_own_link_and_keeps_everything_else(tmp_path, monkeypatch):
    before = [_queued("treasury-analyst", state="dismissed"), _queued("treasury-risk-analyst"),
              _queued("treasury-manager", closed_on="2026-12-19", closed_reason="gone"),
              _queued("treasury-officer", id="Acme:https://acme.com/jobs/77", link="https://acme.com/jobs/77", state="dismissed")]
    (tmp_path / "config.json").write_text(json.dumps(dict(notify={}, keywords=[], filters=dict(title_include=["treasury"]),
        companies=[dict(name="Acme", ats="careers_page", pages=[ROLES], location="New York, NY")])))
    (tmp_path / "queue.json").write_text(json.dumps(before))
    (tmp_path / "state.json").write_text(json.dumps({"Acme": [f"{ROLES}#treasury-analyst", f"{ROLES}#treasury-risk-analyst"]}))
    alerts = []
    monkeypatch.setattr(job_scout, "HOME", tmp_path)
    monkeypatch.setattr(job_scout, "http", fake_http({ROLES: TWO_HEADINGS}))
    monkeypatch.setattr(job_scout, "_reverify_recent_posted", lambda q, c: None)
    monkeypatch.setattr(job_scout, "_refresh_candidates", [])
    monkeypatch.setattr(job_scout, "_apply_refreshed_dates", lambda *a: None)
    monkeypatch.setattr(job_scout, "notify", lambda cfg, e, dry: alerts.append(e["link"]) or True)
    monkeypatch.setattr(job_scout.time, "sleep", lambda s: None)
    for _ in range(2):  # the second run finds nothing left to move
        job_scout.run(argparse.Namespace(from_fetched=None, dry_run=False, check=False))
    after = {e["id"]: e for e in json.loads((tmp_path / "queue.json").read_text())}
    assert len(after) == 5  # the four rows, plus the one new heading
    kept = ("id", "state", "first_seen", "posted", "posted_source", "closed_on", "closed_reason", "role")
    for old in before:
        assert {k: after[old["id"]][k] for k in kept} == {k: old[k] for k in kept}
        assert after[old["id"]]["link"] == (old["id"][5:] if "#" in old["id"] else old["link"])
    assert alerts == [f"{ROLES}#treasury-associate"]  # only the heading never seen before
    seen = seen_state.SeenIds(json.loads((tmp_path / "state.json").read_text())["Acme"])
    assert all(i[5:] in seen for i in after if "#" in i and "manager" not in i)
