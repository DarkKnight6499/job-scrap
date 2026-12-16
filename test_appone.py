"""Paychex AppOne portal RSS fetcher."""
from unittest import mock

import pytest

import job_scout as js
import validate_config as vc

FEED = b"""<?xml version='1.0' encoding='iso-8859-1' ?>
<rss version='2.0'><channel><title>Pennington Partners & Co Jobs</title>
<item>
   <title><![CDATA[Service Desk Specialist (Automation & AI)  (PA, Pittsburgh)]]></title>
   <description><![CDATA[<p><strong>Job Summary:</strong></p><p>Support the desk&rsquo;s users.</p>]]></description>
   <link>https://recruiting.myapps.paychex.com/appone/MainInfoReq.asp?R_ID=7229656&amp;B_ID=91&amp;fid=1&amp;SearchScreenID=23985&amp;ssbgcolor=#FFFFFF</link>
   <pubDate>Tue, 24 Nov 2026 00:00:00 GMT</pubDate>
</item>
<item>
   <title><![CDATA[Analyst   (Bath, BA1 2HN UK)]]></title>
   <description><![CDATA[x]]></description>
   <link>https://recruiting.myapps.paychex.com/appone/MainInfoReq.asp?R_ID=7234190&amp;B_ID=91</link>
   <pubDate>bad</pubDate>
</item>
</channel></rss>"""


def test_appone_reads_title_location_date_url_and_description():
    with mock.patch.object(js, "http", return_value=FEED):
        jobs, complete = js.appone(dict(portal="23985"))
    assert complete and [j["id"] for j in jobs] == ["7229656", "7234190"]
    a, b = jobs
    assert a["title"] == "Service Desk Specialist (Automation & AI)"
    assert a["location"] == "Pittsburgh, PA" and a["posted"] == "2026-11-24"
    assert a["url"] == "https://recruiting.myapps.paychex.com/appone/MainInfoReq.asp?R_ID=7229656&B_ID=91&fid=1&SearchScreenID=23985"
    assert "Job Summary" in a["desc"] and "<p>" not in a["desc"]
    assert b["location"] == "Bath, BA1 2HN UK" and b["posted"] == ""


def test_appone_empty_feed_is_empty_but_a_non_feed_raises():
    with mock.patch.object(js, "http", return_value=b"<?xml version='1.0'?><rss><channel></channel></rss>"):
        assert js.appone(dict(portal="1")) == ([], True)
    with mock.patch.object(js, "http", return_value=b"<html>not found</html>"):
        with pytest.raises(ValueError):
            js.appone(dict(portal="1"))


def test_appone_is_registered_and_keyed_by_portal():
    assert js.FETCH["appone"] is js.appone and vc.REQUIRED_FIELDS["appone"] == ("portal",)
    assert vc.endpoints(dict(ats="appone", portal="1")) != vc.endpoints(dict(ats="appone", portal="2"))
