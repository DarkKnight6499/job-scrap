"""Clears the scout's run-scoped state after each test, so one test's challenged hosts, failed gateways or queued
Workday refreshes never reach the next one (a leaked refresh once made a real request to a Workday site in CI)."""
import pytest

import job_scout as js


@pytest.fixture(autouse=True)
def _fresh_run_state():
    yield
    js._CHALLENGED.clear()
    js._GATEWAY_FAILED.clear()
    del js._refresh_candidates[:]
    js.TITLE_TERMS = []  # a loaded title list would override the terms a later test passes in
