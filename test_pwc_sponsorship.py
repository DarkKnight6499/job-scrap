"""PwC's H-1B lottery policy: listed groups stay open, every other PwC role is Blocked."""
import job_scout as js

CLAUSE = ("PwC does not intend to hire experienced or entry level job seekers who will need, now or in the future, PwC "
          "sponsorship through the H-1B lottery, except as set forth within the following policy: "
          "https://pwc.to/H-1B-Lottery-Policy.")


def test_a_role_outside_the_listed_groups_is_blocked():
    status, why = js.classify_sponsorship(CLAUSE, "Oracle Cloud Finance - Senior Associate")
    assert status == "Blocked" and why.startswith("[PwC H-1B policy]")


def test_listed_groups_are_unclear():
    for title in ("Deals Valuation - Financial Analytics & Derivatives (FAD) - Senior Associate",
                  "Risk & Reg Consulting - Financial Credit Risk, Director", "Deals Diligence Analytics Manager",
                  "Strategy& Deals Strategy - Senior Associate"):
        status, why = js.classify_sponsorship(CLAUSE, title)
        assert status == "Unclear" and why.startswith("[PwC exception group]"), title


def test_a_listed_group_role_that_says_no_sponsorship_stays_opt_only():
    text = CLAUSE + " " * 500 + "We are unable to sponsor visas for this position."
    assert js.classify_sponsorship(text, "Deals Diligence Analytics Manager")[0] == "OPT Only"


def test_a_stored_row_is_reclassified_once_and_dismissed_rows_keep_their_state():
    row = {"role": "Tax Senior Associate", "state": "opt_only", "sponsorship_status": "OPT Only",
           "sponsorship_evidence": "[now or future] ..." + CLAUSE[:200] + "..."}
    assert js.heal_pwc(row) == 1 and (row["sponsorship_status"], row["state"]) == ("Blocked", "auto_blocked")
    assert js.heal_pwc(row) == 0
    row = {"role": "Deals Diligence Analytics Manager", "state": "dismissed", "sponsorship_status": "OPT Only",
           "sponsorship_evidence": CLAUSE}
    assert js.heal_pwc(row) == 1 and (row["sponsorship_status"], row["state"]) == ("Unclear", "dismissed")


def test_other_employers_are_unchanged():
    assert js.classify_sponsorship("We will not sponsor visas now or in the future.", "Treasury Analyst")[0] == "OPT Only"
    row = {"role": "Analyst", "state": "opt_only", "sponsorship_status": "OPT Only", "sponsorship_evidence": "no sponsorship"}
    assert js.heal_pwc(row) == 0


def test_likely_cyber_risk_and_reg_teams_stay_open_with_a_confirm_tag():
    for title in ("Financial Risk Management - Risk Data Transformation Senior Associate",
                  "Regulatory Risk & Compliance - Health Industries - Revenue Excellence - Manager",
                  "Deal Data Technology & Analytics, Manager", "Privileged Access Management - Sr Associate"):
        status, why = js.classify_sponsorship(CLAUSE, title)
        assert status == "Unclear" and why.startswith("[PwC exception group, likely: confirm with the recruiter]"), title
    assert js.classify_sponsorship(CLAUSE, "Deals Diligence Analytics Manager")[1].startswith("[PwC exception group] ")


def test_a_row_blocked_by_the_older_list_is_reopened():
    row = {"role": "Financial Risk Management  - Senior Manager", "state": "auto_blocked", "sponsorship_status": "Blocked",
           "sponsorship_evidence": "[PwC H-1B policy] ..." + CLAUSE[:200] + "..."}
    assert js.heal_pwc(row) == 1 and (row["sponsorship_status"], row["state"]) == ("Unclear", "new")
    assert js.heal_pwc(row) == 0
    blocked = {"role": "Tax Senior Associate", "state": "auto_blocked", "sponsorship_status": "Blocked",
               "sponsorship_evidence": "[PwC H-1B policy] ..." + CLAUSE[:200] + "..."}
    assert js.heal_pwc(blocked) == 0
