"""data/sponsor_policies.json: employer H-1B policies with exception groups (PwC, 2026-12-19)."""
import json

import job_scout as js

PWC_SENTENCE = ("PwC does not intend to hire experienced or entry level job seekers who will need, now or in the future, "
                "PwC sponsorship through the H-1B lottery, except as set forth within the following policy: "
                "https://pwc.to/H-1B-Lottery-Policy.")
JD = "The Opportunity As a Senior Associate you will value derivatives. Equal opportunity employer. " + PWC_SENTENCE + \
     " Learn more about how we work: https://pwc.to/how-we-work"


def _policies(tmp_path, monkeypatch, data=None):
    monkeypatch.setattr(js, "HOME", tmp_path)
    monkeypatch.setattr(js, "_SPONSOR_POLICIES", None)
    if data is None:
        data = json.loads((js.REPO_DIR / "data" / "sponsor_policies.json").read_text(encoding="utf-8"))
    if data is not False:
        (tmp_path / "sponsor_policies.json").write_text(json.dumps(data) if isinstance(data, dict) else data)


def test_real_file_loads(tmp_path, monkeypatch):
    _policies(tmp_path, monkeypatch)
    pols = js.sponsor_policies()
    assert [p["employer"] for p in pols] == ["PwC"]
    assert pols[0]["refusal"].search(PWC_SENTENCE)
    assert pols[0]["marker"] == "pwc does not intend to hire"


def test_exception_group_title_is_allowed(tmp_path, monkeypatch):
    _policies(tmp_path, monkeypatch)
    status, ev = js.classify_sponsorship(JD, "Deals Valuation - Financial Analytics & Derivatives (FAD) - Senior Associate")
    assert status == "Allowed"
    assert ev.startswith("[PwC H-1B policy exception: Advisory - Deals - Valuation - Financial Analytics and Derivatives (FAD)]")


def test_likely_group_asks_to_confirm(tmp_path, monkeypatch):
    _policies(tmp_path, monkeypatch)
    status, ev = js.classify_sponsorship(JD, "Financial Risk Management - Risk Data Transformation Senior Associate")
    assert status == "Allowed" and "confirm with the recruiter" in ev and "Cyber Risk & Reg" in ev


def test_stem_opt_condition_is_shown(tmp_path, monkeypatch):
    _policies(tmp_path, monkeypatch)
    status, ev = js.classify_sponsorship(JD, "PwC Intelligence - Data Engineer, Senior Associate")
    assert status == "Allowed" and "STEM OPT" in ev


def test_other_titles_stay_opt_only(tmp_path, monkeypatch):
    _policies(tmp_path, monkeypatch)
    status, ev = js.classify_sponsorship(JD, "Audit Senior Associate")
    assert status == "OPT Only" and "policy exception" not in ev


def test_other_refusal_in_the_posting_still_wins(tmp_path, monkeypatch):
    _policies(tmp_path, monkeypatch)
    no = JD + " Available for Work Visa Sponsorship? No. Sponsorship is not available for this role."
    assert js.classify_sponsorship(no, "Strategy& Senior Associate")[0] == "OPT Only"
    cit = JD + " Must be a U.S. citizen."
    assert js.classify_sponsorship(cit, "Strategy& Senior Associate")[0] == "Blocked"


def test_other_employers_untouched(tmp_path, monkeypatch):
    _policies(tmp_path, monkeypatch)
    text = "We will not sponsor visas for this role."
    assert js.classify_sponsorship(text, "Strategy& Senior Associate")[0] == "OPT Only"


def test_missing_or_broken_file_changes_nothing(tmp_path, monkeypatch):
    for data in (False, "{not json", {"policies": [{"employer": "X"}, {"refusal": "("}, "junk"]}):
        _policies(tmp_path, monkeypatch, data)
        assert js.sponsor_policies() == []
        assert js.classify_sponsorship(JD, "Strategy& Senior Associate")[0] == "OPT Only"


def _row(**kw):
    row = dict(id="PwC:1", company="PwC", role="Deals - Diligence Analytics Director", state="opt_only",
               sponsorship_status="OPT Only", link="https://example.com/1", location="NY-New York",
               sponsorship_evidence="[now or future] ...status protected by law. PwC does not intend to hire experienced or entry level...")
    row.update(kw)
    return row


def test_backfill_from_evidence_moves_row_to_new(tmp_path, monkeypatch):
    _policies(tmp_path, monkeypatch)
    q = [_row(), _row(id="PwC:2", role="Audit Senior Associate"), _row(id="Acme:3", company="Acme")]
    assert js._apply_sponsor_policies(q) == 1
    assert q[0]["state"] == "new" and q[0]["sponsorship_status"] == "Allowed"
    assert q[0]["sponsorship_evidence"].startswith("[PwC H-1B policy exception: Advisory - Deals - Diligence Analytics] [now or future]")
    assert q[1]["state"] == "opt_only" and q[2]["state"] == "opt_only"
    assert js._apply_sponsor_policies(q) == 0  # idempotent


def test_backfill_leaves_decided_and_closed_rows(tmp_path, monkeypatch):
    _policies(tmp_path, monkeypatch)
    q = [_row(state="dismissed"), _row(id="PwC:2", closed_on="2026-12-01"), _row(id="PwC:3", sponsorship_status="Blocked", state="new")]
    assert js._apply_sponsor_policies(q) == 0


def test_backfill_reads_saved_description(tmp_path, monkeypatch):
    _policies(tmp_path, monkeypatch)
    row = _row(sponsorship_evidence="...something else...")
    jd = tmp_path.parent / "docs" / "jd"
    jd.mkdir(parents=True, exist_ok=True)
    (jd / f"{js.jd_key(row['id'])}.txt").write_text(js.jd_render(row, JD), encoding="utf-8")
    q = [row]
    assert js._apply_sponsor_policies(q) == 1 and q[0]["state"] == "new"


def test_backfill_reverts_when_policy_drops_the_group(tmp_path, monkeypatch):
    _policies(tmp_path, monkeypatch)
    q = [_row()]
    js._apply_sponsor_policies(q)
    data = json.loads((js.REPO_DIR / "data" / "sponsor_policies.json").read_text(encoding="utf-8"))
    data["policies"][0]["exceptions"] = [x for x in data["policies"][0]["exceptions"] if "Diligence Analytics" not in x["group"]]
    _policies(tmp_path, monkeypatch, data)
    assert js._apply_sponsor_policies(q) == 1
    assert q[0]["state"] == "opt_only" and q[0]["sponsorship_status"] == "OPT Only"
    assert q[0]["sponsorship_evidence"].startswith("[now or future]")


def test_page_shows_green_tag(tmp_path, monkeypatch):
    _policies(tmp_path, monkeypatch)
    q = [_row(kw_hits=[], posted="2026-12-18", first_seen="2026-12-18"),
         _row(id="PwC:2", role="Audit Senior Associate", kw_hits=[], posted="2026-12-18", first_seen="2026-12-18")]
    js._apply_sponsor_policies(q)
    out = tmp_path / "q.html"
    js.write_queue_html(q, str(out))
    page = out.read_text(encoding="utf-8")
    assert page.count('class="polexc"') == 1 and "H1B group exception" in page
    assert page.count('class="optbadge"') == 1
