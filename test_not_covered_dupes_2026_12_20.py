import collections
import json
from pathlib import Path

HERE = Path(__file__).parent


def test_not_covered_duplicates_removed():
    names = collections.Counter(c["name"] for c in json.loads((HERE / "data" / "unsupported.json").read_text(encoding="utf-8"))["companies"])
    for n in ("Nipun Capital", "Parallax Volatility Advisers", "J. Goldman &", "Hg (US)"):
        assert names[n] == 1
    assert "Hg" not in names
