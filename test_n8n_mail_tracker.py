"""The n8n mail flow (n8n/): the shipped workflow JSON is built from n8n/lib/mailtracker.js, and its JS tests pass."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

N8N = Path(__file__).resolve().parent / "n8n"


def test_workflow_json_is_built_from_the_library():
    r = subprocess.run([sys.executable, str(N8N / "build_workflow.py"), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_workflow_has_no_secrets_and_never_writes_main_directly():
    text = (N8N / "job_mail_tracker.json").read_text(encoding="utf-8")
    wf = json.loads(text)
    assert "credentials" not in text  # credentials are picked in n8n after import
    assert "@gmail.com" not in text
    writes = [n for n in wf["nodes"] if n["type"].endswith("httpRequest") and n["parameters"].get("method") in ("PUT", "POST")]
    assert {n["name"] for n in writes} == {"GitHub: write applied.json", "GitHub: create branch", "GitHub: write low_odds.json", "GitHub: open the PR"}
    plan = next(n for n in wf["nodes"] if n["name"] == "Plan low-odds PR")["parameters"]["jsCode"]
    assert 'base: "main"' in plan and 'head: branch' in plan  # low_odds changes go through a PR
    cfg = next(n for n in wf["nodes"] if n["name"] == "Config")
    assert {a["name"]: a["value"] for a in cfg["parameters"]["assignments"]["assignments"]}["applied_branch"] == "applied-ids"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_js_rules():
    r = subprocess.run(["node", "--test", *sorted(str(p) for p in (N8N / "tests").glob("*.test.js"))],
                       capture_output=True, text=True, cwd=N8N.parent)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
