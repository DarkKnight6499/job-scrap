"""IFM Investors and TheGuarantors are each read through one board, not two copies of the same openings."""
import json
import pathlib

CFG = pathlib.Path(__file__).parent / "data" / "config.json"


def test_one_board_each():
    names = {c["name"] for c in json.loads(CFG.read_text())["companies"]}
    assert "IFM Investors" in names and "IFM Investors (US)" not in names
    assert "TheGuarantors (GuarantR)" in names and "GuarantR, Inc. d/b/a TheGuarantors" not in names
