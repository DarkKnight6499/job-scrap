import identity_lib
import job_scout as js

BOARD = "https://secure7.saashr.com/ta/6204190.careers"
OLD = BOARD + "?ShowJob=654806720&ein_id="
NEW = BOARD + "?ShowJob=654806720"


def read(monkeypatch, board):
    row = {"id": 654806720, "job_title": "Risk Manager"}
    monkeypatch.setattr(js, "http", lambda url, **kw: {"job_requisitions": [row], "_paging": {"total": 1}})
    return js.ukg_ready({"board": board})[0][0]["url"]


def test_link_drops_an_empty_ein_id(monkeypatch):
    assert read(monkeypatch, BOARD) == NEW
    assert read(monkeypatch, BOARD + "?ein_id=118955345") == NEW + "&ein_id=118955345"


def test_old_and_new_links_are_one_job_and_queued_rows_are_rewritten():
    assert identity_lib.normalize_link(OLD) == identity_lib.normalize_link(NEW)
    assert identity_lib.normalize_link(NEW + "&ein_id=1") != identity_lib.normalize_link(NEW)
    queue = [{"id": "Bank:654806720", "company": "Bank", "link": OLD}]
    js._update_liveness("Bank", [{"id": "654806720", "url": NEW}], True, queue, {"closed": 0, "reopened": 0}, {"ats": "ukg_ready"})
    assert queue[0]["link"] == NEW
