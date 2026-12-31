import identity_lib
import job_scout as js

BASE = "https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?cid=c1&ccId=19000101_000001"
OLD = BASE + "&jobId=2979&lang=en_US"
NEW = BASE + "&jobId=944852&lang=en_US&reqNum=2979"
ROW = {"itemID": "9201_1", "requisitionTitle": "Treasury Analyst", "clientRequisitionID": "2979",
       "customFieldGroup": {"stringFields": [{"nameCode": {"codeValue": "ExternalJobID"}, "stringValue": "944852"}]}}


def test_link_opens_by_adp_id_and_keeps_the_old_identity(monkeypatch):
    monkeypatch.setattr(js, "http", lambda url, **kw: {"jobRequisitions": [ROW] if "$skip=0" in url else []})
    jobs, complete = js.adp_wfn({"cid": "c1"})
    assert complete and jobs[0]["url"] == NEW
    assert identity_lib.normalize_link(NEW) == identity_lib.normalize_link(OLD)
    assert identity_lib.normalize_link(NEW) != identity_lib.normalize_link(OLD.replace("2979", "2980"))


def test_queued_row_gets_the_working_link():
    queue = [{"id": "Bank:9201_1", "company": "Bank", "link": OLD}]
    js._update_liveness("Bank", [{"id": "9201_1", "url": NEW}], True, queue, {"closed": 0, "reopened": 0}, {"ats": "adp_wfn"})
    assert queue[0]["link"] == NEW
