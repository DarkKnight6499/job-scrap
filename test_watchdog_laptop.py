"""The watchdog warns when the laptop loop stops publishing its Workday snapshot, and the Hirebase feed does not run
without its API key."""
import pathlib

WF = pathlib.Path(__file__).parent / ".github" / "workflows"


def test_watchdog_checks_the_laptop_snapshot_branch():
    text = (WF / "watchdog.yml").read_text()
    assert "branches/workday-local" in text and '-ge 360' in text and "laptop loop stopped" in text
    assert "job-scrap/_local/workday-loop only" in text  # the loop force-checks-out whatever folder it runs in


def test_hirebase_skips_without_its_key():
    text = (WF / "hirebase.yml").read_text()
    assert "secrets.HIREBASE_API_KEY != ''" in text and 'echo "go=false"' in text
