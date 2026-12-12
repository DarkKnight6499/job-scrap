"""A plain "analyst" title is a candidate (Calamos Wealth Management's "Analyst"), while the 2026-12-12 excludes drop
IT support, QA, supply chain, HR-benefits and similar analyst roles, and finance analysts still pass."""
import json

import job_scout as js

F = json.load(open("data/config.json", encoding="utf-8"))["filters"]


def _ok(title):
    return js.matches({"title": title, "location": "Chicago, IL 60607, USA", "link": ""}, F)


def test_plain_analyst_passes():
    for t in ("Analyst", "Senior Analyst", "Analyst I", "Investment Operations Analyst", "Treasury Analyst",
              "Credit Analyst", "Portfolio Analyst", "Valuation Analyst", "Analyst, Wealth Management"):
        assert _ok(t), t


def test_noise_analysts_drop():
    for t in ("Tech Support Senior Analyst - Los Angeles", "Service Desk Analyst", "Help Desk Analyst",
              "Desktop Support Analyst", "Network Analyst", "SOC Analyst", "QA Analyst", "Quality Assurance Analyst",
              "Test Analyst", "Procurement Analyst", "Sourcing Analyst", "Inventory Analyst", "Logistics Analyst",
              "Merchandising Analyst", "Demand Planning Analyst", "Workforce Management Analyst", "GIS Analyst",
              "Technical Writer Senior Analyst", "Salesforce Analyst", "SAP Analyst", "ServiceNow Analyst",
              "UX Analyst", "Web Analyst", "Digital Analyst", "Benefits Analyst"):
        assert not _ok(t), t


def test_analyst_alone_does_not_lift_internship_excludes():
    assert not _ok("Spring 2027 Analyst Intern")
    assert not _ok("Summer Analyst")
