import json

import find_websites as fw


def test_site_normalises_and_drops_social():
    assert fw.site("www.Example-Bank.com/about") == "https://www.example-bank.com/"
    assert fw.site("http://abc.com") == "https://abc.com/"
    assert fw.site("https://www.linkedin.com/company/x") == ""
    assert fw.site("") == "" and fw.site("n/a") == ""


def test_fdic_rows_pages():
    pages = {0: {"meta": {"total": 3}, "data": [{"data": {"NAME": "First Bank", "NAMEHCR": "First Corp", "WEBADDR": "www.firstbank.com", "STALP": "NY"}},
                                               {"data": {"NAME": "Second Bank", "WEBADDR": "", "STALP": "NJ"}}]},
             2: {"meta": {"total": 3}, "data": [{"data": {"NAME": "Third Bank", "WEBADDR": "thirdbank.com", "STALP": "CA"}}]}}

    def fetch(url, **_):
        off = int(url.split("offset=")[1].split("&")[0])
        return json.dumps(pages[off]).encode()
    rows = fw.fdic_rows(fetch)
    assert [r["name"] for r in rows] == ["First Bank", "Second Bank", "Third Bank"]
    assert rows[0]["url"] == "https://www.firstbank.com/" and rows[0]["alt"] == "First Corp"


def test_pick_unique_state_and_ambiguous():
    a = {"url": "https://a.com/", "state": "NY", "source": "fdic", "name": "A"}
    b = {"url": "https://b.com/", "state": "TX", "source": "fdic", "name": "A"}
    assert fw.pick("A", [a, dict(a)], set())[1] == "unique"
    r, why = fw.pick("A", [a, b], {"NY"})
    assert r["url"] == "https://a.com/" and why == "worksite state"
    assert fw.pick("A", [a, b], {"FL"})[0] is None
    assert fw.pick("A", [dict(a, url="")], set())[1] == "no website"


def test_match_all_uses_legal_entities_and_wiki_fallback():
    lca = {"Acme Capital": {"legal_name": "Acme Capital Management LLC", "worksites": ["New York, NY"],
                            "entities": [{"legal_name": "Acme Capital Partners LP"}]},
           "Zeta Fin": {"worksites": []}}
    registry = [{"source": "sec_ia", "name": "ACME CAPITAL PARTNERS LP", "alt": "", "state": "NY", "url": "https://acmecap.com/"}]
    found, why = fw.match_all(["Acme Capital", "Zeta Fin"], lca, registry, {})
    assert found["Acme Capital"]["url"] == "https://acmecap.com/" and "Zeta Fin" not in found
    wiki = {"Zeta Fin": [{"source": "wikidata", "name": "Zeta Fin", "alt": "investment firm", "state": "", "url": "https://zeta.com/"}]}
    found, _ = fw.match_all(["Zeta Fin"], lca, [], wiki)
    assert found["Zeta Fin"]["source"] == "wikidata"


def test_careers_urls_finds_links_or_falls_back():
    page = '<a href="/about">About</a><a href="/join-us">Join us</a><a href="https://boards.greenhouse.io/acme">Careers</a>'
    urls = fw.careers_urls("https://acme.com/", lambda u: ("https://acme.com/", page))
    assert urls == ["https://acme.com/", "https://acme.com/join-us", "https://boards.greenhouse.io/acme"]
    assert fw.careers_urls("https://acme.com/", lambda u: (u, "")) == ["https://acme.com/", "https://acme.com/careers"]


def test_wikidata_lookup_needs_core_label_and_finance_description(monkeypatch):
    def fetch(url, **_):
        if "wbsearchentities" in url:
            return json.dumps({"search": [{"id": "Q1", "label": "Acme Capital"}, {"id": "Q2", "label": "Other"}]}).encode()
        return json.dumps({"entities": {"Q1": {"labels": {"en": {"value": "Acme Capital"}},
                                               "descriptions": {"en": {"value": "American investment firm"}},
                                               "claims": {"P856": [{"mainsnak": {"datavalue": {"value": "https://www.acme.com"}}}]}}}}).encode()
    monkeypatch.setattr(fw.time, "sleep", lambda _s: None)
    out = fw.wikidata_lookup(["Acme Capital"], fetch)
    assert out["Acme Capital"][0]["url"] == "https://www.acme.com/"


def test_fdic_rows_only_match_bank_names():
    reg = [{"source": "fdic", "name": "Ocean Bank", "alt": "", "state": "FL", "url": "https://oceanbank.com/"}]
    assert fw.match_all(["Ocean Partners"], {}, reg, {})[0] == {}
    assert fw.match_all(["Ocean Bank, N.A."], {}, reg, {})[0]["Ocean Bank, N.A."]["url"] == "https://oceanbank.com/"
