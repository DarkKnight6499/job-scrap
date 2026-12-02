"""The shard fetch budget must end before the fetch job's own time limit, or GitHub kills the job and cancels the run,
and a long run must queue the next scheduled one rather than overlap it."""
import pathlib
import re

import job_scout

WORKFLOW = pathlib.Path(__file__).parent / ".github" / "workflows" / "scout.yml"


def _fetch_timeout_minutes():
    text = WORKFLOW.read_text()
    block = text.split("\n  fetch:\n", 1)[1].split("\n  scout:\n", 1)[0]
    return int(re.search(r"timeout-minutes:\s*(\d+)", block).group(1))


def test_budget_leaves_margin_under_fetch_job_limit():
    margin = _fetch_timeout_minutes() * 60 - job_scout.SHARD_BUDGET_SECONDS
    assert margin >= 180, margin  # checkout, setup-python and the artifact upload need a few minutes


def test_budget_is_longer_than_the_old_twelve_minutes():
    assert job_scout.SHARD_BUDGET_SECONDS >= 1800


def test_runs_queue_instead_of_overlapping():
    text = WORKFLOW.read_text()
    top = text.split("\njobs:\n", 1)[0]
    assert re.search(r"concurrency:\s*\n\s*group:\s*job-scout-run\s*\n\s*cancel-in-progress:\s*false", top)
