"""EU-hosted Greenhouse boards read through the EU API, and the name guesses can be limited to some systems (2026-12-19)."""
import json

import ats_directory as ad
import job_scout as js


def test_greenhouse_eu_board_uses_the_eu_api(monkeypatch):
    seen = []

    def fake(url, **k):
        seen.append(url)
        return {"jobs": [{"id": 1, "title": "Analyst", "location": {"name": "New York"}, "absolute_url": "u",
                          "first_published": "2026-12-18T10:00:00Z"}]}

    monkeypatch.setattr(js, "http", fake)
    jobs, ok = js.greenhouse({"name": "X", "slug": "x", "region": "eu"})
    assert ok and jobs[0]["title"] == "Analyst"
    assert seen == ["https://boards-api.eu.greenhouse.io/v1/boards/x/jobs"]
    js.greenhouse({"name": "Y", "slug": "y"})
    assert seen[-1] == "https://boards-api.greenhouse.io/v1/boards/y/jobs"


def test_guess_systems_limit(tmp_path):
    out = tmp_path / "g.json"
    args = type("A", (), {"out": str(out), "systems": ["greenhouse_eu", "lever_eu"]})()
    assert ad.cmd_guess(args) == 0
    found = json.loads(out.read_text(encoding="utf-8"))
    kinds = {c["ats"] for cands in found.values() for c in cands}
    assert kinds == {"greenhouse_eu", "lever_eu"}
    assert all(c["fields"]["region"] == "eu" for cands in found.values() for c in cands)


def test_board_title_url_for_eu_boards():
    urls = []
    ad.board_title({"ats": "greenhouse", "slug": "permira", "region": "eu"}, lambda u: urls.append(u) or "<title>T</title>")
    ad.board_title({"ats": "lever", "slug": "x", "region": "eu"}, lambda u: urls.append(u) or "")
    assert urls == ["https://job-boards.eu.greenhouse.io/permira", "https://jobs.eu.lever.co/x"]
