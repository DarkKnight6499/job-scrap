"""Author: Priyanshu Kundu. A renamed company keeps its seen ids and queue rows, so nothing re-alerts."""
import job_scout
import seen_state

COMPANIES = [{"name": "New Co", "formerly": "Old Co"}]


def test_rename_moves_state_and_queue_and_is_repeatable():
    state = {"Old Co": ["2", "1"]}
    queue = [{"company": "Old Co", "id": "Old Co:1", "lineage_root": "Old Co:1"}, {"company": "Other", "id": "Other:9"}]
    for _ in range(2):
        job_scout.apply_renames(COMPANIES, state, queue)
    assert state == seen_state.migrate({"New Co": ["1", "2"]})
    assert queue[0] == {"company": "New Co", "id": "New Co:1", "lineage_root": "New Co:1"}
    assert queue[1] == {"company": "Other", "id": "Other:9"}
    assert job_scout._renamed_id("Old Co:1", {"Old Co": "New Co"}) == "New Co:1"


def test_rename_merges_packed_values_without_losing_ids():
    state = seen_state.migrate({"Old Co": ["1", "2"], "New Co": ["3"]})
    job_scout.apply_renames(COMPANIES, state, [])
    seen = seen_state.SeenIds(state["New Co"])
    assert set(state) == {"New Co"} and all(i in seen for i in ("1", "2", "3")) and "4" not in seen
