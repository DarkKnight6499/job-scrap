"""Offline tests for Tal.net boards that publish no Atom feed (Morgan Stanley campus): the fetcher reads the board's own
HTML page (board_path) for posting links and titles, then each posting page for Location, as for feed boards."""
from unittest import mock

import pytest

import job_scout as js

BOARD = """<html><body><h2>47 results match</h2>
<ul>
 <li><a href="https://ms.tal.net/vx/lang-en-GB/mobile-0/brand-2/candidate/so/pm/1/pl/1/opp/22417-2027-Quantitative-Investment-Strategies/en-GB">
   2027 Quantitative Investment Strategies Summer Associate Program (New York)</a>
   <a class="btn" href="https://ms.tal.net/vx/lang-en-GB/mobile-0/brand-2/candidate/so/pm/1/pl/1/opp/22417-2027-Quantitative-Investment-Strategies/en-GB">More</a></li>
 <li><a href="/vx/lang-en-GB/mobile-0/brand-2/candidate/so/pm/1/pl/1/opp/20751-Risk-Full-Time-Program/en-GB">2027 Risk Management Full-Time Analyst Program (New York)</a></li>
 <li><a href="/vx/lang-en-GB/mobile-0/brand-2/candidate/jobboard/vacancy/2/adv/">Campus Events</a></li>
</ul></body></html>"""

PAGE = """<html><div class="form-group"><label><span class="hform_lbl_text"  >Location</span></label>
<div class="form-control-static" role="definition">
New York
</div></div>
<div class="form-group"><label><span class="hform_lbl_text"  >Job description</span></label>
<div class="form-control-static"><p>Join the <b>risk</b> program.</p></div></div></html>"""


def test_board_page_parses_links_titles_and_count():
    found, total = js._tal_board_page(BOARD)
    assert total == 47
    assert set(found) == {"22417", "20751"}
    assert found["22417"][1] == "2027 Quantitative Investment Strategies Summer Associate Program (New York)"


def test_tal_reads_html_board_when_board_path_set():
    calls = []

    def fake_http(url, data=None, headers=None, timeout=20, raw=False):
        calls.append(url)
        assert not url.endswith("/feed")
        return (BOARD if "/jobboard/vacancy/" in url else PAGE).encode()

    with mock.patch.object(js, "http", fake_http):
        jobs, complete = js.tal(dict(host="ms.tal.net", vacancies=[1],
                                     board_path="vx/lang-en-GB/mobile-0/brand-2/candidate/jobboard/vacancy/{n}/adv/"))
    assert calls[0] == "https://ms.tal.net/vx/lang-en-GB/mobile-0/brand-2/candidate/jobboard/vacancy/1/adv/"
    by_id = {j["id"]: j for j in jobs}
    assert set(by_id) == {"22417", "20751"}
    risk = by_id["20751"]
    assert risk["url"] == "https://ms.tal.net/vx/lang-en-GB/mobile-0/brand-2/candidate/so/pm/1/pl/1/opp/20751-Risk-Full-Time-Program/en-GB"
    assert risk["location"] == "New York" and risk["posted"] == ""
    assert "Join the risk program." in risk["desc"]
    assert not complete  # the page says 47 results but only 2 links were read


def test_tal_html_board_complete_when_count_matches():
    board = BOARD.replace("47 results match", "2 results match")
    with mock.patch.object(js, "http", lambda url, **kw: (board if "/jobboard/" in url else PAGE).encode()):
        jobs, complete = js.tal(dict(host="ms.tal.net", board_path="vx/x/jobboard/vacancy/{n}/adv/"))
    assert complete and len(jobs) == 2


def _label(name, value):
    return f'<div><label><span class="hform_lbl_text"  >{name}</span></label><div class="form-control-static" role="definition">{value}</div></div>'


def _fetch(page, title="Analyst Program", **cfg):
    board = f'<h2>1 results match</h2><a href="/x/opp/1-a/en-GB">{title}</a>'
    with mock.patch.object(js, "http", lambda url, **kw: (board if "/jobboard/" in url else page).encode()):
        jobs, _ = js.tal(dict(host="a.tal.net", board_path="x/jobboard/vacancy/{n}/", **cfg))
    return jobs[0]


@pytest.mark.parametrize("label", ["City", "Country"])
def test_city_or_country_label_gives_location(label):
    assert _fetch(_label(label, "Luxembourg"))["location"] == "Luxembourg"


@pytest.mark.parametrize("label", ["Job Description", "Programme Description"])
def test_description_label_variants(label):
    assert "Join the risk program." in _fetch(_label(label, "<p>Join the risk program.</p>"))["desc"]


@pytest.mark.parametrize("title,place", [
    ("2027 Investment Banking Spring Insight - London", "London"),
    ("2027 Analyst, Shareholder Advisory (Los Angeles)", "Los Angeles"),
    ("2027 Summer Associate \u2013 Generalist \u2013 New York", "New York"),
    ("2027 Analyst - Shareholder Advisory", ""),
    ("2027 Analyst Program", ""),
])
def test_place_from_title(title, place):
    cfg = {"filters": {"locations_exclude": ["london"]}}
    with mock.patch.object(js, "load_json", lambda path, default=None: cfg):
        assert _fetch(_label("Level", "Analyst"), title, place_from_title=True)["location"] == place

