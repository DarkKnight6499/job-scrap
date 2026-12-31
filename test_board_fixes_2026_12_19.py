"""Natixis' POST moved with a 308, New York Life's Eightfold tenant refuses the old endpoint, and four dead boards
moved to Not covered."""
import io
import json
import pathlib
import urllib.error

import pytest

import job_scout as js

DATA = pathlib.Path(__file__).parent / "data"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    js.clear_challenged()
    js._EIGHTFOLD_PCSX.clear()
    monkeypatch.setattr(js.time, "sleep", lambda s: None)
    yield
    js._EIGHTFOLD_PCSX.clear()


def test_a_post_answered_with_308_is_sent_again_to_the_new_address(monkeypatch):
    seen = []

    def fake(req, timeout=None):
        seen.append((req.full_url, req.data))
        if "old.example.com" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 308, "Permanent Redirect", {"Location": "https://new.example.com/api/jobs"}, None)
        return io.BytesIO(b'{"data": {"items": []}}')
    monkeypatch.setattr(js.urllib.request, "urlopen", fake)
    assert js.post_following("https://old.example.com/api/jobs", {"size": 5}) == {"data": {"items": []}}
    assert [u for u, _ in seen] == ["https://old.example.com/api/jobs", "https://new.example.com/api/jobs"]
    assert seen[0][1] == seen[1][1] == b'{"size": 5}'


def test_bpce_reads_through_the_moved_endpoint(monkeypatch):
    def fake(req, timeout=None):
        if "recrutement.natixis.com" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 308, "Permanent Redirect", {"Location": "https://careers.natixis.com/app/wp-json/bpce/v1/search/jobs"}, None)
        return io.BytesIO(b'{"data": {"items": []}}')
    monkeypatch.setattr(js.urllib.request, "urlopen", fake)
    assert js.bpce({"name": "Natixis", "ats": "bpce", "host": "recrutement.natixis.com"}) is not None


def test_a_get_redirect_error_or_a_non_https_target_is_not_followed():
    err = urllib.error.HTTPError("https://a.com/x", 308, "x", {"Location": "http://b.com/x"}, None)
    assert js._post_redirect("https://a.com/x", b"{}", err) is None
    err = urllib.error.HTTPError("https://a.com/x", 308, "x", {"Location": "/y"}, None)
    assert js._post_redirect("https://a.com/x", None, err) is None
    assert js._post_redirect("https://a.com/x", b"{}", err) == "https://a.com/y"
    err = urllib.error.HTTPError("https://a.com/x", 301, "x", {"Location": "/y"}, None)
    assert js._post_redirect("https://a.com/x", b"{}", err) is None


def test_eightfold_falls_back_to_pcsx_when_the_old_endpoint_refuses(monkeypatch):
    calls = []

    def fake(url, **k):
        calls.append(url)
        if "/api/apply/v2/" in url:
            raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
        if "/api/pcsx/search" in url:
            return {"data": {"count": 1, "positions": [{"id": 9, "name": "Model Risk Analyst", "locations": ["New York"],
                                                         "creationTs": 1765843200, "positionUrl": "/careers/job/9"}]}}
        if "/api/pcsx/position_details" in url:
            return {"data": {"jobDescription": "<p>Validate models</p>"}}
        raise AssertionError(url)
    monkeypatch.setattr(js, "http", fake)
    c = {"name": "New York Life", "ats": "eightfold", "host": "careers.newyorklife.com", "domain": "newyorklife.com"}
    d = js._eightfold_page(c, "", 0)
    assert d["positions"][0]["id"] == 9 and js._is_pcsx(c)
    js._eightfold_page(c, "", 10)
    assert sum("/api/apply/v2/" in u for u in calls) == 1  # the host is remembered for the rest of the run
    assert js._eightfold_detail(c, "9") == "<p>Validate models</p>"


def test_eightfold_still_reports_a_403_when_pcsx_fails_too(monkeypatch):
    def fake(url, **k):
        raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
    monkeypatch.setattr(js, "http", fake)
    c = {"name": "X", "ats": "eightfold", "host": "careers.x.com", "domain": "x.com"}
    with pytest.raises(urllib.error.HTTPError) as e:
        js._eightfold_page(c, "", 0)
    assert "/api/apply/v2/" in e.value.url and not js._is_pcsx(c)


def test_dead_boards_moved_to_not_covered():
    cfg = {c["name"] for c in json.loads((DATA / "config.json").read_text(encoding="utf-8"))["companies"]}
    unsupported = {c["name"] for c in json.loads((DATA / "unsupported.json").read_text(encoding="utf-8"))["companies"]}
    assert "xAI" not in cfg and "xAI" in unsupported
    # Payabli left Ashby for Workable (linked from payabli.com)
    companies = json.loads((DATA / "config.json").read_text(encoding="utf-8"))["companies"]
    assert [c["ats"] for c in companies if c["name"] == "Payabli"] == ["workable"] and "Payabli" not in unsupported


def test_dz_bank_and_drivewealth_read_through_their_new_boards():
    # Both were moved to Not covered on 2026-12-19; the ATS directory check that day proved a SuccessFactors board
    # for DZ Bank (20 jobs) and an Ashby board for DriveWealth (29 jobs) from GitHub's runners.
    cfg = {c["name"]: c for c in json.loads((DATA / "config.json").read_text(encoding="utf-8"))["companies"]}
    unsupported = {c["name"] for c in json.loads((DATA / "unsupported.json").read_text(encoding="utf-8"))["companies"]}
    assert cfg["DZ Bank"]["ats"] == "successfactors" and cfg["DZ Bank"]["host"] == "jobs.dzbank.de"
    assert cfg["DriveWealth"]["ats"] == "ashby" and cfg["DriveWealth"]["slug"] == "drivewealth"
    assert not {"DZ Bank", "DriveWealth"} & unsupported
