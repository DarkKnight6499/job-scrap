"""Client service titles stay out unless they are valuation roles (2026-12-19)."""
import json
from pathlib import Path

import job_scout

F = json.loads((Path(__file__).resolve().parent / "data" / "config.json").read_text(encoding="utf-8"))["filters"]


def _ok(title):
    return job_scout.matches({"title": title, "location": "New York, NY"}, F)


def test_valuation_client_service_role_passes():
    assert _ok("Valuations Vice President | Dedicated Client Service")


def test_plain_client_service_roles_still_drop():
    assert not _ok("Client Service Analyst")
    assert not _ok("Operations Client Service Associate")
