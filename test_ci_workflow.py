"""Every pull request runs the whole test suite and the config check (tests.yml)."""
import pathlib

WF = pathlib.Path(__file__).parent / ".github" / "workflows" / "tests.yml"


def test_pull_requests_run_the_whole_suite_and_the_config_check():
    text = WF.read_text()
    assert "\n  pull_request:" in text
    assert "python validate_config.py" in text
    run = [line for line in text.splitlines() if "pytest" in line and "run:" in line and "install" not in line]
    assert run == ["        run: python -m pytest -q"]  # no file list: every test_*.py is collected
