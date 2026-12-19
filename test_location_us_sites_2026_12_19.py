"""Dublin, Ohio from a blank-location Workday link, and Baltimore beside Canadian sites, are US roles."""
import job_scout as js

F = {"title_include": [], "title_exclude": [], "locations_include": [], "locations_exclude": ["canada", "montreal", "ireland"]}


def _ok(location, link=""):
    return js.matches({"title": "Financial Analyst", "location": location, "link": link}, F)


def test_dublin_ohio_from_the_link_slug_passes():
    assert _ok("", "https://x.wd1.myworkdayjobs.com/Ext/job/OH-Dublin-Cardinal-Place/Financial-Analyst_1")
    assert _ok("Dublin, OH")


def test_dublin_ireland_still_drops():
    assert not _ok("Dublin")
    assert not _ok("", "https://x.wd1.myworkdayjobs.com/Ext/job/Dublin-Ireland/Financial-Analyst_1")


def test_baltimore_beside_canadian_sites_passes():
    assert _ok("Ottawa; Canada- Montreal- 2351 Alfred Nobel; Baltimore")
    assert not _ok("Ottawa; Canada- Montreal- 2351 Alfred Nobel")
    assert not _ok("Baltimore, Ireland")
