"""data/sponsor_policies.json: employer-wide sponsorship policies the postings do not repeat (EY early careers, 2026-12-19)."""
import json

import job_scout as js


def _policies(tmp_path, monkeypatch, data=None):
    monkeypatch.setattr(js, "HOME", tmp_path)
    monkeypatch.setattr(js, "_SPONSOR_POLICIES", None)
    if data is None:
        data = json.loads((js.REPO_DIR / "data" / "sponsor_policies.json").read_text(encoding="utf-8"))
    if data is not False:
        (tmp_path / "sponsor_policies.json").write_text(json.dumps(data) if isinstance(data, dict) else data)


def _ey(**kw):
    row = dict(id="EY Early Careers:1", company="EY Early Careers", state="new", sponsorship_status="Unclear",
               role="USA - Consulting - Financial Services - Quantitative Advisory Services - Staff",
               sponsorship_evidence="No sponsorship language in the description.", link="https://example.com/ey/1",
               location="New York, New York", kw_hits=[], posted="2026-12-18", first_seen="2026-12-18")
    row.update(kw)
    return row


def test_real_file_loads():
    pols = js.load_sponsor_policies(js.REPO_DIR / "data" / "sponsor_policies.json")
    ey = [p for p in pols if p["employer"] == "EY Early Careers"][0]
    assert ey["default"] == "OPT Only" and ey["source"].startswith("https://www.ey.com/")
    assert js.policy_exception_group(ey, "USA - EY-Parthenon - Corporate Finance - Quantitative Finance and Economics - Associate")


def test_board_is_in_config():
    cfg = json.loads((js.REPO_DIR / "data" / "config.json").read_text(encoding="utf-8"))
    ey = [c for c in cfg["companies"] if c["name"] == "EY Early Careers"]
    assert ey == [{"name": "EY Early Careers", "ats": "talentbrew", "host": "usearlycareers.ey.com"}]


def test_policy_decides_silent_postings(tmp_path, monkeypatch):
    _policies(tmp_path, monkeypatch)
    q = [_ey(), _ey(id="EY Early Careers:2", role="USA - EY-Parthenon - Corporate Finance - Quantitative Finance and Economics - Associate"),
         _ey(id="EY Early Careers:3", role="USA - Assurance - Audit - Staff - Winter 2027"),
         _ey(id="EY Early Careers:4", sponsorship_status="Blocked", state="auto_blocked"),
         _ey(id="EY:5", company="EY")]
    assert js._apply_sponsor_policies(q) == 3
    assert q[0]["sponsorship_status"] == "Allowed" and "Quantitative Advisory Services" in q[0]["sponsorship_evidence"]
    assert (q[1]["sponsorship_status"], q[1]["state"]) == ("Allowed", "new")
    assert (q[2]["sponsorship_status"], q[2]["state"]) == ("OPT Only", "opt_only")
    assert q[2]["sponsorship_evidence"].startswith("[EY Early Careers early careers policy")
    assert q[3]["state"] == "auto_blocked" and q[4]["sponsorship_status"] == "Unclear"
    assert js._apply_sponsor_policies(q) == 0


def test_posting_wording_wins(tmp_path, monkeypatch):
    _policies(tmp_path, monkeypatch)
    q = [_ey(sponsorship_status="OPT Only", state="opt_only", sponsorship_evidence="...will not sponsor..."),
         _ey(id="x:2", state="dismissed"), _ey(id="x:3", closed_on="2026-12-01")]
    assert js._apply_sponsor_policies(q) == 0


def test_policy_edit_moves_tagged_rows(tmp_path, monkeypatch):
    _policies(tmp_path, monkeypatch)
    q = [_ey()]
    js._apply_sponsor_policies(q)
    data = json.loads((js.REPO_DIR / "data" / "sponsor_policies.json").read_text(encoding="utf-8"))
    data["policies"][0]["exceptions"] = []
    _policies(tmp_path, monkeypatch, data)
    assert js._apply_sponsor_policies(q) == 1 and q[0]["state"] == "opt_only"


def test_missing_or_broken_file_changes_nothing(tmp_path, monkeypatch):
    for data in (False, "{not json", {"policies": [{"aliases": ["x"]}, "junk"]}):
        _policies(tmp_path, monkeypatch, data)
        assert js.sponsor_policies() == []
        q = [_ey()]
        assert js._apply_sponsor_policies(q) == 0


def test_page_shows_green_tag(tmp_path, monkeypatch):
    _policies(tmp_path, monkeypatch)
    q = [_ey(), _ey(id="EY Early Careers:2", role="USA - Assurance - Audit - Staff - Winter 2027")]
    js._apply_sponsor_policies(q)
    out = tmp_path / "q.html"
    js.write_queue_html(q, str(out))
    page = out.read_text(encoding="utf-8")
    assert page.count('class="polexc"') == 1 and "H1B group exception" in page
    assert page.count('class="optbadge"') == 1
