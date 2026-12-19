"""Capital One's "will consider sponsoring", relocation-assistance false offers, and the one-time recheck (2026-12-19)."""
import job_scout as js

CAP1 = ("Basic Qualifications: Bachelor's degree. Capital One will consider sponsoring a new qualified applicant for "
        "employment authorization for this position. The minimum and maximum full-time annual salaries are listed.")


def test_capital_one_offer_is_allowed():
    assert js.classify_sponsorship(CAP1, "Senior Associate, Risk")[0] == "Allowed"
    no = "At this time, Capital One will not sponsor a new applicant for employment authorization for this position."
    assert js.classify_sponsorship(no, "Senior Associate, Risk")[0] in ("OPT Only", "Blocked")


def test_non_visa_assistance_is_not_an_offer():
    for text in ("Relocation assistance is available!", "Education assistance is available through tuition reimbursement.",
                 "Training and support will be provided.", "Training and licensing support are provided."):
        assert js.classify_sponsorship(text, "Analyst")[0] == "Unclear", text
    for text in ("Visa sponsorship is available for this role.", "Immigration support is provided.", "Sponsorship is provided.",
                 "Visa sponsorship support is available.", "Sponsorship assistance is available.", "H-1B support is available."):
        assert js.classify_sponsorship(text, "Analyst")[0] == "Allowed", text


def _row(**kw):
    row = dict(id="Capital One:R1", company="Capital One", role="Senior Associate, Risk", state="new",
               sponsorship_status="Unclear", sponsorship_evidence="No sponsorship language in the description.",
               link="https://example.com/1", location="McLean, VA")
    row.update(kw)
    return row


def _jd(tmp_path, row, text):
    jd = tmp_path.parent / "docs" / "jd"
    jd.mkdir(parents=True, exist_ok=True)
    (jd / f"{js.jd_key(row['id'])}.txt").write_text(js.jd_render(row, text), encoding="utf-8")


def test_silent_rows_are_reread_from_the_saved_description_once(tmp_path, monkeypatch):
    monkeypatch.setattr(js, "HOME", tmp_path)
    a, b, c = _row(), _row(id="Capital One:R2"), _row(id="Capital One:R3", state="dismissed")
    _jd(tmp_path, a, CAP1)
    _jd(tmp_path, c, CAP1)
    q = [a, b, c]
    assert js._recheck_unclear_sponsorship(q) == 1
    assert (a["sponsorship_status"], a["state"]) == ("Allowed", "new") and a["spons_rules"] == js.SPONSORSHIP_RULES_VERSION
    assert b["sponsorship_status"] == "Unclear" and "spons_rules" not in b  # no description yet: waits for one
    assert c["sponsorship_status"] == "Unclear"
    assert js._recheck_unclear_sponsorship(q) == 0


def test_false_offers_are_withdrawn_from_their_quote(tmp_path, monkeypatch):
    monkeypatch.setattr(js, "HOME", tmp_path)
    fp = _row(id="X:1", company="Cardinal Health", sponsorship_status="Allowed",
              sponsorship_evidence="...willing to relocate to Columbus, Ohio. Relocation assistance is available! What...")
    real = _row(id="X:2", company="Anthropic", sponsorship_status="Allowed",
                sponsorship_evidence="...Visa sponsorship is available for this role...")
    tagged = _row(id="X:3", sponsorship_status="Allowed", sponsorship_evidence="[sponsorship if you sign a declaration] ...")
    q = [fp, real, tagged]
    assert js._recheck_unclear_sponsorship(q) == 1
    assert fp["sponsorship_status"] == "Unclear" and fp["sponsorship_evidence"] == "No sponsorship language in the description."
    assert real["sponsorship_status"] == "Allowed" and tagged["sponsorship_status"] == "Allowed"
