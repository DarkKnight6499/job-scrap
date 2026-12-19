"""Workflow triggers and pushes that keep overlapping runs from wasting reads or failing on save."""
import pathlib

import pytest

yaml = pytest.importorskip("yaml")

WF = pathlib.Path(__file__).parent / ".github" / "workflows"


def _load(name):
    text = (WF / name).read_text()
    data = yaml.safe_load(text)
    return text, data[True] if True in data else data["on"], data  # PyYAML reads the bare key `on` as True


def test_job_scout_has_no_github_cron_and_the_watchdog_starts_a_missed_run():
    _, on, _ = _load("scout.yml")
    assert "schedule" not in on and "workflow_dispatch" in on
    text, _, data = _load("watchdog.yml")
    assert data["permissions"]["actions"] == "write"
    assert "gh workflow run scout.yml" in text and '-ge 75' in text


def test_watchdog_ignores_merge_only_runs():
    _, _, scout = _load("scout.yml")
    assert "inputs.local_only && 'job-scout merge only'" in scout["run-name"]
    text, _, _ = _load("watchdog.yml")
    assert 'select(.display_title != "job-scout merge only")' in text


def test_feeds_check_out_main_and_only_a_manual_run_skips_the_due_check():
    for name in ("handshake.yml", "recruiters.yml", "hirebase.yml"):
        text, on, data = _load(name)
        checkout = data["jobs"]["read"]["steps"][0]
        assert checkout["uses"].startswith("actions/checkout") and "'main'" in checkout["with"]["ref"], name
        assert '!= "workflow_run" ]; then echo "go=true"' not in text, name


def test_feed_pushes_keep_this_runs_read_on_a_clash():
    for name in ("handshake.yml", "recruiters.yml", "hirebase.yml"):
        text, _, _ = _load(name)
        assert "git pull --rebase -X theirs" in text and "git rebase --abort" in text, name
