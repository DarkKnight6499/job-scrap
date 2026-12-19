"""PwC's H-1B lottery policy: listed groups stay open, every other PwC role is Blocked."""
import argparse
import json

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


def test_a_row_blocked_before_its_team_was_listed_comes_back():
    row = {"role": "Financial Risk Management - Senior Manager", "state": "auto_blocked", "sponsorship_status": "Blocked",
           "sponsorship_evidence": "[PwC H-1B policy] ..." + CLAUSE[:200] + "..."}
    assert js.heal_pwc(row) == 1 and (row["sponsorship_status"], row["state"]) == ("Unclear", "new")
    assert js.heal_pwc(row) == 0


def test_a_new_posting_is_classified_when_a_run_first_queues_it(tmp_path, monkeypatch):
    jobs = [dict(id="1", title="Treasury Senior Associate", location="New York, NY", url="u1"),
            dict(id="2", title="Financial Risk Management - Senior Manager", location="New York, NY", url="u2")]
    (tmp_path / "config.json").write_text(json.dumps(dict(notify={}, filters=dict(title_include=[]), keywords=[],
                                                         companies=[dict(name="PwC", ats="fake")])))
    (tmp_path / "state.json").write_text(json.dumps({"PwC": ["0"]}))  # board seen before, so both jobs are new
    monkeypatch.setattr(js, "HOME", tmp_path)
    monkeypatch.setitem(js.FETCH, "fake", lambda c: (jobs, True))
    monkeypatch.setattr(js, "describe", lambda c, j: (CLAUSE.replace(" intend ", " intend\n"), "", ""))
    monkeypatch.setattr(js, "_reverify_recent_posted", lambda q, c: None)
    monkeypatch.setattr(js, "_refresh_candidates", [])
    monkeypatch.setattr(js, "_apply_refreshed_dates", lambda *a: None)
    monkeypatch.setattr(js, "notify", lambda *a: True)
    js.run(argparse.Namespace(from_fetched=None, dry_run=False, check=False))
    rows = {e["role"]: (e["sponsorship_status"], e["state"]) for e in json.loads((tmp_path / "queue.json").read_text())}
    assert rows == {"Treasury Senior Associate": ("Blocked", "auto_blocked"),
                    "Financial Risk Management - Senior Manager": ("Unclear", "new")}


def test_other_employers_are_unchanged():
    assert js.classify_sponsorship("We will not sponsor visas now or in the future.", "Treasury Analyst")[0] == "OPT Only"
    row = {"role": "Analyst", "state": "opt_only", "sponsorship_status": "OPT Only", "sponsorship_evidence": "no sponsorship"}
    assert js.heal_pwc(row) == 0
