"""Roles found on job boards on 2026-12-02 that the title filters dropped, and guards that keep the old exclusions."""
import json
import pytest
import job_scout as js

FILTERS = json.load(open("data/config.json", encoding="utf-8"))["filters"]


def _job(title):
    return {"title": title, "location": "New York, NY"}


@pytest.mark.parametrize("title", [
    "Treasury and Chief Investment Office (TCIO) Liquidity Controller,  Associate",
    "Treasury and Chief Investment Office (TCIO) Liquidity Controller, Vice President",
    "Market Risk Coverage Lead - Chief Investment Office, Treasury and Corporate Risk - Vice President",
    "Wholesale Credit Risk Controllers - Chief Financial Office - Vice President",
    "Director of Credit Stress Loss Modeling",
    "Quantitative Analytics & Model Analyst Senior - Credit Loss Forecasting (CLF)",
    "2027 BNY Analyst Program - Credit and Trading - (New York, NY)",
    "SVP, Cash Collateral Reinvestment",
    "Valuation Control Group - Commodities NAM SVP",
    "Interest Rate Risk Analytics and Reporting Senior Lead Analyst - C14/SVP - GETZVILLE",
    "VP, Head of Financial Risk",
    "VP, Head of Credit Risk Portfolio Management",
    "Corporate Liquidity Specialist Vice President/Executive Director",
])
def test_gap_roles_kept(title):
    assert js.matches(_job(title), FILTERS)


@pytest.mark.parametrize("title", [
    "Chief Risk Officer",
    "Chief of Staff, Market Risk",
    "Head of Market Risk",
    "Executive Director, Market Risk",
    "Managing Director, Treasury",
    "Senior Director, Treasury",
])
def test_senior_titles_still_excluded(title):
    assert not js.matches(_job(title), FILTERS)


@pytest.mark.parametrize("title", [
    "Manager, Data Scientist - Model Risk Office",
    "Front Office Quantitative Analytics (Latin America Rates & FX) - Associate / Vice President",
    "Latin America Credit Risk Officer - Assistant Vice President",
])
def test_model_risk_scientist_and_latam_risk_kept(title):
    assert js.matches(_job(title), FILTERS)


@pytest.mark.parametrize("title", [
    "Senior Associate, Data Scientist - Consumer Credit Underwriting",
    "Treasury Sales Officer, Latin America",
    "LATAM Corporate Banking Associate",
])
def test_other_scientist_and_latam_still_excluded(title):
    assert not js.matches(_job(title), FILTERS)


def test_talentbrew_reads_cards_with_extra_attributes_and_no_locale_prefix():
    from unittest import mock
    card = ('<section data-total-pages="1"><a href="/job/mountain-view/staff-financial-risk-analyst/27595/104" data-job-id="24484" '
            'class="sr-item" data-title="x"><h2>Staff Financial Risk Analyst</h2><span class="job-location">Multiple Locations</span></a>')
    with mock.patch.object(js, "http", lambda *a, **k: {"results": card}):
        jobs, complete = js.talentbrew({"host": "jobs.intuit.com"})
    assert complete and jobs[0]["title"] == "Staff Financial Risk Analyst" and jobs[0]["url"].endswith("/27595/104")
