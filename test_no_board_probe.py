"""Offline tests for no_board_probe.py (no network)."""
import json

import no_board_probe as nb


def test_count_per_vendor_shape():
    assert nb.count("greenhouse", json.dumps({"jobs": [1, 2]})) == 2
    assert nb.count("lever", json.dumps([1, 2, 3])) == 3
    assert nb.count("rippling", json.dumps({"items": [1], "totalItems": 1})) == 1
    assert nb.count("recruitee", json.dumps({"offers": []})) == 0
    assert nb.count("pinpoint", json.dumps({"data": [1, 2]})) == 2
    assert nb.count("teamtailor", "<?xml version='1.0'?><rss><channel><item></item><item></item></channel></rss>") == 2
    assert nb.count("teamtailor", "<html>not found</html><item>") == 0
    assert nb.count("jazzhr", '<a href="/apply/AbC123xyz/Risk-Analyst">x</a><a href="/apply/AbC123xyz/Risk-Analyst">') == 1
    assert nb.count("ashby", "") == 0 and nb.count("ashby", "<html>") == 0


def test_slug_guesses_drop_legal_suffixes_and_parens():
    assert nb.slug_guesses("IFM Investors (US) LLC") == ["ifminvestors", "ifm-investors"]
    assert nb.slug_guesses("A&B Co") == ["aandb", "a-and-b"]


def test_directory_match_and_check_label():
    rows = [("greenhouse", "arenaco", "Arena Investors"), ("lever", "quiethill", "Quiet Hill Capital Partners")]
    idx = nb.directory_index(rows)
    replies = {"https://boards-api.greenhouse.io/v1/boards/arenaco/jobs": json.dumps({"jobs": [1, 2]}),
               "https://api.lever.co/v0/postings/quiethill?mode=json": json.dumps([1])}
    hits = list(nb.directory_hits(["Arena Investors LP", "Quiet Hill Management", "Nobody Here"], idx, fetch=lambda u: replies.get(u, "")))
    by = {h["name"]: h for h in hits}
    assert by["Arena Investors LP"]["slug"] == "arenaco" and by["Arena Investors LP"]["check"] == "name match"
    assert by["Quiet Hill Management"]["check"] == "verify"  # core names match, full names do not
    assert "Nobody Here" not in by


def test_directory_skips_empty_boards():
    idx = nb.directory_index([("ashby", "deadboard", "Dead Board Capital")])
    assert list(nb.directory_hits(["Dead Board Capital"], idx, fetch=lambda u: json.dumps({"jobs": []}))) == []


def test_slug_hit_tries_extra_atss():
    def fetch(url):
        return json.dumps({"offers": [{"id": 1}]}) if url == "https://quiet-hill.recruitee.com/api/offers/" else ""
    h = nb.slug_hit("Quiet Hill LLC", fetch=fetch)
    assert (h["ats"], h["slug"], h["jobs"], h["check"]) == ("recruitee", "quiet-hill", 1, "verify")
    assert nb.slug_hit("Nothing Co", fetch=lambda u: "") is None


def test_summary_counts_unique_sponsors(tmp_path, capsys):
    a = tmp_path / "a.log"
    a.write_text("# x\nHIT | Arena | greenhouse | arenaco | jobs 2 | name match | directory (Arena)\n")
    b = tmp_path / "b.log"
    b.write_text("HIT | Arena | rippling | arena | jobs 1 | verify | slug guess\nHIT | Quiet | pinpoint | quiet | jobs 3 | verify | slug guess\n")
    nb.main(["summary", str(a), str(b)])
    out = capsys.readouterr().out
    assert out.startswith("sponsors with a board found: 2;")


def test_name_verdict_needs_the_firm_name_in_the_postings():
    body = json.dumps({"jobs": [{"content": "&lt;p&gt;Sands Capital is an active, long-term investor..."}]})
    assert nb.name_verdict("Sands Capital Management", body) == "likely"
    assert nb.name_verdict("Sands Capital Management LLC", "Join Sands Capital Management today") == "confirmed"
    assert nb.name_verdict("Spark Capital Partners", "Spark Advisors helps Medicare clients") == "no"
    assert nb.name_verdict("Oscar Management", "Oscar Health is hiring") == "no"


def test_verify_reads_the_report(tmp_path, capsys):
    rep = tmp_path / "r.txt"
    rep.write_text("sponsors with a board found: 2; by ATS: {}\n"
                   "Wolfe Research | jazzhr | wolferesearch | jobs 5 | verify | slug guess\n"
                   "Spark Capital Partners | greenhouse | sparkadvisors | jobs 9 | verify | directory (Spark Advisors)\n")
    replies = {"https://wolferesearch.applytojob.com/apply": "Wolfe Research, LLC is hiring",
               "https://boards-api.greenhouse.io/v1/boards/sparkadvisors/jobs?content=true": "Spark Advisors"}
    nb.cmd_verify(type("A", (), {"report": str(rep)}), fetch=lambda u: replies.get(u, ""))
    out = capsys.readouterr().out.splitlines()
    assert out[0] == 'verified: {"confirmed": 1, "no": 1}'
    assert out[1].startswith("CONFIRMED | Wolfe Research") and out[2].startswith("NO        | Spark Capital")
