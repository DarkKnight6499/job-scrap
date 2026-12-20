"""Offline tests for ats_directory.py: directory parsing, field mapping, name matching and the report."""
import json

import ats_directory as ad


def test_parse_stapply_and_slug_lists():
    rows = ad.parse_stapply("paylocity", "name,slug,url\nWestamerica Bank,e5208dd8-054d-476e-a023-41cf787de93e,https://recruiting.paylocity.com/Recruiting/Jobs/All/e5208dd8-054d-476e-a023-41cf787de93e\n")
    assert rows == [("paylocity", "e5208dd8-054d-476e-a023-41cf787de93e", "Westamerica Bank",
                     "https://recruiting.paylocity.com/Recruiting/Jobs/All/e5208dd8-054d-476e-a023-41cf787de93e", "stapply")]
    assert ad.parse_slug_list("workday", "a|wd1|b\n\nc|wd5|d\n", "upstreamit") == [
        ("workday", "a|wd1|b", "", "", "upstreamit"), ("workday", "c|wd5|d", "", "", "upstreamit")]
    assert ad.parse_rda_paylocity(json.dumps([{"guid": "g1", "name": "X"}, {"name": "no guid"}])) == [("paylocity", "g1", "X", "", "rda")]


def test_to_fields_maps_each_ats_to_the_scout_adapter():
    assert ad.to_fields("greenhouse", "kiavi", "") == {"ats": "greenhouse", "slug": "kiavi"}
    assert ad.to_fields("jazzhr", "acme", "https://acme.applytojob.com") == {"ats": "jazzhr", "host": "acme.applytojob.com"}
    assert ad.to_fields("workday", "gunvor|wd3|gunvor", "") == {"ats": "workday", "host": "gunvor.wd3.myworkdayjobs.com", "tenant": "gunvor", "site": "gunvor"}
    assert ad.to_fields("workday", "23andme/23", "https://23andme.wd5.myworkdayjobs.com/23") == {
        "ats": "workday", "host": "23andme.wd5.myworkdayjobs.com", "tenant": "23andme", "site": "23"}
    assert ad.to_fields("icims", "nisa", "") == {"ats": "icims", "hosts": ["careers-nisa.icims.com"]}
    guid = "e5208dd8-054d-476e-a023-41cf787de93e"
    assert ad.to_fields("paylocity", guid, "")["board"].endswith(guid)
    assert ad.to_fields("adp", "1a779e2a-f32e-424e-a59e-acd1347a0bdf/19000101_000001", "") == {
        "ats": "adp_wfn", "cid": "1a779e2a-f32e-424e-a59e-acd1347a0bdf", "ccId": "19000101_000001"}
    assert ad.to_fields("dayforce", "planetfg/CANDIDATEPORTAL", "") == {"ats": "dayforce", "namespace": "planetfg", "board": "CANDIDATEPORTAL"}
    assert ad.to_fields("oracle", "eozs/cx_21", "https://eozs.fa.us6.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_21") == {
        "ats": "oracle", "host": "eozs.fa.us6.oraclecloud.com", "site": "CX_21"}
    assert ad.to_fields("taleo", "x", "https://phh.tbe.taleo.net/phh02/ats/careers/v2/searchResults?org=IMRF&cws=37") == {
        "ats": "taleo_cws", "host": "phh.tbe.taleo.net", "path": "phh02", "org": "IMRF", "cws": "37"}
    assert ad.to_fields("applicantpro", "hcu", "https://hcu.applicantpro.com/jobs/") == {"ats": "isolvedhire", "host": "hcu.applicantpro.com"}
    assert ad.to_fields("cornerstone", "germanamerican", "https://germanamerican.csod.com/ux/ats/careersite/1/home?c=germanamerican") == {
        "ats": "csod", "corp": "germanamerican"}
    assert ad.to_fields("ukg", "x", "https://recruiting.ultipro.com/NEP1001NEPC/JobBoard/9b5186b6-746b-4f1c-9a3b-1234567890ab/") == {
        "ats": "ukg", "board": "https://recruiting.ultipro.com/NEP1001NEPC/JobBoard/9b5186b6-746b-4f1c-9a3b-1234567890ab"}
    assert ad.to_fields("manatal", "x", "https://www.careers-page.com/x") is None
    assert ad.to_fields("paycom", "x", "https://www.paycomonline.net/v4/ats/web.php/portal/38CBF00EC5A30DD0F5859FC6251BFD31/career-page") == {
        "ats": "paycom", "portal": "38cbf00ec5a30dd0f5859fc6251bfd31"}
    assert ad.to_fields("paycom", "x", "https://x.example") is None
    assert ad.to_fields("recruitee", "junto", "https://junto.recruitee.com") == {"ats": "recruitee", "slug": "junto"}
    assert ad.to_fields("recruitee", "x", "https://careers.acme.com") == {"ats": "recruitee", "slug": "careers.acme.com"}
    assert ad.to_fields("hiringthing", "x", "https://the-first-security-bank.prismhr-hire.com") == {
        "ats": "hiringthing", "host": "the-first-security-bank.prismhr-hire.com"}
    assert ad.to_fields("hiringthing", "halo-llc", "") == {"ats": "hiringthing", "host": "halo-llc.hiringthing.com"}
    assert ad.to_fields("recruiterbox", "x", "https://sunrisefutures.hire.trakstar.com") == {"ats": "trakstar", "slug": "sunrisefutures"}
    assert ad.to_fields("recruiterbox", "x", "https://georgiatech.recruiterbox.com") == {"ats": "trakstar", "slug": "georgiatech"}


def test_match_ranks_exact_name_over_core_and_slug():
    rows = [("paylocity", "e5208dd8-054d-476e-a023-41cf787de93e", "Westamerica Bank, N.A.", "", "stapply"),
            ("bamboohr", "westamerica", "", "", "rda"),
            ("lever", "westamericafoods", "Westamerica Foods", "", "stapply")]
    cands = ad.match("Westamerica Bank", ad.build_index(rows))
    assert [c["check"] for c in cands][0] == "name"
    assert cands[0]["fields"]["ats"] == "paylocity"
    assert all(c["directory_name"] != "Westamerica Foods" or c["check"] != "name" for c in cands)


def test_match_skips_boards_already_polled_and_short_keys():
    rows = [("greenhouse", "kiavi", "Kiavi", "", "stapply"), ("greenhouse", "abc", "ABC", "", "stapply")]
    idx = ad.build_index(rows)
    covered = {json.dumps({"ats": "greenhouse", "slug": "kiavi"}, sort_keys=True)}
    assert ad.match("Kiavi", idx, covered) == []
    assert ad.match("ABC", idx) == []  # core name under MIN_CORE matches too much


def test_prove_one_uses_the_scout_fetcher_and_reports_needs_adapter():
    cand = {"check": "name", "ats": "greenhouse", "fields": {"ats": "greenhouse", "slug": "kiavi"}}
    fetchers = {"greenhouse": lambda c: ([{"title": "Credit Risk Analyst", "location": "San Francisco, CA"}], True)}
    r = ad.prove_one("Kiavi", cand, fetchers)
    assert r["status"] == "proven" and r["jobs"] == 1 and "Credit Risk Analyst" in r["sample"][0]
    assert ad.prove_one("X", {"check": "name", "ats": "paycom", "fields": None}, fetchers)["status"] == "needs adapter"

    def boom(c):
        raise TimeoutError
    assert ad.prove_one("Kiavi", cand, {"greenhouse": boom})["status"].startswith("fetch failed")


def test_report_keeps_the_strongest_proven_row(tmp_path, capsys):
    log = tmp_path / "p.log"
    rows = [{"name": "A", "check": "core", "ats": "lever", "fields": {"ats": "lever", "slug": "a"}, "directory_name": "A Co",
             "source": "stapply", "status": "proven", "jobs": 9, "sample": []},
            {"name": "A", "check": "name", "ats": "greenhouse", "fields": {"ats": "greenhouse", "slug": "a"}, "directory_name": "A",
             "source": "stapply", "status": "proven", "jobs": 1, "sample": []},
            {"name": "B", "check": "name", "ats": "paycom", "fields": None, "directory_name": "B", "source": "stapply",
             "status": "needs adapter", "jobs": None, "sample": []}]
    log.write_text("\n".join("ROW\t" + json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    ad.cmd_report(type("A", (), {"logs": [str(log)]}))
    out = capsys.readouterr().out
    assert out.startswith("employers with a proven board: 1")
    assert '"paycom": 1' in out
    best = [json.loads(ln[5:]) for ln in out.splitlines() if ln.startswith("BEST\t")]
    assert best[0]["ats"] == "greenhouse"


def test_apply_adds_vetted_rows_and_drops_covered_ones(tmp_path, monkeypatch, capsys):
    import add_board
    cfg = {"companies": [{"name": "Jackson", "ats": "workday", "host": "j.wd1.myworkdayjobs.com", "tenant": "j", "site": "J_Careers",
                          "search": ["risk"]},
                         {"name": "Vista", "ats": "icims", "hosts": ["careers-vista.icims.com", "careers2-vista.icims.com"]}]}
    (tmp_path / "config.json").write_text(json.dumps(cfg, indent=1) + "\n", encoding="utf-8")
    unsup = {"note": "n", "companies": [{"name": n, "reason": "r"} for n in ("Jackson Financial", "Vista Mgmt", "Kiavi", "Other")]}
    (tmp_path / "unsupported.json").write_text(json.dumps(unsup, indent=1) + "\n", encoding="utf-8")
    monkeypatch.setattr(ad, "CONFIG", tmp_path / "config.json")
    monkeypatch.setattr(ad, "UNSUPPORTED", tmp_path / "unsupported.json")
    monkeypatch.setattr(add_board, "LOG_FILE", tmp_path / "log.json")
    best = [{"name": "Jackson Financial", "check": "core", "ats": "workday", "jobs": 3, "source": "s", "directory_name": "Jackson",
             "fields": {"ats": "workday", "host": "j.wd1.myworkdayjobs.com", "tenant": "j", "site": "j_careers"}},
            {"name": "Vista Mgmt", "check": "core", "ats": "icims", "jobs": 3, "source": "s", "directory_name": "Vista",
             "fields": {"ats": "icims", "hosts": ["careers-vista.icims.com"]}},
            {"name": "Kiavi", "check": "name", "ats": "greenhouse", "jobs": 4, "source": "s", "directory_name": "Kiavi",
             "fields": {"ats": "greenhouse", "slug": "kiavi"}},
            {"name": "Other", "check": "slug", "ats": "lever", "jobs": 2, "source": "s", "directory_name": "x",
             "fields": {"ats": "lever", "slug": "x"}}]
    (tmp_path / "r.txt").write_text("".join("BEST\t" + json.dumps(b) + "\n" for b in best), encoding="utf-8")
    (tmp_path / "only.txt").write_text("# vetted\nJackson Financial\nVista Mgmt\nKiavi\n", encoding="utf-8")
    a = type("A", (), {"report": str(tmp_path / "r.txt"), "min": "name", "only": None, "only_file": str(tmp_path / "only.txt"),
                       "from_report": True, "dry_run": False})
    ad.cmd_apply(a)
    names = [c["name"] for c in json.loads((tmp_path / "config.json").read_text())["companies"]]
    assert names == ["Jackson", "Vista", "Kiavi"]  # case-only and shared-host twins are not added again
    left = [c["name"] for c in json.loads((tmp_path / "unsupported.json").read_text())["companies"]]
    assert left == ["Other"]  # not on the vetted list, so it stays Not covered
    assert "added 1, already polled 2" in capsys.readouterr().out


def test_domain_guesses_use_the_website_stem():
    assert ad.domain_slug("https://www.klimllc.com/") == "klimllc"
    assert ad.domain_slug("https://acmecapital.com/x") == "acmecapital"
    assert ad.domain_slug("https://wedbush.atsondemand.com/") == ""
    assert ad.domain_slug("https://pennington.addepar.com/") == ""
    assert ad.domain_slug("https://abc.com/") == ""
    links = {"Kennedy Lewis Management": {"url": "https://www.klimllc.com/"}, "Acme Capital": {"url": "https://acmecapital.com/"}}
    found = ad.domain_guesses(["Kennedy Lewis Management", "Acme Capital"], links, set())
    assert "Acme Capital" not in found  # its name already gives that slug
    assert {"ats": "greenhouse", "slug": "klimllc"} in [c["fields"] for c in found["Kennedy Lewis Management"]]
