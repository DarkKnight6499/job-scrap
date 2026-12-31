import sponsor_boards as sb


def site(**kw):
    base = {"website": "https://acme.com/", "from": "test", "root_status": 200, "names_firm": "Acme Capital", "city": "",
            "careers_url": "https://acme.com/careers", "careers_status": 200, "boards": [], "vendors": [],
            "email_apply": False, "linkedin_jobs": False, "no_openings": False, "portfolio": False, "jsonld_jobs": 0,
            "blocked": "", "redirect_host": "", "pages_read": ["https://acme.com/"]}
    base.update(kw)
    return base


def scan(*sites):
    return {"name": "Acme Capital", "filings": 4, "sites": list(sites), "checked_on": "2026-12-31"}


def test_board_on_own_careers_page_is_found():
    b = {"fields": {"ats": "greenhouse", "slug": "acme"}, "evidence": "careers page https://acme.com/careers", "dup": None,
         "jobs": 3, "sample": []}
    row = sb.classify(scan(site(boards=[b])))
    assert row["status"] == "board_found"
    assert row["board_url"] == "https://job-boards.greenhouse.io/acme"
    assert row["proof_url"] == "https://acme.com/careers"


def test_board_on_site_that_does_not_name_the_firm_is_unsure():
    b = {"fields": {"ats": "greenhouse", "slug": "acme"}, "evidence": "careers page", "dup": None, "jobs": 3}
    assert sb.classify(scan(site(names_firm="", boards=[b])))["status"] == "unsure"


def test_board_already_polled_names_the_config_entry():
    b = {"fields": {"ats": "lever", "slug": "acme"}, "evidence": "careers page", "dup": "Acme Group", "jobs": 2}
    row = sb.classify(scan(site(boards=[b])))
    assert (row["status"], row["polled_as"]) == ("already_polled", "Acme Group")


def test_page_signals_pick_email_linkedin_and_blocked():
    assert sb.classify(scan(site(email_apply=True)))["status"] == "email_only"
    assert sb.classify(scan(site(linkedin_jobs=True)))["status"] == "linkedin_only"
    assert sb.classify(scan(site(blocked="HTTP 429 at https://acme.com/", pages_read=[])))["status"] == "blocked"
    assert sb.classify(scan(site()))["status"] == "own_page"
    assert sb.classify({"name": "X", "filings": 1, "sites": []})["status"] == "not_found"


def test_fields_from_url_drops_locale_and_skips_old_dayforce():
    assert sb.fields_from_url("workday", "https://spgi.wd5.myworkdayjobs.com/en-us/SPGI_Careers")["site"] == "SPGI_Careers"
    assert sb.fields_from_url("rippling", "https://ats.rippling.com/es-ES/acme-jobs/jobs/1")["slug"] == "acme-jobs"
    assert sb.fields_from_url("dayforce", "https://www.dayforcehcm.com/CandidatePortal/en-us/acme") is None
    assert sb.fields_from_url("greenhouse", "https://job-boards.greenhouse.io/acme/jobs/123") == {"ats": "greenhouse", "slug": "acme"}


def test_merge_prefers_research_and_marks_missing_readers():
    targets = [{"name": "Acme Capital", "part": 1, "filings": 4}, {"name": "Beta Bank", "part": 2, "filings": 2}]
    research = [{"name": "Acme Capital", "status": "board_found", "ats": "trinethire", "board_url": "https://app.trinethire.com/x",
                 "proof_url": "https://acme.com/careers", "proof_note": "careers page links it"}]
    rows = sb.merge(targets, [], research, {"Beta Bank": "Beta Holdings"}, {"Beta Holdings"}, fetch_names={"greenhouse"})
    assert rows[0]["status"] == "no_reader"
    assert (rows[1]["status"], rows[1]["polled_as"]) == ("already_polled", "Beta Holdings")
    assert list(rows[0]) == list(sb.FIELDS)


def test_build_targets_orders_by_filings_and_never_repeats():
    unsupported = [{"name": "Low Co", "reason": "H-1B LCA sponsor (1 quant, risk or finance LCAs FY2024-26, X)"},
                   {"name": "High Co", "reason": "H-1B LCA sponsor (9 quant, risk or finance LCAs FY2024-26, X)"},
                   {"name": "No Count Co", "reason": "custom site"}]
    lca = [{"name": "High Co", "legal_name": "High Co LLC", "matching_lcas": 9, "worksites": ["New York, NY"]},
           {"name": "Fresh Fund", "legal_name": "Fresh Fund LP", "matching_lcas": 3, "worksites": []},
           {"name": "Fresh Fund", "legal_name": "Fresh Fund LP", "matching_lcas": 3, "worksites": []}]
    t = sb.build_targets(unsupported, [], lca, {}, [], {})
    assert [x["name"] for x in t] == ["High Co", "Low Co", "No Count Co", "Fresh Fund"]
    assert t[0]["cities"] == ["New York, NY"] and t[-1]["part"] == 2


def test_relaxed_identity_needs_word_title_finance_and_city():
    t = {"name": "Ampersand Management", "legal_names": [], "cities": ["Boston, MA"]}
    home = "<title>Ampersand Capital Partners</title><body>Growth equity investing in healthcare. Boston</body>"
    assert sb.relaxed_identity(t, "https://ampersandcapital.com/", "research", [("https://ampersandcapital.com/", home)])
    other = "<title>Ampersand Health</title><body>Clinics in Boston</body>"
    assert not sb.relaxed_identity(t, "https://ampersandhealth.com/", "research", [("https://ampersandhealth.com/", other)])
    no_city = home.replace("Boston", "Denver")
    assert not sb.relaxed_identity(t, "https://ampersandcapital.com/", "research", [("https://ampersandcapital.com/", no_city)])


def test_relaxed_identity_accepts_filing_email_domain_with_city():
    t = {"name": "Kestrel Ops", "legal_names": [], "cities": ["Austin, TX"]}
    page = "<title>Kestrel</title><body>Austin, Texas</body>"
    assert "contact email" in sb.relaxed_identity(t, "https://kestrel.io/", "links:site:lca_email", [("https://kestrel.io/", page)])


def test_upgrade_scan_lifts_unsure_only_when_it_proves_more():
    targets = [{"name": "Acme Capital", "part": 1, "filings": 4}]
    research = [{"name": "Acme Capital", "status": "unsure", "proof_note": "site does not name the firm"}]
    proven = scan(site(names_firm="'acme' in the domain", relaxed_identity="'acme' in the domain", email_apply=True))
    rows = sb.merge(targets, [], research, {}, set(), fetch_names={"greenhouse"}, upgrades=[proven])
    assert rows[0]["status"] == "email_only" and "was unsure" in rows[0]["proof_note"]
    weak = scan(site(names_firm=""))
    rows = sb.merge(targets, [], research, {}, set(), fetch_names={"greenhouse"}, upgrades=[weak])
    assert rows[0]["status"] == "unsure"


def test_final_hand_row_beats_a_scan_board():
    targets = [{"name": "Acme Capital", "part": 1, "filings": 1}]
    b = {"fields": {"ats": "neogov", "agency": "state"}, "evidence": "one click", "dup": None, "jobs": 0}
    research = [{"name": "Acme Capital", "status": "unsure", "proof_note": "board is a state portal", "final": True}]
    rows = sb.merge(targets, [scan(site(boards=[b]))], research, {}, set(), fetch_names={"neogov"})
    assert rows[0]["status"] == "unsure"
