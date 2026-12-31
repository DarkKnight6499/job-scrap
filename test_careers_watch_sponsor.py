import json

import careers_watch as cw


def test_candidates_lists_readable_pages_without_touching_config(tmp_path, monkeypatch):
    log = tmp_path / "watch.log"
    rows = [{"name": "Acme Capital", "url": "https://acme.com/careers", "ok": True, "sample": ["Risk Analyst"], "roles": 1,
             "matching": ["Risk Analyst"], "location": "New York, NY", "portfolio": False},
            {"name": "Script Co", "url": "https://script.co/careers", "ok": True, "sample": [], "roles": 0, "portfolio": False},
            {"name": "Fund VC", "url": "https://fundvc.com/jobs", "ok": True, "sample": ["Analyst"], "portfolio": True}]
    log.write_text("".join("WATCH\t" + json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    out = tmp_path / "cands.json"
    before = (cw.DATA / "config.json").read_text(encoding="utf-8")
    assert cw.main(["candidates", str(log), "--out", str(out)]) == 0
    got = json.loads(out.read_text(encoding="utf-8"))["candidates"]
    assert [c["entry"] for c in got] == [{"name": "Acme Capital", "ats": "careers_page", "pages": ["https://acme.com/careers"],
                                         "location": "New York, NY"}]
    assert (cw.DATA / "config.json").read_text(encoding="utf-8") == before
