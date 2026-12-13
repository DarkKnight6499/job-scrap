import guess_websites as g


def test_domains_from_name():
    assert g.domains("Varadero Capital, LLC") == ["https://www.varaderocapital.com/", "https://www.varadero.com/",
                                                   "https://www.varadero-capital.com/"]
    assert g.domains("The Baupost Group")[0] == "https://www.baupostgroup.com/"
    assert g.domains("Rjm & Co., LLC") == []          # too short to guess
    assert len(g.domains("Semper Capital Management, L.P.")) <= g.MAX_DOMAINS


def test_page_must_name_the_firm():
    assert g.page_names_firm("Varadero Capital", "<title>Home</title><p>Varadero Capital, L.P. invests</p>")
    assert g.page_names_firm("Semper Capital Management", "<p>Welcome to Semper Capital</p>")
    assert not g.page_names_firm("Varadero Capital", "<p>Varadero beach resort</p>")
    assert not g.page_names_firm("Varadero Capital", "<p>Varadero Capital: this domain is for sale</p>")


def test_one_word_name_needs_the_title():
    assert g.page_names_firm("Annaly", "<title>Annaly Capital Management</title><p>annaly</p>")
    assert not g.page_names_firm("Annaly", "<title>Home</title><p>annaly</p>")
    assert not g.page_names_firm("Arch", "<title>Arch</title>")   # too short to trust


def test_check_tries_aliases_and_stops_at_first_hit():
    pages = {"https://www.a.com/": "<p>nothing</p>", "https://www.b.com/": "<p>Blue Owl Capital Inc.</p>"}
    calls = []

    def fetch(u):
        calls.append(u)
        return u, pages.get(u, "")
    hit = g.check("Blue Owl", ["Blue Owl Capital Inc"], ["https://www.a.com/", "https://www.b.com/", "https://www.c.com/"],
                  fetch)
    assert hit == ("https://www.b.com/", "Blue Owl") and calls == ["https://www.a.com/", "https://www.b.com/"]


def test_candidates_skip_known_sites():
    uns = [{"name": "Known Capital"}, {"name": "Listed Capital", "url": "https://listed.com"}, {"name": "New Capital"}]
    out = g.candidates(uns, {"Known Capital"}, {"New Capital": {"legal_name": "New Capital Partners LLC"}})
    assert list(out) == ["New Capital"] and out["New Capital"]["aliases"] == ["New Capital Partners LLC"]
