import careers_watch as cw


def test_readable_needs_a_role_or_an_empty_note():
    assert cw.readable({"ok": True, "roles": 2})
    assert cw.readable({"ok": True, "roles": 0, "empty_note": True})
    assert not cw.readable({"ok": True, "roles": 0, "empty_note": False})
    assert not cw.readable({"ok": False, "roles": 3})
    assert not cw.readable({"ok": True, "roles": 9, "portfolio": True})


def test_role_and_portfolio_patterns():
    assert cw.ROLE.search("Junior Financial Analyst") and cw.ROLE.search("VP, Treasury")
    assert not cw.ROLE.search("View open positions") and not cw.ROLE.search("Talent Community")
    assert cw.PORTFOLIO.search('<a href="https://www.getro.com">Powered by Getro</a>')
    assert not cw.PORTFOLIO.search("<p>Our portfolio managers</p>")
