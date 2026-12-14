import careers_watch as cw


def test_readable_needs_a_role_or_an_empty_note():
    assert cw.readable({"ok": True, "sample": ["Risk Analyst"]})
    assert cw.readable({"ok": True, "sample": [], "empty_note": True})
    assert not cw.readable({"ok": True, "sample": [], "empty_note": False})
    assert not cw.readable({"ok": False, "sample": ["Risk Analyst"]})
    assert not cw.readable({"ok": True, "sample": ["Risk Analyst"], "portfolio": True})
    assert not cw.readable({"ok": True, "sample": ["Explore Internship Opportunities", "Analyst jobs 694,057 open jobs"]})


def test_role_and_portfolio_patterns():
    assert cw.ROLE.search("Junior Financial Analyst") and cw.ROLE.search("VP, Treasury")
    assert not cw.ROLE.search("View open positions") and not cw.ROLE.search("Talent Community")
    assert cw.role_like("2026 Summer Analyst Internship Program") and not cw.role_like("Internship Program")
    assert cw.PORTFOLIO.search('<a href="https://www.getro.com">Powered by Getro</a>')
    assert not cw.PORTFOLIO.search("<p>Our portfolio managers</p>")
