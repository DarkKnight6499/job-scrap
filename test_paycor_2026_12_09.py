"""Offline tests for the Paycor Recruiting fetcher; all HTTP is mocked. The fixture mirrors the table seen in a browser
on Quantinno's careers iframe 2026-12-09: a link cell per job and a location cell."""
from unittest import mock

import pytest

import job_scout as js
import validate_config as vc
from test_fetchers import fake_http

CID = "8a7883c69520a6c80195806fb5361f35"
PAGE = f"""<html><body><table id="gnewtonJobsTable">
<tr><th>Job Title</th><th>Location</th></tr>
<tr class="gnewtonJobNode"><td><a href="JobIntroduction.action?clientId={CID}&amp;id=8a7883a8a184746e01a1c0e7025f7299&amp;source=&amp;lang=en">Portfolio Strategy, Analyst</a></td><td> New York, NY </td></tr>
<tr class="gnewtonJobNode"><td><a href="/career/JobIntroduction.action?clientId={CID}&amp;id=8a7883a8a184746e01a1c0e7025f7300&amp;source=&amp;lang=en">Investor Relations, Vice President</a></td><td></td><td>New York, NY</td></tr>
<tr class="gnewtonJobNode"><td><a href="JobIntroduction.action?clientId={CID}&amp;id=8a7883a8a184746e01a1c0e7025f7299&amp;source=&amp;lang=en">dup</a></td><td>X</td></tr>
</table><script>var CareerHome = 1;</script></body></html>"""


@pytest.fixture(autouse=True)
def no_live_http():
    with mock.patch.object(js, "http", side_effect=AssertionError("HTTP must be mocked")):
        yield


def test_paycor_reads_rows_locations_absolute_urls_and_dedupes():
    with mock.patch.object(js, "http", side_effect=fake_http({f"CareerHome.action?clientId={CID}": PAGE})):
        jobs, complete = js.paycor(dict(client_id=CID))
    assert complete is True
    assert [(j["title"], j["location"]) for j in jobs] == [
        ("Portfolio Strategy, Analyst", "New York, NY"), ("Investor Relations, Vice President", "New York, NY")]
    assert jobs[0]["id"] == "8a7883a8a184746e01a1c0e7025f7299"
    for j in jobs:
        assert j["url"].startswith("https://recruitingbypaycor.com/career/JobIntroduction.action?clientId=")
        assert "&amp;" not in j["url"]


def test_paycor_empty_board_is_empty_but_a_redirect_raises():
    empty = '<html><table id="gnewtonJobsTable"></table><form action="CareerHome.action"></form></html>'
    with mock.patch.object(js, "http", side_effect=fake_http({"CareerHome.action": empty})):
        assert js.paycor(dict(client_id=CID)) == ([], True)
    with mock.patch.object(js, "http", side_effect=fake_http({"CareerHome.action": "<html>Careers - Example Co</html>"})):
        with pytest.raises(ValueError):
            js.paycor(dict(client_id=CID))


def test_paycor_is_registered_and_requires_client_id():
    assert js.FETCH["paycor"] is js.paycor and vc.REQUIRED_FIELDS["paycor"] == ("client_id",)
