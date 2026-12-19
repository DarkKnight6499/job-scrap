"""campus_probe_local.py: laptop probe of Workday campus site names (2026-12-19)."""
import io
import json
import urllib.error

import campus_probe_local as cp
import job_scout as js

ACME = {"name": "Acme Bank", "ats": "workday", "host": "acme.wd5.myworkdayjobs.com", "tenant": "acme", "site": "External"}
F = {"title_include": ["risk", "analyst"], "title_exclude": ["intern"]}


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _opener(sites):
    """Fake urlopen: sites maps a site name to its jobPostings; any other site 404s; 'CF' raises a bot check."""
    asked = []

    def opener(req, timeout=None):
        site = req.full_url.split("/wday/cxs/acme/")[1].split("/")[0]
        asked.append(site)
        if site == "CF":
            raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {"cf-mitigated": "challenge"}, None)
        if site not in sites:
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
        return _Resp(json.dumps({"total": len(sites[site]), "jobPostings": sites[site]}).encode())
    return opener, asked


def _fast(monkeypatch):
    monkeypatch.setattr(js, "_WORKDAY_GATE", js._RateGate(0))


def test_candidates_skip_the_configured_site_and_use_the_tenant():
    names = cp.site_candidates(dict(ACME, site=["External", "Campus"]))
    assert "Campus" not in names and "EarlyCareers" in names and "acme_Campus" in names and "ACMEEARLYTALENT" in names
    assert len(names) == len({n.lower() for n in names})


def test_targets_are_finance_employers_once_per_tenant():
    other = dict(ACME, name="Acme Bank Campus", site="Campus")
    shoe = dict(ACME, name="Shoe Co", host="shoe.wd1.myworkdayjobs.com", tenant="shoe")
    assert [c["name"] for c in cp.targets([ACME, other, shoe])] == ["Acme Bank"]
    assert len(cp.targets([ACME, other, shoe], everything=True)) == 2
    assert [c["name"] for c in cp.targets([ACME, shoe], names=["shoe co"])] == ["Shoe Co"]


def test_probe_finds_a_campus_site_and_remembers_it(monkeypatch):
    _fast(monkeypatch)
    jobs = [{"title": "Risk Analyst - Early Careers 2027", "locationsText": "New York, NY"},
            {"title": "Summer Intern", "locationsText": "New York, NY"}]
    opener, asked = _opener({"EarlyCareers": jobs})
    state = {}
    hits, failed, probed = cp.probe([ACME], F, state, "2026-12-19", opener=opener)
    assert failed == [] and probed == ["Acme Bank"]
    assert [(h["site"], h["total"], h["passing_count"]) for h in hits] == [("EarlyCareers", 2, 1)]
    assert state["Acme Bank"]["ok_on"] == "2026-12-19"
    n = len(asked)
    hits2, _, probed2 = cp.probe([ACME], F, state, "2026-12-20", opener=opener)  # within RETRY_DAYS: not asked again
    assert probed2 == [] and len(asked) == n and hits2[0]["site"] == "EarlyCareers"


def test_bot_check_stops_the_employer_and_retries_next_run(monkeypatch):
    _fast(monkeypatch)
    monkeypatch.setattr(cp, "SITE_NAMES", ["CF", "Campus"])
    monkeypatch.setattr(cp, "TENANT_PATTERNS", [])
    opener, asked = _opener({"Campus": [{"title": "Risk Analyst"}]})
    state = {}
    hits, failed, _ = cp.probe([ACME], F, state, "2026-12-19", opener=opener)
    assert hits == [] and failed and "bot check" in failed[0]["error"] and asked == ["CF"]
    assert "ok_on" not in state["Acme Bank"]


def test_apply_adds_only_hits_with_passing_titles(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"filters": {}, "companies": [ACME]}, indent=1) + "\n", encoding="utf-8")
    log = tmp_path / "log.json"
    hit = dict(company="Acme Bank", host=ACME["host"], tenant="acme", site="EarlyCareers", passing_count=1)
    empty = dict(hit, site="Students", passing_count=0)
    msgs = cp.apply_hits([hit, empty], cfg, log, "2026-12-19", fetch=lambda e: ([{"id": "1", "title": "Risk Analyst"}], True))
    assert msgs[0].startswith("added Acme Bank Campus") and msgs[1].startswith("skipped")
    added = json.loads(cfg.read_text(encoding="utf-8"))["companies"][-1]
    assert added == {"name": "Acme Bank Campus", "ats": "workday", "host": ACME["host"], "tenant": "acme", "site": "EarlyCareers"}


def test_report_lists_hits_and_failures(tmp_path, monkeypatch):
    monkeypatch.setattr(cp, "REPORT_JSON", tmp_path / "r.json")
    monkeypatch.setattr(cp, "REPORT_MD", tmp_path / "r.md")
    hit = dict(company="Acme Bank", site="EarlyCareers", total=3, passing_count=1, passing=["Risk Analyst"],
               url="https://acme.wd5.myworkdayjobs.com/EarlyCareers")
    cp.write_report([hit], [dict(company="Zeta", host="z", error="CF: bot check")], ["Acme Bank", "Zeta"], "2026-12-19")
    md = (tmp_path / "r.md").read_text(encoding="utf-8")
    assert "Acme Bank: site `EarlyCareers`, 3 jobs" in md and "Zeta: CF: bot check" in md


def test_progress_is_saved_after_each_employer(tmp_path, monkeypatch):
    _fast(monkeypatch)
    opener, _ = _opener({})
    path, saved = tmp_path / "state.json", []

    def save(state):
        cp.save_state(state, path)
        saved.append(sorted(json.loads(path.read_text(encoding="utf-8"))))

    cp.probe([ACME, dict(ACME, name="Beta Bank")], F, {}, "2026-12-19", opener=opener, save=save)
    assert saved == [["Acme Bank"], ["Acme Bank", "Beta Bank"]]
