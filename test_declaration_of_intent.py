"""Federal Reserve postings that offer visa sponsorship to non-citizens who sign a declaration of intent (2026-12-19)."""
import job_scout as js

OFFER = ("This position requires access to confidential supervisory information and/or FOMC information, which is limited to "
         "\"Protected Individuals\" as defined in the U.S. federal immigration law. Protected Individuals include, but are not "
         "limited to, U.S. citizens, U.S. nationals, and U.S. permanent residents who either are not yet eligible to apply for "
         "naturalization or who have applied for naturalization within the requisite timeframe. Candidates who are not U.S. "
         "citizens or U.S. permanent residents may be eligible for the information access required for this position and "
         "sponsorship for a work visa, and subsequently for permanent residence, if they sign a declaration of intent to become "
         "a U.S. citizen and meet other eligibility requirements. In addition, all candidates must undergo an enhanced "
         "background check.")


def test_offer_reads_as_allowed_with_its_condition():
    status, ev = js.classify_sponsorship("Analyze credit risk. " + OFFER, "Senior Credit Risk and Reserves Analyst")
    assert status == "Allowed"
    assert ev.startswith(js.DECLARATION_TAG) and "sponsorship for a work visa" in ev


def test_a_real_refusal_elsewhere_still_wins():
    text = OFFER + " Sponsorship is not available for this role."
    assert js.classify_sponsorship(text, "Analyst - Credit Risk - Sr")[0] == "OPT Only"
    assert js.classify_sponsorship(OFFER + " You must be a U.S. citizen.", "Analyst")[0] == "Blocked"


def test_permanent_resident_only_wording_is_not_an_offer():
    text = ("Candidates who are permanent residents may be eligible for the information access required for this position "
            "if they sign a declaration of intent to become a U.S. citizen and pursue a path to citizenship.")
    assert js.classify_sponsorship(text, "Research Analyst")[0] != "Allowed"


def _row(**kw):
    row = dict(id="Federal Reserve System:R-1", company="Federal Reserve System", role="Capital Markets Examiner",
               state="opt_only", sponsorship_status="OPT Only", link="https://example.com/1", location="Dallas, TX",
               sponsorship_evidence="...on within the requisite timeframe. Candidates who are not U.S. citizens or U.S. "
                                    "permanent residents may be eligible for the information access required for this "
                                    "position and sponsorship for a work visa, and subsequently for permane...")
    row.update(kw)
    return row


def test_queued_rows_heal_from_their_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(js, "HOME", tmp_path)
    q = [_row(), _row(id="x:2", state="dismissed"), _row(id="x:3", closed_on="2026-12-01"),
         _row(id="x:4", sponsorship_evidence="...Sponsorship is not available for this role...")]
    assert js._heal_declaration_rows(q) == 1
    assert (q[0]["state"], q[0]["sponsorship_status"]) == ("new", "Allowed")
    assert q[0]["sponsorship_evidence"].startswith(js.DECLARATION_TAG)
    assert [r["state"] for r in q[1:]] == ["dismissed", "opt_only", "opt_only"]
    assert js._heal_declaration_rows(q) == 0


def test_queued_rows_prefer_the_saved_description(tmp_path, monkeypatch):
    monkeypatch.setattr(js, "HOME", tmp_path)
    row = _row()
    jd = tmp_path.parent / "docs" / "jd"
    jd.mkdir(parents=True, exist_ok=True)
    (jd / f"{js.jd_key(row['id'])}.txt").write_text(js.jd_render(row, OFFER + " Sponsorship is not available for this role."),
                                                    encoding="utf-8")
    q = [row]
    assert js._heal_declaration_rows(q) == 0 and q[0]["state"] == "opt_only"
