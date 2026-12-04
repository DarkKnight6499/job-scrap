"""Small Workday boards and the pinned ones are read every run, big boards in turns (run 47179251969 drew 429s on 305 of 454
reading all of them), and an off-turn board is a skip, not a failure."""
import json
import pathlib
from types import SimpleNamespace

import health
import job_scout as js

CFG = json.loads((pathlib.Path(__file__).parent / "data" / "config.json").read_text(encoding="utf-8"))
WORKDAY = [c for c in CFG["companies"] if c.get("ats") == "workday"]
OTHER = [c for c in CFG["companies"] if c.get("ats") != "workday"]


BIG = js._workday_lanes()[1] - {c["name"] for c in WORKDAY if c.get("mirror")}  # mirrored boards do not rotate
TURNS = -(-len({c["name"] for c in WORKDAY} & BIG - set(js.WORKDAY_PINNED)) // js.WORKDAY_BIG_PER_RUN)


def test_no_slot_reads_everything():
    read, skipped = js.rotation_split(CFG["companies"], None)
    assert len(read) == len(CFG["companies"]) and skipped == []


def test_every_run_reads_small_pinned_and_other_ats_boards():
    read, skipped = js.rotation_split(CFG["companies"], 7)
    names = {c["name"] for c in read}
    assert {c["name"] for c in OTHER} <= names and set(js.WORKDAY_PINNED) <= names
    assert {c["name"] for c in WORKDAY if c["name"] not in BIG} <= names
    assert all(c.get("ats") == "workday" and c["name"] in BIG for c in skipped)
    assert len({c["name"] for c in read} & BIG - set(js.WORKDAY_PINNED)) <= js.WORKDAY_BIG_PER_RUN


def test_big_boards_each_get_exactly_one_turn_per_cycle():
    seen = []
    for slot in range(40, 40 + TURNS):
        read, _ = js.rotation_split(CFG["companies"], slot)
        seen += [c["name"] for c in read if c.get("ats") == "workday" and c["name"] in BIG and c["name"] not in js.WORKDAY_PINNED]
    assert sorted(seen) == sorted({c["name"] for c in WORKDAY} & BIG - set(js.WORKDAY_PINNED))


def test_pinned_first_then_tiny_mid_big(monkeypatch):
    monkeypatch.setattr(js, "_workday_lanes", lambda: ({"Tiny"}, {"Big", "Citi"}))
    boards = [{"name": n, "ats": "workday"} for n in ("Big", "Mid", "Tiny", "PNC", "Citi")]
    order = [c["name"] for c in js._fetch_order(boards, slow=["Citi"])]
    assert set(order[:2]) == {"Citi", "PNC"} and order[2:] == ["Tiny", "Mid", "Big"]


def test_pinned_names_are_configured_workday_boards():
    assert set(js.WORKDAY_PINNED) <= {c["name"] for c in WORKDAY}


def test_slot_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("JOB_SCOUT_ROTATION_SLOT", "412")
    assert js._rotation_slot() == 412
    monkeypatch.setenv("JOB_SCOUT_ROTATION_SLOT", "")
    assert js._rotation_slot() is None


def test_shard_zero_records_off_turn_boards(monkeypatch, tmp_path):
    cfg = {"companies": [{"name": "WdA", "ats": "workday"}, {"name": "WdB", "ats": "workday"}, {"name": "Gh", "ats": "greenhouse"}]}
    monkeypatch.setattr(js, "load_json", lambda path, default=None: cfg if str(path).endswith("config.json") else default)
    monkeypatch.setattr(js, "rotation_split", lambda companies, slot: (companies[2:], companies[:2]))
    monkeypatch.setattr(js, "fetch_all", lambda mine, **kw: ({c["name"]: ([], True, None) for c in mine}, {c["name"]: 0.1 for c in mine}))
    monkeypatch.setattr(js.os, "_exit", lambda code: None)
    for i in (0, 1):
        js.cmd_fetch_shard(SimpleNamespace(fetch_shard=f"{i}/2", out=str(tmp_path / f"s{i}.json")))
    merged = js.load_fetched(tmp_path, cfg["companies"])
    assert merged["WdA"][2] == merged["WdB"][2] == js.ROTATION_SKIP_ERROR
    assert merged["Gh"][2] is None


def test_health_counts_rotation_skips_apart_from_failures():
    fetched = {"Wd": {"jobs": None, "complete": None, "err": js.ROTATION_SKIP_ERROR},
               "Bad": {"jobs": None, "complete": None, "err": "HTTP Error 429: Too Many Requests"}}
    counts = health.build_summary([], {}, fetched, now=health.datetime.now(health.timezone.utc), companies=["Wd", "Bad"])["counts"]
    assert counts["rotation_skipped"] == 1 and counts["failed_fetches"] == 1 and counts["failed_rate_limited"] == 1
