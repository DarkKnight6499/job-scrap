import json
from pathlib import Path

import ats_directory

HERE = Path(__file__).parent


def _cfg():
    return json.loads((HERE / "data" / "config.json").read_text())


def test_webbank_polled_on_adp():
    rows = [c for c in _cfg()["companies"] if c["name"] == "WebBank"]
    assert rows == [{"name": "WebBank", "ats": "adp_rm", "domain": "webbankcareers"}]


def test_webbank_off_not_covered():
    names = {e["name"] for e in json.loads((HERE / "data" / "unsupported.json").read_text())["companies"]}
    assert "WebBank" not in names


def test_adp_guess_systems():
    for system, suffix in (("adp_rm_external", "external"), ("adp_rm_careers", "careers"),
                           ("adp_rm_externalcareers", "externalcareers")):
        assert ats_directory.GUESS_ATS[system]("web-bank") == {"ats": "adp_rm", "domain": "webbank" + suffix}
